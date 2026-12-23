from types import SimpleNamespace
import os
import sys

import pytest

from crossdesk.native import NativeCapture, NativeOutput, check_permissions


class Suppressed(Exception):
    pass


def capture(remote=False):
    value = NativeCapture.__new__(NativeCapture)
    calls = []
    state = {"remote": remote}
    value.mouse_remote = value.keyboard_remote = lambda: state["remote"]
    value.on_delta = lambda *args: calls.append(("delta", *args))
    value.on_move = lambda *args: calls.append(("move", *args))
    value.on_button = lambda *args: calls.append(("button", *args))
    value.on_scroll = lambda *args: calls.append(("scroll", *args))
    value.on_key = lambda *args: calls.append(("key", *args))
    def suppress():
        raise Suppressed
    value.mouse_listener = value.keyboard_listener = SimpleNamespace(suppress_event=suppress)
    return value, calls, state


def test_windows_legacy_movement_is_suppressed_without_duplicate_remote_delta():
    value, calls, _ = capture(remote=True)
    data = SimpleNamespace(flags=0, pt=SimpleNamespace(x=971, y=538))
    with pytest.raises(Suppressed):
        value._win_mouse(0x200, data)
    assert not calls


def test_windows_raw_motion_only_routes_during_remote_control_and_never_clips():
    value, calls, state = capture()
    value._win_raw_mouse(0, 30, -6)
    assert not calls
    state["remote"] = True
    value._win_raw_mouse(0, 30, -6)
    value._win_raw_mouse(8, -12, 2)  # MOUSE_MOVE_NOCOALESCE is still relative.
    value._win_raw_mouse(0, 0, 0)
    assert calls == [("delta", 30, -6), ("delta", -12, 2)]


def test_windows_absolute_device_never_turns_coordinates_into_huge_deltas():
    value, calls, state = capture()
    value._win_raw_mouse(1, 65535, 32768)
    assert not calls
    state["remote"] = True
    with pytest.raises(RuntimeError, match="절대 좌표"):
        value._win_raw_mouse(3, 65535, 32768)
    assert not calls


def test_raw_capture_failure_is_visible_and_startup_cleans_up_before_enabling_hooks():
    value, _, _ = capture()
    stopped = []
    def failed_start():
        raise RuntimeError("Raw registration failed")
    value.raw_mouse = SimpleNamespace(start=failed_start, stop=lambda: stopped.append("raw"),
                                      alive=lambda: False, error=OSError("Raw registration failed"))
    listener = SimpleNamespace(start=lambda: pytest.fail("Hook started without raw input"),
                               stop=lambda: stopped.append("hook"), is_alive=lambda: True)
    value.mouse_listener = value.keyboard_listener = listener
    assert not value.alive() and "Raw registration failed" in value.failure_reason()
    with pytest.raises(RuntimeError, match="Raw registration failed"):
        value.start()
    assert stopped == ["hook", "hook", "raw"]


def test_windows_receiver_does_not_register_raw_mouse_input(monkeypatch):
    import crossdesk.win_raw_input as raw_module
    def forbidden(*_):
        pytest.fail("Receiver must not create a raw mouse window")
    keyboard = SimpleNamespace(Listener=lambda **kwargs: SimpleNamespace())
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "pynput", SimpleNamespace(keyboard=keyboard))
    monkeypatch.setattr(raw_module, "WindowsRawMouse", forbidden)
    noop = lambda *_: None
    value = NativeCapture(noop, noop, noop, noop, noop, lambda: False, lambda: False, capture_mouse=False)
    assert value.raw_mouse is None and value.mouse_listener is None


def test_raw_motion_crosses_screen_and_returns_without_moving_source_during_ownership():
    from crossdesk.engine import SourceRouter, ReceiverSink
    from crossdesk.geometry import Screen
    from .helpers import FakeOutput, FakeHost, FakeChannel
    source_output, receiver_output = FakeOutput(), FakeOutput()
    source_output.position((1917, 400))
    router = SourceRouter(Screen(0, 0, 1920, 1080), source_output, lambda _: None)
    channel = FakeChannel()
    sink = ReceiverSink(Screen(0, 0, 1440, 900), receiver_output,
        lambda message: router.message("right", channel, message), lambda _: None, platform="darwin")
    sink.ready("win32")
    channel.send = lambda message: (sink.message(message), True)[1]
    router.host = FakeHost({"right": channel})
    value, _, _ = capture()
    value.mouse_remote, value.keyboard_remote = router.mouse_remote, router.keyboard_remote
    value.on_move, value.on_delta = router.local_move, router.delta
    with pytest.raises(Suppressed):
        value._win_mouse(0x200, SimpleNamespace(flags=0, pt=SimpleNamespace(x=1919, y=400)))
    assert sink.active and source_output.position_value == (1917, 400)
    entry = receiver_output.position_value
    value._win_raw_mouse(0, 20, 0)
    value._win_raw_mouse(0, 20, 0)
    assert receiver_output.position_value[0] == entry[0] + 40
    assert source_output.position_value == (1917, 400)
    value._win_raw_mouse(0, -60, 0)
    assert not sink.active and not router.mouse_remote()
    assert source_output.position_value[0] == 1907


