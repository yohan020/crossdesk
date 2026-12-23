import json
from pathlib import Path

import pytest

from crossdesk.profiles import MAX_PROFILES, ProfileStore, clean_profile, valid_address, write_json
from crossdesk.security import identity, load_pairing


@pytest.fixture
def pairing(tmp_path):
    return identity(tmp_path / "source")


def config(address="192.168.0.12", **changes):
    return {"name": "작업용 PC", "address": address, "port": 24890, "side": "right",
            "swap": True, "pairing_path": "", **changes}


def test_successful_connection_round_trip_and_private_pairing_cache(tmp_path, pairing):
    store = ProfileStore(tmp_path / "app")
    result = store.remember(config(), pairing)
    restored = ProfileStore(tmp_path / "app")
    assert restored.get(result["id"]) == result
    assert result["last_connected"]
    assert load_pairing(Path(result["pairing_path"])) == {"version": 1, **pairing}
    metadata = store.path.read_text(encoding="utf-8")
    assert pairing["token"] not in metadata
    assert "BEGIN CERTIFICATE" not in metadata


def test_same_endpoint_updates_settings_without_duplicate_history(tmp_path, pairing):
    store = ProfileStore(tmp_path)
    first = store.remember(config(), pairing)
    second = store.remember(config(name="이름 변경", side="top", swap=False), pairing)
    assert first["id"] == second["id"]
    assert len(store.profiles) == 1
    assert second["name"] == "이름 변경" and second["side"] == "top" and not second["swap"]


def test_recent_connection_moves_to_top_and_history_is_bounded(tmp_path, pairing):
    store = ProfileStore(tmp_path)
    first = store.remember(config(), pairing)
    store.remember(config("192.168.0.25"), pairing)
    store.remember(config(), pairing)
    assert store.profiles[0]["id"] == first["id"]
    for number in range(MAX_PROFILES + 1):
        store.remember(config(f"192.168.1.{number + 1}"), pairing)
    assert len(store.profiles) == MAX_PROFILES
    assert len(list(store.cache.glob("*.json"))) == MAX_PROFILES


def test_legacy_settings_migrate_once_without_claiming_success(tmp_path):
    store = ProfileStore(tmp_path)
    store.migrate(config(pairing_path="original.json"))
    assert len(store.profiles) == 1
    assert store.profiles[0]["last_connected"] == ""
    identifier = store.profiles[0]["id"]
    store.remove(identifier)
    store.migrate(config())
    assert not store.profiles


def test_forgetting_history_keeps_original_pairing_file(tmp_path, pairing):
    original = tmp_path / "original.json"
    original.write_text("original", encoding="utf-8")
    store = ProfileStore(tmp_path / "app")
    profile = store.remember(config(pairing_path=str(original)), pairing)
    store.remove(profile["id"])
    assert original.read_text(encoding="utf-8") == "original"
    assert not Path(profile["pairing_path"]).exists()
    assert not ProfileStore(tmp_path / "app").profiles


def test_corrupt_history_does_not_break_app_startup(tmp_path):
    path = tmp_path / "connections.json"
    path.write_text("invalid", encoding="utf-8")
    assert not ProfileStore(tmp_path).profiles
    path.write_text(json.dumps({"connections": [None, {"address": "a"}, "wrong"]}), encoding="utf-8")
    assert not ProfileStore(tmp_path).profiles


@pytest.mark.parametrize("address", ["", "192.168.0.12:24890", "http://192.168.0.12", "a,b", "a b", " a", None])
def test_address_field_accepts_one_host_without_scheme_or_port(address):
    assert not valid_address(address)


def test_invalid_metadata_cannot_use_cache_path_as_identifier():
    assert clean_profile({**config(), "id": "../outside"}) is None


def test_atomic_settings_write_preserves_unicode(tmp_path):
    path = tmp_path / "nested" / "settings.json"
    write_json(path, {"name": "작업용 컴퓨터"})
    assert json.loads(path.read_text(encoding="utf-8"))["name"] == "작업용 컴퓨터"
    assert not list(path.parent.glob("*.tmp"))


def test_input_tuning_persists_per_computer_without_reordering_or_recopying_pairing(tmp_path, pairing):
    store = ProfileStore(tmp_path)
    first = store.remember(config(sensitivity=0.8, scroll_speed=2.5), pairing)
    second = store.remember(config("192.168.0.25"), pairing)
    pairing_path = Path(first["pairing_path"])
    before = pairing_path.stat().st_mtime_ns
    timestamp = first["last_connected"]
    assert store.update_tuning(first["id"], 1.25, 4.0)
    restored = ProfileStore(tmp_path)
    assert [p["id"] for p in restored.profiles] == [second["id"], first["id"]]
    assert restored.get(first["id"])["sensitivity"] == 1.25
    assert restored.get(first["id"])["scroll_speed"] == 4.0
    assert restored.get(first["id"])["last_connected"] == timestamp
    assert pairing_path.stat().st_mtime_ns == before


def test_old_and_invalid_input_tuning_falls_back_to_one(tmp_path, pairing):
    store = ProfileStore(tmp_path)
    profile = store.remember(config(), pairing)
    value = json.loads(store.path.read_text(encoding="utf-8"))
    entry = value["connections"][0]
    entry.pop("sensitivity")
    entry["scroll_speed"] = -1
    write_json(store.path, value)
    restored = ProfileStore(tmp_path).get(profile["id"])
    assert restored["sensitivity"] == restored["scroll_speed"] == 1.0
