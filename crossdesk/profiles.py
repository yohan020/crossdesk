"""Bounded connection history and app-owned pairing copies for reconnecting."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import uuid

from .geometry import SIDES
from .security import export_pairing
from .input_settings import MAX_SENSITIVITY, MAX_SCROLL_SPEED, normalise_multiplier, valid_multiplier

MAX_PROFILES = 12


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".settings-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def valid_address(address):
    return (isinstance(address, str) and 1 <= len(address) <= 253
            and address == address.strip() and not any(char.isspace() for char in address)
            and not any(char in address for char in ",:/") and address.isprintable())


def clean_profile(value):
    if not isinstance(value, dict) or not valid_address(value.get("address")):
        return None
    port = value.get("port")
    if type(port) is not int or not 1024 <= port <= 65535 or value.get("side") not in SIDES:
        return None
    identifier = value.get("id")
    if not isinstance(identifier, str) or len(identifier) != 32:
        return None
    try:
        int(identifier, 16)
    except ValueError:
        return None
    name = value.get("name", "")
    path = value.get("pairing_path", "")
    if not isinstance(name, str) or not isinstance(path, str) or len(path) > 4096 or "\x00" in path:
        return None
    timestamp = value.get("last_connected", "")
    if not isinstance(timestamp, str):
        return None
    if timestamp:
        try:
            datetime.fromisoformat(timestamp)
        except ValueError:
            return None
    return {"id": identifier, "name": "".join(c for c in name if c.isprintable())[:48] or value["address"],
            "address": value["address"], "port": port, "side": value["side"],
            "swap": bool(value.get("swap", True)), "pairing_path": path,
            "sensitivity": normalise_multiplier(value.get("sensitivity", 1.0), MAX_SENSITIVITY),
            "scroll_speed": normalise_multiplier(value.get("scroll_speed", 1.0), MAX_SCROLL_SPEED),
            "last_connected": timestamp}


class ProfileStore:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.path = self.directory / "connections.json"
        self.cache = self.directory / "pairings"
        self.profiles = []
        try:
            if self.path.stat().st_size > 131072:
                return
            value = json.loads(self.path.read_text(encoding="utf-8"))
            entries = value.get("connections", []) if isinstance(value, dict) else []
            seen = set()
            for entry in entries[:MAX_PROFILES * 2]:
                profile = clean_profile(entry)
                if profile and profile["id"] not in seen:
                    self.profiles.append(profile)
                    seen.add(profile["id"])
            self.profiles = sorted(self.profiles, key=lambda p: p["last_connected"], reverse=True)[:MAX_PROFILES]
        except (OSError, ValueError, TypeError):
            pass

    def _save(self):
        write_json(self.path, {"version": 1, "connections": self.profiles})

    def migrate(self, settings):
        # Old releases only saved the last attempted settings, so don't label
        # them as a confirmed success. Migrate once, including an empty list.
        if self.path.exists() or settings.get("schema_version") == 2 or not valid_address(settings.get("address")):
            return
        value = {**settings, "id": uuid.uuid4().hex, "name": settings.get("name", "이전 연결 설정"),
                 "port": settings.get("port", 24890), "side": settings.get("side", "right"),
                 "pairing_path": settings.get("pairing_path", ""), "last_connected": ""}
        profile = clean_profile(value)
        if profile:
            self.profiles = [profile]
            self._save()

    def get(self, identifier):
        return next((dict(p) for p in self.profiles if p["id"] == identifier), None)

    def remember(self, configuration, pairing):
        address, port = configuration["address"], configuration["port"]
        existing = next((p for p in self.profiles if p["address"].casefold() == address.casefold()
                         and p["port"] == port), None)
        identifier = existing["id"] if existing else uuid.uuid4().hex
        profile = clean_profile({**configuration, "id": identifier,
                                 "last_connected": datetime.now(timezone.utc).isoformat()})
        if profile is None:
            raise ValueError("연결 기록을 저장할 수 없습니다. 주소와 포트를 확인하세요.")
        self.cache.mkdir(parents=True, exist_ok=True)
        cache_path = self.cache / f"{identifier}.pairing.json"
        export_pairing(cache_path, {key: pairing[key] for key in ("certificate", "token")})
        profile["pairing_path"] = str(cache_path)
        previous = self.profiles
        self.profiles = [profile] + [p for p in previous if p["id"] != identifier]
        removed = self.profiles[MAX_PROFILES:]
        self.profiles = self.profiles[:MAX_PROFILES]
        try:
            self._save()
        except OSError:
            self.profiles = previous
            raise
        for old in removed:
            self._remove_cache(old["id"])
        return dict(profile)

    def _remove_cache(self, identifier):
        # Never delete the user's imported original pairing file.
        path = self.cache / f"{identifier}.pairing.json"
        if path.parent.resolve() == self.cache.resolve():
            path.unlink(missing_ok=True)

    def update_tuning(self, identifier, sensitivity, scroll_speed):
        if not valid_multiplier(sensitivity, MAX_SENSITIVITY) or not valid_multiplier(scroll_speed, MAX_SCROLL_SPEED):
            raise ValueError("Invalid input tuning")
        profile = self.get(identifier)
        if profile is None:
            return False
        if profile["sensitivity"] == sensitivity and profile["scroll_speed"] == scroll_speed:
            return True
        previous = self.profiles
        self.profiles = [{**item, "sensitivity": float(sensitivity), "scroll_speed": float(scroll_speed)}
                         if item["id"] == identifier else item for item in previous]
        try:
            self._save()
        except OSError:
            self.profiles = previous
            raise
        return True

    def remove(self, identifier):
        if self.get(identifier) is None:
            return
        previous = self.profiles
        self.profiles = [p for p in previous if p["id"] != identifier]
        try:
            self._save()
        except OSError:
            self.profiles = previous
            raise
        self._remove_cache(identifier)