def test_windows_injected_events_do_not_feed_back():
    value, calls, _ = capture(remote=True)
    assert value._win_mouse(0x200, SimpleNamespace(flags=1)) is False
    assert value._win_keyboard(0x100, SimpleNamespace(flags=0x10, vkCode=65)) is False
    assert not calls


def test_windows_transition_event_is_also_suppressed():
    value, calls, state = capture()
    value.on_move = lambda *_: state.update(remote=True)
    with pytest.raises(Suppressed):
        value._win_mouse(0x200, SimpleNamespace(flags=0, pt=SimpleNamespace(x=1919, y=400)))


def test_windows_modifier_sides_and_keyboard_suppression():
    value, calls, _ = capture(remote=True)
    with pytest.raises(Suppressed):
        value._win_keyboard(0x100, SimpleNamespace(flags=1, vkCode=17, scanCode=29))
    assert calls == [("key", "ctrl_r", True)]


@pytest.fixture
def quartz(monkeypatch):
    q = SimpleNamespace(kCGEventKeyDown=10, kCGEventKeyUp=11, kCGEventFlagsChanged=12,
                        kCGKeyboardEventKeycode=9, kCGEventSourceUnixProcessID=41,
                        kCGEventFlagMaskAlphaShift=65536,
                        CGEventGetIntegerValueField=lambda event, field: event.get(field, 0),
                        CGEventGetFlags=lambda event: event.get("flags", 0))
    monkeypatch.setitem(sys.modules, "Quartz", q)
    return q


def test_mac_physical_keys_and_modifier_release(quartz):
    value, calls, _ = capture(remote=True)
    assert value._mac_keyboard(10, {9: 0}) is None  # mac virtual key 0 = A
    value._mac_keyboard(12, {9: 59, "flags": 1})
    value._mac_keyboard(12, {9: 59, "flags": 0})
    assert calls == [("key", "a", True), ("key", "ctrl_l", True), ("key", "ctrl_l", False)]


def test_mac_caps_lock_does_not_remain_held(quartz):
    value, calls, _ = capture(remote=True)
    value._mac_keyboard(12, {9: 57, "flags": 65536})
    assert calls == [("key", "caps_lock", True), ("key", "caps_lock", False)]


def test_mac_own_injected_keys_are_ignored(quartz):
    value, calls, _ = capture(remote=True)
    event = {9: 0, 41: os.getpid()}
    assert value._mac_keyboard(10, event) is event
    assert not calls


def test_fractional_scroll_accumulates_instead_of_disappearing():
    output = NativeOutput.__new__(NativeOutput)
    calls = []
    output.mouse = SimpleNamespace(scroll=lambda *args: calls.append(args))
    output.scroll_x = output.scroll_y = 0.0
    output.platform = "win32"
    for _ in range(4):
        output.scroll(0, 0.25)
    assert len(calls) == 4
    assert sum(int(dy * 120) for dx, dy in calls) == 120


def test_windows_scroll_preserves_small_units_and_signed_residuals():
    output = NativeOutput.__new__(NativeOutput)
    calls = []
    output.platform = "win32"
    output.mouse = SimpleNamespace(scroll=lambda dx, dy: calls.append((int(dx * 120), int(dy * 120))))
    output.reset_scroll()
    for _ in range(2):
        output.scroll(0.0625, -0.0625)
    assert calls == [(7, -7), (8, -8)]


def test_mac_scroll_uses_lines_and_retains_fractional_lines(monkeypatch):
    posted = []
    def create(source, units, count, y, x):
        return {"units": units, "count": count, "y": y, "x": x}
    q = SimpleNamespace(kCGScrollEventUnitLine=1, kCGEventSourceUnixProcessID=41, kCGHIDEventTap=0,
                        CGEventCreateScrollWheelEvent=create,
                        CGEventSetIntegerValueField=lambda event, field, value: event.update({field: value}),
                        CGEventPost=lambda tap, event: posted.append(event))
    monkeypatch.setitem(sys.modules, "Quartz", q)
    output = NativeOutput.__new__(NativeOutput)
    output.platform = "darwin"
    output.reset_scroll()
    output.scroll(0, 1)
    assert posted[0]["units"] == 1 and posted[0]["y"] == 3
    output.scroll(0.25, -0.25)
    assert len(posted) == 1
    output.scroll(0.25, -0.25)
    assert posted[-1]["x"] == 1 and posted[-1]["y"] == -1
    assert all(event[41] == os.getpid() for event in posted)


def test_scroll_residue_is_cleared_when_control_leaves():
    output = NativeOutput.__new__(NativeOutput)
    output.scroll_x, output.scroll_y = 0.4, -0.4
    output.reset_scroll()
    assert output.scroll_x == output.scroll_y == 0


