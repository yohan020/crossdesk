"""Real Tk + real loopback TLS, with OS input adapters replaced by fakes."""

from pathlib import Path
import gc
import tkinter as tk

import pytest

import crossdesk.app as app_module
from crossdesk.app import App
from crossdesk.engine import SourceRouter
from crossdesk.geometry import Screen
from crossdesk.network import Host
from crossdesk.profiles import ProfileStore, write_json
from crossdesk.security import export_pairing, identity
from .helpers import FakeOutput, eventually


@pytest.fixture(scope="module")
def tk_master():
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()
    # Collect destroyed Tk variables/widgets on their owning thread, rather
    # than letting a later network worker trigger their cyclic finalizers.
    gc.collect()


@pytest.fixture
def desktop(tmp_path, monkeypatch, tk_master):
    class Capture:
        def __init__(self, *args, **kwargs):
            self.active = False
        def start(self):
            self.active = True
        def stop(self):
            self.active = False
        def alive(self):
            return self.active
    monkeypatch.setattr(app_module, "NativeCapture", Capture)
    monkeypatch.setattr(app_module, "NativeOutput", FakeOutput)
    monkeypatch.setattr(app_module, "check_permissions", lambda: None)
    monkeypatch.setattr(app_module, "primary_screen", lambda: Screen(0, 0, 1440, 900))
    own = identity(tmp_path / "source")
    router = SourceRouter(Screen(0, 0, 1920, 1080), FakeOutput(), lambda _: None)
    host = Host(tmp_path / "source", own["token"], 0, "win32", lambda *_: None,
                router.message, router.disconnected, lambda _: None)
    router.host = host
    host.start()
    pairing_file = tmp_path / "original.pairing.json"
    export_pairing(pairing_file, own)
    apps = []
    directory = tmp_path / "receiver"
    def open_app(allow_autoconnect=False):
        # One Tcl interpreter per process; simulate reopen with separate windows.
        root = tk.Toplevel(tk_master)
        root.withdraw()
        app = App(root, directory, enable_tray=False, allow_autoconnect=allow_autoconnect)
        apps.append(app)
        return app
    yield open_app, host, router, directory, pairing_file
    for app in apps:
        app.close()
    router.stop()
    host.stop()


def wait_for(app, predicate):
    def check():
        app.root.update()
        return predicate()
    eventually(check)


def connect(app, host, pairing_file):
    app.new_connection()
    app.address.set("127.0.0.1")
    app.port.set(str(host.port))
    app.profile_name.set("검증용 컴퓨터")
    app.pairing_path.set(str(pairing_file))
    app.start()
    wait_for(app, lambda: app.connection_ready and len(app.store.profiles) == 1)


def test_successful_history_prefills_and_reconnects_after_original_file_removed(desktop):
    open_app, host, _, directory, original = desktop
    first = open_app()
    connect(first, host, original)
    cached = Path(first.pairing_path.get())
    assert cached != original and cached.is_file()
    identifier = first.selected_profile_id
    first.close()
    eventually(lambda: host.get("right") is None)
    original.unlink()
    second = open_app()
    assert second.address.get() == "127.0.0.1"
    assert second.port.get() == str(host.port)
    assert second.pairing_path.get() == str(cached)
    assert second.selected_profile_id == identifier
    assert second.pairing_display.get() == "저장된 페어링 정보 사용"
    second.connect_recent()
    wait_for(second, lambda: second.connection_ready)
    assert len(ProfileStore(directory).profiles) == 1


def test_failed_attempt_is_not_saved_as_a_success_or_legacy_connection(desktop):
    open_app, host, _, directory, original = desktop
    app = open_app()
    app.new_connection()
    app.address.set("127.0.0.1")
    app.port.set(str(host.port))
    wrong = identity(directory / "wrong-source")
    wrong_file = directory / "wrong.pairing.json"
    export_pairing(wrong_file, wrong)
    app.pairing_path.set(str(wrong_file))
    app.start()
    wait_for(app, lambda: "[TLS_CERT]" in app.status_text.get())
    assert not app.store.profiles
    app.close()
    restored = open_app()
    assert not restored.store.profiles


def test_user_enabled_auto_restore_reconnects_on_next_app_launch(desktop):
    open_app, host, _, _, original = desktop
    first = open_app()
    connect(first, host, original)
    first.auto_connect.set(True)
    first.save_preferences()
    first.close()
    eventually(lambda: host.get("right") is None)
    second = open_app(allow_autoconnect=True)
    wait_for(second, lambda: second.connection_ready)
    assert second.running and len(second.store.profiles) == 1


def test_auto_restore_disabled_for_smoke_and_manual_preview(desktop):
    open_app, _, _, directory, _ = desktop
    write_json(directory / "settings.json", {"mode": "source", "auto_connect": True})
    app = open_app(allow_autoconnect=False)
    attempted = []
    app.start = lambda **kwargs: attempted.append(kwargs)
    finished = []
    app.root.after(600, lambda: finished.append(True))
    wait_for(app, lambda: bool(finished))
    assert not attempted and not app.running


