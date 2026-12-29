import queue
import socket
import ssl
import threading
from types import SimpleNamespace

import pytest

from crossdesk import protocol
from crossdesk.app import App
from crossdesk.engine import ReceiverSink, SourceRouter
from crossdesk.geometry import Screen
from crossdesk.network import Channel, Client, Host, ConnectionRejected, connection_error
from crossdesk.security import client_context, export_pairing, identity, load_pairing
from .helpers import FakeOutput, eventually


@pytest.fixture
def group(tmp_path):
    own = identity(tmp_path)
    output = FakeOutput()
    router = SourceRouter(Screen(0, 0, 1920, 1080), output, lambda _: None)
    joined = threading.Event()
    host = Host(tmp_path, own["token"], 0, "win32", lambda *_: joined.set(),
                router.message, router.disconnected, lambda _: None)
    router.host = host
    host.start()
    clients = []

    def connect(side="right", pairing=None):
        remote_output = FakeOutput()
        holder = {}
        sink = ReceiverSink(Screen(0, 0, 1440, 900), remote_output,
                            lambda msg: holder["client"].send(msg), lambda _: None,
                            platform="darwin")
        client = Client("127.0.0.1", host.port, pairing or own, side, "Test Mac",
                        sink.ready, sink.message, sink.disconnected, lambda _: None)
        holder["client"] = client
        clients.append(client)
        client.start()
        return client, sink, remote_output

    yield host, router, own, connect
    router.stop()
    for client in clients:
        client.stop()
    host.stop()


def test_pairing_contains_no_private_key_and_persists(tmp_path):
    own = identity(tmp_path / "identity")
    assert identity(tmp_path / "identity") == own
    path = tmp_path / "test.pairing.json"
    export_pairing(path, own)
    assert load_pairing(path) == {"version": 1, **own}
    assert "PRIVATE KEY" not in path.read_text()


def test_actual_tls_transfer_and_boundary_return(group):
    host, router, _, connect = group
    _, sink, output = connect()
    eventually(lambda: host.get("right") is not None and sink.connected)
    router.local_move(1919, 540)
    eventually(lambda: sink.active)
    assert output.position_value == (3, 450)
    router.delta(40, 10)
    eventually(lambda: output.position_value == (43, 460))
    router.key("ctrl_l", True)
    router.key("c", True)
    router.key("c", False)
    router.key("ctrl_l", False)
    router.button("left", True)
    router.button("left", False)
    router.scroll(0, -2)
    eventually(lambda: ("scroll", 0, -2) in output.events)
    assert ("key", "cmd_l", True) in output.events
    assert ("key", "c", True) in output.events
    assert ("key", "cmd_l", False) in output.events
    assert ("button", "left", False) in output.events
    router.delta(-100, 0)
    eventually(lambda: router.active is None and not sink.active)
    assert not sink.keys and not sink.buttons


def test_network_loss_returns_source_and_releases_remote_keys(group):
    host, router, _, connect = group
    client, sink, output = connect()
    eventually(lambda: sink.connected and host.get("right") is not None)
    router.local_move(1919, 540)
    eventually(lambda: sink.active)
    router.key("a", True)
    router.button("left", True)
    eventually(lambda: sink.keys == {"a"} and sink.buttons == {"left"})
    client.stop()
    eventually(lambda: not sink.keys and not sink.buttons and router.active is None)
    assert ("key", "a", False) in output.events
    assert ("button", "left", False) in output.events


def test_multiple_receivers_have_distinct_sides(group):
    host, router, _, connect = group
    _, right, _ = connect("right")
    _, left, _ = connect("left")
    eventually(lambda: right.connected and left.connected)
    router.local_move(0, 540)
    eventually(lambda: left.active)
    assert not right.active


def test_wrong_pairing_token_rejected(group):
    host, _, own, _ = group
    context = client_context(own)
    with socket.create_connection(("127.0.0.1", host.port), timeout=2) as raw:
        with context.wrap_socket(raw, server_hostname="crossdesk.local") as sock:
            protocol.send(sock, {"type": "hello", "version": 1, "name": "Unknown",
                                 "side": "right", "token": "x" * 43})
            assert protocol.receive(sock) == {"type": "reject", "reason": "pairing_mismatch"}
            with pytest.raises((EOFError, OSError)):
                protocol.receive(sock)
    assert host.get("right") is None


