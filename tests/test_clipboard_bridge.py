import threading

import pytest

from crossdesk.clipboard_bridge import ClipboardBridge
from crossdesk.protocol import MAX_CLIPBOARD_BYTES
from .helpers import FakeChannel, eventually


class MemoryClipboard:
    def __init__(self, text="텍스트 😀"):
        self.text, self.reads, self.writes = text, 0, []
        self.entered, self.proceed = threading.Event(), threading.Event()
        self.block_read = self.block_write = False
        self.fail = False
    def read(self):
        self.reads += 1
        self.entered.set()
        if self.block_read:
            assert self.proceed.wait(3)
        if self.fail:
            raise RuntimeError("secret must never be logged")
        return self.text
    def write(self, text, valid=lambda: True):
        self.entered.set()
        if self.block_write:
            assert self.proceed.wait(3)
        if self.fail:
            raise RuntimeError("secret must never be logged")
        if valid():
            self.text = text
            self.writes.append(text)


def handoff(kind="enter", text=None):
    message = {"type": kind, "fraction": .5, "handoff_id": 1}
    if kind == "enter":
        message["side"] = "left"
    if text is not None:
        message["clipboard_text"] = text
    return message


@pytest.fixture
def session():
    clipboard, channel, statuses = MemoryClipboard(), FakeChannel(), []
    channel.clipboard_enabled = True
    channel.close = lambda *_: channel.closed.set()
    bridge = ClipboardBridge(clipboard, statuses.append)
    yield bridge, clipboard, channel, statuses
    clipboard.proceed.set()
    bridge.stop()


def test_send_handoff_is_nonblocking_and_preserves_paste_order(session):
    bridge, clipboard, channel, _ = session
    clipboard.block_read = True
    assert bridge.send(channel, handoff())
    assert clipboard.entered.wait(1)
    paste = {"type": "key", "key": "v", "down": True}
    assert bridge.send(channel, paste) and not channel.messages
    clipboard.proceed.set()
    eventually(lambda: len(channel.messages) == 2)
    assert channel.messages == [handoff(text="텍스트 😀"), paste]
    eventually(lambda: bridge.pending["send"] == 0)
    assert bridge.send(channel, {"type": "move", "dx": 1, "dy": 0})
    assert len(channel.messages) == 3 and clipboard.reads == 1


def test_receive_applies_clipboard_before_enter_and_paste(session):
    bridge, clipboard, channel, _ = session
    clipboard.block_write = True
    calls = []
    callback = lambda message: calls.append((message["type"], clipboard.text))
    bridge.receive(channel, handoff(text="new"), callback)
    assert clipboard.entered.wait(1)
    bridge.receive(channel, {"type": "key", "key": "v", "down": True}, callback)
    assert not calls
    clipboard.proceed.set()
    eventually(lambda: len(calls) == 2)
    assert calls == [("enter", "new"), ("key", "new")]
    assert clipboard.writes == ["new"]


def test_old_peer_or_switch_off_never_reads_or_applies_clipboard(session):
    bridge, clipboard, channel, _ = session
    channel.clipboard_enabled = False
    assert bridge.send(channel, handoff())
    calls = []
    bridge.receive(channel, handoff(text="unwanted"), calls.append)
    assert calls == [handoff()] and clipboard.reads == 0 and not clipboard.writes


@pytest.mark.parametrize("text", [None, "", "x" * MAX_CLIPBOARD_BYTES])
def test_empty_text_is_distinct_from_unsupported_copy(session, text):
    bridge, clipboard, channel, _ = session
    clipboard.text = text
    bridge.send(channel, handoff("return"))
    eventually(lambda: bool(channel.messages))
    assert channel.messages == [handoff("return", text)]


@pytest.mark.parametrize("text", ["x" * (MAX_CLIPBOARD_BYTES + 1), "bad\0text", "\ud800"])
def test_large_or_invalid_text_skips_copy_but_control_still_transfers(session, text):
    bridge, clipboard, channel, statuses = session
    clipboard.text = text
    bridge.send(channel, handoff())
    eventually(lambda: bool(channel.messages))
    assert channel.messages == [handoff()] and statuses
    assert text not in statuses[0]


