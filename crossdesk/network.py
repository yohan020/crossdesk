"""Nonblocking input producers, bounded queues, TLS, and liveness timeouts."""

import hmac
import errno
import queue
import select
import socket
import ssl
import struct
import threading
import time

from . import protocol
from .security import client_context, server_context

HOST_MESSAGES = {"enter", "leave", "move", "button", "scroll", "key", "ping", "pong"}
CLIENT_MESSAGES = {"return", "ping", "pong"}

REJECTIONS = {
    "pairing_mismatch": "[PAIRING_TOKEN] 페어링 파일이 현재 송신 컴퓨터와 다릅니다. 송신에서 다시 저장해 가져오세요.",
    "side_in_use": "[SIDE_IN_USE] 선택한 화면 위치를 다른 수신 컴퓨터가 사용 중입니다. 위치를 바꾸거나 기존 연결을 중지하세요.",
    "host_stopping": "[HOST_STOPPED] 송신 컴퓨터의 공유가 중지되었습니다. 송신에서 공유 시작을 눌러주세요.",
}


class ConnectionRejected(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(REJECTIONS[reason])


def connection_error(error, stage):
    """Actionable, bounded messages; never log pairing tokens or input content."""
    if isinstance(error, ConnectionRejected):
        return str(error)
    if isinstance(error, ssl.SSLCertVerificationError):
        if error.verify_code in (9, 10):
            return "[TLS_DATE] 인증서 유효기간 또는 두 컴퓨터의 날짜·시간을 확인하세요."
        return "[TLS_CERT] 송신 인증서를 확인할 수 없습니다. 현재 송신 앱에서 페어링 파일을 다시 저장해 가져오세요."
    if isinstance(error, ssl.SSLError):
        return "[TLS_HANDSHAKE] TCP 연결은 됐지만 암호화 연결에 실패했습니다. 해당 IP·포트가 CrossDesk 송신인지 확인하세요."
    if isinstance(error, socket.gaierror):
        return "[TCP_ADDRESS] IP/호스트명을 찾을 수 없습니다. 송신 컴퓨터의 Wi-Fi 또는 유선 IPv4 주소 한 개를 입력하세요."
    if isinstance(error, PermissionError):
        return "[TCP_PERMISSION] 네트워크 접근이 거부됐습니다. macOS 개인정보 보호 및 보안의 로컬 네트워크 권한을 확인하세요."
    if isinstance(error, ConnectionRefusedError):
        return "[TCP_REFUSED] 연결이 거절됐습니다. 송신에서 공유 시작을 누르고 포트가 같은지 확인하세요."
    if isinstance(error, TimeoutError):
        if stage == "tcp":
            return "[TCP_TIMEOUT] 송신 주소에서 응답이 없습니다. 같은 LAN, Windows 방화벽, VPN, 맥 로컬 네트워크 권한을 확인하세요."
        if stage == "tls":
            return "[TLS_TIMEOUT] 포트에 연결됐지만 암호화 응답이 없습니다. CrossDesk 송신의 포트인지 확인하세요."
        return "[PAIRING_TIMEOUT] 암호화 연결은 됐지만 송신의 페어링 응답이 없습니다. 송신 앱 상태를 확인하세요."
    if isinstance(error, OSError) and error.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH):
        return "[TCP_ROUTE] 송신 주소에 도달할 수 없습니다. 같은 LAN, VPN 및 맥 로컬 네트워크 권한을 확인하세요."
    if isinstance(error, EOFError) or isinstance(error, ConnectionResetError):
        if stage == "pairing":
            return "[PAIRING_CLOSED] 암호화 연결 후 송신이 연결을 종료했습니다. 송신 로그와 현재 페어링 파일·화면 위치를 확인하세요."
        return "[TCP_CLOSED] 상대가 연결을 종료했습니다. 송신 앱의 상태와 IP·포트를 확인하세요."
    if isinstance(error, protocol.ProtocolError):
        return "[PROTOCOL] 상대의 응답을 읽을 수 없습니다. 양쪽 CrossDesk 버전과 연결 포트를 확인하세요."
    return f"[CONNECT_ERROR] 연결 단계 {stage}에서 오류가 발생했습니다. OS 오류 번호: {getattr(error, 'errno', None)}"


