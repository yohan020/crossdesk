"""Regression coverage for the macOS TSM worker-thread crash.

These use a Quartz double on Windows; a real macOS run is still required.
"""

import os
import sys
import threading
from types import SimpleNamespace

import pytest

from crossdesk.native import NativeCapture, NativeOutput
from crossdesk.quartz_keyboard import QuartzKeyboardListener, QuartzKeyboardOutput


class QuartzDouble:
    kCGEventKeyDown, kCGEventKeyUp, kCGEventFlagsChanged = 10, 11, 12
    kCGEventTapDisabledByTimeout, kCGEventTapDisabledByUserInput = 0xFFFFFFFE, 0xFFFFFFFF
    kCGSessionEventTap, kCGHeadInsertEventTap, kCGEventTapOptionDefault = 1, 0, 0
    kCFRunLoopDefaultMode = "default"
    kCGEventSourceStateHIDSystemState, kCGHIDEventTap = 1, 0
    kCGEventSourceUnixProcessID, kCGKeyboardEventKeycode = 41, 9
    kCGEventFlagMaskAlphaShift, kCGEventFlagMaskShift = 0x10000, 0x20000
    kCGEventFlagMaskControl, kCGEventFlagMaskAlternate = 0x40000, 0x80000
    kCGEventFlagMaskCommand = 0x100000

    def __init__(self, tap_allowed=True):
        self.tap_allowed = tap_allowed
        self.callback = None
        self.posts, self.enables = [], []
        self.loop_stop = threading.Event()
        self.invalidated = False
        self.removed = False
        self.tap_thread = None

    def CGEventMaskBit(self, kind):
        return 1 << kind

    def CGEventTapCreate(self, location, placement, options, mask, callback, refcon):
        self.mask = mask
        self.callback = callback
        self.tap_thread = threading.get_ident()
        return object() if self.tap_allowed else None

    def CFMachPortCreateRunLoopSource(self, allocator, tap, order):
        return object()

    def CFRunLoopGetCurrent(self):
        return threading.get_ident()

    def CFRunLoopAddSource(self, *args):
        pass

    def CFRunLoopRemoveSource(self, *args):
        self.removed = True

    def CGEventTapEnable(self, tap, enabled):
        self.enables.append(enabled)

    def CFMachPortInvalidate(self, tap):
        self.invalidated = True

    def CFRunLoopRunInMode(self, *args):
        self.loop_stop.wait(0.01)

    def CFRunLoopStop(self, loop):
        self.loop_stop.set()

    def CGEventSourceFlagsState(self, source):
        return 0

    def CGEventCreateKeyboardEvent(self, source, code, down):
        return {"code": code, "down": down}

    def CGEventSetFlags(self, event, flags):
        event["flags"] = flags

    def CGEventSetIntegerValueField(self, event, field, value):
        event[field] = value

    def CGEventPost(self, tap, event):
        self.posts.append(event)


def test_raw_listener_starts_and_cleans_up_without_layout_translation():
    q = QuartzDouble()
    listener = QuartzKeyboardListener(lambda kind, event: event, quartz=q)
    try:
        listener.start()
        listener.wait()
        assert listener.is_alive()
        assert q.tap_thread != threading.get_ident()
        assert q.mask == (1 << 10) | (1 << 11) | (1 << 12)
    finally:
        listener.stop()
        listener.join(timeout=2)
    assert not listener.is_alive()
    assert q.invalidated and q.removed
    assert q.enables[-1] is False


def test_access_denied_unblocks_startup_with_an_error():
    listener = QuartzKeyboardListener(lambda *_: None, quartz=QuartzDouble(tap_allowed=False))
    listener.start()
    assert listener.ready.wait(2)
    with pytest.raises(RuntimeError, match="macOS"):
        listener.wait()
    listener.join(timeout=2)
    assert not listener.is_alive()


def test_timeout_reenables_tap_without_treating_it_as_a_key():
    q = QuartzDouble()
    intercepted = []
    listener = QuartzKeyboardListener(lambda *args: intercepted.append(args), quartz=q)
    listener.tap = object()
    event = object()
    assert listener._callback(None, q.kCGEventTapDisabledByTimeout, event, None) is event
    assert not intercepted
    assert q.enables == [True]


def test_raw_callback_supports_suppression_and_fails_open_on_python_error():
    q = QuartzDouble()
    listener = QuartzKeyboardListener(lambda *_: None, quartz=q)
    assert listener._callback(None, 10, {}, None) is None
    def broken(*_):
        raise ValueError("Test callback failure")
    listener.intercept = broken
    event = {"code": 0}
    assert listener._callback(None, 10, event, None) is event
    assert listener.stopped.is_set()
    assert isinstance(listener.error, ValueError)


