"""Control ownership and fail-safe release, testable without touching real input."""

import sys
import threading
import time

from .geometry import OPPOSITE
from .keys import remap
from .input_settings import MAX_SENSITIVITY, MAX_SCROLL_SPEED, valid_multiplier


class SourceRouter:
    def __init__(self, screen, output, status, follow_keyboard=True, clock=time.monotonic, emit=None,
                 diagnostics=None):
        self.screen, self.output, self.status = screen, output, status
        self.follow_keyboard, self.clock = follow_keyboard, clock
        self.host = None
        self.active = None
        self.channel = None
        self.keys_down, self.buttons_down = set(), set()
        self.cooldown = 0.0
        self.lock = threading.RLock()
        self.stopped = False
        self.emit = emit or (lambda channel, message: channel.send(message))
        self.handoff_id = 0
        self.diagnostics = diagnostics

    def mouse_remote(self):
        return self.active is not None

    def keyboard_remote(self):
        return self.mouse_remote() and self.follow_keyboard

    def local_move(self, x, y):
        with self.lock:
            if (self.stopped or self.active or self.clock() < self.cooldown or self.buttons_down
                    or (self.follow_keyboard and self.keys_down) or not self.host):
                return
            side = self.screen.edge(x, y)
            channel = self.host.get(side) if side else None
            if channel is None or channel.closed.is_set():
                return
            fraction = self.screen.fraction(side, x, y)
            self.active, self.channel = side, channel
            if self.diagnostics:
                self.diagnostics.boundary()
            self.handoff_id = self.handoff_id % (2**53 - 1) + 1
            # Native relative input remains available at the screen boundary.
            # Suppress the transition event and leave the visible cursor parked.
            message = {"type": "enter", "side": OPPOSITE[side], "fraction": fraction}
            if getattr(channel, "clipboard_enabled", False):
                message["handoff_id"] = self.handoff_id
            if not self.emit(channel, message):
                self.return_local()
            else:
                self.status(f"{side} 컴퓨터 제어 중 · Ctrl+Alt+Esc로 복귀")

    def _send(self, message):
        channel = self.channel
        if channel and not self.emit(channel, message):
            self.return_local()

    def delta(self, dx, dy):
        captured = time.perf_counter()
        with self.lock:
            if self.active and (dx or dy):
                if self.diagnostics:
                    self.diagnostics.gap("capture_gap", captured)
                    self.diagnostics.sample("capture_lock", time.perf_counter() - captured)
                # A large device jump cannot generate an invalid protocol frame.
                message = {"type": "move", "dx": max(-10000, min(10000, dx)),
                           "dy": max(-10000, min(10000, dy))}
                if getattr(self.channel, "motion_timing", False):
                    message["motion_time"] = captured
                self._send(message)

    def button(self, button, down):
        with self.lock:
            (self.buttons_down.add if down else self.buttons_down.discard)(button)
            if self.active:
                self._send({"type": "button", "button": button, "down": down})

    def scroll(self, dx, dy):
        with self.lock:
            if self.active:
                self._send({"type": "scroll", "dx": max(-100, min(100, dx)),
                            "dy": max(-100, min(100, dy))})

    def key(self, name, down):
        with self.lock:
            (self.keys_down.add if down else self.keys_down.discard)(name)
            ctrl = bool(self.keys_down & {"ctrl_l", "ctrl_r"})
            alt = bool(self.keys_down & {"alt_l", "alt_r"})
            if down and name == "esc" and ctrl and alt:
                self.return_local()
                # Also pause edge switching while the emergency chord is held.
                self.cooldown = self.clock() + 1
                return
            if self.keyboard_remote():
                self._send({"type": "key", "key": name, "down": down})

    def message(self, side, channel, message):
        with self.lock:
            if self.owns(side, channel, message) and message["type"] == "return":
                self.return_local(message["fraction"])

    def owns(self, side, channel, message=None):
        with self.lock:
            return (not self.stopped and side == self.active and channel is self.channel
                    and (not getattr(channel, "clipboard_enabled", False) or message is None
                         or message.get("handoff_id") == self.handoff_id))

    def disconnected(self, side, reason):
        with self.lock:
            if side == self.active:
                self.return_local()
        self.status(f"{side} 연결 종료 · {reason}")

    def return_local(self, fraction=None):
        with self.lock:
            side, channel = self.active, self.channel
            self.active, self.channel = None, None
            self.cooldown = self.clock() + 0.4
            if channel:
                self.emit(channel, {"type": "leave"})
            if side and fraction is not None:
                try:
                    self.output.position(self.screen.entry(side, fraction, inset=12))
                except Exception:
                    self.status("로컬 제어로 복귀했습니다. 포인터 위치를 복원할 수 없습니다.")
                finally:
                    self.status("이 컴퓨터 제어 중")
            elif side:
                # Emergency return, stop, or disconnect: the cursor is already
                # parked at its last local position, so do not warp it.
                self.status("이 컴퓨터 제어 중")

    def stop(self):
        self.stopped = True
        self.return_local()


