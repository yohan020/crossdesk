"""Real Tk + real loopback TLS, with OS input adapters replaced by fakes."""

from pathlib import Path
import gc
import socket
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
from .test_clipboard_bridge import MemoryClipboard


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
    monkeypatch.setattr(app_module, "make_clipboard", lambda _: MemoryClipboard())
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


@pytest.mark.parametrize("source_enabled,receiver_enabled", [(True, True), (True, False), (False, True), (False, False)])
def test_clipboard_handoff_both_directions_over_real_tls(desktop, monkeypatch, source_enabled, receiver_enabled):
    open_app, _, _, directory, _ = desktop
    clipboards = []
    def factory(_):
        clipboard = MemoryClipboard()
        clipboards.append(clipboard)
        return clipboard
    monkeypatch.setattr(app_module, "make_clipboard", factory)
    source, receiver = open_app(), open_app()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    source.source_port.set(str(port))
    source.share_clipboard.set(source_enabled)
    source.start()
    assert source.running
    pairing = directory / "clipboard-test.pairing.json"
    export_pairing(pairing, identity(directory))
    receiver.new_connection()
    receiver.share_clipboard.set(receiver_enabled)
    connect(receiver, source.host, pairing)
    channel = source.host.get("right")
    assert channel.clipboard_enabled is (source_enabled and receiver_enabled)
    assert receiver.client.channel.clipboard_enabled is channel.clipboard_enabled
    assert receiver.clipboard_check.switch.cget("state") == "disabled"
    if source_enabled and receiver_enabled:
        source_clipboard, receiver_clipboard = clipboards
        source_clipboard.text = "윈도우 → 맥\n" + "😀" * 8192  # Larger than the old 16KiB input limit.
        source.router.follow_keyboard = False  # Clipboard is independent of keyboard following.
        source.router.local_move(1439, 450)
        wait_for(receiver, lambda: receiver.sink.active)
        assert receiver_clipboard.text == source_clipboard.text
        assert receiver_clipboard.writes == [source_clipboard.text]
        receiver_clipboard.text = "맥 → 윈도우\n복사 😀"
        source.router.delta(-10, 0)
        wait_for(receiver, lambda: source.router.active is None)
        assert source_clipboard.text == "맥 → 윈도우\n복사 😀"
        # A paired peer cannot overwrite the clipboard without active ownership.
        writes = len(source_clipboard.writes)
        receiver.client.send({"type": "return", "fraction": .5, "handoff_id": 1,
                              "clipboard_text": "unsolicited"})
        marker = {"type": "return", "fraction": .5, "handoff_id": 999}
        received = []
        original = source.host.on_message
        def traced(side, channel, message):
            original(side, channel, message)
            received.append(message)
        source.host.on_message = traced
        receiver.client.send(marker)
        wait_for(receiver, lambda: marker in received)
        assert len(source_clipboard.writes) == writes
        assert not any("복사 😀" in line for line in source.history)
    else:
        source.router.local_move(1439, 450)
        wait_for(receiver, lambda: receiver.sink.active)
        assert all(clipboard.reads == 0 and not clipboard.writes for clipboard in clipboards)
    source.stop()
    receiver.stop()
    assert source.clipboard_bridge is None and receiver.clipboard_bridge is None


def test_clipboard_preference_is_global_saved_and_restored(desktop):
    open_app, _, _, _, _ = desktop
    first = open_app()
    assert first.share_clipboard.get() is True
    first.share_clipboard.set(False)
    first.save_preferences()
    first.new_connection()
    assert first.share_clipboard.get() is False
    first.close()
    second = open_app()
    assert second.share_clipboard.get() is False


def test_clipboard_warning_preserves_connected_ui(desktop):
    open_app, host, _, _, original = desktop
    app = open_app()
    connect(app, host, original)
    app._show_status("클립보드 · 받은 텍스트를 적용하지 못했습니다.")
    assert app.connection_ready
    assert app.status_title.get() == "텍스트 이동 확인"


