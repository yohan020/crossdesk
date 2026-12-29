"""Native API contracts without accessing the user's real clipboard."""

import ctypes
from contextlib import contextmanager
import sys
import threading
from types import SimpleNamespace

import pytest

from crossdesk.clipboard import ClipboardError, MacClipboard, WindowsClipboard
from crossdesk.protocol import MAX_CLIPBOARD_BYTES


class Function:
    def __init__(self, action):
        self.action = action
    def __call__(self, *args):
        return self.action(*args)


class WinAPI:
    def __init__(self, text="복사\r\n한글 😀", files=False):
        self.buffers, self.freed, self.unlocks = {}, [], []
        self.opens, self.closes, self.emptied = [], 0, 0
        self.fail_open = self.fail_set = self.fail_alloc = self.fail_lock = False
        self.files, self.has_text = files, True
        self.handle = self.allocate((text.encode("utf-16-le") + b"\0\0") if text is not None else b"\0\0")
        for name in ("OpenClipboard", "CloseClipboard", "IsClipboardFormatAvailable", "GetClipboardData",
                     "EmptyClipboard", "SetClipboardData", "GlobalAlloc", "GlobalSize", "GlobalLock",
                     "GlobalUnlock", "GlobalFree"):
            setattr(self, name, Function(getattr(self, name)))
    def allocate(self, raw):
        buffer = ctypes.create_string_buffer(raw, len(raw))
        handle = ctypes.addressof(buffer)
        self.buffers[handle] = buffer
        return handle
    def OpenClipboard(self, owner):
        self.opens.append(owner)
        return not self.fail_open
    def CloseClipboard(self):
        self.closes += 1
        return True
    def IsClipboardFormatAvailable(self, format):
        return self.files if format == 15 else self.has_text
    def GetClipboardData(self, format):
        return self.handle
    def EmptyClipboard(self):
        self.emptied += 1
        return True
    def SetClipboardData(self, format, handle):
        if self.fail_set:
            return 0
        self.handle = handle
        return handle
    def GlobalAlloc(self, flags, size):
        assert flags == 2
        return 0 if self.fail_alloc else self.allocate(bytes(size))
    def GlobalSize(self, handle):
        return len(self.buffers[handle])
    def GlobalLock(self, handle):
        return 0 if self.fail_lock else handle
    def GlobalUnlock(self, handle):
        self.unlocks.append(handle)
    def GlobalFree(self, handle):
        self.freed.append(handle)
        del self.buffers[handle]


def test_windows_unicode_roundtrip_and_system_ownership():
    api = WinAPI()
    clipboard = WindowsClipboard(123456, api, api)
    assert clipboard.read() == "복사\r\n한글 😀"
    for text in ("", "안녕\nhello 🌍", "x" * MAX_CLIPBOARD_BYTES):
        clipboard.write(text)
        assert clipboard.read() == text
        assert api.handle not in api.freed
    assert set(api.opens) == {123456}  # Never EmptyClipboard with NULL owner.
    assert len(api.opens) == api.closes
    assert api.GetClipboardData.restype is ctypes.c_void_p


@pytest.mark.parametrize("files,has_text", [(True, True), (False, False)])
def test_windows_does_not_convert_files_or_nontext(files, has_text):
    api = WinAPI(files=files)
    api.has_text = has_text
    assert WindowsClipboard(1, api, api).read() is None
    assert api.closes == 1 and api.emptied == 0


@pytest.mark.parametrize("failure", ["fail_alloc", "fail_lock", "fail_set"])
def test_windows_failure_releases_owned_memory_and_open_handle(failure):
    api = WinAPI()
    original = api.handle
    setattr(api, failure, True)
    with pytest.raises(ClipboardError):
        WindowsClipboard(1, api, api).write("new text")
    assert set(api.buffers) == {original}
    assert len(api.opens) == api.closes


def test_windows_busy_retry_is_bounded(monkeypatch):
    api = WinAPI()
    api.fail_open = True
    sleeps = []
    monkeypatch.setattr("crossdesk.clipboard.time.sleep", sleeps.append)
    with pytest.raises(ClipboardError):
        WindowsClipboard(1, api, api).read()
    assert len(sleeps) == 6 and sum(sleeps) <= .311


def test_windows_canceled_write_does_not_clear():
    api = WinAPI()
    WindowsClipboard(1, api, api).write("new", lambda: False)
    assert not api.opens and api.emptied == 0 and len(api.freed) == 1


@pytest.mark.parametrize("raw", [b"a\0b\0", b"\0\xd8\0\0", bytes((MAX_CLIPBOARD_BYTES + 1) * 2 + 4097)])
def test_windows_rejects_unterminated_invalid_or_large_native_text(raw):
    api = WinAPI()
    api.handle = api.allocate(raw)
    with pytest.raises((ClipboardError, UnicodeError)):
        WindowsClipboard(1, api, api).read()
    assert api.closes == 1