def test_a_uses_virtual_key_zero_and_preserves_modifier_state():
    q = QuartzDouble()
    output = QuartzKeyboardOutput(quartz=q)
    for name, down in (("cmd_l", True), ("a", True), ("a", False), ("cmd_l", False)):
        assert output.key(name, down)
    assert q.posts[1]["code"] == 0  # Code 0 must not be mistaken for a missing code.
    assert q.posts[1]["flags"] & q.kCGEventFlagMaskCommand
    assert q.posts[-1]["flags"] == 0
    assert all(event[q.kCGEventSourceUnixProcessID] == os.getpid() for event in q.posts)
    assert not output.pressed


def test_releasing_one_shift_keeps_the_other_shift_active():
    q = QuartzDouble()
    output = QuartzKeyboardOutput(quartz=q)
    output.key("shift_l", True)
    output.key("shift_r", True)
    output.key("shift_l", False)
    assert q.posts[-1]["flags"] & q.kCGEventFlagMaskShift
    output.key("shift_r", False)
    assert q.posts[-1]["flags"] == 0


def test_caps_lock_toggles_on_press_and_unknown_keys_are_not_injected():
    q = QuartzDouble()
    output = QuartzKeyboardOutput(quartz=q)
    output.key("caps_lock", True)
    output.key("caps_lock", False)
    assert all(event["flags"] & q.kCGEventFlagMaskAlphaShift for event in q.posts)
    output.key("caps_lock", True)
    output.key("caps_lock", False)
    assert q.posts[-1]["flags"] == 0
    count = len(q.posts)
    assert not output.key("unknown", True)
    assert len(q.posts) == count


def test_mac_receiver_capture_never_constructs_pynput_keyboard(monkeypatch):
    q = QuartzDouble()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "Quartz", q)
    # An attempted pynput keyboard import/constructor would fail this test.
    monkeypatch.setitem(sys.modules, "pynput", SimpleNamespace())
    noop = lambda *_: None
    capture = NativeCapture(noop, noop, noop, noop, noop, lambda: False,
                            lambda: False, capture_mouse=False)
    assert isinstance(capture.keyboard_listener, QuartzKeyboardListener)
    try:
        capture.start()
        assert capture.alive()
    finally:
        capture.stop()
        capture.keyboard_listener.join(timeout=2)


def test_mac_output_never_constructs_pynput_keyboard_controller(monkeypatch):
    import crossdesk.quartz_mouse as mouse_module
    q = QuartzDouble()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "Quartz", q)
    monkeypatch.setitem(sys.modules, "pynput", SimpleNamespace(
        mouse=SimpleNamespace(Controller=lambda: object())))
    monkeypatch.setattr(mouse_module, "QuartzMouseOutput", lambda: object())
    output = NativeOutput()
    assert isinstance(output.keyboard, QuartzKeyboardOutput)
    assert output.key("a", True)
    assert q.posts[-1]["code"] == 0


@pytest.mark.parametrize("button,code", [("x1", 33), ("x2", 30)])
@pytest.mark.parametrize("physical_shift", [False, True])
def test_navigation_uses_command_brackets_and_restores_local_and_remote_modifiers(button, code, physical_shift):
    q = QuartzDouble()
    output = QuartzKeyboardOutput(quartz=q)
    output.key("ctrl_l", True)
    held = set(output.pressed)
    q.CGEventSourceFlagsState = lambda _: q.kCGEventFlagMaskShift if physical_shift else 0
    q.posts.clear()
    assert output.navigate(button)
    assert [(event["code"], event["down"]) for event in q.posts] == [(code, True), (code, False)]
    assert q.posts[0]["flags"] == q.kCGEventFlagMaskCommand
    expected = q.kCGEventFlagMaskControl | (q.kCGEventFlagMaskShift if physical_shift else 0)
    assert q.posts[1]["flags"] == expected and output.pressed == held
    assert all(event[q.kCGEventSourceUnixProcessID] == os.getpid() for event in q.posts)


def test_navigation_creates_key_up_before_posting_anything():
    q = QuartzDouble()
    output = QuartzKeyboardOutput(quartz=q)
    create = q.CGEventCreateKeyboardEvent
    q.CGEventCreateKeyboardEvent = lambda source, code, down: create(source, code, down) if down else None
    with pytest.raises(RuntimeError, match="이벤트"):
        output.navigate("x1")
    assert not q.posts and not output.pressed


def test_navigation_attempts_key_up_if_key_down_posting_fails():
    q = QuartzDouble()
    output = QuartzKeyboardOutput(quartz=q)
    def post(tap, event):
        q.posts.append(event)
        if event["down"]:
            raise OSError("Posting failed")
    q.CGEventPost = post
    with pytest.raises(OSError, match="Posting failed"):
        output.navigate("x2")
    assert [event["down"] for event in q.posts] == [True, False]
    assert not output.pressed


def test_unknown_navigation_button_does_not_inject_a_key():
    q = QuartzDouble()
    output = QuartzKeyboardOutput(quartz=q)
    assert not output.navigate("left") and not q.posts
