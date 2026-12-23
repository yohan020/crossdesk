import io
import json
import struct

import pytest

from crossdesk import protocol
from crossdesk.keys import native_key, remap


class MemorySocket:
    def __init__(self, payload=b"", chunk=2):
        self.stream = io.BytesIO(payload)
        self.sent = b""
        self.chunk = chunk

    def recv(self, size):
        return self.stream.read(min(size, self.chunk))

    def sendall(self, value):
        self.sent += value


def test_fragmented_frames_and_unicode():
    sock = MemorySocket()
    value = {"type": "hello", "name": "맥북"}
    protocol.send(sock, value)
    assert protocol.receive(MemorySocket(sock.sent, chunk=1)) == value


@pytest.mark.parametrize("size", [0, protocol.MAX_FRAME + 1, 0xFFFFFFFF])
def test_frame_length_bound(size):
    with pytest.raises(protocol.ProtocolError):
        protocol.receive(MemorySocket(struct.pack("!I", size)))


def test_truncated_frame_and_invalid_json():
    with pytest.raises(EOFError):
        protocol.receive(MemorySocket(b"\x00\x00\x00\x10{}"))
    for payload in (b"[]", b"null", b"{", b'{"type":1}', b"\xff"):
        with pytest.raises(protocol.ProtocolError):
            protocol.receive(MemorySocket(struct.pack("!I", len(payload)) + payload))


@pytest.mark.parametrize("message", [
    {"type": "move", "dx": float("nan"), "dy": 0},
    {"type": "move", "dx": float("inf"), "dy": 0},
    {"type": "move", "dx": True, "dy": 0},
    {"type": "move", "dx": 10001, "dy": 0},
    {"type": "enter", "side": "elsewhere", "fraction": 0.5},
    {"type": "return", "fraction": -0.1},
    {"type": "key", "key": "invalid", "down": True},
    {"type": "key", "key": "a", "down": 1},
    {"type": "button", "button": "invalid", "down": True},
    {"type": "scroll", "dx": 101, "dy": 0},
    {"type": "hello", "version": 1, "name": "Mac", "side": "left", "token": "한" * 43},
])
def test_invalid_input_messages_rejected(message):
    with pytest.raises(protocol.ProtocolError):
        protocol.validate(message, {message["type"]})


def test_receiver_cannot_send_input_to_source():
    with pytest.raises(protocol.ProtocolError):
        protocol.validate({"type": "key", "key": "a", "down": True}, {"return", "ping", "pong"})


@pytest.mark.parametrize("source,target,key,expected", [
    ("win32", "darwin", "ctrl_l", "cmd_l"),
    ("darwin", "win32", "cmd_r", "ctrl_r"),
    ("win32", "darwin", "cmd_l", "ctrl_l"),
    ("win32", "win32", "ctrl_l", "ctrl_l"),
    ("win32", "darwin", "a", "a"),
])
def test_modifier_mapping(source, target, key, expected):
    assert remap(key, source, target, True) == expected
    assert remap(key, source, target, False) == key


def test_native_keys_and_numpad_enter():
    assert native_key(65, "win32") == "a"
    assert native_key(0, "darwin") == "a"
    assert native_key(13, "win32", extended=True) == "num_enter"
    assert native_key(55, "darwin") == "cmd_l"
