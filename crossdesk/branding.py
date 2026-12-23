"""Application identity for the macOS Dock and desktop window icons."""

from pathlib import Path
import sys
import threading


ASSETS = Path(__file__).resolve().parent / "assets"


def set_mac_dock_icon(appkit=None):
    # Tk has already created NSApplication. Use that same application and loop.
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("macOS Dock 아이콘은 메인 스레드에서만 설정할 수 있습니다.")
    if appkit is None:
        import AppKit
        appkit = AppKit
    image = appkit.NSImage.alloc().initWithContentsOfFile_(str(ASSETS / "crossdesk.icns"))
    if image is None:
        raise OSError("CrossDesk Dock 아이콘 파일을 읽을 수 없습니다.")
    application = appkit.NSApplication.sharedApplication()
    application.setApplicationIconImage_(image)
    # A source launcher pinned to the Dock is a file tile, separate from the
    # running application's tile. Give that one file the same custom icon too.
    launcher = ASSETS.parent.parent / "start_mac.command"
    if launcher.is_file():
        workspace = appkit.NSWorkspace.sharedWorkspace()
        if not workspace.setIcon_forFile_options_(image, str(launcher), 0):
            return "Dock 앱 아이콘은 적용했지만 실행 파일 아이콘을 저장하지 못했습니다. 프로젝트 폴더의 쓰기 권한을 확인하세요."
    return None


def apply_app_icon(root):
    if sys.platform == "darwin":
        return set_mac_dock_icon()
    else:
        from PIL import Image, ImageTk
        with Image.open(ASSETS / "crossdesk.png") as image:
            # Keep Tk references alive for the lifetime of this window.
            root._crossdesk_icons = [ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS), master=root)
                                     for size in (32, 64, 128, 256)]
        root.iconphoto(True, *root._crossdesk_icons)
