"""Native plain-text clipboard access, used only by the handoff worker."""

import ctypes
import sys
import time

from .protocol import MAX_CLIPBOARD_BYTES, valid_clipboard_text


class ClipboardError(Exception):
    """No clipboard contents or native exception text should reach diagnostics."""

    def __init__(self, reason="access"):
        self.reason = reason if reason in {"access", "busy", "too_large", "invalid_text", "read", "write"} else "access"
        super().__init__(self.reason)


class WindowsClipboard:
    def __init__(self, owner, user=None, kernel=None):
        self.owner = owner
        self.user = user or ctypes.WinDLL("user32", use_last_error=True)
        self.kernel = kernel or ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = (
            (self.user.OpenClipboard, [ctypes.c_void_p], ctypes.c_int),
            (self.user.CloseClipboard, [], ctypes.c_int),
            (self.user.IsClipboardFormatAvailable, [ctypes.c_uint], ctypes.c_int),
            (self.user.GetClipboardData, [ctypes.c_uint], ctypes.c_void_p),
            (self.user.EmptyClipboard, [], ctypes.c_int),
            (self.user.SetClipboardData, [ctypes.c_uint, ctypes.c_void_p], ctypes.c_void_p),
            (self.kernel.GlobalAlloc, [ctypes.c_uint, ctypes.c_size_t], ctypes.c_void_p),
            (self.kernel.GlobalSize, [ctypes.c_void_p], ctypes.c_size_t),
            (self.kernel.GlobalLock, [ctypes.c_void_p], ctypes.c_void_p),
            (self.kernel.GlobalUnlock, [ctypes.c_void_p], ctypes.c_int),
            (self.kernel.GlobalFree, [ctypes.c_void_p], ctypes.c_void_p),
        )
        for function, arguments, result in signatures:
            function.argtypes, function.restype = arguments, result

    def _open(self, valid):
        for delay in (.01, .02, .04, .08, .08, .08):
            if not valid():
                return False
            if self.user.OpenClipboard(self.owner):
                return True
            time.sleep(delay)
        raise ClipboardError("busy")

    def read(self):
        if not self._open(lambda: True):
            return None
        try:
            # File copies may also advertise a filename as text. Do not turn
            # such copies into plain text on the other computer.
            if self.user.IsClipboardFormatAvailable(15) or not self.user.IsClipboardFormatAvailable(13):
                return None
            handle = self.user.GetClipboardData(13)
            size = self.kernel.GlobalSize(handle) if handle else 0
            if not 2 <= size <= 2 * (MAX_CLIPBOARD_BYTES + 1) + 4096:
                raise ClipboardError("too_large" if size > 2 else "read")
            pointer = self.kernel.GlobalLock(handle)
            if not pointer:
                raise ClipboardError()
            try:
                raw = ctypes.string_at(pointer, size)
                end = next((index for index in range(0, size - 1, 2)
                            if raw[index:index + 2] == b"\0\0"), None)
                if end is None:
                    raise ClipboardError()
                try:
                    text = raw[:end].decode("utf-16-le")
                except UnicodeError:
                    raise ClipboardError("invalid_text") from None
            finally:
                self.kernel.GlobalUnlock(handle)
            if not valid_clipboard_text(text):
                raise ClipboardError("too_large" if len(text.encode("utf-8")) > MAX_CLIPBOARD_BYTES else "invalid_text")
            return text
        finally:
            self.user.CloseClipboard()

    def write(self, text, valid=lambda: True):
        if not valid_clipboard_text(text):
            raise ClipboardError()
        raw = text.encode("utf-16-le") + b"\0\0"
        handle = self.kernel.GlobalAlloc(2, len(raw))
        if not handle:
            raise ClipboardError()
        try:
            pointer = self.kernel.GlobalLock(handle)
            if not pointer:
                raise ClipboardError()
            try:
                ctypes.memmove(pointer, raw, len(raw))
            finally:
                self.kernel.GlobalUnlock(handle)
            if not self._open(valid):
                return
            try:
                if not valid():
                    return
                if not self.user.EmptyClipboard() or not self.user.SetClipboardData(13, handle):
                    raise ClipboardError()
                handle = None  # The system owns the allocation after success.
            finally:
                self.user.CloseClipboard()
        finally:
            if handle:
                self.kernel.GlobalFree(handle)


class MacClipboard:
    def __init__(self, pasteboard=None):
        import AppKit
        from objc import autorelease_pool
        # PyObjC owns the pool's lifetime. Manually draining an Objective-C
        # pool also deallocates it, leaving its Python proxy liable to release
        # that same native object again when the proxy is collected.
        self.api, self.autorelease_pool = AppKit, autorelease_pool
        self.pasteboard = pasteboard

    def _board(self):
        return getattr(self, "pasteboard", None) or self.api.NSPasteboard.generalPasteboard()

    def read(self):
        with self.autorelease_pool():
            board = self._board()
            types = board.types() or ()
            if self.api.NSPasteboardTypeFileURL in types or "NSFilenamesPboardType" in types:
                return None
            # Older Cocoa apps may publish NSStringPboardType, and other apps
            # publish a UTF-16 UTI. Do not require one exact UTF-8 identifier.
            candidates = (self.api.NSPasteboardTypeString,
                          getattr(self.api, "NSStringPboardType", "NSStringPboardType"),
                          "public.utf16-external-plain-text", "public.utf16-plain-text", "public.plain-text")
            offered_text = False
            for format in candidates:
                if format not in types:
                    continue
                offered_text = True
                value = board.stringForType_(format)
                if value is None:
                    continue
                if len(value) > MAX_CLIPBOARD_BYTES:
                    raise ClipboardError("too_large")
                text = str(value)
                if not valid_clipboard_text(text):
                    raise ClipboardError("invalid_text")
                return text
            if offered_text:
                # A promised text value that cannot be read is a failure,
                # not an image/file copy. It must not disappear silently.
                raise ClipboardError("read")
            return None

    def write(self, text, valid=lambda: True):
        if not valid_clipboard_text(text):
            raise ClipboardError()
        with self.autorelease_pool():
            board = self._board()
            if not valid():
                return
            # setString:forType: requires a declared type. Clearing alone is
            # not the publication contract and may leave the copy unreadable.
            board.declareTypes_owner_([self.api.NSPasteboardTypeString], None)
            if not board.setString_forType_(text, self.api.NSPasteboardTypeString):
                raise ClipboardError("write")


def make_clipboard(owner):
    if sys.platform == "win32":
        return WindowsClipboard(owner)
    if sys.platform == "darwin":
        return MacClipboard()
    raise ClipboardError()
