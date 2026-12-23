import queue
import sys
import threading
from types import SimpleNamespace

import pytest

from crossdesk.app import App
from crossdesk.tray import MacTray, WindowsTray


class Value:
    def __init__(self, value=""):
        self.value = value
    def get(self):
        return self.value
    def set(self, value):
        self.value = value


class Widget:
    def __init__(self):
        self.options = {}
    def configure(self, **kwargs):
        self.options.update(kwargs)


class FakeRoot:
    def __init__(self):
        self.calls = []
    def withdraw(self):
        self.calls.append("withdraw")
    def deiconify(self):
        self.calls.append("deiconify")
    def lift(self):
        self.calls.append("lift")
    def focus_force(self):
        self.calls.append("focus")
    def destroy(self):
        self.calls.append("destroy")
    def after(self, delay, callback):
        self.calls.append("after")


class FakeTray:
    def __init__(self, available=True):
        self.available = available
        self.calls = []
    def activate(self):
        self.calls.append("activate")
    def update(self, *args):
        self.calls.append(("update", *args))
    def stop(self):
        self.available = False
        self.calls.append("tray-stop")


def bare_app(tray=None):
    app = App.__new__(App)
    app.root, app.tray = FakeRoot(), tray
    app.closing, app.running = False, True
    app.commands, app.events = queue.SimpleQueue(), queue.Queue()
    app.generation = 1
    app.stop_calls = []
    app.stop = lambda: app.stop_calls.append("sharing-stop")
    return app


def test_closing_window_hides_without_stopping_sharing():
    app = bare_app(FakeTray())
    app.hide()
    assert app.root.calls == ["withdraw"]
    assert not app.stop_calls
    assert app.running and not app.closing


def test_open_from_tray_restores_window_without_restarting_session():
    app = bare_app(FakeTray())
    app.hide()
    app.show()
    assert app.root.calls == ["withdraw", "deiconify", "lift", "focus"]
    assert app.tray.calls == ["activate"]
    assert not app.stop_calls


def test_quit_stops_sharing_removes_icon_and_destroys_window_once():
    app = bare_app(FakeTray())
    app.close()
    app.close()
    assert app.stop_calls == ["sharing-stop"]
    assert app.tray.calls == ["tray-stop"]
    assert app.root.calls == ["destroy"]


@pytest.mark.parametrize("tray", [None, FakeTray(available=False)])
def test_missing_tray_does_not_leave_an_unreachable_background_app(tray):
    app = bare_app(tray)
    app.hide()
    assert app.closing
    assert app.root.calls == ["destroy"]
    assert app.stop_calls == ["sharing-stop"]


def test_tray_failure_brings_window_back_and_preserves_sharing():
    app = bare_app(FakeTray())
    def broken_update(*_):
        raise RuntimeError("Icon unavailable")
    app.tray.update = broken_update
    app.status_text = Value("Receiving input")
    app.hide_button = Widget()
    statuses = []
    app._show_status = statuses.append
    app._refresh_tray()
    assert app.tray is None
    assert "deiconify" in app.root.calls
    assert not app.stop_calls and app.running
    assert app.hide_button.options["state"] == "disabled"
    assert statuses


def test_worker_menu_command_runs_on_tk_thread_even_after_session_generation_changes():
    app = bare_app(FakeTray())
    observed = []
    app.show = lambda: observed.append(threading.get_ident())
    app.start = lambda: None
    worker = threading.Thread(target=lambda: app.commands.put("show"))
    worker.start()
    worker.join()
    assert not observed
    app.generation += 1
    app._drain()
    assert observed == [threading.get_ident()]


def test_quit_command_does_not_schedule_more_tk_work_after_destroy():
    app = bare_app(FakeTray())
    app.start = lambda: None
    app.commands.put("quit")
    app._drain()
    assert app.root.calls == ["destroy"]


class CocoaObject:
    @classmethod
    def alloc(cls):
        return cls()
    def init(self):
        return self


class MenuTarget(CocoaObject):
    def show_(self, sender):
        self.dispatch("show")


