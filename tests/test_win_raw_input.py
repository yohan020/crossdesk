"""Native packet layout, failure cleanup, and real registration without hooks."""

import ctypes as C
from types import SimpleNamespace
import sys

import pytest

from crossdesk.win_raw_input import (WindowsRawMouse, Win32, RAWINPUT, RAWINPUTHEADER, RAWMOUSE,
                                     RAWINPUTDEVICE, U32, RID_INPUT, WM_INPUT, WM_CLOSE, MSG)


def packet_api(packet, count=None):
    calls = []
    def read(handle, command, target, size, header_size):
        assert command == RID_INPUT and header_size == C.sizeof(RAWINPUTHEADER)
        assert C.cast(size, C.POINTER(U32)).contents.value == C.sizeof(RAWINPUT)
        C.memmove(target, C.byref(packet), C.sizeof(packet))
        return C.sizeof(packet) if count is None else count
    api = SimpleNamespace(GetRawInputData=read,
        DefWindowProcW=lambda *args: calls.append(("default", *args)),
        PostMessageW=lambda *args: calls.append(("post", *args)),
        error=lambda operation: OSError(operation))
    return api, calls


def mouse_packet(flags=0, dx=17, dy=-4):
    packet = RAWINPUT()
    packet.header.dwSize = C.sizeof(packet)
    packet.mouse.usFlags = flags
    packet.mouse.lLastX, packet.mouse.lLastY = dx, dy
    return packet


def test_native_packet_layout_uses_signed_32_bit_deltas_and_pointer_sized_handles():
    assert C.sizeof(RAWMOUSE) == 24
    assert RAWMOUSE.lLastX.offset == 12 and RAWMOUSE.lLastY.offset == 16
    assert C.sizeof(RAWINPUTHEADER) == (24 if C.sizeof(C.c_void_p) == 8 else 16)
    assert C.sizeof(RAWINPUTDEVICE) == (16 if C.sizeof(C.c_void_p) == 8 else 12)
    assert C.sizeof(MSG) == (48 if C.sizeof(C.c_void_p) == 8 else 32)


def test_raw_packet_routes_once_and_always_runs_native_foreground_cleanup():
    api, calls = packet_api(mouse_packet())
    routed = []
    reader = WindowsRawMouse(lambda *args: routed.append(args), api)
    assert reader._window_proc(123, WM_INPUT, 0, 456) == 0
    assert routed == [(0, 17, -4)]
    assert calls == [("default", 123, WM_INPUT, 0, 456)]
    assert reader.error is None


@pytest.mark.parametrize("count", [0, C.sizeof(RAWINPUTHEADER), 0xFFFFFFFF])
def test_invalid_raw_input_fails_closed_and_requests_cleanup_instead_of_escaping_callback(count):
    api, calls = packet_api(mouse_packet(), count)
    reader = WindowsRawMouse(lambda *_: pytest.fail("Invalid packet was routed"), api)
    reader.ready.set()
    reader._window_proc(123, WM_INPUT, 1, 456)
    assert reader.error is not None and not reader.ready.is_set()
    assert calls == [("post", 123, WM_CLOSE, 0, 0), ("default", 123, WM_INPUT, 1, 456)]


def test_native_callback_failure_is_observable_and_keeps_system_cleanup():
    api, calls = packet_api(mouse_packet(flags=1))
    def unsupported(*_):
        raise RuntimeError("Unsupported absolute device")
    reader = WindowsRawMouse(unsupported, api)
    reader._window_proc(123, WM_INPUT, 0, 456)
    assert str(reader.error) == "Unsupported absolute device"
    assert calls[-1] == ("default", 123, WM_INPUT, 0, 456)


def test_stopped_reader_does_not_forward_queued_raw_packets():
    api, calls = packet_api(mouse_packet())
    reader = WindowsRawMouse(lambda *_: pytest.fail("Stopped input was routed"), api)
    reader.stopping.set()
    reader._window_proc(123, WM_INPUT, 0, 456)
    assert calls == [("default", 123, WM_INPUT, 0, 456)]


def test_raw_backend_startup_failure_is_reported_without_a_live_thread(monkeypatch):
    import crossdesk.win_raw_input as module
    def unavailable():
        raise OSError("Raw input unavailable")
    monkeypatch.setattr(module, "Win32", unavailable)
    reader = WindowsRawMouse(lambda *_: None)
    with pytest.raises(RuntimeError, match="Raw input unavailable"):
        reader.start()
    assert not reader.alive() and not reader.thread.is_alive() and reader.hwnd is None


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows message-only window")
def test_real_raw_registration_is_ready_before_start_returns_and_cleans_up():
    # This owns a hidden raw-input window only; it installs no input hooks,
    # suppresses/injects nothing, and records no physical input.
    api = Win32()
    user = C.WinDLL("user32", use_last_error=True)
    registered = user.GetRegisteredRawInputDevices
    registered.restype, registered.argtypes = U32, (C.POINTER(RAWINPUTDEVICE), C.POINTER(U32), U32)
    def devices():
        count = U32()
        assert registered(None, C.byref(count), C.sizeof(RAWINPUTDEVICE)) != 0xFFFFFFFF
        if not count.value:
            return []
        buffer = (RAWINPUTDEVICE * count.value)()
        assert registered(buffer, C.byref(count), C.sizeof(RAWINPUTDEVICE)) != 0xFFFFFFFF
        return [(item.usUsagePage, item.usUsage, item.dwFlags, item.hwndTarget) for item in buffer]
    before = devices()
    reader = WindowsRawMouse(lambda *_: None, api)
    try:
        reader.start()
        assert reader.alive()
        assert (1, 2, 0x100, reader.hwnd) in devices()
    finally:
        reader.stop()
    assert not reader.thread.is_alive() and reader.hwnd is None
    assert devices() == before
