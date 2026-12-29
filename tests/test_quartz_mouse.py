"""Quartz mouse metadata/drag regression tests without posting real input."""

import os
import sys
from types import SimpleNamespace

import pytest

from crossdesk.engine import ReceiverSink
from crossdesk.geometry import Screen
from crossdesk.native import NativeOutput
from crossdesk.quartz_mouse import QuartzMouseOutput
from .helpers import FakeOutput, eventually


class QuartzMouseDouble:
    kCGMouseButtonLeft, kCGMouseButtonRight, kCGMouseButtonCenter = 0, 1, 2
    kCGEventLeftMouseDown, kCGEventLeftMouseUp = 1, 2
    kCGEventRightMouseDown, kCGEventRightMouseUp = 3, 4
    kCGEventMouseMoved, kCGEventLeftMouseDragged, kCGEventRightMouseDragged = 5, 6, 7
    kCGEventOtherMouseDown, kCGEventOtherMouseUp, kCGEventOtherMouseDragged = 25, 26, 27
    kCGMouseEventClickState, kCGMouseEventNumber = 1, 0
    kCGEventSourceUnixProcessID, kCGHIDEventTap = 41, 0

    def __init__(self):
        self.point = (400, 300)
        self.posts = []
        self.fail_kind = None
        self.fail_query = False

    def CGEventCreate(self, source):
        return None if self.fail_query else object()

    def CGEventGetLocation(self, event):
        return SimpleNamespace(x=self.point[0], y=self.point[1])

    def CGEventCreateMouseEvent(self, source, kind, point, button):
        return None if kind == self.fail_kind else {"kind": kind, "point": point, "button": button}

    def CGEventSetIntegerValueField(self, event, field, value):
        event[field] = value

    def CGEventPost(self, tap, event):
        self.posts.append(event)
        self.point = event["point"]


@pytest.fixture
def mouse():
    q, now = QuartzMouseDouble(), [100.0]
    output = QuartzMouseOutput(q, .5, clock=lambda: now[0])
    return output, q, now


def click(output, now, button="left", duration=.03):
    assert output.button(button, True)
    now[0] += duration
    assert output.button(button, False)


def counts(q):
    return [event[q.kCGMouseEventClickState] for event in q.posts if q.kCGMouseEventClickState in event]


@pytest.mark.parametrize("button,kinds", [("left", (1, 2)), ("right", (3, 4)), ("middle", (25, 26))])
def test_single_double_triple_clicks_keep_real_down_up_order(mouse, button, kinds):
    output, q, now = mouse
    for _ in range(3):
        click(output, now, button)
        now[0] += .1
    assert counts(q) == [1, 1, 2, 2, 3, 3]
    assert [event["kind"] for event in q.posts] == list(kinds) * 3
    numbers = [event[q.kCGMouseEventNumber] for event in q.posts]
    assert numbers[0] == numbers[1] and numbers[2] == numbers[3] and numbers[4] == numbers[5]
    assert len(set(numbers)) == 3
    assert all(event[q.kCGEventSourceUnixProcessID] == os.getpid() for event in q.posts)


def test_double_click_setting_is_read_from_mac_when_output_is_created(monkeypatch):
    q = QuartzMouseDouble()
    calls = []
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSEvent=SimpleNamespace(
        doubleClickInterval=lambda: calls.append(True) or .83)))
    output = QuartzMouseOutput(quartz=q)
    assert output.interval == .83 and calls == [True]


@pytest.mark.parametrize("interval", [0, -1, float("nan"), float("inf")])
def test_invalid_system_interval_fails_before_injecting(interval):
    q = QuartzMouseDouble()
    with pytest.raises(RuntimeError):
        QuartzMouseOutput(q, interval)
    assert not q.posts


def test_slow_clicks_stay_single_and_use_down_to_down_time(mouse):
    output, q, now = mouse
    click(output, now, duration=.3)
    now[0] += .25  # Short up-to-down gap, but .55s since the previous down.
    click(output, now)
    assert counts(q) == [1, 1, 1, 1]