class Channel:
    def __init__(self, sock, allowed, on_message, on_close, diagnostics=None):
        self.sock = sock
        try:
            self.peer_address = sock.getpeername()[0]
        except (AttributeError, OSError):
            self.peer_address = None
        self.allowed = allowed
        self.on_message = on_message
        self.on_close = on_close
        self.queue = queue.Queue(maxsize=2048)
        self.closed = threading.Event()
        self.finished = threading.Event()
        self.close_lock = threading.Lock()
        self.overflow_lock = threading.Lock()
        self.thread = None
        self.clipboard_enabled = False
        self.diagnostics = diagnostics
        self.motion_timing = False
        self.probe_sent = None
        # Selectable notification: enqueueing input wakes the socket owner
        # immediately. Timed polling can round 5 ms up to ~15.6 ms on Windows.
        self.wake_reader, self.wake_writer = socket.socketpair()
        self.wake_reader.setblocking(False)
        self.wake_writer.setblocking(False)

    def start(self):
        with self.close_lock:
            if self.closed.is_set():
                return
            if self.thread is not None:
                raise RuntimeError("Channel is already started")
            self.thread = threading.Thread(target=self._run, daemon=True, name="crossdesk-io")
            self.thread.start()

    def _wake(self):
        try:
            self.wake_writer.send(b"\0")
        except (BlockingIOError, OSError):
            # A full signal socket is already readable; a closed one means
            # teardown won the race. Neither case should block an input hook.
            pass

    def _close_waker(self):
        self.wake_reader.close()
        self.wake_writer.close()

    def _fill_outgoing(self, outgoing):
        moves = False
        for _ in range(64):
            try:
                item = self.queue.get_nowait()
            except queue.Empty:
                break
            if self.diagnostics:
                message, queued = item
                if message["type"] == "move":
                    self.diagnostics.sample("send_queue", time.perf_counter() - queued)
            else:
                message = item
            moves |= message["type"] == "move"
            outgoing.extend(protocol.encode(message))
        return moves

    def send(self, message):
        try:
            with self.close_lock:
                if self.closed.is_set():
                    return False
                now = time.perf_counter()
                self.queue.put_nowait((message, now) if self.diagnostics else message)
                if self.diagnostics and message["type"] == "move" and "motion_time" in message:
                    self.diagnostics.sample("prequeue", now - message["motion_time"])
            self._wake()
            return True
        except queue.Full:
            # Never discard a key-up or block an OS input hook.
            if self.overflow_lock.acquire(blocking=False):
                threading.Thread(target=self.close,
                                 args=("Input queue overflow; control returned locally",),
                                 daemon=True).start()
            return False

    def _run(self):
        # SSLSocket is owned by ONE thread, including its final close. In particular,
        # calling SSL shutdown/close concurrently with recv can crash on Windows.
        incoming = bytearray()
        outgoing = bytearray()
        flush_started = None
        last_probe = time.monotonic()
        last_received = last_sent = time.monotonic()
        try:
            self.sock.setblocking(False)
            while not self.closed.is_set():
                now = time.monotonic()
                if now - last_received > 3:
                    raise TimeoutError("Peer heartbeat timed out")
                if not outgoing:
                    if self._fill_outgoing(outgoing):
                        flush_started = time.perf_counter()
                    if (self.motion_timing and now - last_probe >= .5
                            and (self.probe_sent is None or now - last_probe > 3)):
                        last_probe = now
                        self.probe_sent = time.perf_counter()
                        outgoing.extend(protocol.encode({"type": "ping", "probe": self.probe_sent}))
                    if not outgoing and now - last_sent >= 0.5:
                        outgoing.extend(protocol.encode({"type": "ping"}))
                timeout = min(0.5, max(0, 3 - (now - last_received)))
                if not outgoing:
                    timeout = min(timeout, max(0, 0.5 - (now - last_sent)))
                readable, writable, _ = select.select(
                    [self.sock, self.wake_reader], [self.sock] if outgoing else [], [],
                    0 if self.sock.pending() else timeout)
                notified = self.wake_reader in readable
                if notified:
                    try:
                        self.wake_reader.recv(4096)
                    except BlockingIOError:
                        pass
                    if self.closed.is_set():
                        break
                    if not outgoing:
                        if self._fill_outgoing(outgoing):
                            flush_started = time.perf_counter()
                if outgoing and (writable or notified):
                    try:
                        count = self.sock.send(outgoing)
                        del outgoing[:count]
                        last_sent = time.monotonic()
                        if not outgoing and flush_started is not None:
                            if self.diagnostics:
                                self.diagnostics.sample("flush", time.perf_counter() - flush_started)
                            flush_started = None
                    except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
                        pass
                if self.sock in readable or self.sock.pending():
                    try:
                        chunk = self.sock.recv(65536)
                        if not chunk:
                            raise EOFError("Peer closed")
                        incoming.extend(chunk)
                    except (ssl.SSLWantReadError, ssl.SSLWantWriteError):
                        pass
                while len(incoming) >= 4 and not self.closed.is_set():
                    size, = struct.unpack("!I", incoming[:4])
                    limit = protocol.MAX_FRAME if self.clipboard_enabled else protocol.MAX_INPUT_FRAME
                    if not 1 <= size <= limit:
                        raise protocol.ProtocolError("Invalid frame size")
                    if len(incoming) < size + 4:
                        break
                    decoded = protocol.decode(incoming[4:size + 4])
                    if "clipboard_text" in decoded and not self.clipboard_enabled:
                        raise protocol.ProtocolError("Clipboard sharing was not negotiated")
                    if size > protocol.MAX_INPUT_FRAME and not (
                            decoded.get("type") in ("enter", "return") and "clipboard_text" in decoded):
                        raise protocol.ProtocolError("Oversized input frame")
                    message = protocol.validate(decoded, self.allowed)
                    del incoming[:size + 4]
                    last_received = time.monotonic()
                    if message["type"] == "ping":
                        reply = {"type": "pong"}
                        if self.motion_timing and "probe" in message:
                            reply["probe"] = message["probe"]
                        self.send(reply)
                    elif message["type"] == "pong":
                        if (self.diagnostics and self.probe_sent is not None
                                and message.get("probe") == self.probe_sent):
                            self.diagnostics.sample("rtt", time.perf_counter() - self.probe_sent)
                            self.probe_sent = None
                    elif message["type"] != "pong":
                        if self.diagnostics:
                            if message["type"] in ("enter", "leave", "return"):
                                self.diagnostics.boundary()
                            elif message["type"] == "move":
                                received = time.perf_counter()
                                self.diagnostics.received(received, message.get("motion_time")
                                                          if self.motion_timing else None)
                                # Local-only timestamp, always overwrite peer-supplied data.
                                message["_motion_received"] = received
                        self.on_message(message)
        except (OSError, EOFError, ValueError):
            self.close("Connection lost or invalid message")
        except Exception:
            self.close("Input processing failed; sharing stopped")
        finally:
            try:
                self.sock.close()
            finally:
                self._close_waker()

    def close(self, reason="Stopped"):
        with self.close_lock:
            if self.closed.is_set():
                return
            self.closed.set()
            if self.thread is None:
                try:
                    self.sock.close()
                finally:
                    self._close_waker()
            else:
                self._wake()
        try:
            self.on_close(reason)
        finally:
            self.finished.set()