def test_different_certificate_cannot_impersonate_source(group, tmp_path):
    host, _, _, _ = group
    unrelated = identity(tmp_path / "unrelated")
    context = client_context(unrelated)
    with socket.create_connection(("127.0.0.1", host.port), timeout=2) as raw:
        with pytest.raises(ssl.SSLCertVerificationError):
            context.wrap_socket(raw, server_hostname="crossdesk.local")


def test_duplicate_side_does_not_disconnect_first_receiver(group):
    host, _, own, connect = group
    _, sink, _ = connect()
    eventually(lambda: sink.connected and host.get("right") is not None)
    original = host.get("right")
    with socket.create_connection(("127.0.0.1", host.port), timeout=2) as raw:
        with client_context(own).wrap_socket(raw, server_hostname="crossdesk.local") as sock:
            protocol.send(sock, {"type": "hello", "version": 1, "name": "Duplicate",
                                 "side": "right", "token": own["token"]})
            assert protocol.receive(sock) == {"type": "reject", "reason": "side_in_use"}
            with pytest.raises((OSError, EOFError)):
                protocol.receive(sock)
    assert host.get("right") is original
    assert sink.connected


def test_silent_peer_times_out_and_source_recovers(group):
    host, router, own, _ = group
    with socket.create_connection(("127.0.0.1", host.port), timeout=2) as raw:
        with client_context(own).wrap_socket(raw, server_hostname="crossdesk.local") as sock:
            protocol.send(sock, {"type": "hello", "version": 1, "name": "Silent peer",
                                 "side": "right", "token": own["token"]})
            assert protocol.receive(sock)["type"] == "welcome"
            eventually(lambda: host.get("right") is not None)
            router.local_move(1919, 540)
            assert router.mouse_remote()
            # The socket stays open, but sends no heartbeats or input messages.
            eventually(lambda: host.get("right") is None and not router.mouse_remote(), timeout=5)


def test_receiver_reconnects_after_connection_loss(group):
    host, router, _, connect = group
    _, sink, _ = connect()
    eventually(lambda: sink.connected and host.get("right") is not None)
    original = host.get("right")
    original.close("Simulated interrupted connection")
    eventually(lambda: host.get("right") is not None and host.get("right") is not original
               and sink.connected)
    router.local_move(1919, 540)
    eventually(lambda: sink.active)


def test_queue_overflow_closes_instead_of_losing_key_up():
    class Socket:
        def shutdown(self, _):
            pass
        def close(self):
            pass
    released = threading.Event()
    channel = Channel(Socket(), set(), lambda _: None, lambda _: released.set())
    channel.queue = queue.Queue(maxsize=1)
    assert channel.send({"type": "key", "key": "a", "down": True})
    assert not channel.send({"type": "key", "key": "a", "down": False})
    assert released.wait(2)
    assert channel.closed.is_set()


@pytest.mark.parametrize("error,stage,code", [
    (socket.gaierror("invalid host"), "tcp", "TCP_ADDRESS"),
    (PermissionError("not permitted"), "tcp", "TCP_PERMISSION"),
    (ConnectionRefusedError("refused"), "tcp", "TCP_REFUSED"),
    (TimeoutError("timed out"), "tcp", "TCP_TIMEOUT"),
    (TimeoutError("timed out"), "tls", "TLS_TIMEOUT"),
    (TimeoutError("timed out"), "pairing", "PAIRING_TIMEOUT"),
    (ssl.SSLError("wrong version"), "tls", "TLS_HANDSHAKE"),
    (EOFError(), "pairing", "PAIRING_CLOSED"),
    (ConnectionResetError(), "tls", "TCP_CLOSED"),
    (protocol.ProtocolError("invalid message"), "pairing", "PROTOCOL"),
    (ConnectionRejected("pairing_mismatch"), "pairing", "PAIRING_TOKEN"),
    (ConnectionRejected("side_in_use"), "pairing", "SIDE_IN_USE"),
])
def test_actionable_connection_errors(error, stage, code):
    assert f"[{code}]" in connection_error(error, stage)


@pytest.mark.parametrize("verify_code,expected", [(9, "TLS_DATE"), (10, "TLS_DATE"), (18, "TLS_CERT")])
def test_certificate_errors_preserve_verification_and_explain_cause(verify_code, expected):
    error = ssl.SSLCertVerificationError("untrusted certificate")
    error.verify_code = verify_code
    assert f"[{expected}]" in connection_error(error, "tls")