class Board:
    def __init__(self):
        self.value, self.formats, self.cleared = "맥 😀\ntext", ["text"], 0
        self.accept = True
        self.declared = False
    def types(self):
        return self.formats
    def stringForType_(self, format):
        return self.value
    def declareTypes_owner_(self, formats, owner):
        assert owner is None
        self.cleared += 1
        self.formats = list(formats)
        self.declared = True
    def setString_forType_(self, text, format):
        # Match the documented NSPasteboard contract instead of accepting
        # any undeclared write (which masked the original publication bug).
        if not self.declared or format not in self.formats:
            return False
        self.value = text
        return self.accept


def mac_fake():
    board, drained = Board(), []
    clipboard = MacClipboard.__new__(MacClipboard)
    clipboard.api = SimpleNamespace(NSPasteboardTypeString="text", NSPasteboardTypeFileURL="file",
                                    NSPasteboard=SimpleNamespace(generalPasteboard=lambda: board))
    @contextmanager
    def managed_pool():
        owner = threading.get_ident()
        try:
            yield  # No native pool object or manual drain/release is exposed.
        finally:
            assert threading.get_ident() == owner
            drained.append(True)
    clipboard.autorelease_pool = managed_pool
    return clipboard, board, drained


def test_mac_unicode_empty_cancel_and_autorelease_pool():
    clipboard, board, drained = mac_fake()
    assert clipboard.read() == "맥 😀\ntext"
    clipboard.write("")
    assert board.value == "" and board.cleared == 1
    clipboard.write("ignored", lambda: False)
    assert board.cleared == 1 and len(drained) == 3


@pytest.mark.parametrize("formats", [[], ["image"], ["text", "file"], ["text", "NSFilenamesPboardType"]])
def test_mac_unsupported_copy_leaves_other_clipboard_alone(formats):
    clipboard, board, drained = mac_fake()
    board.formats = formats
    assert clipboard.read() is None
    assert drained and not board.cleared


def test_mac_failed_write_exits_managed_pool():
    clipboard, board, drained = mac_fake()
    board.accept = False
    with pytest.raises(ClipboardError):
        clipboard.write("test")
    assert len(drained) == 1


@pytest.mark.parametrize("format", ["NSStringPboardType", "public.utf16-plain-text", "public.utf16-external-plain-text", "public.plain-text"])
def test_mac_reads_text_published_with_legacy_or_utf16_formats(format):
    clipboard, board, _ = mac_fake()
    board.formats = [format]
    assert clipboard.read() == "맥 😀\ntext"


def test_mac_declares_text_before_publishing_and_other_readers_see_it():
    clipboard, board, _ = mac_fake()
    board.formats = ["image"]
    clipboard.write("새로운 텍스트 😀")
    assert board.formats == ["text"] and board.declared
    assert clipboard.read() == "새로운 텍스트 😀"


def test_mac_advertised_but_unreadable_text_does_not_silently_skip_transfer():
    clipboard, board, drained = mac_fake()
    board.value = None
    with pytest.raises(ClipboardError) as error:
        clipboard.read()
    assert error.value.reason == "read" and len(drained) == 1


def test_mac_constructor_uses_the_pyobjc_managed_pool(monkeypatch):
    fake, board, exited = mac_fake()
    monkeypatch.setitem(sys.modules, "AppKit", fake.api)
    monkeypatch.setitem(sys.modules, "objc", SimpleNamespace(autorelease_pool=fake.autorelease_pool))
    # Using the previous manual NSAutoreleasePool path must fail this test.
    monkeypatch.setitem(sys.modules, "Foundation", SimpleNamespace(NSAutoreleasePool=object()))
    clipboard = MacClipboard(pasteboard=board)
    clipboard.write("한글 😀")
    assert clipboard.read() == "한글 😀"
    assert len(exited) == 2


def test_mac_repeated_worker_operations_balance_pool_exit_on_every_path():
    clipboard, board, exited = mac_fake()
    errors = []
    def worker():
        try:
            for index in range(500):
                clipboard.write(f"text {index} 😀")
                assert clipboard.read() == f"text {index} 😀"
            clipboard.write("canceled", lambda: False)
            board.accept = False
            with pytest.raises(ClipboardError):
                clipboard.write("rejected")
            board.value = None
            with pytest.raises(ClipboardError):
                clipboard.read()
        except BaseException as error:
            errors.append(error)
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout=3)
    assert not thread.is_alive() and not errors
    assert len(exited) == 1003
