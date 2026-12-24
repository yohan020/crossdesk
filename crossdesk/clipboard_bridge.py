"""Serialize handoff clipboard I/O without blocking hooks or TLS heartbeats."""

import queue
import threading

from .protocol import MAX_CLIPBOARD_BYTES, valid_clipboard_text


class ClipboardBridge:
    def __init__(self, clipboard, status, capacity=512):
        self.clipboard, self.status = clipboard, status
        self.queue = queue.Queue(maxsize=capacity)
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.pending = {"send": 0, "receive": 0}
        self.queued_bytes = 0
        self.thread = threading.Thread(target=self._run, daemon=True, name="crossdesk-clipboard")
        self.thread.start()

    def _alive(self, channel, guard):
        return not self.stopped.is_set() and not channel.closed.is_set() and guard()

    @staticmethod
    def _close(channel):
        # Never invoke engine disconnect callbacks while a hook/bridge lock
        # is held. Overflow returns control locally rather than dropping keys.
        threading.Thread(target=channel.close, args=("Clipboard handoff queue stopped",), daemon=True).start()

    def _enqueue(self, direction, channel, message, action, guard):
        size = len(message.get("clipboard_text", "").encode("utf-8"))
        if self.queue.full() or self.queued_bytes + size > MAX_CLIPBOARD_BYTES * 4:
            self._close(channel)
            return False
        self.pending[direction] += 1
        self.queued_bytes += size
        self.queue.put_nowait((direction, channel, message, action, guard, size))
        return True

    def send(self, channel, message, guard=lambda: True):
        if channel is None or self.stopped.is_set():
            return False
        handoff = channel.clipboard_enabled and message["type"] in ("enter", "return")
        with self.lock:
            if self.stopped.is_set():
                return False
            if handoff or self.pending["send"]:
                return self._enqueue("send", channel, message.copy(), None, guard)
            # Normal movement follows the existing immediate wakeup path.
            return channel.send(message)

    def receive(self, channel, message, callback, guard=lambda: True):
        if channel is None or self.stopped.is_set():
            return
        message = message.copy() if "clipboard_text" in message else message
        if "clipboard_text" in message and not channel.clipboard_enabled:
            message.pop("clipboard_text")
        with self.lock:
            if self.stopped.is_set():
                return
            if "clipboard_text" in message or self.pending["receive"]:
                self._enqueue("receive", channel, message, callback, guard)
                return
        # Never call engine code under the bridge lock (router -> send also
        # acquires it). The channel invokes its callbacks in wire order.
        if self._alive(channel, guard):
            callback(message)

    def _run(self):
        while True:
            job = self.queue.get()
            if job is None:
                return
            direction, channel, message, callback, guard, size = job
            try:
                if not self._alive(channel, guard):
                    continue
                valid = lambda: self._alive(channel, guard)
                warning = None
                if direction == "send":
                    if channel.clipboard_enabled and message["type"] in ("enter", "return"):
                        try:
                            text = self.clipboard.read()
                            if text is not None:
                                if not valid_clipboard_text(text):
                                    raise ValueError()
                                message["clipboard_text"] = text
                        except Exception:
                            warning = "클립보드 · 복사한 텍스트를 읽을 수 없어 이번 전환에서는 건너뛰었습니다. 텍스트는 256 KiB까지 지원합니다."
                    if valid():
                        channel.send(message)
                else:
                    text = message.pop("clipboard_text", None)
                    if text is not None:
                        try:
                            if not valid_clipboard_text(text):
                                raise ValueError()
                            self.clipboard.write(text, valid)
                        except Exception:
                            warning = "클립보드 · 받은 텍스트를 적용하지 못했습니다. 다시 복사한 뒤 화면을 이동하세요."
                    if valid():
                        callback(message)
                if warning and not self.stopped.is_set():
                    # Post after the engine's normal handoff status, so the
                    # optional-copy failure stays visible to the user.
                    self.status(warning)
            except Exception:
                self._close(channel)
            finally:
                with self.lock:
                    self.pending[direction] -= 1
                    self.queued_bytes -= size

    def stop(self):
        self.stopped.set()
        with self.lock:
            while True:
                try:
                    job = self.queue.get_nowait()
                except queue.Empty:
                    break
                if job is not None:
                    self.pending[job[0]] -= 1
                    self.queued_bytes -= job[5]
            self.queue.put_nowait(None)
        # A third-party clipboard owner can hang delayed rendering. Do not
        # hang app shutdown; canceled work cannot send/apply its result later.
        if threading.current_thread() is not self.thread:
            self.thread.join(timeout=.1)
