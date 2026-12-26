"""Turn diagnostic details into short, actionable connection states."""

import re


def status_summary(text, running, mode, peer_count=0):
    if text.startswith("클립보드 ·"):
        return "warning", "텍스트 이동 확인", text.split("·", 1)[1].strip()
    if text.startswith("연결됐지만"):
        return "warning", "연결됨 · 기록 저장 확인", text
    match = re.search(r"\[([A-Z_]+)\]", text)
    if match:
        code = match.group(1)
        title = ("페어링 정보를 확인하세요" if code.startswith(("PAIRING", "TLS")) else
                 "화면 위치가 이미 사용 중이에요" if code == "SIDE_IN_USE" else
                 "컴퓨터에 연결할 수 없어요")
        return "error", title, text[match.end():].strip()
    if "실패" in text or "없습니다" in text or "중단되어" in text:
        return "error", "설정을 확인해주세요", text
    if "연결 중" in text:
        return "connecting", "컴퓨터에 연결하는 중", "주소와 페어링 정보를 확인하고 있습니다. 잠시만 기다려주세요."
    if "끊겨" in text or "연결 종료" in text:
        if mode == "source":
            return "waiting", "다른 컴퓨터의 재연결을 기다리는 중", "상대 컴퓨터의 앱과 네트워크 연결을 확인하세요."
        return "warning", "연결이 끊겼어요", "다시 연결을 시도합니다. 상대 컴퓨터의 앱이 켜져 있는지 확인하세요."
    if "연결됨" in text or "제어 중" in text or "수신 중" in text:
        if running:
            return "connected", "연결됨", text
    if "페어링 파일 저장" in text:
        return "idle", "페어링 파일을 저장했어요", "다른 컴퓨터로 파일을 전달한 뒤 연결하세요. 다음부터는 다시 선택할 필요가 없습니다."
    if running and mode == "source":
        if peer_count:
            return "connected", f"컴퓨터 {peer_count}대와 연결됨", "연결한 방향의 화면 경계로 마우스를 이동하세요."
        return "waiting", "다른 컴퓨터의 연결을 기다리는 중", "다른 컴퓨터에서 이 컴퓨터의 LAN 주소와 페어링 파일로 연결하세요."
    if running:
        return "connecting", "연결을 준비하는 중", text
    return "idle", "연결 준비", text
