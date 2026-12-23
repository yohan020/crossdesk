"""Exercise the native Dock bridge without requiring or changing a Mac."""

import threading
from types import SimpleNamespace

import pytest

from crossdesk.branding import ASSETS, set_mac_dock_icon


def appkit_bridge(image):
    loaded, assigned = [], []
    def load(path):
        loaded.append((path, threading.get_ident()))
        return image
    api = SimpleNamespace(
        NSImage=SimpleNamespace(alloc=lambda: SimpleNamespace(initWithContentsOfFile_=load)),
        NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: SimpleNamespace(setIcon_forFile_options_=lambda *_: True)),
        NSApplication=SimpleNamespace(sharedApplication=lambda: SimpleNamespace(setApplicationIconImage_=assigned.append)))
    return api, loaded, assigned


def test_mac_dock_uses_multiresolution_icon_on_the_current_application():
    image = object()
    api, loaded, assigned = appkit_bridge(image)
    set_mac_dock_icon(api)
    assert loaded == [(str(ASSETS / "crossdesk.icns"), threading.get_ident())]
    assert assigned == [image]


def test_missing_mac_artwork_does_not_clear_the_existing_application_icon():
    api, _, assigned = appkit_bridge(None)
    with pytest.raises(OSError):
        set_mac_dock_icon(api)
    assert not assigned


def test_source_launcher_file_gets_the_same_icon_and_readonly_failure_keeps_dock(monkeypatch, tmp_path):
    import crossdesk.branding as branding
    assets = tmp_path / "crossdesk" / "assets"
    assets.mkdir(parents=True)
    launcher = tmp_path / "start_mac.command"
    launcher.write_text("#!/bin/bash\n")
    monkeypatch.setattr(branding, "ASSETS", assets)
    image = object()
    api, _, assigned = appkit_bridge(image)
    file_icons = []
    def set_file_icon(*args):
        file_icons.append(args)
        return False
    api.NSWorkspace = SimpleNamespace(sharedWorkspace=lambda: SimpleNamespace(setIcon_forFile_options_=set_file_icon))
    warning = set_mac_dock_icon(api)
    assert file_icons == [(image, str(launcher), 0)]
    assert assigned == [image] and "쓰기 권한" in warning


def test_mac_dock_never_touches_appkit_from_a_worker_thread():
    api, loaded, assigned = appkit_bridge(object())
    errors = []
    def worker():
        try:
            set_mac_dock_icon(api)
        except RuntimeError as exc:
            errors.append(exc)
    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    assert len(errors) == 1 and not loaded and not assigned
