"""Manual desktop smoke check: real Windows icon, no input capture/injection.

Run with: python -m tests.smoke_tray
"""

from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import tkinter as tk

from crossdesk.app import App
from crossdesk.native import prepare_platform


def main():
    prepare_platform()
    with TemporaryDirectory() as temporary:
        root = tk.Tk()
        app = App(root, Path(temporary), allow_autoconnect=False)
        tray = app.tray
        try:
            root.update()
            assert tray is not None and tray.available, app.status_text.get()
            print("Native tray icon created", flush=True)
            for size in ("1280x960", "1120x840", "1040x740"):
                root.geometry(size)
                for mode in ("source", "receiver"):
                    app.mode.set(mode)
                    app._mode_changed()
                    for expanded in (False, True):
                        if app.log_visible != expanded:
                            app.toggle_log()
                        root.update()
                        widgets = [app.start_button, app.stop_button, app.hide_button, app.log_button, app.clipboard_check, app.update_button]
                        widgets += [app.local_address_entry, app.source_port_entry] if mode == "source" else [app.address_entry, app.port_entry, app.browse_button, app.sensitivity_slider, app.scroll_speed_slider, app.reset_tuning_button]
                        if expanded:
                            widgets.extend([app.log, app.log_frame])
                        for widget in widgets:
                            assert widget.winfo_ismapped(), (size, mode, expanded, widget)
                            assert widget.winfo_rooty() + widget.winfo_height() <= root.winfo_rooty() + root.winfo_height(), (size, mode, expanded, widget, widget.winfo_rooty() + widget.winfo_height() - root.winfo_rooty() - root.winfo_height())
                            assert widget.winfo_rootx() + widget.winfo_width() <= root.winfo_rootx() + root.winfo_width(), (size, mode, expanded, widget)
                    print(mode, size, "layout fits with diagnostics open and closed", flush=True)
            root.tk.call(root.protocol("WM_DELETE_WINDOW"))
            root.update()
            assert root.state() == "withdrawn" and tray.available
            print("Window hidden; icon remains available", flush=True)
            if sys.platform == "win32":
                tray.icon.menu.items[0](tray.icon)
            else:
                tray.target.show_(None)
            app._drain()
            root.update()
            assert root.state() == "normal" and tray.available
            print("Menu show command restored settings", flush=True)
        finally:
            app.close()
        assert not tray.available
        print("Quit removed icon; no input hooks started", flush=True)


if __name__ == "__main__":
    main()
