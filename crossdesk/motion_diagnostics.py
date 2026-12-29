"""Bounded timing summaries; never retain coordinates, keys or clipboard text."""

from collections import deque
import math
import threading
import time


class MotionDiagnostics:
    LABELS = {
        "capture_gap": "입력 간격", "capture_lock": "입력 잠금 대기",
        "prequeue": "전송 접수 전", "send_queue": "송신 큐",
        "flush": "소켓 쓰기", "receive_gap": "수신 간격",
        "source_gap": "송신 입력 간격", "gap_growth": "간격 증가",
        "apply_queue": "수신 적용 대기", "apply": "커서 적용 호출",
        "rtt": "통신 왕복(처리 포함)",
    }

    def __init__(self, role, clock=time.perf_counter):
        self.role, self.clock = role, clock
        self.lock = threading.Lock()
        self.samples = {}
        self.counts = {}
        self.maximums = {}
        self.previous = {}
        self.last_report = clock()

    def sample(self, name, seconds):
        if not math.isfinite(seconds) or seconds < 0:
            return
        with self.lock:
            self.samples.setdefault(name, deque(maxlen=1024)).append(seconds * 1000)
            self.counts[name] = self.counts.get(name, 0) + 1
            self.maximums[name] = max(self.maximums.get(name, 0), seconds * 1000)

    def gap(self, name, now):
        with self.lock:
            previous = self.previous.get(name)
            self.previous[name] = now
        if previous is not None:
            # Long gaps may be intentional pauses; keep them out of pacing stats.
            gap = now - previous
            if 0 <= gap <= .25:
                self.sample(name, gap)
            elif gap > .25:
                self.sample(name + "_pause", gap)

    def received(self, now, origin):
        self.gap("receive_gap", now)
        with self.lock:
            previous = self.previous.get("pair")
            self.previous["pair"] = (now, origin) if origin is not None else None
        if origin is not None and previous is not None:
            received_gap, source_gap = now - previous[0], origin - previous[1]
            if 0 <= source_gap <= .25:
                self.sample("source_gap", source_gap)
                # Differences of intervals do not require synchronized clocks.
                self.sample("gap_growth", max(0, received_gap - source_gap))

    def boundary(self):
        with self.lock:
            self.previous.clear()

    def report(self, force=False):
        now = self.clock()
        with self.lock:
            if not force and now - self.last_report < 5:
                return None
            elapsed = max(.001, now - self.last_report)
            self.last_report = now
            samples, counts, maximums = self.samples, self.counts, self.maximums
            self.samples, self.counts, self.maximums = {}, {}, {}
        if not any(name != "rtt" for name in samples):
            return None
        parts = []
        for name, values in samples.items():
            if name.endswith("_pause"):
                parts.append(f"긴 공백(정지 포함) {counts[name]}회/{maximums[name]:.0f}ms")
                continue
            ordered = sorted(values)
            p95 = ordered[max(0, math.ceil(len(ordered) * .95) - 1)]
            parts.append(f"{self.LABELS[name]} {p95:.1f}/{maximums[name]:.1f}")
        count = counts.get("capture_lock", counts.get("apply", 0))
        return (f"성능 · {self.role} · {elapsed:.1f}초/{count}개 · "
                + " · ".join(parts) + " ms(p95 최근 1024개/구간 전체 최대)")