def test_mac_permissions_use_hiservices_without_quartz_ax_export(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "HIServices", SimpleNamespace(AXIsProcessTrusted=lambda: True))
    monkeypatch.setitem(sys.modules, "Quartz", SimpleNamespace(CGPreflightListenEventAccess=lambda: True))
    check_permissions()


def test_mac_missing_permissions_request_user_consent_and_refuse_start(monkeypatch):
    requests = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "HIServices", SimpleNamespace(
        AXIsProcessTrusted=lambda: False, kAXTrustedCheckOptionPrompt="prompt",
        AXIsProcessTrustedWithOptions=lambda options: requests.append("accessibility")))
    monkeypatch.setitem(sys.modules, "Quartz", SimpleNamespace(
        CGPreflightListenEventAccess=lambda: False,
        CGRequestListenEventAccess=lambda: requests.append("input-monitoring")))
    with pytest.raises(RuntimeError, match="macOS"):
        check_permissions()
    assert requests == ["accessibility", "input-monitoring"]


@pytest.mark.parametrize("injected", [0, 1])
@pytest.mark.parametrize("delta", [-30, 120])
def test_windows_thumb_wheel_routes_signed_fractional_horizontal_input(injected, delta):
    value, calls, _ = capture(remote=True)
    data = SimpleNamespace(flags=injected, mouseData=(delta & 0xFFFF) << 16)
    with pytest.raises(Suppressed):
        value._win_mouse(0x020E, data)
    assert calls == [("scroll", delta / 120, 0)]


def test_vertical_wheel_keeps_existing_filter_and_vertical_axis():
    value, calls, _ = capture(remote=True)
    assert value._win_mouse(0x020A, SimpleNamespace(flags=1, mouseData=120 << 16)) is False
    assert not calls
    with pytest.raises(Suppressed):
        value._win_mouse(0x020A, SimpleNamespace(flags=0, mouseData=120 << 16))
    assert calls == [("scroll", 0, 1)]


@pytest.mark.parametrize("injected", [0, 1])
@pytest.mark.parametrize("number,name", [(1, "x1"), (2, "x2")])
def test_windows_side_buttons_include_driver_generated_down_and_up(injected, number, name):
    value, calls, _ = capture(remote=True)
    for message in (0x020B, 0x020C):
        with pytest.raises(Suppressed):
            value._win_mouse(message, SimpleNamespace(flags=injected, mouseData=number << 16))
    assert calls == [("button", name, True), ("button", name, False)]


@pytest.mark.parametrize("follow_keyboard", [True, False])
@pytest.mark.parametrize("code,name", [(0xA6, "x1"), (0xA7, "x2")])
def test_driver_browser_keys_follow_mouse_even_when_keyboard_stays_local(follow_keyboard, code, name):
    value, calls, _ = capture(remote=True)
    value.keyboard_remote = lambda: follow_keyboard
    for message in (0x0100, 0x0101):
        with pytest.raises(Suppressed):
            value._win_keyboard(message, SimpleNamespace(flags=0x10, vkCode=code))
    assert calls == [("button", name, True), ("button", name, False)]


@pytest.mark.parametrize("code,name", [(0xA6, "x1"), (0xA7, "x2")])
def test_local_driver_browser_keys_are_not_suppressed(code, name):
    value, calls, _ = capture()
    assert value._win_keyboard(0x0100, SimpleNamespace(flags=0x10, vkCode=code)) is False
    assert value._win_keyboard(0x0101, SimpleNamespace(flags=0x10, vkCode=code)) is False
    assert calls == [("button", name, True), ("button", name, False)]


@pytest.mark.parametrize("name", ["x1", "x2"])
def test_mac_side_button_navigates_once_per_press_without_a_pynput_extended_button(name):
    output = NativeOutput.__new__(NativeOutput)
    output.platform = "darwin"
    output.navigation_pressed = set()
    calls = []
    output.keyboard = SimpleNamespace(navigate=calls.append)
    output.mouse_module = SimpleNamespace(Button=SimpleNamespace())
    assert output.button(name, True)
    assert output.button(name, True)
    assert calls == [name]
    assert output.button(name, False)
    assert output.button(name, True)
    assert calls == [name, name]
    assert output.button(name, False) and not output.navigation_pressed


def test_windows_extended_buttons_keep_native_mouse_behavior():
    output = NativeOutput.__new__(NativeOutput)
    output.platform = "win32"
    output.mouse_module = SimpleNamespace(Button=SimpleNamespace(x1=4, x2=5))
    calls = []
    output.mouse = SimpleNamespace(press=lambda button: calls.append((button, True)),
                                   release=lambda button: calls.append((button, False)))
    for name in ("x1", "x2"):
        assert output.button(name, True) and output.button(name, False)
    assert calls == [(4, True), (4, False), (5, True), (5, False)]
