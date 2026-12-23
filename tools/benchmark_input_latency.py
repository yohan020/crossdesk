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
from crossdesk.security import identity


def summary(values):
    values = sorted(values)
    return {"median": round(statistics.median(values), 3),
            "p95": round(values[min(len(values) - 1, int(len(values) * .95))], 3),
            "max": round(max(values), 3)}


def run(rate, count):
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        pairing = identity(directory)
        ready, done = threading.Event(), threading.Event()
        started, arrived, delays = {}, [], []
        def receive(message):
            if message["type"] == "move":
                now = time.perf_counter()
                arrived.append(now)
                delays.append((now - started[message["dx"]]) * 1000)
                if len(delays) == count:
                    done.set()
        host = Host(directory, pairing["token"], 0, "win32", lambda *_: None,
                    lambda *_: None, lambda *_: None, lambda _: None)
        host.start()
        client = Client("127.0.0.1", host.port, pairing, "right", "Latency benchmark",
                        lambda _: ready.set(), receive, lambda _: None, lambda _: None)
        try:
            client.start()
            if not ready.wait(5):
                raise RuntimeError("Loopback TLS handshake did not complete")
            channel = host.get("right")
            epoch = time.perf_counter()
            for index in range(count):
                due = epoch + index / rate
                wait = due - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
                started[index + 1] = time.perf_counter()
                if not channel.send({"type": "move", "dx": index + 1, "dy": 0}):
                    raise RuntimeError("Input channel closed")
            if not done.wait(5):
                raise RuntimeError(f"Only {len(delays)}/{count} messages arrived")
            intervals = [(after - before) * 1000 for before, after in zip(arrived, arrived[1:])]
            # Adjacent callbacks <1 ms apart belong to one receive burst for
            # this diagnostic. This is not a monitor refresh-rate measurement.
            bursts = 1 + sum(interval >= 1 for interval in intervals)
            span = max(1 / rate, arrived[-1] - arrived[0])
            print(f"loopback TLS; target={rate} events/s; received={len(delays)}/{count}")
            print("enqueue-to-receive latency (ms):", summary(delays))
            print("receive intervals (ms):", summary(intervals))
            print(f"distinct receive bursts (>1ms apart): {bursts / span:.1f}/s")
        finally:
            client.stop()
            host.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rate", type=int, default=240)
    parser.add_argument("--samples", type=int, default=480)
    args = parser.parse_args()
    if not 1 <= args.rate <= 1000 or not 10 <= args.samples <= 10000:
        parser.error("rate must be 1..1000; samples must be 10..10000")
    run(args.rate, args.samples)


if __name__ == "__main__":
    main()