def test_client_reports_pairing_rejection_without_logging_secret(group):
    host, _, own, _ = group
    statuses = []
    wrong = {**own, "token": "x" * 43}
    client = Client("127.0.0.1", host.port, wrong, "right", "Wrong pairing",
                    lambda _: None, lambda _: None, lambda _: None, statuses.append)
    try:
        client.start()
        eventually(lambda: any("[PAIRING_TOKEN]" in text for text in statuses))
        assert not any(wrong["token"] in text or own["token"] in text for text in statuses)
    finally:
        client.stop()


def test_client_reports_tcp_refusal(monkeypatch, tmp_path):
    statuses = []
    def refused(*args, **kwargs):
        raise ConnectionRefusedError("refused")
    monkeypatch.setattr(socket, "create_connection", refused)
    client = Client("192.168.0.12", 24890, identity(tmp_path), "right", "Receiver",
                    lambda _: None, lambda _: None, lambda _: None, statuses.append)
    try:
        client.start()
        eventually(lambda: any("[TCP_REFUSED]" in text for text in statuses))
        assert "192.168.0.12:24890" in statuses[-1]
    finally:
        client.stop()


def test_hiding_settings_preserves_tls_connection_and_input_delivery(group):
    host, router, _, connect = group
    _, sink, output = connect()
    eventually(lambda: sink.connected and host.get("right") is not None)
    original = host.get("right")
    hidden = []
    app = App.__new__(App)
    app.tray = SimpleNamespace(available=True)
    app.root = SimpleNamespace(withdraw=lambda: hidden.append(True))
    app.hide()
    assert hidden == [True]
    assert host.get("right") is original and not original.closed.is_set()
    router.local_move(1919, 540)
    eventually(lambda: sink.active)
    router.key("a", True)
    router.key("a", False)
    eventually(lambda: ("key", "a", False) in output.events)
    assert sink.connected and host.get("right") is original


def test_horizontal_wheel_and_side_buttons_cross_tls_and_release_on_disconnect(group):
    host, router, _, connect = group
    client, sink, output = connect()
    eventually(lambda: sink.connected and host.get("right") is not None)
    router.follow_keyboard = False
    router.local_move(1919, 540)
    eventually(lambda: sink.active)
    router.scroll(.5, 0)
    router.button("x1", True)
    router.button("x1", False)
    router.button("x2", True)
    eventually(lambda: sink.buttons == {"x2"})
    assert ("scroll", -.5, 0) in output.events
    assert ("button", "x1", True) in output.events and ("button", "x1", False) in output.events
    client.stop()
    eventually(lambda: not sink.buttons and not router.mouse_remote())
    assert ("button", "x2", False) in output.events


@pytest.mark.parametrize("receiver_timing", [True, False])
def test_motion_diagnostics_negotiation_and_input_over_actual_tls(group, receiver_timing):
    from crossdesk.motion_diagnostics import MotionDiagnostics
    host, router, pairing, _ = group
    source_diag = host.diagnostics = router.diagnostics = MotionDiagnostics("송신")
    remote_diag = MotionDiagnostics("수신") if receiver_timing else None
    received, holder = [], {}
    output = FakeOutput()
    sink = ReceiverSink(Screen(0, 0, 1440, 900), output,
                        lambda msg: holder["client"].send(msg), lambda _: None)
    def receive(message):
        received.append(message)
        sink.message(message)
    client = Client("127.0.0.1", host.port, pairing, "right", "Timing test",
                    sink.ready, receive, sink.disconnected, lambda _: None, diagnostics=remote_diag)
    holder["client"] = client
    try:
        client.start()
        eventually(lambda: sink.connected and host.get("right") is not None)
        assert client.channel.motion_timing is receiver_timing
        assert host.get("right").motion_timing is receiver_timing
        router.local_move(1919, 540)
        eventually(lambda: sink.active)
        router.delta(5, 0)
        eventually(lambda: output.position_value == (8, 450))
        move = next(msg for msg in received if msg["type"] == "move")
        assert ("motion_time" in move) is receiver_timing
        assert ("_motion_received" in move) is receiver_timing
        assert source_diag.samples["send_queue"]
        if receiver_timing:
            eventually(lambda: bool(source_diag.samples.get("rtt"))
                       and bool(remote_diag.samples.get("rtt")))
    finally:
        client.stop()
