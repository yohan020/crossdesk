"""Use established TLS and certificate verification; share only the pairing file."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def identity(directory: Path) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    cert_path, key_path, token_path = (directory / name for name in
                                      ("server.crt", "server.key", "token"))
    existing = [path.exists() for path in (cert_path, key_path, token_path)]
    if any(existing) and not all(existing):
        raise ValueError("Incomplete identity. Restore the .crossdesk folder or use a new folder.")
    if not all(existing):
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "CrossDesk")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5))
                .not_valid_after(now + timedelta(days=365))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("crossdesk.local")]), False)
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
                .sign(key, hashes.SHA256()))
        _private_write(key_path, key.private_bytes(serialization.Encoding.PEM,
                       serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        _private_write(token_path, secrets.token_urlsafe(32).encode("ascii"))
    return {"certificate": cert_path.read_text(encoding="ascii"),
            "token": token_path.read_text(encoding="ascii").strip()}


def _private_write(path: Path, content: bytes):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(content)


def export_pairing(path: Path, pairing: dict):
    # The token grants input-sharing access. Never include the server private key.
    content = json.dumps({"version": 1, **pairing}, indent=2).encode("utf-8")
    if path.exists():
        path.write_bytes(content)
    else:
        _private_write(path, content)


def load_pairing(path: Path) -> dict:
    if path.stat().st_size > 16_384:
        raise ValueError("Pairing file is too large")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or value.get("version") != 1
            or not isinstance(value.get("certificate"), str)
            or not isinstance(value.get("token"), str) or len(value["token"]) != 43):
        raise ValueError("Invalid CrossDesk pairing file")
    return value


def server_context(directory: Path) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(directory / "server.crt"), str(directory / "server.key"))
    return context


def client_context(pairing: dict) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cadata=pairing["certificate"])
    return context
