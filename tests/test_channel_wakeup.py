"""Event-driven transport, ordered writes, and wakeup socket lifetime."""

import queue
import socket
import threading

import pytest

from crossdesk import network, protocol
from crossdesk.network import Channel
from .helpers import eventually


class Stream:
    """Plain socket stand-in with the same nonblocking methods as SSLSocket."""
    def __init__(self, sock, write_limit=None):
        self.sock, self.write_limit = sock, write_limit
        self.operations = []
    def fileno(self):
        return self.sock.fileno()
    def setblocking(self, value):
        self.sock.setblocking(value)
    def pending(self):
        return 0
    def send(self, data):
        self.operations.append(("send", threading.get_ident()))
        return self.sock.send(data[:self.write_limit] if self.write_limit else data)
    def recv(self, size):
        self.operations.append(("recv", threading.get_ident()))
        return self.sock.recv(size)
    def close(self):
        self.operations.append(("close", threading.get_ident()))
        self.sock.close()


@pytest.fixture
def stream():
    local, peer = socket.socketpair()
    peer.settimeout(2)
    output = Stream(local)
    closed = []
    channel = Channel(output, network.HOST_MESSAGES, lambda _: None, closed.append)
    yield channel, peer, output, closed
    channel.close()
    if channel.thread:
        channel.thread.join(timeout=2)
    peer.close()


def test_enqueue_wakes_idle_select_even_if_timer_resolution_is_slow(stream, monkeypatch):
    channel, peer, _, _ = stream
    selecting = threading.Event()
    real_select = network.select.select
    def slow_timer(read, write, error, timeout):
        if channel.wake_reader in read and not write:
            selecting.set()
        # Emulate a long timer tick. Socket readiness must still wake it.
        return real_select(read, write, error, max(timeout, .5))
    monkeypatch.setattr(network.select, "select", slow_timer)
    channel.start()
    assert selecting.wait(2)
    peer.settimeout(.25)
    message = {"type": "move", "dx": 12, "dy": -3}
    assert channel.send(message)
    assert protocol.receive(peer) == message


def test_input_order_and_partial_writes_preserve_every_move_and_key_up(stream):
    channel, peer, output, _ = stream
    output.write_limit = 7
    messages = [{"type": "key", "key": "ctrl_l", "down": True}]
    messages += [{"type": "move", "dx": index, "dy": -index} for index in range(140)]
    messages += [{"type": "key", "key": "ctrl_l", "down": False},
                 {"type": "scroll", "dx": 0, "dy": -1}, {"type": "leave"}]
    for message in messages:
        assert channel.send(message)
    channel.start()
    assert [protocol.receive(peer) for _ in messages] == messages


def test_close_wakes_idle_owner_and_only_owner_operates_or_closes_stream(stream):
    channel, peer, output, closed = stream
    channel.start()
    message = {"type": "move", "dx": 1, "dy": 0}
    channel.send(message)
    assert protocol.receive(peer) == message
    channel.close("Test complete")
    channel.close("Repeated close")
    channel.thread.join(timeout=1)
    assert not channel.thread.is_alive()
    assert closed == ["Test complete"]
    assert output.operations and {thread for _, thread in output.operations} == {channel.thread.ident}
    assert channel.wake_reader.fileno() == channel.wake_writer.fileno() == -1


def test_closed_before_start_releases_signal_sockets_and_never_starts_worker(stream):
    channel, _, output, closed = stream
    channel.close()
    channel.start()
    assert channel.thread is None and output.fileno() == -1
    assert channel.wake_reader.fileno() == channel.wake_writer.fileno() == -1
    assert not channel.send({"type": "ping"})
    assert len(closed) == 1


def test_full_signal_socket_does_not_block_or_drop_queued_input(stream):
    channel, peer, _, _ = stream
    channel.wake_writer.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024)
    while True:
        try:
            channel.wake_writer.send(b"\0" * 4096)
        except BlockingIOError:
            break
    message = {"type": "key", "key": "a", "down": False}
    assert channel.send(message)
    channel.start()
    assert protocol.receive(peer) == message


def test_queue_overflow_before_start_releases_stream_and_signal_sockets(stream):
    channel, _, output, closed = stream
    channel.queue = queue.Queue(maxsize=1)
    assert channel.send({"type": "key", "key": "a", "down": True})
    assert not channel.send({"type": "key", "key": "a", "down": False})
    assert channel.finished.wait(2)
    assert channel.closed.is_set() and closed
    assert output.fileno() == -1
    assert channel.wake_reader.fileno() == channel.wake_writer.fileno() == -1


def test_unnegotiated_peer_cannot_inject_clipboard(stream):
    channel, peer, _, _ = stream
    received = []
    channel.on_message = received.append
    channel.start()
    protocol.send(peer, {"type": "enter", "side": "left", "fraction": .5,
                         "handoff_id": 1, "clipboard_text": "unwanted"})
    eventually(channel.closed.is_set)
    assert not received


def test_large_frame_requires_valid_clipboard_payload_even_when_negotiated(stream):
    channel, peer, _, _ = stream
    channel.clipboard_enabled = True
    received = []
    channel.on_message = received.append
    channel.start()
    import json
    import struct
    payload = json.dumps({"type": "move", "dx": 1, "dy": 0, "padding": "x" * 17000}).encode()
    peer.sendall(struct.pack("!I", len(payload)) + payload)
    eventually(channel.closed.is_set)
    assert not received
