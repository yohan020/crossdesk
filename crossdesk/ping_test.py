"""OS ICMP probes, independent of the input transport and its heartbeat."""

from dataclasses import dataclass
import ipaddress
import os
import re
import subprocess
import sys
import time


@dataclass(frozen=True)
class PingResult:
    sent: int
    replies: tuple
    cancelled: bool = False

    def summary(self):
        lost = self.sent - len(self.replies)
        text = f"응답 {len(self.replies)}/{self.sent} · 응답 없음 {lost}회"
        if self.replies:
            text += (f" · 최소 {min(self.replies):.1f}ms · 평균 {sum(self.replies)/len(self.replies):.1f}ms"
                     f" · 최대 {max(self.replies):.1f}ms")
        return ("중지 · " if self.cancelled else "완료 · ") + text


def parse_reply(output, returncode):
    if returncode != 0:
        return None
    match = re.search(r"([=<])\s*(\d+(?:[.,]\d+)?)\s*(?:ms|밀리초)", output, re.I)
    if not match:
        return None
    value = float(match[2].replace(",", "."))
    return value / 2 if match[1] == "<" else value


def probe(address, cancel, platform=sys.platform):
    # Accept actual IPv4 peer addresses only; no shell, options or DNS targets.
    address = str(ipaddress.IPv4Address(address))
    command = (["ping", "-n", "1", "-w", "1000", address] if platform == "win32" else
               ["/sbin/ping", "-n", "-c", "1", "-W", "1000", address])
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if platform == "win32" else {}
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               env={**os.environ, "LC_ALL": "C"}, **options)
    deadline = time.monotonic() + 2.5
    try:
        while not cancel.is_set() and time.monotonic() < deadline:
            try:
                output, _ = process.communicate(timeout=.1)
                encoding = "mbcs" if platform == "win32" else "utf-8"
                return parse_reply(output.decode(encoding, errors="replace"), process.returncode)
            except subprocess.TimeoutExpired:
                pass
        return None
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate()


def run_test(address, cancel, progress, count=20, probe_fn=probe):
    replies, sent = [], 0
    for index in range(count):
        if cancel.is_set():
            break
        started = time.monotonic()
        value = probe_fn(address, cancel)
        sent += 1
        if cancel.is_set():
            # The interrupted probe has no completed result.
            sent -= 1
            break
        if value is not None:
            replies.append(value)
        progress(index + 1, value)
        if index + 1 < count and cancel.wait(max(0, 1 - (time.monotonic() - started))):
            break
    return PingResult(sent, tuple(replies), cancel.is_set())
