"""Measure real loopback TLS input delivery, without native capture/injection.

Run: python tools/benchmark_input_latency.py --rate 240 --samples 480
This measures enqueue-to-receive latency on one computer, not Wi-Fi or display Hz.
Temporary pairing material is discarded; input contents/credentials are not logged.
"""

import argparse
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory
import threading
import time

from crossdesk.network import Client, Host
from crossdesk.clipboard_bridge import ClipboardBridge
from crossdesk.security import identity
from crossdesk.motion_diagnostics import MotionDiagnostics


def summary(values):
    values = sorted(values)
    return {"median": round(statistics.median(values), 3),
            "p95": round(values[min(len(values) - 1, int(len(values) * .95))], 3),
            "max": round(max(values), 3)}


def run(rate, count, clipboard=False, diagnostics=False):
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        pairing = identity(directory)
        ready, done, entered = threading.Event(), threading.Event(), threading.Event()
        started, arrived, delays = {}, [], []
        source_diag = MotionDiagnostics("송신") if diagnostics else None
        receiver_diag = MotionDiagnostics("수신") if diagnostics else None
        class BenchmarkClipboard:
            # Never inspect or modify the system clipboard during a benchmark.
            def read(self):
                return "benchmark"
            def write(self, text, valid):
                pass
        source_bridge = ClipboardBridge(BenchmarkClipboard(), lambda _: None) if clipboard else None
        receiver_bridge = ClipboardBridge(BenchmarkClipboard(), lambda _: None) if clipboard else None
        def receive(message):
            if message["type"] == "enter":
                entered.set()
            if message["type"] == "move":
                now = time.perf_counter()
                arrived.append(now)
                delays.append((now - started[message["dx"]]) * 1000)
                if len(delays) == count:
                    done.set()
        host = Host(directory, pairing["token"], 0, "win32", lambda *_: None,
                    lambda *_: None, lambda *_: None, lambda _: None, clipboard_enabled=clipboard,
                    diagnostics=source_diag)
        host.start()
        def deliver(message):
            if receiver_bridge:
                receiver_bridge.receive(client.channel, message, receive)
            else:
                receive(message)
        client = Client("127.0.0.1", host.port, pairing, "right", "Latency benchmark",
                        lambda _: ready.set(), deliver, lambda _: None, lambda _: None, clipboard_enabled=clipboard,
                        diagnostics=receiver_diag)
        try:
            client.start()
            if not ready.wait(5):
                raise RuntimeError("Loopback TLS handshake did not complete")
            channel = host.get("right")
            send = (lambda message: source_bridge.send(channel, message)) if source_bridge else channel.send
            if clipboard:
                send({"type": "enter", "side": "left", "fraction": .5, "handoff_id": 1})
                if not entered.wait(5):
                    raise RuntimeError("Clipboard handoff did not complete")
            epoch = time.perf_counter()
            for index in range(count):
                due = epoch + index / rate
                wait = due - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
                started[index + 1] = time.perf_counter()
                message = {"type": "move", "dx": index + 1, "dy": 0}
                if channel.motion_timing:
                    message["motion_time"] = time.perf_counter()
                if not send(message):
                    raise RuntimeError("Input channel closed")
            if not done.wait(5):
                raise RuntimeError(f"Only {len(delays)}/{count} messages arrived")
            intervals = [(after - before) * 1000 for before, after in zip(arrived, arrived[1:])]
            # Adjacent callbacks <1 ms apart belong to one receive burst for
            # this diagnostic. This is not a monitor refresh-rate measurement.
            bursts = 1 + sum(interval >= 1 for interval in intervals)
            span = max(1 / rate, arrived[-1] - arrived[0])
            print(f"loopback TLS; target={rate} events/s; received={len(delays)}/{count}")
            print(f"clipboard handoff feature: {'enabled (fake clipboard)' if clipboard else 'disabled'}")
            print(f"motion diagnostics: {'enabled' if diagnostics else 'disabled'}")
            print("enqueue-to-receive latency (ms):", summary(delays))
            print("receive intervals (ms):", summary(intervals))
            print(f"distinct receive bursts (>1ms apart): {bursts / span:.1f}/s")
        finally:
            if source_bridge:
                source_bridge.stop()
                receiver_bridge.stop()
            client.stop()
            host.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rate", type=int, default=240)
    parser.add_argument("--samples", type=int, default=480)
    parser.add_argument("--clipboard", action="store_true", help="Measure the clipboard-enabled path using a fake clipboard")
    parser.add_argument("--diagnostics", action="store_true", help="Measure with negotiated motion timing enabled")
    args = parser.parse_args()
    if not 1 <= args.rate <= 1000 or not 10 <= args.samples <= 10000:
        parser.error("rate must be 1..1000; samples must be 10..10000")
    run(args.rate, args.samples, args.clipboard, args.diagnostics)


if __name__ == "__main__":
    main()
