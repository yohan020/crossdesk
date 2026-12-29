"""Bounded JSON frames on an authenticated TLS stream. No pickle or eval."""

import json
import math
import struct

from .geometry import SIDES
from .keys import ALL_KEYS

VERSION = 1
MAX_INPUT_FRAME = 16_384
MAX_CLIPBOARD_BYTES = 256 * 1024
MAX_FRAME = MAX_CLIPBOARD_BYTES * 6 + 4096  # Worst-case JSON escaping, bounded.


class ProtocolError(ValueError):
    pass


def _exact(sock, size: int) -> bytes:
    result = bytearray()
    while len(result) < size:
        chunk = sock.recv(size - len(result))
        if not chunk:
            raise EOFError("Connection closed")
        result.extend(chunk)
    return bytes(result)


def receive(sock, max_frame=MAX_INPUT_FRAME) -> dict:
    size, = struct.unpack("!I", _exact(sock, 4))
    if not 1 <= size <= max_frame:
        raise ProtocolError("Invalid frame size")
    return decode(_exact(sock, size))


def decode(payload: bytes) -> dict:
    try:
        value = json.loads(payload)
    except (ValueError, UnicodeError) as exc:
        raise ProtocolError("Invalid JSON") from exc
    if not isinstance(value, dict) or not isinstance(value.get("type"), str):
        raise ProtocolError("Invalid message")
    return value


def send(sock, value: dict):
    sock.sendall(encode(value))


def encode(value: dict) -> bytes:
    payload = json.dumps(value, ensure_ascii=True, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    limit = MAX_FRAME if value.get("type") in ("enter", "return") and "clipboard_text" in value else MAX_INPUT_FRAME
    if not 1 <= len(payload) <= limit:
        raise ProtocolError("Message too large")
    return struct.pack("!I", len(payload)) + payload


def number(value, minimum: float, maximum: float) -> bool:
    return (type(value) in (int, float) and math.isfinite(value)
            and minimum <= value <= maximum)


def valid_clipboard_text(text):
    if not isinstance(text, str) or "\0" in text:
        return False
    try:
        return len(text.encode("utf-8")) <= MAX_CLIPBOARD_BYTES
    except UnicodeError:
        return False


def validate(value: dict, allowed: set[str]) -> dict:
    kind = value.get("type")
    valid = kind in allowed
    if "motion_timing" in value:
        valid &= kind in ("hello", "welcome") and type(value["motion_timing"]) is bool
    if "motion_time" in value:
        valid &= kind == "move" and number(value["motion_time"], 0, 10**15)
    if "probe" in value:
        valid &= kind in ("ping", "pong") and number(value["probe"], 0, 10**15)
    if "clipboard_text" in value:
        valid &= kind in ("enter", "return") and valid_clipboard_text(value["clipboard_text"])
        valid &= type(value.get("handoff_id")) is int
    if "handoff_id" in value:
        valid &= kind in ("enter", "return") and type(value["handoff_id"]) is int
        valid &= number(value["handoff_id"], 1, 2**53 - 1)
    if kind in ("hello", "welcome") and "clipboard" in value:
        valid &= type(value["clipboard"]) is bool
    if kind == "hello":
        valid &= (value.get("version") == VERSION and value.get("side") in SIDES
                  and isinstance(value.get("name"), str) and 1 <= len(value["name"]) <= 64
                  and isinstance(value.get("token"), str) and len(value["token"]) == 43
                  and value["token"].isascii())
    elif kind == "welcome":
        valid &= value.get("version") == VERSION and value.get("platform") in ("win32", "darwin")
        if "name" in value:
            valid &= isinstance(value["name"], str) and 1 <= len(value["name"]) <= 64 and value["name"].isprintable()
    elif kind == "reject":
        valid &= value.get("reason") in ("pairing_mismatch", "side_in_use", "host_stopping")
    elif kind in ("enter", "return"):
        valid &= number(value.get("fraction"), 0, 1)
        if kind == "enter":
            valid &= value.get("side") in SIDES
    elif kind == "move":
        valid &= number(value.get("dx"), -10000, 10000) and number(value.get("dy"), -10000, 10000)
    elif kind == "button":
        valid &= value.get("button") in ("left", "right", "middle", "x1", "x2")
        valid &= type(value.get("down")) is bool
    elif kind == "scroll":
        valid &= number(value.get("dx"), -100, 100) and number(value.get("dy"), -100, 100)
    elif kind == "key":
        valid &= isinstance(value.get("key"), str) and value["key"] in ALL_KEYS
        valid &= type(value.get("down")) is bool
    elif kind not in {"ping", "pong", "leave"}:
        valid = False
    if not valid:
        raise ProtocolError(f"Unexpected or malformed message: {kind!r}")
    return value
