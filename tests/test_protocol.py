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


@pytest.mark.parametrize("text", ["", "한글\n😀", "\x01" * protocol.MAX_CLIPBOARD_BYTES])
def test_clipboard_handoff_frame_bounds_and_unicode(text):
    value = {"type": "enter", "side": "left", "fraction": .5,
             "handoff_id": 1, "clipboard_text": text}
    assert protocol.validate(value, {"enter"}) == value
    encoded = protocol.encode(value)
    assert protocol.receive(MemorySocket(encoded, chunk=65536), protocol.MAX_FRAME) == value
    if len(encoded) > protocol.MAX_INPUT_FRAME + 4:
        # Unauthenticated handshakes keep their original small bound.
        with pytest.raises(protocol.ProtocolError):
            protocol.receive(MemorySocket(encoded))


@pytest.mark.parametrize("changes", [
    {"clipboard_text": "x" * (protocol.MAX_CLIPBOARD_BYTES + 1)},
    {"clipboard_text": "\ud800"}, {"clipboard_text": "null\0byte"},
    {"clipboard_text": 123}, {"handoff_id": None}, {"handoff_id": True},
    {"handoff_id": 0}, {"handoff_id": 2**53}, {"handoff_id": 1.5},
    {"type": "move", "dx": 1, "dy": 1},
])
def test_invalid_clipboard_messages_are_rejected(changes):
    value = {"type": "return", "fraction": .5, "handoff_id": 1, "clipboard_text": "text", **changes}
    with pytest.raises(protocol.ProtocolError):
        protocol.validate(value, {value["type"]})


def test_clipboard_capability_requires_explicit_boolean():
    value = {"type": "welcome", "version": 1, "platform": "darwin"}
    for capability in (True, False):
        protocol.validate({**value, "clipboard": capability}, {"welcome"})
    for capability in (1, "true", None):
        with pytest.raises(protocol.ProtocolError):
            protocol.validate({**value, "clipboard": capability}, {"welcome"})