def test_jitter_within_four_points_keeps_double_click(mouse):
    output, q, now = mouse
    click(output, now)
    output.position((403, 302))
    now[0] += .1
    click(output, now)
    assert counts(q) == [1, 1, 2, 2]


def test_move_away_and_back_does_not_double_click(mouse):
    output, q, now = mouse
    click(output, now)
    original = q.point
    output.position((450, 330))
    output.position(original)
    click(output, now)
    assert counts(q) == [1, 1, 1, 1]


def test_click_series_uses_original_anchor_not_accumulating_drift(mouse):
    output, q, now = mouse
    click(output, now)
    output.position((403, 300))
    click(output, now)
    output.position((406, 300))
    click(output, now)
    assert counts(q) == [1, 1, 2, 2, 1, 1]


def test_button_change_breaks_click_series(mouse):
    output, q, now = mouse
    for button in ("left", "right", "left"):
        click(output, now, button)
    assert counts(q) == [1] * 6


@pytest.mark.parametrize("button,drag_kind", [("left", 6), ("right", 7), ("middle", 27)])
def test_drag_uses_matching_button_and_cannot_become_following_double_click(mouse, button, drag_kind):
    output, q, now = mouse
    output.button(button, True)
    output.position((500, 350))
    output.position((400, 300))
    output.button(button, False)
    click(output, now, button)
    assert [event["kind"] for event in q.posts][1:3] == [drag_kind, drag_kind]
    assert counts(q) == [1] * 6
    assert len({event[q.kCGMouseEventNumber] for event in q.posts[:4]}) == 1


def test_long_hold_does_not_start_double_click_series(mouse):
    output, q, now = mouse
    click(output, now, duration=.8)
    click(output, now)
    assert counts(q) == [1] * 4


def test_chord_and_duplicate_events_do_not_create_phantom_clicks(mouse):
    output, q, now = mouse
    output.button("left", True)
    output.button("left", True)
    output.button("right", True)
    output.button("right", False)
    output.button("left", False)
    output.button("left", False)
    click(output, now)
    assert len(q.posts) == 6 and counts(q) == [1] * 6
    assert not output.button("x1", True) and not output.button("unknown", False)
    assert len(q.posts) == 6


def test_reset_keeps_matching_up_but_breaks_series(mouse):
    output, q, now = mouse
    click(output, now)
    output.reset_clicks()
    output.button("left", True)
    output.reset_clicks()
    output.button("left", False)
    click(output, now)
    assert counts(q) == [1] * 6
    assert not output.held


def test_creation_failure_keeps_release_state_for_retry(mouse):
    output, q, _ = mouse
    q.fail_query = True
    with pytest.raises(RuntimeError):
        output.button("left", True)
    assert not output.held and not q.posts
    q.fail_query = False
    q.fail_kind = q.kCGEventLeftMouseDown
    with pytest.raises(RuntimeError):
        output.button("left", True)
    assert not output.held and not q.posts
    q.fail_kind = None
    output.button("left", True)
    q.fail_kind = q.kCGEventLeftMouseUp
    with pytest.raises(RuntimeError):
        output.button("left", False)
    assert "left" in output.held
    q.fail_kind = None
    output.button("left", False)
    assert not output.held and len(q.posts) == 2


def test_safety_release_is_created_before_posting_down(mouse):
    output, q, _ = mouse
    q.fail_kind = q.kCGEventLeftMouseUp
    with pytest.raises(RuntimeError):
        output.button("left", True)
    assert not q.posts and not output.held


def test_failed_down_post_attempts_matching_release(mouse):
    output, q, _ = mouse
    post = q.CGEventPost
    def fail(tap, event):
        post(tap, event)
        if event["kind"] == q.kCGEventLeftMouseDown:
            raise OSError("posting failed")
    q.CGEventPost = fail
    with pytest.raises(OSError):
        output.button("left", True)
    assert [event["kind"] for event in q.posts] == [1, 2]
    assert counts(q) == [1, 1] and not output.held and output.last_click is None


