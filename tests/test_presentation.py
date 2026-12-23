from crossdesk.addresses import address_kind
from crossdesk.presentation import status_summary


def test_network_adapters_distinguish_vpn_virtual_and_lan():
    assert address_kind("Wi-Fi", "192.168.0.12") == "LAN"
    assert address_kind("NordLynx", "10.5.0.2") == "VPN"
    assert address_kind("en0", "100.102.210.105") == "VPN"
    assert address_kind("vEthernet (WSL)", "172.28.160.1") == "가상"


def test_main_status_explains_error_without_internal_code():
    tone, title, detail = status_summary("수신 · 192.168.0.12:24890 · [TLS_CERT] 페어링 파일을 다시 선택하세요.", True, "receiver")
    assert tone == "error" and "페어링" in title
    assert detail == "페어링 파일을 다시 선택하세요."
    assert "[TLS_CERT]" not in detail


def test_sender_waiting_is_distinct_from_successful_connection():
    assert status_summary("송신 시작", True, "source")[0] == "waiting"
    assert status_summary("송신 시작", True, "source", 1)[0] == "connected"