def test_recent_selection_fills_all_fields_and_position_map_is_editable(desktop):
    open_app, _, _, directory, original = desktop
    store = ProfileStore(directory)
    pairing = identity(directory / "fixture")
    first = store.remember({"name": "첫 번째 PC", "address": "192.168.0.12", "port": 24890,
                            "side": "left", "swap": False, "pairing_path": str(original)}, pairing)
    second = store.remember({"name": "두 번째 PC", "address": "192.168.0.25", "port": 24891,
                             "side": "top", "swap": True, "pairing_path": str(original)}, pairing)
    app = open_app()
    app.device_tree.selection_set(first["id"])
    app.select_recent()
    assert app.address.get() == first["address"] and app.port.get() == "24890"
    assert app.side.get() == "왼쪽" and not app.swap.get()
    assert app.mode.get() == "receiver"
    app.choose_side("bottom")
    assert app.side.get() == "아래쪽"
    app.running = True
    app.choose_side("top")
    assert app.side.get() == "아래쪽"
    app.running = False


def test_source_port_does_not_get_overwritten_by_last_receiver_profile(desktop):
    open_app, _, _, directory, original = desktop
    profile = ProfileStore(directory).remember({"name": "PC", "address": "192.168.0.12", "port": 24891,
        "side": "right", "swap": True, "pairing_path": str(original)}, identity(directory / "fixture"))
    write_json(directory / "settings.json", {"mode": "source", "source_port": 24900,
                                               "last_profile_id": profile["id"]})
    app = open_app()
    assert app.source_port.get() == "24900" and app.port.get() == "24891"
    app.mode.set("receiver")
    app._mode_changed()
    assert app.port.get() == "24891"


def test_recent_cards_click_and_keyboard_preserve_autofill_and_cleanup(desktop):
    open_app, _, _, directory, original = desktop
    store = ProfileStore(directory)
    pairing = identity(directory / "fixture")
    for number in range(3):
        store.remember({"name": f"PC {number}", "address": f"192.168.0.{number + 20}", "port": 24890,
            "side": "right", "swap": True, "pairing_path": str(original)}, pairing)
    app = open_app()
    identifiers = app.device_tree.get_children()
    app.device_tree._click(identifiers[1])
    app.root.update()
    assert app.selected_profile_id == identifiers[1]
    assert app.address.get() == store.get(identifiers[1])["address"]
    app.device_tree._move(1)
    app.root.update()
    assert app.selected_profile_id == identifiers[2]
    assert app.address.get() == store.get(identifiers[2])["address"]
    cards = app.device_tree
    app.close()
    assert cards.closed and not cards.pending


def test_tuning_applies_live_saves_on_quit_and_restores_with_history(desktop):
    open_app, host, router, directory, original = desktop
    first = open_app()
    connect(first, host, original)
    first.sensitivity.set(0.5)
    first.scroll_speed.set(3.0)
    first.tuning_changed()
    assert first.sink.sensitivity == 0.5 and first.sink.scroll_speed == 3.0
    assert first.sensitivity_slider.cget("state") == "normal"
    router.local_move(1919, 540)
    wait_for(first, lambda: first.sink.active)
    start_x = first.sink.output.position_value[0]
    router.delta(20, 0)
    router.scroll(0, -1)
    wait_for(first, lambda: ("scroll", 0.0, -3.0) in first.sink.output.events)
    assert first.sink.output.position_value[0] == start_x + 10
    identifier = first.selected_profile_id
    first.close()  # Save even if the slider debounce timer hasn't fired yet.
    eventually(lambda: host.get("right") is None)
    second = open_app()
    assert second.selected_profile_id == identifier
    assert second.sensitivity.get() == 0.5 and second.scroll_speed.get() == 3.0
    second.connect_recent()
    wait_for(second, lambda: second.connection_ready)
    assert second.sink.sensitivity == 0.5 and second.sink.scroll_speed == 3.0
    second.reset_tuning()
    assert second.sink.sensitivity == second.sink.scroll_speed == 1.0


def test_switching_recent_profile_flushes_pending_tuning_to_the_old_profile(desktop):
    open_app, _, _, directory, original = desktop
    store = ProfileStore(directory)
    pairing = identity(directory / "fixture")
    first = store.remember({"name": "PC 1", "address": "192.168.0.21", "port": 24890,
        "side": "right", "swap": True, "pairing_path": str(original)}, pairing)
    second = store.remember({"name": "PC 2", "address": "192.168.0.22", "port": 24890,
        "side": "right", "swap": True, "pairing_path": str(original)}, pairing)
    app = open_app()
    assert app.selected_profile_id == second["id"]
    app.sensitivity.set(0.8)
    app.scroll_speed.set(4.0)
    app.tuning_changed()
    app.device_tree.selection_set(first["id"])
    app.select_recent()
    assert app.sensitivity.get() == app.scroll_speed.get() == 1.0
    saved = ProfileStore(directory)
    assert saved.get(second["id"])["sensitivity"] == 0.8
    assert saved.get(second["id"])["scroll_speed"] == 4.0
