"""Windows/macOS adapters. Hooks only enqueue work; no network I/O in callbacks."""

import ctypes
import math
import os
import sys
import threading

from .geometry import Screen
from .keys import MAC_KEYS, WIN_KEYS, native_key


def prepare_platform():
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()
    elif sys.platform != "darwin":
        raise RuntimeError("이 버전은 Windows와 macOS를 지원합니다.")


def primary_screen() -> Screen:
    if sys.platform == "win32":
        return Screen(0, 0, ctypes.windll.user32.GetSystemMetrics(0),
                      ctypes.windll.user32.GetSystemMetrics(1))
    import Quartz
    rect = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
    return Screen(int(rect.origin.x), int(rect.origin.y),
                  int(rect.size.width), int(rect.size.height))


def check_permissions():
    if sys.platform == "darwin":
        import HIServices
        import Quartz
        # Accessibility lives in HIServices, not Quartz (not exported there in
        # recent PyObjC releases). pynput uses the same framework directly.
        trusted = HIServices.AXIsProcessTrusted()
        listening = (Quartz.CGPreflightListenEventAccess()
                     if hasattr(Quartz, "CGPreflightListenEventAccess") else True)
        if not trusted or not listening:
            if not trusted:
                HIServices.AXIsProcessTrustedWithOptions({HIServices.kAXTrustedCheckOptionPrompt: True})
            if not listening and hasattr(Quartz, "CGRequestListenEventAccess"):
                Quartz.CGRequestListenEventAccess()
            raise RuntimeError(
                "macOS 시스템 설정 → 개인정보 보호 및 보안에서 실행 중인 터미널/Python에\n"
                "손쉬운 사용 및 입력 모니터링 권한을 허용한 뒤 앱을 다시 실행하세요.")


class NativeOutput:
    def __init__(self):
        self.platform = sys.platform
        if sys.platform == "darwin":
            from .quartz_keyboard import QuartzKeyboardOutput
            from .quartz_mouse import QuartzMouseOutput
            self.mouse = QuartzMouseOutput()
            self.keyboard = QuartzKeyboardOutput()
        else:
            from pynput import mouse
            self.mouse_module, self.mouse = mouse, mouse.Controller()
            from pynput import keyboard
            self.keyboard_module, self.keyboard = keyboard, keyboard.Controller()
        self.scroll_x = self.scroll_y = 0.0
        self.navigation_pressed = set()

    def position(self, point):
        if self.platform == "darwin":
            self.mouse.position(point)
        else:
            self.mouse.position = point

    def key(self, name, down):
        if sys.platform == "darwin":
            return self.keyboard.key(name, down)
        codes = WIN_KEYS if sys.platform == "win32" else MAC_KEYS
        special = getattr(self.keyboard_module.Key, name, None)
        if special is not None:
            value = special
        elif name == "num_enter" and sys.platform == "win32":
            value = self.keyboard_module.Key.enter
        elif name in codes:
            value = self.keyboard_module.KeyCode.from_vk(codes[name])
        else:
            return False
        (self.keyboard.press if down else self.keyboard.release)(value)
        return True

    def button(self, name, down):
        if self.platform == "darwin" and name in ("x1", "x2"):
            # macOS pynput only exposes left/right/middle. Use native browser
            # navigation instead of silently discarding the two side buttons.
            if down and name not in self.navigation_pressed:
                self.reset_clicks()
                self.keyboard.navigate(name)
                self.navigation_pressed.add(name)
            elif not down:
                self.navigation_pressed.discard(name)
            return True
        if self.platform == "darwin":
            return self.mouse.button(name, down)
        value = getattr(self.mouse_module.Button, name, None)
        if value is None:
            return False
        (self.mouse.press if down else self.mouse.release)(value)
        return True

    def scroll(self, dx, dy):
        platform = getattr(self, "platform", sys.platform)
        # One physical wheel notch becomes 120 Windows wheel units or three
        # macOS lines, instead of pynput's fixed 10-pixel macOS scroll.
        unit = 3 if platform == "darwin" else 120
        self.scroll_x += dx * unit
        self.scroll_y += dy * unit
        x, y = int(self.scroll_x), int(self.scroll_y)
        self.scroll_x -= x
        self.scroll_y -= y
        if not (x or y):
            return
        if platform == "darwin":
            import Quartz as Q
            event = Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitLine, 2, y, x)
            if event is None:
                raise RuntimeError("macOS 스크롤 이벤트를 만들 수 없습니다.")
            Q.CGEventSetIntegerValueField(event, Q.kCGEventSourceUnixProcessID, os.getpid())
            Q.CGEventPost(Q.kCGHIDEventTap, event)
        else:
            # pynput converts notches back to integer wheel units. Nudge one ULP
            # away from zero so the float round trip cannot lose an entire unit.
            def notches(value):
                return math.nextafter(value / 120, math.inf if value > 0 else -math.inf) if value else 0
            self.mouse.scroll(notches(x), notches(y))

    def reset_scroll(self):
        self.scroll_x = self.scroll_y = 0.0

    def reset_clicks(self):
        if self.platform == "darwin" and getattr(self, "mouse", None) is not None:
            self.mouse.reset_clicks()