class ReceiverSink:
    def __init__(self, screen, output, send, status, swap_modifiers=True, platform=sys.platform,
                 sensitivity=1.0, scroll_speed=1.0):
        self.screen, self.output, self.send, self.status = screen, output, send, status
        self.swap_modifiers, self.platform = swap_modifiers, platform
        self.source_platform = platform
        self.active = False
        self.connected = False
        self.stopped = False
        self.entry_side = "left"
        self.handoff_id = None
        self.x, self.y = screen.entry("left", 0.5)
        self.keys, self.buttons = set(), set()
        self.lock = threading.RLock()
        self.set_tuning(sensitivity, scroll_speed)

    def set_tuning(self, sensitivity, scroll_speed):
        if not valid_multiplier(sensitivity, MAX_SENSITIVITY) or not valid_multiplier(scroll_speed, MAX_SCROLL_SPEED):
            raise ValueError("Invalid input sensitivity or scroll speed")
        with self.lock:
            self.sensitivity, self.scroll_speed = float(sensitivity), float(scroll_speed)

    def ready(self, source_platform):
        with self.lock:
            if self.stopped:
                return
            self.source_platform = source_platform
            self.connected = True
            self.status("연결됨 · 송신 컴퓨터에서 화면 경계를 넘으세요.")

    def message(self, message):
        with self.lock:
            if not self.connected or self.stopped:
                return
            kind = message["type"]
            if kind == "enter":
                self.release()
                self.active, self.entry_side = True, message["side"]
                self.handoff_id = message.get("handoff_id")
                self.x, self.y = self.screen.entry(self.entry_side, message["fraction"])
                self.output.position((self.x, self.y))
                self.status("이 컴퓨터에 입력 수신 중")
                return
            if kind == "leave":
                self.release()
                self.status("연결됨 · 송신 컴퓨터 제어 중")
                return
            if not self.active:
                return
            if kind == "move":
                x, y = self.x + message["dx"] * self.sensitivity, self.y + message["dy"] * self.sensitivity
                if self.screen.outside(self.entry_side, x, y) and not self.keys and not self.buttons:
                    fraction = self.screen.fraction(self.entry_side, x, y)
                    handoff_id = self.handoff_id
                    self.release()
                    message = {"type": "return", "fraction": fraction}
                    if handoff_id is not None:
                        message["handoff_id"] = handoff_id
                    self.send(message)
                    return
                # Preserve subpixel movement; only round when writing to the OS.
                # Clamp the float accumulator too, so reversing at an edge is immediate.
                self.x = max(self.screen.x, min(self.screen.x + self.screen.width - 1, x))
                self.y = max(self.screen.y, min(self.screen.y + self.screen.height - 1, y))
                self.output.position(self.screen.clamp(self.x, self.y))
            elif kind == "button":
                name, down = message["button"], message["down"]
                if self.output.button(name, down):
                    (self.buttons.add if down else self.buttons.discard)(name)
            elif kind == "scroll":
                # Win32 positive horizontal wheel delta scrolls right; Quartz
                # positive horizontal delta scrolls left. Keep native signs on
                # the wire for compatibility and convert only across platforms.
                horizontal = -message["dx"] if self.source_platform != self.platform else message["dx"]
                self.output.scroll(horizontal * self.scroll_speed, message["dy"] * self.scroll_speed)
            elif kind == "key":
                name = remap(message["key"], self.source_platform, self.platform, self.swap_modifiers)
                down = message["down"]
                if self.output.key(name, down):
                    (self.keys.add if down else self.keys.discard)(name)

    def release(self):
        with self.lock:
            self.active = False
            self.handoff_id = None
            for name in list(self.keys):
                try:
                    self.output.key(name, False)
                except Exception:
                    pass
            for name in list(self.buttons):
                try:
                    self.output.button(name, False)
                except Exception:
                    pass
            self.keys.clear()
            self.buttons.clear()
            if hasattr(self.output, "reset_scroll"):
                self.output.reset_scroll()
            if hasattr(self.output, "reset_clicks"):
                self.output.reset_clicks()

    def disconnected(self, reason):
        with self.lock:
            self.connected = False
            self.release()
        self.status("연결이 끊겨 모든 원격 키와 버튼을 해제했습니다.")

    def stop(self):
        with self.lock:
            self.stopped = True
            self.connected = False
            self.release()
