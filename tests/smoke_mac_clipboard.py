"""Native macOS clipboard worker check using a private, disposable pasteboard.

Run: .venv/bin/python -m tests.smoke_mac_clipboard
Never reads or overwrites the user's general clipboard; no input hooks.
"""

import sys
import threading


def main():
    if sys.platform != "darwin":
        raise SystemExit("This native smoke check requires macOS.")
    from AppKit import NSPasteboard, NSPasteboardTypeString, NSStringPboardType
    from Foundation import NSAutoreleasePool
    from crossdesk.clipboard import MacClipboard
    from crossdesk.protocol import MAX_CLIPBOARD_BYTES

    pool = NSAutoreleasePool.alloc().init()
    board = NSPasteboard.pasteboardWithUniqueName()
    errors = []
    def worker():
        worker_pool = NSAutoreleasePool.alloc().init()
        try:
            clipboard = MacClipboard(pasteboard=board)
            # Exercise read-side legacy type handling before declaring modern text.
            board.declareTypes_owner_([NSStringPboardType], None)
            assert board.setString_forType_("legacy text", NSStringPboardType)
            assert clipboard.read() == "legacy text"
            for text in ("CrossDesk native test", "한글\n😀", "", "😀" * (MAX_CLIPBOARD_BYTES // 4)):
                clipboard.write(text)
                assert clipboard.read() == text
                reader = NSPasteboard.pasteboardWithName_(board.name())
                assert reader.stringForType_(NSPasteboardTypeString) == text
        except BaseException as error:
            # Only a safe error type is reported, never any pasteboard data.
            errors.append(type(error).__name__)
        finally:
            worker_pool.drain()
    thread = threading.Thread(target=worker, daemon=True, name="crossdesk-clipboard-smoke")
    try:
        thread.start()
        thread.join(timeout=10)
        assert not thread.is_alive(), "Native private pasteboard worker timed out"
        assert not errors, "Native private pasteboard check failed: " + ", ".join(errors)
        print("Native macOS private pasteboard: legacy/Unicode/empty/256 KiB roundtrip OK; general clipboard untouched")
    finally:
        if not thread.is_alive():
            board.releaseGlobally()
        pool.drain()


if __name__ == "__main__":
    main()
