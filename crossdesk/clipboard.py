"""Native plain-text clipboard access, used only by the handoff worker."""

import ctypes
import sys
import time

from .protocol import MAX_CLIPBOARD_BYTES, valid_clipboard_text


class ClipboardError(Exception):
    """No clipboard contents or native exception text should reach diagnostics."""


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
        for _ in range(6):
            if not valid():
                return False
            if self.user.OpenClipboard(self.owner):
                return True
            time.sleep(.01)
        raise ClipboardError()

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
                raise ClipboardError()
            pointer = self.kernel.GlobalLock(handle)
            if not pointer:
                raise ClipboardError()
            try:
                raw = ctypes.string_at(pointer, size)
                end = next((index for index in range(0, size - 1, 2)
                            if raw[index:index + 2] == b"\0\0"), None)
                if end is None:
                    raise ClipboardError()
                text = raw[:end].decode("utf-16-le")
            finally:
                self.kernel.GlobalUnlock(handle)
            if not valid_clipboard_text(text):
                raise ClipboardError()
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
    def __init__(self):
        import AppKit
        from Foundation import NSAutoreleasePool
        self.api, self.pool = AppKit, NSAutoreleasePool

    def read(self):
        pool = self.pool.alloc().init()
        try:
            board = self.api.NSPasteboard.generalPasteboard()
            types = board.types() or ()
            if self.api.NSPasteboardTypeFileURL in types or "NSFilenamesPboardType" in types:
                return None
            if self.api.NSPasteboardTypeString not in types:
                return None
            value = board.stringForType_(self.api.NSPasteboardTypeString)
            if value is None:
                return None
            if len(value) > MAX_CLIPBOARD_BYTES:
                raise ClipboardError()
            text = str(value)
            if not valid_clipboard_text(text):
                raise ClipboardError()
            return text
        finally:
            pool.drain()

    def write(self, text, valid=lambda: True):
        if not valid_clipboard_text(text):
            raise ClipboardError()
        pool = self.pool.alloc().init()
        try:
            board = self.api.NSPasteboard.generalPasteboard()
            if not valid():
                return
            board.clearContents()
            if not board.setString_forType_(text, self.api.NSPasteboardTypeString):
                raise ClipboardError()
        finally:
            pool.drain()


def make_clipboard(owner):
    if sys.platform == "win32":
        return WindowsClipboard(owner)
    if sys.platform == "darwin":
        return MacClipboard()
    raise ClipboardError()