class NativeCapture:
    def __init__(self, on_move, on_delta, on_button, on_scroll, on_key,
                 mouse_remote, keyboard_remote, capture_mouse=True):
        self.on_move, self.on_delta = on_move, on_delta
        self.on_button, self.on_scroll, self.on_key = on_button, on_scroll, on_key
        self.mouse_remote, self.keyboard_remote = mouse_remote, keyboard_remote
        self.mouse_listener = None
        self.raw_mouse = None
        if capture_mouse:
            if sys.platform == "win32":
                from .win_raw_input import WindowsRawMouse
                self.raw_mouse = WindowsRawMouse(self._win_raw_mouse)
            from pynput import mouse
            options = ({"win32_event_filter": self._win_mouse} if sys.platform == "win32"
                       else {"darwin_intercept": self._mac_mouse})
            self.mouse_listener = mouse.Listener(**options)
        if sys.platform == "darwin":
            from .quartz_keyboard import QuartzKeyboardListener
            self.keyboard_listener = QuartzKeyboardListener(self._mac_keyboard)
        else:
            from pynput import keyboard
            self.keyboard_listener = keyboard.Listener(win32_event_filter=self._win_keyboard)

    def start(self):
        # wait() ensures hooks exist before the UI reports sharing as started.
        try:
            if self.raw_mouse:
                self.raw_mouse.start()
            for listener in (self.mouse_listener, self.keyboard_listener):
                if listener:
                    listener.start()
                    ready = threading.Event()
                    errors = []
                    def wait_ready(current=listener, event=ready, failures=errors):
                        try:
                            current.wait()
                        except Exception as exc:
                            failures.append(exc)
                        finally:
                            event.set()
                    threading.Thread(target=wait_ready, daemon=True).start()
                    if not ready.wait(3) or errors or not listener.is_alive():
                        raise RuntimeError("입력 감지 시작 실패: 운영체제 권한을 확인하세요.")
        except Exception:
            self.stop()
            raise

    def alive(self):
        return self.keyboard_listener.is_alive() and (
            self.mouse_listener is None or self.mouse_listener.is_alive()) and (
            self.raw_mouse is None or self.raw_mouse.alive())

    def failure_reason(self):
        if self.raw_mouse and self.raw_mouse.error:
            return f"상대 마우스 입력이 중단되어 공유를 종료했습니다: {self.raw_mouse.error}"
        return "입력 감지가 중단되어 공유를 종료했습니다. 권한을 확인한 뒤 다시 시작하세요."

    def stop(self):
        for listener in (self.mouse_listener, self.keyboard_listener):
            if listener:
                listener.stop()
        if self.raw_mouse:
            self.raw_mouse.stop()

    def _win_raw_mouse(self, flags, dx, dy):
        if self.mouse_remote():
            if flags & 0x01:  # MOUSE_MOVE_ABSOLUTE: don't treat coordinates as deltas.
                raise RuntimeError("절대 좌표 입력 장치 대신 일반 마우스를 사용하세요. 이 장치의 원격 이동은 지원하지 않습니다.")
            if dx or dy:
                self.on_delta(dx, dy)

    def _win_mouse(self, msg, data):
        # Mouse software can generate horizontal-wheel/X-button events. Accept those narrow
        # categories; keep injected movement and ordinary clicks out of capture.
        if data.flags & 1 and msg not in (0x020E, 0x020B, 0x020C):
            return False
        remote = self.mouse_remote()
        if msg == 0x0200:  # WM_MOUSEMOVE
            if not remote:
                self.on_move(data.pt.x, data.pt.y)
        elif msg in (0x0201, 0x0202, 0x0204, 0x0205, 0x0207, 0x0208, 0x020B, 0x020C):
            buttons = {0x0201: "left", 0x0202: "left", 0x0204: "right", 0x0205: "right",
                       0x0207: "middle", 0x0208: "middle"}
            button = buttons.get(msg, "x1" if (data.mouseData >> 16) == 1 else "x2")
            self.on_button(button, msg in (0x0201, 0x0204, 0x0207, 0x020B))
        elif msg in (0x020A, 0x020E):
            amount = ctypes.c_short(data.mouseData >> 16).value / 120
            self.on_scroll(amount if msg == 0x020E else 0, amount if msg == 0x020A else 0)
        if remote or self.mouse_remote():
            self.mouse_listener.suppress_event()
        return False

    def _win_keyboard(self, msg, data):
        # Some mouse drivers emit browser navigation keys instead of X buttons.
        # Normalize to the existing mouse-button messages, even when the user
        # has chosen to keep normal keyboard input on the source computer.
        browser_button = {0xA6: "x1", 0xA7: "x2"}.get(data.vkCode)
        if data.flags & 0x10 and browser_button is None:
            return False
        if browser_button:
            remote = self.mouse_remote()
            self.on_button(browser_button, msg in (0x0100, 0x0104))
            if remote or self.mouse_remote():
                self.keyboard_listener.suppress_event()
            return False
        remote = self.keyboard_remote()
        code = data.vkCode
        if code == 16:
            code = 161 if data.scanCode == 54 else 160
        elif code == 17:
            code = 163 if data.flags & 1 else 162
        elif code == 18:
            code = 165 if data.flags & 1 else 164
        name = native_key(code, "win32", bool(data.flags & 1))
        if name:
            self.on_key(name, msg in (0x0100, 0x0104))
        if remote:
            self.keyboard_listener.suppress_event()
        return False

    @staticmethod
    def _mac_injected(event):
        import Quartz as Q
        return Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUnixProcessID) == os.getpid()

    def _mac_mouse(self, kind, event):
        import Quartz as Q
        if self._mac_injected(event):
            return event
        remote = self.mouse_remote()
        if kind in (Q.kCGEventMouseMoved, Q.kCGEventLeftMouseDragged,
                    Q.kCGEventRightMouseDragged, Q.kCGEventOtherMouseDragged):
            if remote:
                self.on_delta(Q.CGEventGetIntegerValueField(event, Q.kCGMouseEventDeltaX),
                              Q.CGEventGetIntegerValueField(event, Q.kCGMouseEventDeltaY))
            else:
                point = Q.CGEventGetLocation(event)
                self.on_move(point.x, point.y)
        elif kind in (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp,
                      Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp,
                      Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp):
            number = Q.CGEventGetIntegerValueField(event, Q.kCGMouseEventButtonNumber)
            name = {0: "left", 1: "right", 2: "middle", 3: "x1", 4: "x2"}.get(number)
            if name:
                self.on_button(name, kind in (Q.kCGEventLeftMouseDown, Q.kCGEventRightMouseDown,
                                             Q.kCGEventOtherMouseDown))
        elif kind == Q.kCGEventScrollWheel:
            self.on_scroll(Q.CGEventGetIntegerValueField(event, Q.kCGScrollWheelEventDeltaAxis2),
                           Q.CGEventGetIntegerValueField(event, Q.kCGScrollWheelEventDeltaAxis1))
        return None if remote or self.mouse_remote() else event

    def _mac_keyboard(self, kind, event):
        import Quartz as Q
        if self._mac_injected(event):
            return event
        remote = self.keyboard_remote()
        name = native_key(Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode), "darwin")
        if name:
            if kind == Q.kCGEventFlagsChanged and name == "caps_lock":
                self.on_key(name, True)
                self.on_key(name, False)
                return None if remote else event
            if kind == Q.kCGEventFlagsChanged:
                # Device-specific modifier bits distinguish left/right releases.
                bits = {"ctrl_l": 0x1, "ctrl_r": 0x2000, "shift_l": 0x2, "shift_r": 0x4,
                        "cmd_l": 0x8, "cmd_r": 0x10, "alt_l": 0x20, "alt_r": 0x40,
                        "caps_lock": Q.kCGEventFlagMaskAlphaShift}
                down = bool(Q.CGEventGetFlags(event) & bits.get(name, 0))
            else:
                down = kind == Q.kCGEventKeyDown
            self.on_key(name, down)
        return None if remote else event