class MenuItem(CocoaObject):
    def initWithTitle_action_keyEquivalent_(self, title, action, shortcut):
        self.title, self.action = title, action
        self.enabled = True
        return self
    @classmethod
    def separatorItem(cls):
        return cls()
    def setTarget_(self, target):
        self.target = target
    def setTitle_(self, title):
        self.title = title
    def setEnabled_(self, enabled):
        self.enabled = enabled


class Menu(CocoaObject):
    def __init__(self):
        self.items = []
    def setAutoenablesItems_(self, enabled):
        self.auto_enables = enabled
    def addItem_(self, item):
        self.items.append(item)


class StatusButton:
    def setTitle_(self, title):
        self.title = title
    def setToolTip_(self, title):
        self.tooltip = title


class StatusItem:
    def __init__(self):
        self._button = StatusButton()
    def button(self):
        return self._button
    def setMenu_(self, menu):
        self.menu = menu


class StatusBar:
    def __init__(self):
        self.removed = []
        self.created_on = []
    def statusItemWithLength_(self, length):
        self.created_on.append(threading.get_ident())
        return StatusItem()
    def removeStatusItem_(self, item):
        self.removed.append(item)


@pytest.fixture
def cocoa():
    bar = StatusBar()
    app = SimpleNamespace(activateIgnoringOtherApps_=lambda flag: None)
    api = SimpleNamespace(
        NSStatusBar=SimpleNamespace(systemStatusBar=lambda: bar),
        NSVariableStatusItemLength=-1, NSImage=SimpleNamespace(),
        NSMenu=Menu, NSMenuItem=MenuItem,
        NSApplication=SimpleNamespace(sharedApplication=lambda: app))
    return api, bar


def test_mac_status_item_lifetime_and_menu_states(cocoa):
    api, bar = cocoa
    commands = []
    tray = MacTray(commands.append, appkit=api, target_class=MenuTarget)
    tray.start()
    assert tray.available
    assert bar.created_on == [threading.get_ident()]
    assert tray.items["start"].enabled and not tray.items["stop"].enabled
    assert not tray.items["status"].enabled
    assert tray.menu.auto_enables is False
    tray.update("수신 컴퓨터 연결됨", True)
    assert tray.items["status"].title == "수신 컴퓨터 연결됨"
    assert not tray.items["start"].enabled and tray.items["stop"].enabled
    tray.target.show_(None)
    assert commands == ["show"]
    item = tray.item
    tray.stop()
    tray.stop()
    assert not tray.available
    assert bar.removed == [item]


def test_mac_rejects_background_thread_appkit_calls(cocoa):
    api, bar = cocoa
    tray = MacTray(lambda _: None, appkit=api, target_class=MenuTarget)
    errors = []
    def worker():
        try:
            tray.start()
        except RuntimeError as exc:
            errors.append(str(exc))
    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    assert len(errors) == 1
    assert not bar.created_on


def test_windows_callbacks_only_dispatch_commands():
    commands = []
    tray = WindowsTray(commands.append)
    tray._action("show")(None, None)
    tray._action("stop")(None, None)
    tray._action("quit")(None, None)
    assert commands == ["show", "stop", "quit"]


def test_failed_windows_loop_does_not_hang_startup_or_leave_a_live_tray(monkeypatch):
    pytest.importorskip("PIL")
    class StubMenu:
        SEPARATOR = object()
        def __init__(self, *args):
            pass
    class FailingIcon:
        def __init__(self, *args):
            pass
        def run(self, setup):
            raise PermissionError("Shell access denied")
        def stop(self):
            pass
    monkeypatch.setitem(sys.modules, "pystray", SimpleNamespace(
        Icon=FailingIcon, Menu=StubMenu, MenuItem=lambda *args, **kwargs: object()))
    tray = WindowsTray(lambda _: None)
    with pytest.raises(RuntimeError, match="Windows"):
        tray.start()
    assert isinstance(tray.error, PermissionError)
    assert not tray.available
    assert tray.thread.daemon and not tray.thread.is_alive()
