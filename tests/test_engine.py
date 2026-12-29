import pytest

from crossdesk.engine import ReceiverSink, SourceRouter
from crossdesk.geometry import OPPOSITE, Screen
from .helpers import FakeChannel, FakeHost, FakeOutput


@pytest.fixture
def source():
    output, channel = FakeOutput(), FakeChannel()
    clock = [10.0]
    router = SourceRouter(Screen(0, 0, 1920, 1080), output, lambda _: None,
                          clock=lambda: clock[0])
    router.host = FakeHost({"right": channel})
    return router, channel, output, clock


@pytest.fixture
def receiver():
    output, messages = FakeOutput(), []
    sink = ReceiverSink(Screen(0, 0, 1440, 900), output, messages.append,
                        lambda _: None, platform="darwin")
    sink.ready("win32")
    return sink, output, messages


def test_edge_transfer_fraction_and_relative_input(source):
    router, channel, output, _ = source
    output.position((1917, 540))
    router.local_move(1919, 540)
    assert router.mouse_remote() and router.keyboard_remote()
    assert output.position_value == (1917, 540)
    assert channel.messages[0]["type"] == "enter"
    assert channel.messages[0]["side"] == "left"
    assert channel.messages[0]["fraction"] == pytest.approx(540 / 1079)
    router.delta(14, -5)
    router.button("left", True)
    router.button("left", False)
    router.scroll(0, -1)
    assert channel.messages[1] == {"type": "move", "dx": 14, "dy": -5}
    assert channel.messages[-1] == {"type": "scroll", "dx": 0, "dy": -1}


def test_unconnected_edge_keeps_control_local(source):
    router, channel, _, _ = source
    router.local_move(0, 540)
    assert router.active is None
    assert not channel.messages


@pytest.mark.parametrize("held", ["key", "button"])
def test_no_switch_with_held_inputs(source, held):
    router, channel, _, _ = source
    handler, name = (router.key, "shift_l") if held == "key" else (router.button, "left")
    handler(name, True)
    router.local_move(1919, 540)
    assert router.active is None
    handler(name, False)
    router.local_move(1919, 540)
    assert router.active == "right"


def test_keyboard_can_stay_on_source(source):
    router, channel, _, _ = source
    router.follow_keyboard = False
    router.local_move(1919, 540)
    router.key("a", True)
    router.key("a", False)
    assert router.mouse_remote() and not router.keyboard_remote()
    assert all(m["type"] != "key" for m in channel.messages)


def test_emergency_chord_returns_and_does_not_send_escape(source):
    router, channel, _, _ = source
    router.local_move(1919, 540)
    for key in ("ctrl_l", "alt_l", "esc"):
        router.key(key, True)
    assert router.active is None
    assert channel.messages[-1] == {"type": "leave"}
    assert not any(m.get("key") == "esc" for m in channel.messages)


def test_return_only_from_current_channel_and_cooldown(source):
    router, channel, output, clock = source
    router.local_move(1919, 540)
    router.message("right", FakeChannel(), {"type": "return", "fraction": 0.2})
    assert router.active == "right"
    router.message("right", channel, {"type": "return", "fraction": 0.2})
    assert output.position_value == (1907, 216)
    router.local_move(1919, 540)
    assert router.active is None
    clock[0] += 0.5
    router.local_move(1919, 540)
    assert router.active == "right"


def test_disconnect_and_stop_disable_suppression(source):
    router, _, _, clock = source
    router.local_move(1919, 540)
    router.disconnected("right", "lost")
    assert not router.mouse_remote()
    router.stop()
    clock[0] += 1
    router.local_move(1919, 540)
    assert not router.mouse_remote()


@pytest.mark.parametrize("side,point", [("left", (1, 400)), ("right", (1918, 400)),
                                       ("top", (700, 1)), ("bottom", (700, 1078))])
@pytest.mark.parametrize("exit_kind", ["emergency", "disconnect", "stop"])
def test_transfer_and_fail_safe_return_leave_the_source_cursor_parked(source, side, point, exit_kind):
    router, channel, output, _ = source
    router.host = FakeHost({side: channel})
    output.position(point)
    output.events.clear()
    router.local_move(*point)
    for _ in range(20):
        router.delta(40, -12)
    assert router.active == side and output.position_value == point
    if exit_kind == "emergency":
        for name in ("ctrl_l", "alt_l", "esc"):
            router.key(name, True)
    elif exit_kind == "disconnect":
        router.disconnected(side, "lost")
    else:
        router.stop()
    assert not router.mouse_remote()
    assert output.position_value == point
    assert not any(event[0] == "position" for event in output.events)


def test_failed_transfer_keeps_source_cursor_without_a_center_jump(source):
    router, channel, output, _ = source
    output.position((1917, 400))
    output.events.clear()
    channel.send = lambda _: False
    router.local_move(1919, 400)
    assert not router.mouse_remote() and output.position_value == (1917, 400)
    assert not output.events


def test_receiver_requires_connection_and_ownership(receiver):
    sink, output, _ = receiver
    sink.message({"type": "key", "key": "a", "down": True})
    assert not output.events
    sink.disconnected("lost")
    sink.message({"type": "enter", "side": "left", "fraction": 0.5})
    assert not sink.active


