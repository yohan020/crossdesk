"""macOS mouse events with explicit multi-click state and paired button IDs."""

from dataclasses import dataclass
import math
import os
import time


@dataclass
class _Press:
    started: float
    origin: tuple
    anchor: tuple
    count: int
    number: int
    dragged: bool = False


class QuartzMouseOutput:
    def __init__(self, quartz=None, double_click_interval=None, clock=time.monotonic):
        if quartz is None:
            import Quartz as quartz
        if double_click_interval is None:
            # Constructed by App.start on the UI thread. Refresh the system
            # preference on the next sharing start, without AppKit in hooks.
            from AppKit import NSEvent
            double_click_interval = NSEvent.doubleClickInterval()
        self.interval = float(double_click_interval)
        if not math.isfinite(self.interval) or self.interval <= 0:
            raise RuntimeError("macOS 더블클릭 시간 설정을 읽을 수 없습니다.")
        self.q, self.clock = quartz, clock
        self.held, self.last_click = {}, None
        self.event_number = 0
        q = self.q
        self.buttons = {
            "left": (q.kCGMouseButtonLeft, q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp, q.kCGEventLeftMouseDragged),
            "right": (q.kCGMouseButtonRight, q.kCGEventRightMouseDown, q.kCGEventRightMouseUp, q.kCGEventRightMouseDragged),
            "middle": (q.kCGMouseButtonCenter, q.kCGEventOtherMouseDown, q.kCGEventOtherMouseUp, q.kCGEventOtherMouseDragged),
        }

    @staticmethod
    def _near(first, second):
        # Logical screen points; no public macOS double-click distance setting.
        return (first[0] - second[0]) ** 2 + (first[1] - second[1]) ** 2 <= 4 ** 2

    def _point(self):
        event = self.q.CGEventCreate(None)
        if event is None:
            raise RuntimeError("macOS 포인터 위치를 읽을 수 없습니다.")
        point = self.q.CGEventGetLocation(event)
        return point.x, point.y

    def _event(self, kind, point, button, press=None):
        q = self.q
        event = q.CGEventCreateMouseEvent(None, kind, point, button)
        if event is None:
            raise RuntimeError("macOS 마우스 이벤트를 만들 수 없습니다.")
        if press is not None:
            q.CGEventSetIntegerValueField(event, q.kCGMouseEventClickState, press.count)
            q.CGEventSetIntegerValueField(event, q.kCGMouseEventNumber, press.number)
        q.CGEventSetIntegerValueField(event, q.kCGEventSourceUnixProcessID, os.getpid())
        # PyObjC owns CGEvent references; never CFRelease them manually.
        return event

    def _post(self, kind, point, button, press=None):
        self.q.CGEventPost(self.q.kCGHIDEventTap, self._event(kind, point, button, press))

    def position(self, point):
        if self.held:
            name = next(reversed(self.held))
            button, _, _, kind = self.buttons[name]
            self._post(kind, point, button, self.held[name])
        else:
            self._post(self.q.kCGEventMouseMoved, point, self.q.kCGMouseButtonLeft)
        for press in self.held.values():
            if not self._near(point, press.origin):
                press.dragged = True
        if self.last_click and not self._near(point, self.last_click[1].anchor):
            self.last_click = None

    def button(self, name, down):
        if name not in self.buttons:
            return False
        if (down and name in self.held) or (not down and name not in self.held):
            return True  # No repeated down or phantom up events.
        point, now = self._point(), self.clock()
        button, pressed, released, _ = self.buttons[name]
        if down:
            previous = self.last_click
            repeat = (previous is not None and previous[0] == name and not self.held
                      and 0 <= now - previous[1].started <= self.interval
                      and self._near(point, previous[1].anchor))
            self.event_number = self.event_number % (2**31 - 1) + 1
            press = _Press(now, point, previous[1].anchor if repeat else point,
                           previous[1].count + 1 if repeat else 1, self.event_number,
                           dragged=bool(self.held))
            event = self._event(pressed, point, button, press)
            safety_up = self._event(released, point, button, press)
            try:
                self.q.CGEventPost(self.q.kCGHIDEventTap, event)
            except Exception:
                self.last_click = None
                try:
                    self.q.CGEventPost(self.q.kCGHIDEventTap, safety_up)
                except Exception:
                    pass
                raise
            for other in self.held.values():
                other.dragged = True
            self.held[name], self.last_click = press, None
        else:
            press = self.held[name]
            self._post(released, point, button, press)
            del self.held[name]
            complete = (not press.dragged and not self.held and self._near(point, press.origin)
                        and 0 <= now - press.started <= self.interval)
            self.last_click = (name, press) if complete else None
        return True

    def reset_clicks(self):
        self.last_click = None
        for press in self.held.values():
            # Keep held state for a matching safety key-up, but never continue
            # its click chain across a handoff, emergency release, or disconnect.
            press.dragged = True