def test_native_mac_output_routes_pointer_buttons_and_reset_without_pynput(monkeypatch):
    import crossdesk.quartz_keyboard as keyboard_module
    q, now = QuartzMouseDouble(), [100.0]
    navigate = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "Quartz", q)
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(NSEvent=SimpleNamespace(doubleClickInterval=lambda: .5)))
    monkeypatch.setitem(sys.modules, "pynput", SimpleNamespace())
    monkeypatch.setattr(keyboard_module, "QuartzKeyboardOutput", lambda: SimpleNamespace(navigate=navigate.append))
    output = NativeOutput()
    output.mouse.clock = lambda: now[0]
    output.position((300, 200))
    click(output, now)
    click(output, now)
    assert counts(q) == [1, 1, 2, 2]
    output.button("x1", True)
    output.button("x1", False)
    assert navigate == ["x1"]
    click(output, now)
    assert counts(q)[-2:] == [1, 1]


@pytest.mark.parametrize("transition", ["leave", "enter", "disconnect", "stop", "emergency", "boundary"])
def test_receiver_transitions_reset_native_click_series(mouse, transition):
    output, q, now = mouse
    sent = []
    adapter = SimpleNamespace(position=output.position, button=output.button, reset_clicks=output.reset_clicks)
    sink = ReceiverSink(Screen(0, 0, 1440, 900), adapter, sent.append, lambda _: None, platform="darwin")
    enter = {"type": "enter", "side": "left", "fraction": .5}
    sink.ready("win32")
    sink.message(enter)
    for down in (True, False):
        sink.message({"type": "button", "button": "left", "down": down})
    assert output.last_click is not None
    if transition in ("leave", "enter"):
        sink.message({"type": transition, **({"side": "left", "fraction": .5} if transition == "enter" else {})})
    elif transition == "disconnect":
        sink.disconnected("test")
    elif transition == "stop":
        sink.stop()
    elif transition == "emergency":
        sink.release()
    else:
        sink.message({"type": "move", "dx": -100, "dy": 0})
        assert sent[0]["type"] == "return"
    assert output.last_click is None and not output.held
    q.posts.clear()
    click(output, now)
    assert counts(q) == [1, 1]


def test_real_tls_replays_double_click_and_resets_after_boundary_return(mouse, tmp_path):
    from crossdesk.engine import SourceRouter
    from crossdesk.network import Client, Host
    from crossdesk.security import identity
    output, q, now = mouse
    own, source_clock = identity(tmp_path), [100.0]
    router = SourceRouter(Screen(0, 0, 1920, 1080), FakeOutput(), lambda _: None,
                          clock=lambda: source_clock[0])
    host = Host(tmp_path, own["token"], 0, "win32", lambda *_: None,
                router.message, router.disconnected, lambda _: None)
    router.host = host
    adapter = SimpleNamespace(position=output.position, button=output.button, reset_clicks=output.reset_clicks)
    holder = {}
    sink = ReceiverSink(Screen(0, 0, 1440, 900), adapter, lambda msg: holder["client"].send(msg),
                        lambda _: None, platform="darwin")
    host.start()
    client = Client("127.0.0.1", host.port, own, "right", "Quartz mouse test",
                    sink.ready, sink.message, sink.disconnected, lambda _: None)
    holder["client"] = client
    try:
        client.start()
        eventually(lambda: sink.connected and host.get("right") is not None)
        router.local_move(1919, 540)
        eventually(lambda: sink.active)
        for index, down in enumerate((True, False, True, False), start=1):
            now[0] += .05
            router.button("left", down)
            eventually(lambda: len(counts(q)) == index)
        assert counts(q) == [1, 1, 2, 2]
        router.delta(-20, 0)
        eventually(lambda: router.active is None and not sink.active)
        assert output.last_click is None
        source_clock[0] += 1
        router.local_move(1919, 540)
        eventually(lambda: sink.active)
        for index, down in enumerate((True, False), start=5):
            router.button("left", down)
            eventually(lambda: len(counts(q)) == index)
        assert counts(q)[-2:] == [1, 1]
    finally:
        router.stop()
        client.stop()
        host.stop()