@pytest.mark.parametrize("side", ["left", "right", "top", "bottom"])
def test_each_screen_edge_round_trip(receiver, side):
    sink, output, messages = receiver
    sink.message({"type": "enter", "side": side, "fraction": 0.25})
    assert sink.active
    dx, dy = {"left": (-10, 0), "right": (10, 0),
              "top": (0, -10), "bottom": (0, 10)}[side]
    sink.message({"type": "move", "dx": dx, "dy": dy})
    assert not sink.active
    assert messages[-1]["type"] == "return"
    assert messages[-1]["fraction"] == pytest.approx(0.25, abs=0.002)


def test_receiver_disconnect_releases_keys_and_buttons(receiver):
    sink, output, _ = receiver
    sink.message({"type": "enter", "side": "left", "fraction": 0.5})
    sink.message({"type": "key", "key": "ctrl_l", "down": True})
    sink.message({"type": "button", "button": "left", "down": True})
    assert sink.keys == {"cmd_l"}
    sink.disconnected("network lost")
    assert ("key", "cmd_l", False) in output.events
    assert ("button", "left", False) in output.events
    assert not sink.keys and not sink.buttons and not sink.active


def test_drag_cannot_cross_until_button_up(receiver):
    sink, _, messages = receiver
    sink.message({"type": "enter", "side": "left", "fraction": 0.5})
    sink.message({"type": "button", "button": "left", "down": True})
    sink.message({"type": "move", "dx": -20, "dy": 0})
    assert sink.active and not messages
    sink.message({"type": "button", "button": "left", "down": False})
    sink.message({"type": "move", "dx": -1, "dy": 0})
    assert messages[-1]["type"] == "return"


def test_receiver_stop_rejects_late_events_and_reconnection(receiver):
    sink, output, _ = receiver
    sink.stop()
    sink.ready("win32")
    sink.message({"type": "enter", "side": "left", "fraction": 0.5})
    assert not sink.active and not sink.connected and not output.events


def test_receiver_clamps_other_edges(receiver):
    sink, output, messages = receiver
    sink.message({"type": "enter", "side": "left", "fraction": 0.5})
    sink.message({"type": "move", "dx": 10000, "dy": 10000})
    assert output.position_value == (1439, 899)
    assert sink.active and not messages


def test_low_sensitivity_preserves_subpixel_motion(receiver):
    sink, output, _ = receiver
    sink.set_tuning(0.25, 1.0)
    sink.message({"type": "enter", "side": "left", "fraction": 0.5})
    origin = output.position_value
    for _ in range(4):
        sink.message({"type": "move", "dx": 1, "dy": 0})
    assert output.position_value == (origin[0] + 1, origin[1])


def test_sensitivity_and_scroll_change_live_without_releasing_keys(receiver):
    sink, output, _ = receiver
    sink.message({"type": "enter", "side": "left", "fraction": 0.5})
    sink.message({"type": "key", "key": "a", "down": True})
    sink.set_tuning(2.0, 3.0)
    sink.message({"type": "move", "dx": 5, "dy": 0})
    sink.message({"type": "scroll", "dx": 1, "dy": -2})
    assert output.position_value[0] == 13
    assert ("scroll", -3.0, -6.0) in output.events
    assert sink.active and sink.keys == {"a"}


def test_fast_motion_clamps_accumulator_and_reverses_immediately(receiver):
    sink, output, _ = receiver
    sink.set_tuning(3.0, 1.0)
    sink.message({"type": "enter", "side": "left", "fraction": 0.5})
    sink.message({"type": "move", "dx": 10000, "dy": 0})
    assert output.position_value[0] == 1439
    sink.message({"type": "move", "dx": -1, "dy": 0})
    assert output.position_value[0] == 1436


def test_scaled_motion_still_returns_at_the_entry_edge(receiver):
    sink, _, messages = receiver
    sink.set_tuning(0.25, 1.0)
    sink.message({"type": "enter", "side": "left", "fraction": 0.5})
    for _ in range(13):
        sink.message({"type": "move", "dx": -1, "dy": 0})
    assert not sink.active
    assert messages[-1]["type"] == "return"


@pytest.mark.parametrize("sensitivity,scroll", [(0, 1), (4, 1), (1, 7), (float("nan"), 1), (1, float("inf")), (True, 1)])
def test_invalid_tuning_is_rejected_atomically(receiver, sensitivity, scroll):
    sink, _, _ = receiver
    with pytest.raises(ValueError):
        sink.set_tuning(sensitivity, scroll)
    assert sink.sensitivity == 1.0 and sink.scroll_speed == 1.0


@pytest.mark.parametrize("source,destination,expected", [
    ("win32", "darwin", -1), ("darwin", "win32", -1),
    ("win32", "win32", 1), ("darwin", "darwin", 1)])
def test_horizontal_wheel_preserves_direction_across_native_conventions(source, destination, expected):
    output = FakeOutput()
    sink = ReceiverSink(Screen(0, 0, 1440, 900), output, lambda _: None, lambda _: None,
                        platform=destination, scroll_speed=2)
    sink.ready(source)
    sink.message({"type": "enter", "side": "left", "fraction": .5})
    sink.message({"type": "scroll", "dx": 1, "dy": 0})
    sink.message({"type": "scroll", "dx": -1, "dy": 0})
    assert output.events[-2:] == [("scroll", 2 * expected, 0), ("scroll", -2 * expected, 0)]
