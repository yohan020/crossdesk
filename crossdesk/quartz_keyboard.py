"""macOS keyboard events without Carbon/TIS or keyboard-layout translation.

pynput's Darwin keyboard listener enters keycode_context() on its worker thread.
macOS can trap inside TSMGetInputSourceProperty there, killing the whole process.
We already send physical key codes, so no layout lookup is needed at all.
"""

import os
import threading

from .keys import MAC_KEYS


class QuartzKeyboardListener(threading.Thread):
    def __init__(self, intercept, quartz=None):
        super().__init__(daemon=True, name="crossdesk-mac-keyboard")
        if quartz is None:
            import Quartz as quartz
        self.q = quartz
        self.intercept = intercept
        self.ready = threading.Event()
        self.stopped = threading.Event()
        self.error = None
        self.tap = self.loop = None

    def run(self):
        q = self.q
        source = None
        try:
            mask = sum(q.CGEventMaskBit(kind) for kind in
                       (q.kCGEventKeyDown, q.kCGEventKeyUp, q.kCGEventFlagsChanged))
            self.tap = q.CGEventTapCreate(q.kCGSessionEventTap, q.kCGHeadInsertEventTap,
                                          q.kCGEventTapOptionDefault, mask, self._callback, None)
            if self.tap is None:
                raise RuntimeError("키보드 이벤트 접근이 거부됐습니다. macOS 입력 권한을 확인하세요.")
            source = q.CFMachPortCreateRunLoopSource(None, self.tap, 0)
            if source is None:
                raise RuntimeError("macOS 키보드 이벤트 루프를 만들 수 없습니다.")
            self.loop = q.CFRunLoopGetCurrent()
            q.CFRunLoopAddSource(self.loop, source, q.kCFRunLoopDefaultMode)
            q.CGEventTapEnable(self.tap, True)
            self.ready.set()
            while not self.stopped.is_set():
                q.CFRunLoopRunInMode(q.kCFRunLoopDefaultMode, 0.1, False)
        except Exception as exc:
            self.error = exc
        finally:
            self.stopped.set()
            self.ready.set()  # Wake startup even when the tap could not be created.
            try:
                if self.tap is not None:
                    q.CGEventTapEnable(self.tap, False)
                    q.CFMachPortInvalidate(self.tap)
                if source is not None and self.loop is not None:
                    q.CFRunLoopRemoveSource(self.loop, source, q.kCFRunLoopDefaultMode)
            finally:
                # PyObjC owns the CF objects; don't CFRelease them a second time.
                self.tap = self.loop = None

    def _callback(self, proxy, kind, event, refcon):
        q = self.q
        if self.stopped.is_set():
            return event
        if kind in (q.kCGEventTapDisabledByTimeout, q.kCGEventTapDisabledByUserInput):
            q.CGEventTapEnable(self.tap, True)
            return event
        try:
            return self.intercept(kind, event)
        except Exception as exc:
            # Stop sharing through the app's watchdog; never leave a broken tap
            # swallowing input or let a Python exception escape a C callback.
            self.error = exc
            self.stop()
            return event

    def wait(self):
        self.ready.wait()
        if self.error is not None:
            raise RuntimeError("macOS 키보드 감지를 시작할 수 없습니다.") from self.error

    def stop(self):
        self.stopped.set()
        if self.loop is not None:
            self.q.CFRunLoopStop(self.loop)


class QuartzKeyboardOutput:
    def __init__(self, quartz=None):
        if quartz is None:
            import Quartz as quartz
        self.q = quartz
        self.pressed = set()
        flags = quartz.CGEventSourceFlagsState(quartz.kCGEventSourceStateHIDSystemState)
        self.caps_lock = bool(flags & quartz.kCGEventFlagMaskAlphaShift)

    def _flags(self):
        q = self.q
        flags = q.kCGEventFlagMaskAlphaShift if self.caps_lock else 0
        for prefix, flag in (("shift", q.kCGEventFlagMaskShift),
                             ("ctrl", q.kCGEventFlagMaskControl),
                             ("alt", q.kCGEventFlagMaskAlternate),
                             ("cmd", q.kCGEventFlagMaskCommand)):
            if self.pressed & {f"{prefix}_l", f"{prefix}_r"}:
                flags |= flag
        return flags

    def key(self, name, down):
        if name not in MAC_KEYS:
            return False
        q = self.q
        event = q.CGEventCreateKeyboardEvent(None, MAC_KEYS[name], down)
        if event is None:
            raise RuntimeError("macOS 키보드 이벤트를 만들 수 없습니다.")
        if name == "caps_lock" and down and name not in self.pressed:
            self.caps_lock = not self.caps_lock
        (self.pressed.add if down else self.pressed.discard)(name)
        q.CGEventSetFlags(event, self._flags())
        q.CGEventSetIntegerValueField(event, q.kCGEventSourceUnixProcessID, os.getpid())
        q.CGEventPost(q.kCGHIDEventTap, event)
        return True

    def navigate(self, button):
        """Back/forward with Cmd+[ / Cmd+], leaving held modifiers unchanged."""
        code = {"x1": MAC_KEYS["["], "x2": MAC_KEYS["]"]}.get(button)
        if code is None:
            return False
        q = self.q
        # Snapshot the combined native state, including receiver-local modifiers.
        restore_flags = q.CGEventSourceFlagsState(q.kCGEventSourceStateHIDSystemState) | self._flags()
        command_flags = (restore_flags & q.kCGEventFlagMaskAlphaShift) | q.kCGEventFlagMaskCommand
        events = [q.CGEventCreateKeyboardEvent(None, code, down) for down in (True, False)]
        if any(event is None for event in events):
            raise RuntimeError("macOS 뒤로/앞으로 가기 이벤트를 만들 수 없습니다.")
        for event, flags in zip(events, (command_flags, restore_flags)):
            q.CGEventSetFlags(event, flags)
            q.CGEventSetIntegerValueField(event, q.kCGEventSourceUnixProcessID, os.getpid())
        try:
            q.CGEventPost(q.kCGHIDEventTap, events[0])
        finally:
            q.CGEventPost(q.kCGHIDEventTap, events[1])
        return True
