"""List local adapter addresses without probing other computers."""

from dataclasses import dataclass
import ipaddress
import socket


@dataclass(frozen=True)
class Address:
    interface: str
    address: str
    kind: str

    @property
    def label(self):
        return f"{self.interface} · {self.address}" + (f" · {self.kind}" if self.kind != "LAN" else "")


def address_kind(interface, address):
    lower = interface.lower()
    if any(term in lower for term in ("tailscale", "nord", "vpn", "utun", "wireguard", "openvpn")):
        return "VPN"
    if ipaddress.ip_address(address) in ipaddress.ip_network("100.64.0.0/10"):
        return "VPN"
    if any(term in lower for term in ("vethernet", "wsl", "vmware", "virtual", "vbox", "docker", "bridge")):
        return "가상"
    if ipaddress.ip_address(address).is_link_local:
        return "직접 연결"
    return "LAN"


def local_addresses():
    result = []
    try:
        import psutil
        states = psutil.net_if_stats()
        for name, entries in psutil.net_if_addrs().items():
            if name in states and not states[name].isup:
                continue
            for entry in entries:
                if entry.family == socket.AF_INET and not ipaddress.ip_address(entry.address).is_loopback:
                    result.append(Address(name, entry.address, address_kind(name, entry.address)))
    except (ImportError, OSError):
        try:
            for row in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                address = row[4][0]
                if not ipaddress.ip_address(address).is_loopback:
                    result.append(Address("네트워크", address, address_kind("", address)))
        except OSError:
            pass
    unique = {(item.interface, item.address): item for item in result}
    return sorted(unique.values(), key=lambda item: (
        {"LAN": 0, "직접 연결": 1, "VPN": 2, "가상": 3}[item.kind], item.interface, item.address))