class Host:
    def __init__(self, directory, token, port, platform, on_join, on_message, on_leave, status,
                 clipboard_enabled=False, diagnostics=None):
        self.context = server_context(directory)
        self.token, self.port, self.platform = token, port, platform
        self.on_join, self.on_message, self.on_leave, self.status = on_join, on_message, on_leave, status
        self.peers = {}
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.slots = threading.BoundedSemaphore(8)
        self.listener = None
        self.clipboard_enabled = clipboard_enabled
        self.diagnostics = diagnostics

    def start(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("0.0.0.0", self.port))
            listener.listen(8)
            listener.settimeout(0.5)
        except OSError:
            listener.close()
            raise
        self.listener = listener
        self.port = listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True, name="crossdesk-listen").start()

    def _accept(self):
        while not self.stopped.is_set():
            try:
                sock, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self.slots.acquire(blocking=False):
                sock.close()
                continue
            threading.Thread(target=self._authenticate, args=(sock,), daemon=True).start()

    def _authenticate(self, sock):
        channel = None
        try:
            sock.settimeout(3)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock = self.context.wrap_socket(sock, server_side=True)
            hello = protocol.validate(protocol.receive(sock), {"hello"})
            if not hmac.compare_digest(hello["token"], self.token):
                protocol.send(sock, {"type": "reject", "reason": "pairing_mismatch"})
                raise ConnectionRejected("pairing_mismatch")
            side, name = hello["side"], hello["name"]
            channel = Channel(sock, CLIENT_MESSAGES,
                              lambda msg: self.on_message(side, channel, msg),
                              lambda reason: self._disconnected(side, channel, reason), self.diagnostics)
            channel.clipboard_enabled = self.clipboard_enabled and hello.get("clipboard", False)
            channel.motion_timing = self.diagnostics is not None and hello.get("motion_timing", False)
            with self.lock:
                if self.stopped.is_set() or side in self.peers:
                    reason = "host_stopping" if self.stopped.is_set() else "side_in_use"
                    protocol.send(sock, {"type": "reject", "reason": reason})
                    raise ConnectionRejected(reason)
                protocol.send(sock, {"type": "welcome", "version": protocol.VERSION,
                                     "platform": self.platform,
                                     "clipboard": channel.clipboard_enabled,
                                     "motion_timing": channel.motion_timing,
                                     "name": socket.gethostname()[:64] or "CrossDesk"})
                self.peers[side] = channel
                self.on_join(side, name)
                channel.start()
                if self.clipboard_enabled and not channel.clipboard_enabled:
                    self.status("클립보드 · 텍스트 이동을 사용하려면 양쪽 앱 버전과 텍스트 공유 설정을 확인하세요.")
        except (OSError, EOFError, ValueError) as exc:
            if channel is not None:
                channel.close("Handshake did not complete")
            else:
                sock.close()
            if isinstance(exc, ConnectionRejected):
                self.status("송신 · " + str(exc))
            elif isinstance(exc, ssl.SSLError):
                self.status("송신 · [TLS_HANDSHAKE] 수신 컴퓨터와 암호화 연결에 실패했습니다. 수신의 페어링 파일을 확인하세요.")
            else:
                self.status("송신 · [HANDSHAKE_CLOSED] 연결 요청이 완료되지 않았습니다. 수신 앱의 연결 상태를 확인하세요.")
        finally:
            self.slots.release()

    def _disconnected(self, side, channel, reason):
        with self.lock:
            if self.peers.get(side) is channel:
                del self.peers[side]
                removed = True
            else:
                removed = False
        if removed:
            self.on_leave(side, reason)

    def get(self, side):
        with self.lock:
            return self.peers.get(side)

    def stop(self):
        self.stopped.set()
        if self.listener:
            self.listener.close()
        with self.lock:
            channels = list(self.peers.values())
        for channel in channels:
            channel.close()