def test_clipboard_initialization_failure_does_not_prevent_input(desktop, monkeypatch):
    open_app, host, router, _, original = desktop
    def unavailable(_):
        raise RuntimeError("native clipboard unavailable")
    monkeypatch.setattr(app_module, "make_clipboard", unavailable)
    app = open_app()
    connect(app, host, original)
    assert app.running and app.clipboard_bridge is None
    router.local_move(1919, 540)
    wait_for(app, lambda: app.sink.active)


def test_clipboard_diagnostics_leave_connection_status_intact(desktop):
    open_app, host, _, _, original = desktop
    app = open_app()
    connect(app, host, original)
    previous = app.status_text.get(), app.status_title.get(), app.status_detail.get()
    record = "클립보드 · 받은 텍스트 적용 완료"
    app.post("diagnostic", record)
    wait_for(app, lambda: any(record in line for line in app.history))
    assert previous == (app.status_text.get(), app.status_title.get(), app.status_detail.get())
    assert app.connection_ready


def test_update_check_shows_release_without_installing(desktop, monkeypatch):
    import crossdesk.update_ui as update_ui
    from crossdesk.update_core import Release
    app = desktop[0]()
    release = Release("99.0.0", 12, 10, "a" * 64, "Test release notes")
    monkeypatch.setattr(update_ui, "ReleaseClient", lambda: type("Client", (), {"latest": lambda _: release})())
    app.check_updates()
    wait_for(app, lambda: not app.updates.busy)
    assert app.updates.release == release
    assert "99.0.0" in app.updates.heading.cget("text")
    assert app.updates.install_button.cget("state") == "normal"
    assert app.updates.install_job is None and not app.running


def test_update_network_failure_does_not_interrupt_connected_input(desktop, monkeypatch):
    import crossdesk.update_ui as update_ui
    from crossdesk.update_core import UpdateError
    open_app, host, _, _, original = desktop
    app = open_app()
    connect(app, host, original)
    def fail(_):
        raise UpdateError("업데이트 서버 연결 실패")
    monkeypatch.setattr(update_ui, "ReleaseClient", lambda: type("Client", (), {"latest": fail})())
    app.check_updates()
    wait_for(app, lambda: not app.updates.busy)
    assert app.connection_ready and app.running and app.capture.alive()
    assert "연결 실패" in app.updates.heading.cget("text")


def test_update_download_validates_then_hands_off_without_real_install(desktop, monkeypatch, tmp_path):
    import shutil
    import crossdesk.update_ui as update_ui
    from crossdesk.update_core import Release
    from .test_updates import make_runtime, zip_runtime
    app = desktop[0]()
    release = Release("99.0.0", 12, 10, "a" * 64, "Test release notes")
    archive = zip_runtime(make_runtime(tmp_path / "bundle", "99.0.0"), tmp_path / "update.zip")
    client = type("Client", (), {"latest": lambda _: release,
        "download": lambda _, value, target, cancel: shutil.copyfile(archive, target)})()
    monkeypatch.setattr(update_ui, "ReleaseClient", lambda: client)
    monkeypatch.setattr(update_ui, "dependency_profile", lambda _: (">=3.11", []))
    handoffs = []
    monkeypatch.setattr(app.updates, "begin_install", lambda *args: handoffs.append(args))
    app.check_updates()
    wait_for(app, lambda: not app.updates.busy)
    assert not handoffs
    app.updates.install_button.invoke()
    wait_for(app, lambda: bool(handoffs))
    job, version = handoffs[0]
    assert version == "99.0.0" and (job / "runtime/crossdesk/app.py").exists()
    assert not (app.directory / "updates/active.json").exists()


def test_failed_helper_with_stale_ready_marker_keeps_original_app_open(desktop, tmp_path):
    from types import SimpleNamespace
    app = desktop[0]()
    manager = app.updates
    manager.show()
    job = tmp_path / "failed-helper"
    job.mkdir()
    (job / "ready.json").write_text('{}')
    write_json(job / "result.json", {"ok": False, "message": "업데이트를 중단했습니다."})
    manager.install_job, manager.busy = job, True
    manager.helper = SimpleNamespace(poll=lambda: 1)
    wait_for(app, lambda: manager.install_job is None)
    assert not app.closing and not manager.busy
    assert "중단" in manager.heading.cget("text")


