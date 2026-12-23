"""Real Windows raw-input window and hook lifecycle, without remote ownership.

No events are stored, suppressed, injected, or sent. Run manually on Windows:
python -m tests.smoke_capture
"""

import sys

from crossdesk.native import NativeCapture, prepare_platform


def main():
    if sys.platform != "win32":
        raise RuntimeError("This smoke check is for the Windows Raw Input backend.")
    prepare_platform()
    noop = lambda *_: None
    capture = NativeCapture(noop, noop, noop, noop, noop, lambda: False, lambda: False)
    try:
        capture.start()
        assert capture.alive() and capture.raw_mouse.hwnd
        print("Raw input window and mouse/keyboard hooks ready; ownership stays local", flush=True)
    finally:
        capture.stop()
        for listener in (capture.mouse_listener, capture.keyboard_listener):
            listener.join(timeout=2)
    assert capture.raw_mouse.hwnd is None and not capture.raw_mouse.thread.is_alive()
    assert not capture.mouse_listener.is_alive() and not capture.keyboard_listener.is_alive()
    print("Raw registration/window and both hooks removed; no cursor movement injected", flush=True)


if __name__ == "__main__":
    main()