class Client:
    def __init__(self, address, port, pairing, side, name, on_ready, on_message, on_close, status,
                 clipboard_enabled=False, diagnostics=None):
        self.address, self.port, self.pairing = address, port, pairing
        self.peer_name = address
        self.side, self.name = side, name
        self.on_ready, self.on_message = on_ready, on_message
        self.on_close, self.status = on_close, status
        self.stopped = threading.Event()
        self.channel = None
        self.connecting_socket = None
        self.context = client_context(pairing)
        self.clipboard_enabled = clipboard_enabled
        self.diagnostics = diagnostics

    def start(self):
        threading.Thread(target=self._connect, daemon=True, name="crossdesk-connect").start()

    def _connect(self):
        while not self.stopped.is_set():
            sock = None
            stage = "tcp"
            try:
                self.status(f"수신 · {self.address}:{self.port}에 연결 중…")
                sock = socket.create_connection((self.address, self.port), timeout=3)
                self.connecting_socket = sock
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                stage = "tls"
                sock = self.context.wrap_socket(sock, server_hostname="crossdesk.local")
                self.connecting_socket = None  # Never close an active TLS socket from another thread.
                stage = "pairing"
                protocol.send(sock, {"type": "hello", "version": protocol.VERSION,
                                     "token": self.pairing["token"], "side": self.side,
                                     "clipboard": self.clipboard_enabled,
                                     "motion_timing": self.diagnostics is not None,
                                     "name": self.name})
                welcome = protocol.validate(protocol.receive(sock), {"welcome", "reject"})
                if welcome["type"] == "reject":
                    raise ConnectionRejected(welcome["reason"])
                self.peer_name = welcome.get("name", self.address)
                if self.stopped.is_set():
                    sock.close()
                    return
                channel = Channel(sock, HOST_MESSAGES, self.on_message, self.on_close, self.diagnostics)
                channel.clipboard_enabled = self.clipboard_enabled and welcome.get("clipboard", False)
                channel.motion_timing = self.diagnostics is not None and welcome.get("motion_timing", False)
                self.channel = channel
                self.on_ready(welcome["platform"])
                channel.start()
                if self.clipboard_enabled and not channel.clipboard_enabled:
                    self.status("클립보드 · 텍스트 이동을 사용하려면 양쪽 앱 버전과 텍스트 공유 설정을 확인하세요.")
                while not self.stopped.is_set() and not channel.finished.wait(0.25):
                    pass
            except (OSError, EOFError, ValueError) as exc:
                if sock:
                    sock.close()
                if not self.stopped.is_set():
                    self.status(f"수신 · {self.address}:{self.port} · {connection_error(exc, stage)}")
            finally:
                self.connecting_socket = None
            if self.channel:
                self.channel.close()
                self.channel = None
            if not self.stopped.is_set():
                self.stopped.wait(2)

    def send(self, message):
        channel = self.channel
        return bool(channel and channel.send(message))

    def stop(self):
        self.stopped.set()
        if self.channel:
            self.channel.close()
        if self.connecting_socket:
            try:
                self.connecting_socket.close()
            except OSError:
                pass
