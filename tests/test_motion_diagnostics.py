"""Timing diagnosis with known delays, clock offsets, and old peers."""

import math
import time

import pytest

from crossdesk import protocol
from crossdesk.motion_diagnostics import MotionDiagnostics
from .test_channel_wakeup import stream  # socket fixture; no real OS input
from .helpers import eventually


def test_interval_growth_uses_differences_not_cross_computer_clock_offset():
    diag = MotionDiagnostics("수신")
    diag.received(1000, 12)
    diag.received(1000.080, 12.008)
    assert diag.samples["gap_growth"][0] == pytest.approx(72)
    diag.boundary()
    diag.received(2000, 40)
    assert len(diag.samples["gap_growth"]) == 1


def test_bounded_samples_preserve_early_spike_and_reset_windows():
    clock = [10.0]
    diag = MotionDiagnostics("송신", clock=lambda: clock[0])
    diag.sample("capture_lock", .12)
    for _ in range(5000):
        diag.sample("capture_lock", .001)
    assert len(diag.samples["capture_lock"]) == 1024
    assert diag.report() is None
    clock[0] = 15
    summary = diag.report()
    assert "5001개" in summary and "1.0/120.0" in summary
    assert not diag.samples and not diag.counts and not diag.maximums
    assert diag.report(force=True) is None


def test_long_pause_is_not_presented_as_regular_pacing_and_invalid_samples_are_ignored():
    diag = MotionDiagnostics("수신")
    diag.gap("receive_gap", 1)
    diag.gap("receive_gap", 11)
    for invalid in (-1, math.inf, math.nan):
        diag.sample("apply", invalid)
    assert "receive_gap" not in diag.samples and "apply" not in diag.samples
    assert "긴 공백(정지 포함) 1회/10000ms" in diag.report(force=True)


@pytest.mark.parametrize("value", [-1, True, "3", math.inf, math.nan, 10**16])
def test_invalid_wire_timing_rejected(value):
    for message in ({"type": "move", "dx": 1, "dy": 0, "motion_time": value},
                    {"type": "ping", "probe": value}):
        with pytest.raises(protocol.ProtocolError):
            protocol.validate(message, {"move", "ping"})


def test_delayed_sender_queue_is_measured_without_changing_input(stream):
    channel, peer, _, _ = stream
    diag = channel.diagnostics = MotionDiagnostics("송신")
    message = {"type": "move", "dx": 4, "dy": -3, "motion_time": time.perf_counter() - .04}
    assert channel.send(message)
    time.sleep(.03)
    channel.start()
    assert protocol.receive(peer) == message
    eventually(lambda: bool(diag.samples.get("flush")))
    assert diag.samples["prequeue"][0] >= 40
    assert diag.samples["send_queue"][0] >= 25


def test_receive_timestamps_are_local_and_probe_echo_requires_negotiation(stream):
    channel, peer, _, _ = stream
    diag = channel.diagnostics = MotionDiagnostics("수신")
    channel.motion_timing = True
    received = []
    channel.on_message = received.append
    channel.start()
    protocol.send(peer, {"type": "move", "dx": 1, "dy": 0, "motion_time": 9,
                         "_motion_received": -1})
    eventually(lambda: bool(received))
    assert received[0]["_motion_received"] > 0
    protocol.send(peer, {"type": "ping", "probe": 123})
    assert protocol.receive(peer) == {"type": "pong", "probe": 123}
    channel.motion_timing = False
    protocol.send(peer, {"type": "ping", "probe": 124})
    assert protocol.receive(peer) == {"type": "pong"}


def test_receive_processing_gaps_also_include_slow_callbacks(stream):
    channel, peer, _, _ = stream
    channel.diagnostics = MotionDiagnostics("수신")
    channel.motion_timing = True
    def slow_apply(message):
        time.sleep(.03)
    channel.on_message = slow_apply
    channel.start()
    peer.sendall(protocol.encode({"type": "move", "dx": 1, "dy": 0, "motion_time": 1})
                 + protocol.encode({"type": "move", "dx": 1, "dy": 0, "motion_time": 1.008}))
    eventually(lambda: bool(channel.diagnostics.samples.get("gap_growth")))
    assert channel.diagnostics.samples["receive_gap"][0] >= 25
    assert channel.diagnostics.samples["gap_growth"][0] >= 17


def test_transport_timing_never_subtracts_different_clock_origins(stream, monkeypatch):
    channel, peer, _, _ = stream
    read_perf = time.perf_counter
    # Python 3.11/Windows monotonic and perf_counter have different epochs
    # and resolutions. A large offset makes accidental mixing unambiguous.
    monkeypatch.setattr(time, "perf_counter", lambda: read_perf() + 100_000_000)
    diag = channel.diagnostics = MotionDiagnostics("송신")
    channel.motion_timing = True
    received = []
    channel.on_message = received.append
    message = {"type": "move", "dx": 1, "dy": 0, "motion_time": time.perf_counter() - .04}
    assert channel.send(message)
    time.sleep(.03)
    channel.start()
    assert protocol.receive(peer) == message
    eventually(lambda: bool(diag.samples.get("flush")))
    assert 35 <= diag.samples["prequeue"][0] < 500
    assert 25 <= diag.samples["send_queue"][0] < 500
    assert 0 <= diag.samples["flush"][0] < 500
    probe = channel.probe_sent = time.perf_counter() - .02
    protocol.send(peer, {"type": "pong", "probe": probe})
    eventually(lambda: bool(diag.samples.get("rtt")))
    assert 15 <= diag.samples["rtt"][0] < 500
    protocol.send(peer, {"type": "move", "dx": 1, "dy": 0})
    eventually(lambda: bool(received))
    assert abs(time.perf_counter() - received[0]["_motion_received"]) < .5


def test_source_capture_timestamp_uses_high_resolution_clock(monkeypatch):
    from crossdesk.engine import SourceRouter
    from crossdesk.geometry import Screen
    from .helpers import FakeChannel, FakeHost, FakeOutput
    read_perf = time.perf_counter
    monkeypatch.setattr(time, "perf_counter", lambda: read_perf() + 100_000_000)
    channel = FakeChannel()
    channel.motion_timing = True
    diag = MotionDiagnostics("송신")
    router = SourceRouter(Screen(0, 0, 1920, 1080), FakeOutput(), lambda _: None, diagnostics=diag)
    router.host = FakeHost({"right": channel})
    router.local_move(1919, 540)
    router.delta(5, 0)
    assert abs(channel.messages[-1]["motion_time"] - time.perf_counter()) < .1
    assert 0 <= diag.samples["capture_lock"][0] < 100
