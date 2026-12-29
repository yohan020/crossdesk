import threading
import subprocess

import pytest

from crossdesk import ping_test


@pytest.mark.parametrize("text,code,expected", [
    ("Reply from 1.2.3.4: bytes=32 time=6ms TTL=64", 0, 6),
    ("바이트=32 시간<1ms TTL=64", 0, .5),
    ("64 bytes from 1.2.3.4: icmp_seq=0 ttl=64 time=4.321 ms", 0, 4.321),
    ("time=4,5 ms", 0, 4.5), ("Request timed out", 1, None),
    ("Destination host unreachable", 0, None), ("time=4ms", 1, None),
])
def test_platform_reply_formats(text, code, expected):
    assert ping_test.parse_reply(text, code) == expected


def test_summary_and_partial_cancellation_exclude_interrupted_probe():
    cancel = threading.Event()
    def cancelled_probe(address, event):
        event.set()
        return None
    result = ping_test.run_test("127.0.0.1", cancel, lambda *_: None, probe_fn=cancelled_probe)
    assert result.sent == 0 and result.cancelled and not result.replies
    assert "평균" not in result.summary()
    result = ping_test.PingResult(4, (4, 6, 8))
    assert "평균 6.0ms" in result.summary() and "응답 없음 1회" in result.summary()


def test_progress_timeout_and_result_counts():
    class ImmediateWait(threading.Event):
        def wait(self, timeout=None):
            return False
    values = iter((4.0, None, 8.0))
    seen = []
    result = ping_test.run_test("127.0.0.1", ImmediateWait(), lambda *v: seen.append(v),
                                count=3, probe_fn=lambda *_: next(values))
    assert seen == [(1, 4), (2, None), (3, 8)]
    assert result.sent == 3 and result.replies == (4, 8)


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_probe_arguments_and_cancelled_process_cleanup(monkeypatch, platform):
    cancel = threading.Event()
    operations = []
    class Process:
        returncode = None
        def __init__(self, args, **kwargs):
            operations.append((args, kwargs))
        def communicate(self, timeout=None):
            if self.returncode is None:
                cancel.set()
                raise subprocess.TimeoutExpired("ping", timeout)
            return b"", None
        def poll(self):
            return self.returncode
        def kill(self):
            operations.append("killed")
            self.returncode = -1
    monkeypatch.setattr(ping_test.subprocess, "Popen", Process)
    monkeypatch.setattr(ping_test.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    assert ping_test.probe("127.0.0.1", cancel, platform) is None
    args, kwargs = operations[0]
    assert args[-1] == "127.0.0.1" and not kwargs.get("shell")
    assert ("-w" in args) is (platform == "win32")
    assert operations[-1] == "killed"


@pytest.mark.parametrize("address", ["-f", "example.com", "127.0.0.1;whoami", "::1"])
def test_only_actual_ipv4_targets_accepted(address):
    with pytest.raises(ValueError):
        ping_test.probe(address, threading.Event())
