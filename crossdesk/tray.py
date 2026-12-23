"""Windows notification area and macOS status item.

Callbacks only enqueue commands. Tk and AppKit stay on the main thread;
the Windows tray message loop is owned by pystray's Windows backend.
"""

import sys
import threading

from .branding import ASSETS


class WindowsTray:
    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.icon = None
        self.ready = threading.Event()
        self.startup = threading.Event()
        self.stopped = threading.Event()
        self.thread = None
        self.error = None
        self.running = False
        self.status = "공유 중지됨"

    @property
    def available(self):
        return self.ready.is_set() and not self.stopped.is_set() and self.icon is not None

    def _action(self, command):
        def callback(icon, item):
            self.dispatch(command)
        return callback

    def start(self):
        import pystray
        from PIL import Image

        with Image.open(ASSETS / "crossdesk.png") as artwork:
            image = artwork.resize((64, 64), Image.Resampling.LANCZOS)
        menu = pystray.Menu(
            pystray.MenuItem("설정 창 열기", self._action("show"), default=True),
            pystray.MenuItem(lambda item: self.status[:90], None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("공유 시작", self._action("start"), enabled=lambda item: not self.running),
            pystray.MenuItem("공유 중지 / 로컬로 복귀", self._action("stop"),
                             enabled=lambda item: self.running),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("CrossDesk 종료", self._action("quit")),
        )
        self.icon = pystray.Icon("CrossDesk", image, "CrossDesk · 공유 중지됨", menu)

        def setup(icon):
            try:
                if self.stopped.is_set():
                    icon.stop()
                else:
                    icon.visible = True
                    self.ready.set()
            except Exception as exc:
                self.error = exc
                icon.stop()
            finally:
                self.startup.set()

        icon = self.icon
        def run():
            try:
                icon.run(setup=setup)
            except Exception as exc:
                self.error = exc
            finally:
                self.ready.clear()
                self.startup.set()

        try:
            # Windows explicitly supports run() on a worker. A daemon also
            # prevents pystray's setup waiter from hanging a failed startup.
            self.thread = threading.Thread(target=run, daemon=True, name="crossdesk-tray")
            self.thread.start()
            if not self.startup.wait(3) or not self.available:
                raise RuntimeError("Windows 알림 영역 아이콘을 시작할 수 없습니다.")
        except Exception:
            self.stop()
            raise

    def update(self, status, running):
        self.status, self.running = status, running
        if self.icon and self.available:
            self.icon.title = "CrossDesk · " + ("공유 중" if running else "공유 중지됨")
            self.icon.update_menu()

    def activate(self):
        pass  # Tk's deiconify/lift handles the Windows settings window.

    def stop(self):
        self.stopped.set()
        self.ready.clear()
        if self.icon:
            try:
                self.icon.stop()
                if self.thread and self.thread is not threading.current_thread():
                    self.thread.join(timeout=2)
            finally:
                self.icon = None


_mac_target_class = None


def _cocoa_target_class():
    global _mac_target_class
    if _mac_target_class is None:
        from Foundation import NSObject

        class CrossDeskStatusMenuTarget(NSObject):
            def show_(self, sender):
                self.dispatch("show")

            def start_(self, sender):
                self.dispatch("start")

            def stop_(self, sender):
                self.dispatch("stop")

            def quit_(self, sender):
                self.dispatch("quit")

        _mac_target_class = CrossDeskStatusMenuTarget
    return _mac_target_class


class MacTray:
    def __init__(self, dispatch, appkit=None, target_class=None):
        self.dispatch = dispatch
        self.api, self.target_class = appkit, target_class
        self.bar = self.item = self.target = self.menu = None
        self.items = {}

    @property
    def available(self):
        return self.item is not None

    @staticmethod
    def _main_thread():
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("macOS 메뉴 막대는 메인 스레드에서만 조작할 수 있습니다.")

    def start(self):
        self._main_thread()
        if self.api is None:
            import AppKit
            self.api = AppKit
        api = self.api
        # Tk has already created NSApplication and pumps its native event loop.
        # Do not run another NSApplication loop or move AppKit into a worker.
        target_class = self.target_class or _cocoa_target_class()
        self.target = target_class.alloc().init()
        self.target.dispatch = self.dispatch
        self.bar = api.NSStatusBar.systemStatusBar()
        self.item = self.bar.statusItemWithLength_(api.NSVariableStatusItemLength)
        if self.item is None:
            raise RuntimeError("macOS 메뉴 막대 아이콘을 만들 수 없습니다.")
        try:
            button = self.item.button()
            button.setTitle_("CD")
            button.setToolTip_("CrossDesk")
            if hasattr(api.NSImage, "imageWithSystemSymbolName_accessibilityDescription_"):
                image = api.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
                    "computermouse", "CrossDesk")
                if image is not None:
                    image.setTemplate_(True)
                    button.setImage_(image)
                    button.setTitle_("")
            self.menu = api.NSMenu.alloc().init()
            self.menu.setAutoenablesItems_(False)
            for title, command in (("설정 창 열기", "show"), ("공유 중지됨", "status"),
                                   (None, None), ("공유 시작", "start"),
                                   ("공유 중지 / 로컬로 복귀", "stop"), (None, None),
                                   ("CrossDesk 종료", "quit")):
                if command is None:
                    self.menu.addItem_(api.NSMenuItem.separatorItem())
                    continue
                selector = f"{command}:" if command != "status" else None
                item = api.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, selector, "")
                if selector:
                    item.setTarget_(self.target)
                self.menu.addItem_(item)
                self.items[command] = item
            self.item.setMenu_(self.menu)
            self.update("공유 중지됨", False)
        except Exception:
            self.stop()
            raise

    def update(self, status, running):
        self._main_thread()
        if not self.available:
            return
        self.items["status"].setTitle_(status[:90])
        self.items["status"].setEnabled_(False)
        self.items["start"].setEnabled_(not running)
        self.items["stop"].setEnabled_(running)
        self.item.button().setToolTip_("CrossDesk · " + ("공유 중" if running else "공유 중지됨"))

    def activate(self):
        self._main_thread()
        if self.api:
            self.api.NSApplication.sharedApplication().activateIgnoringOtherApps_(True)

    def stop(self):
        self._main_thread()
        if self.item is not None:
            self.bar.removeStatusItem_(self.item)
        self.item = self.menu = self.target = self.bar = None
        self.items.clear()


def create_tray(dispatch):
    if sys.platform == "win32":
        return WindowsTray(dispatch)
    if sys.platform == "darwin":
        return MacTray(dispatch)
    raise RuntimeError("Windows와 macOS에서 알림 영역 아이콘을 지원합니다.")