def test_helper_start_timeout_cancels_job_and_keeps_original_app_open(desktop, tmp_path):
    from types import SimpleNamespace
    app = desktop[0]()
    manager = app.updates
    manager.show()
    job = tmp_path / "slow-helper"
    job.mkdir()
    terminated = []
    manager.install_job, manager.install_deadline, manager.busy = job, 0, True
    manager.helper = SimpleNamespace(poll=lambda: None, terminate=lambda: terminated.append(True))
    wait_for(app, lambda: manager.install_job is None)
    assert not app.closing and not manager.busy and terminated == [True]
    assert (job / "cancel").exists()


def test_motion_diagnostics_reach_copyable_log_with_old_source(desktop, monkeypatch):
    import time
    app = desktop[0]()
    host, router, pairing_file = desktop[1], desktop[2], desktop[4]
    connect(app, host, pairing_file)
    router.local_move(1919, 540)
    wait_for(app, lambda: app.sink.active)
    position = app.sink.output.position
    def slow_position(point):
        time.sleep(.03)
        position(point)
    monkeypatch.setattr(app.sink.output, "position", slow_position)
    router.delta(5, 0)
    wait_for(app, lambda: bool(app.motion_diagnostics.samples.get("apply")))
    assert app.motion_diagnostics.samples["apply"][0] >= 25
    copied = []
    monkeypatch.setattr(app.root, "clipboard_clear", lambda: None)
    monkeypatch.setattr(app.root, "clipboard_append", copied.append)
    app.copy_log()
    assert copied and copied[0].startswith("CrossDesk ")
    assert "커서 적용 호출" in copied[0] and "수신 적용 대기" in copied[0]
    assert "motion_time" not in copied[0] and "dx" not in copied[0]


def test_ping_dialog_uses_connected_peer_and_keeps_sharing(desktop, monkeypatch):
    from crossdesk.ping_test import PingResult
    import crossdesk.ping_ui as ping_module
    app = desktop[0]()
    connect(app, desktop[1], desktop[4])
    channel = app.client.channel
    assert channel.peer_address == "127.0.0.1"
    app.ping_ui.show()
    called = []
    def probe(address, cancel, progress):
        called.append(address)
        progress(1, 4.25)
        return PingResult(1, (4.25,))
    monkeypatch.setattr(ping_module, "run_test", probe)
    app.ping_ui.start()
    wait_for(app, lambda: "평균 4.2ms" in app.ping_ui.output.get("1.0", "end"))
    assert called == ["127.0.0.1"]
    assert app.running and app.client.channel is channel and not channel.closed.is_set()
    assert any("핑 테스트" in line for line in app.history)
    copied = []
    monkeypatch.setattr(app.root, "clipboard_clear", lambda: None)
    monkeypatch.setattr(app.root, "clipboard_append", copied.append)
    app.ping_ui.copy()
    assert "4.25ms" in copied[0]
    app.ping_ui.hide()
    assert app.ping_ui.cancel.is_set()


def test_ping_dialog_without_connected_peer_disables_start(desktop):
    app = desktop[0]()
    app.ping_ui.show()
    assert not app.ping_ui.peers
    assert app.ping_ui.start_button.cget("state") == "disabled"


def test_app_close_cancels_and_joins_ping_worker(desktop, monkeypatch):
    from crossdesk.ping_test import PingResult
    import crossdesk.ping_ui as ping_module
    import threading
    app = desktop[0]()
    connect(app, desktop[1], desktop[4])
    started = threading.Event()
    def waiting_probe(address, cancel, progress):
        started.set()
        cancel.wait(2)
        return PingResult(0, (), True)
    monkeypatch.setattr(ping_module, "run_test", waiting_probe)
    app.ping_ui.show()
    app.ping_ui.start()
    assert started.wait(1)
    app.close()
    assert app.ping_ui.cancel.is_set() and not app.ping_ui.thread.is_alive()
