"""Temporary UI preview with sample history; never starts input sharing."""

from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import re
import tkinter as tk

from crossdesk.app import App
from crossdesk.native import prepare_platform
from crossdesk.profiles import ProfileStore, write_json
from crossdesk.security import identity
from crossdesk.views import configure_window_size


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--empty", action="store_true")
    parser.add_argument("--mac-size", action="store_true", help="Preview the larger Mac window size; host fonts stay unchanged")
    parser.add_argument("--size", help="Explicit preview size, e.g. 1040x740")
    args = parser.parse_args()
    if args.size and not re.fullmatch(r"[1-9]\d{2,3}x[1-9]\d{2,3}", args.size):
        parser.error("--size must be WIDTHxHEIGHT")
    prepare_platform()
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        store = ProfileStore(directory)
        pairing = identity(directory / "fixture")
        second = store.remember({"name": "Mac mini", "address": "192.168.0.25", "port": 24890,
                                 "side": "left", "swap": True, "pairing_path": ""}, pairing)
        first = store.remember({"name": "작업용 Windows", "address": "192.168.0.12", "port": 24890,
                                "side": "right", "swap": True, "pairing_path": ""}, pairing)
        if args.empty:
            store.remove(first["id"])
            store.remove(second["id"])
        write_json(directory / "settings.json", {"mode": "source" if args.empty else "receiver",
                    "last_profile_id": None if args.empty else first["id"], "auto_connect": False})
        root = tk.Tk()
        app = App(root, directory, enable_tray=False, allow_autoconnect=False)
        if args.mac_size:
            configure_window_size(root, platform_name="darwin")
        if args.size:
            root.geometry(args.size + "+20+20")
        root.title("CrossDesk · UI 확인 · 입력 공유 꺼짐")
        root.after(600000, app.close)
        try:
            root.mainloop()
        finally:
            app.close()


if __name__ == "__main__":
    main()
