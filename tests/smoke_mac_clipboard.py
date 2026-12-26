"""Native macOS clipboard worker check using a private, disposable pasteboard.

Run: .venv/bin/python -m tests.smoke_mac_clipboard
Never reads or overwrites the user's general clipboard; no input hooks.
"""

import sys
import threading
import argparse
import gc


def main():
    if sys.platform != "darwin":
        raise SystemExit("This native smoke check requires macOS.")
    from AppKit import NSPasteboard, NSPasteboardTypeString, NSStringPboardType
    from objc import autorelease_pool
    from crossdesk.clipboard import MacClipboard
    from crossdesk.protocol import MAX_CLIPBOARD_BYTES

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=1000)
    args = parser.parse_args()
    if not 1 <= args.iterations <= 100000:
        parser.error("--iterations must be 1..100000")
    errors = []
    def worker():
        try:
            # Create, use, and dispose of the private board on one worker.
            # PyObjC owns every pool; never manually drain/release its proxy.
            with autorelease_pool():
                board = NSPasteboard.pasteboardWithUniqueName()
                try:
                    clipboard = MacClipboard(pasteboard=board)
                    board.declareTypes_owner_([NSStringPboardType], None)
                    assert board.setString_forType_("legacy text", NSStringPboardType)
                    assert clipboard.read() == "legacy text"
                    for text in ("CrossDesk native test", "한글\n😀", "", "😀" * (MAX_CLIPBOARD_BYTES // 4)):
                        clipboard.write(text)
                        assert clipboard.read() == text
                        reader = NSPasteboard.pasteboardWithName_(board.name())
                        assert reader.stringForType_(NSPasteboardTypeString) == text
                    for index in range(args.iterations):
                        text = f"CrossDesk {index} 한글 😀"
                        clipboard.write(text)
                        assert clipboard.read() == text
                        # Exercise delayed Python proxy collection as well as
                        # rapid native autorelease-pool creation/destruction.
                        if index % 50 == 0:
                            gc.collect()
                finally:
                    board.releaseGlobally()
        except BaseException as error:
            # Only a safe error type is reported, never any pasteboard data.
            errors.append(type(error).__name__)
    thread = threading.Thread(target=worker, daemon=True, name="crossdesk-clipboard-smoke")
    thread.start()
    thread.join(timeout=30)
    assert not thread.is_alive(), "Native private pasteboard worker timed out"
    assert not errors, "Native private pasteboard check failed: " + ", ".join(errors)
    print(f"Native macOS private pasteboard: Unicode/empty/256 KiB + {args.iterations} repeated roundtrips with GC OK; general clipboard untouched")


if __name__ == "__main__":
    main()