def test_read_and_write_errors_are_safe_and_do_not_block_control(session):
    bridge, clipboard, channel, statuses = session
    clipboard.fail = True
    bridge.send(channel, handoff())
    eventually(lambda: bool(channel.messages))
    calls = []
    bridge.receive(channel, handoff(text="secret"), calls.append)
    eventually(lambda: bool(calls) and len(statuses) == 2)
    assert calls == [handoff()] and len(statuses) == 2
    assert all("secret" not in status for status in statuses)


def test_stale_sender_cannot_send_copied_text(session):
    bridge, clipboard, channel, _ = session
    clipboard.block_read = True
    valid = threading.Event()
    valid.set()
    bridge.send(channel, handoff(), valid.is_set)
    assert clipboard.entered.wait(1)
    valid.clear()
    clipboard.proceed.set()
    eventually(lambda: bridge.pending["send"] == 0)
    assert not channel.messages


def test_stale_receiver_cannot_overwrite_clipboard_or_dispatch(session):
    bridge, clipboard, channel, _ = session
    clipboard.block_write = True
    valid = threading.Event()
    valid.set()
    calls = []
    bridge.receive(channel, handoff(text="stale"), calls.append, valid.is_set)
    assert clipboard.entered.wait(1)
    valid.clear()
    clipboard.proceed.set()
    eventually(lambda: bridge.pending["receive"] == 0)
    assert not calls and not clipboard.writes


def test_stop_cancels_inflight_and_queued_work_without_waiting_on_owner(session):
    bridge, clipboard, channel, _ = session
    clipboard.block_read = True
    bridge.send(channel, handoff())
    assert clipboard.entered.wait(1)
    bridge.send(channel, {"type": "key", "key": "a", "down": False})
    bridge.stop()
    clipboard.proceed.set()
    bridge.thread.join(1)
    assert not bridge.thread.is_alive() and not channel.messages
    assert bridge.pending == {"send": 0, "receive": 0}


def test_queue_overflow_disconnects_instead_of_discarding_key_release():
    clipboard, channel = MemoryClipboard(), FakeChannel()
    channel.clipboard_enabled = True
    channel.close = lambda *_: channel.closed.set()
    clipboard.block_read = True
    bridge = ClipboardBridge(clipboard, lambda _: None, capacity=1)
    try:
        bridge.send(channel, handoff())
        assert clipboard.entered.wait(1)
        assert bridge.send(channel, {"type": "key", "key": "a", "down": True})
        assert not bridge.send(channel, {"type": "key", "key": "a", "down": False})
        eventually(channel.closed.is_set)
    finally:
        clipboard.proceed.set()
        bridge.stop()


def test_receive_byte_budget_is_bounded(session):
    bridge, clipboard, channel, _ = session
    clipboard.block_write = True
    message = handoff(text="x" * MAX_CLIPBOARD_BYTES)
    bridge.receive(channel, message, lambda _: None)
    assert clipboard.entered.wait(1)
    for _ in range(4):
        bridge.receive(channel, message, lambda _: None)
    eventually(channel.closed.is_set)
    assert bridge.queued_bytes <= MAX_CLIPBOARD_BYTES * 4


def test_callbacks_can_send_without_bridge_lock_deadlock(session):
    bridge, _, channel, _ = session
    bridge.receive(channel, handoff(text="new"), lambda _: bridge.send(channel, {"type": "leave"}))
    eventually(lambda: channel.messages == [{"type": "leave"}])


def test_diagnostics_distinguish_sent_applied_and_no_text_without_contents(session):
    bridge, clipboard, channel, statuses = session
    records = []
    bridge.diagnostic = records.append
    clipboard.text = "private clipboard contents"
    bridge.send(channel, handoff())
    eventually(lambda: len(records) == 1)
    bridge.receive(channel, handoff(text="private reply"), lambda _: None)
    eventually(lambda: len(records) == 2)
    clipboard.text = None
    bridge.send(channel, handoff("return"))
    eventually(lambda: len(records) == 3)
    assert "전송 완료" in records[0] and "적용 완료" in records[1] and "전송 건너뜀" in records[2]
    assert not any("private" in record for record in records)
    assert not statuses
