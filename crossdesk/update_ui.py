"""Tk update workflow; network/download work never touches Tk from a worker."""

from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import uuid

import customtkinter as ctk
import psutil

from . import __version__
from .update_core import ReleaseClient, UpdateError, dependency_profile, read_json, unpack_bundle, version_tuple, write_json


class UpdateUI:
    def __init__(self, app, auto_check=True):
        self.app, self.root = app, app.root
        self.data = app.directory.resolve()
        self.runtime = Path(__file__).resolve().parent.parent
        self.queue, self.cancel = queue.Queue(), threading.Event()
        self.window = self.release = self.helper = self.install_job = None
        self.busy = self.closed = False
        self.manual = False
        self.poll_job = self.root.after(150, self.poll)
        self.auto_job = self.root.after(2000, self.auto_check) if auto_check else None
        try:
            result = read_json(self.data / "updates" / "result.json", 4096)
            app._record_log("업데이트 · " + (f"{result['version']} 설치 완료" if result.get("ok") else
                                            str(result.get("message", "이전 업데이트를 확인해주세요."))))
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def auto_check(self):
        self.auto_job = self.root.after(24 * 3600 * 1000, self.auto_check)
        try:
            if time.time() - read_json(self.data / "updates" / "checked.json", 4096)["at"] < 24 * 3600:
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.check(manual=False)

    def show(self):
        if self.window and self.window.winfo_exists():
            self.window.deiconify()
            self.window.lift()
            return
        # Match the main window's Tk host. CTk widgets provide the styling;
        # no extra native titlebar manipulation or deferred HWND callbacks.
        self.window = tk.Toplevel(self.root, background="#F3F5FA")
        self.window.title("CrossDesk 업데이트")
        scale = max(1, self.root.winfo_fpixels("1i") / 96) if sys.platform == "win32" else 1
        self.window.geometry(f"{round(560 * scale)}x{round(440 * scale)}")
        self.window.minsize(round(480 * scale), round(370 * scale))
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        ctk.CTkLabel(self.window, text="CrossDesk 업데이트", font=(self.app.ui_fonts[0], 21, "bold")).pack(anchor="w", padx=24, pady=(22, 4))
        self.heading = ctk.CTkLabel(self.window, text=f"현재 버전 {__version__}", anchor="w", wraplength=480, justify="left")
        self.heading.pack(fill="x", padx=24)
        self.notes = ctk.CTkTextbox(self.window, wrap="word", corner_radius=12)
        self.notes.pack(fill="both", expand=True, padx=24, pady=12)
        ctk.CTkLabel(self.window, text="진행하면 입력 공유를 잠시 중지하고 앱을 다시 시작합니다.\n기존 설정·페어링은 유지하며, 시작 실패 시 이전 버전으로 돌아갑니다.",
                     justify="left", anchor="w").pack(fill="x", padx=24)
        buttons = ctk.CTkFrame(self.window, fg_color="transparent")
        buttons.pack(fill="x", padx=24, pady=18)
        self.refresh_button = ctk.CTkButton(buttons, text="다시 확인", width=100, command=self.check,
                                          corner_radius=12, fg_color="#EEF0FF", text_color="#5263F3", hover_color="#E5E9FC")
        self.refresh_button.pack(side="left")
        self.install_button = ctk.CTkButton(buttons, text="업데이트하고 재시작", command=self.download, state="disabled",
                                          corner_radius=12, fg_color="#5263F3", hover_color="#4053D9")
        self.install_button.pack(side="right")

    def hide(self):
        if self.busy and self.install_job is None:
            self.cancel.set()
        self.window.withdraw()

    def message(self, heading, notes="", install=False):
        if self.window and self.window.winfo_exists():
            self.heading.configure(text=heading)
            self.notes.configure(state="normal")
            self.notes.delete("1.0", "end")
            self.notes.insert("end", notes)
            self.notes.configure(state="disabled")
            self.install_button.configure(state="normal" if install and not self.busy else "disabled")
            self.refresh_button.configure(state="disabled" if self.busy else "normal")

    def check(self, manual=True):
        if self.closed:
            return
        if self.busy:
            if manual:
                self.show()
            return
        self.manual = manual
        if manual:
            self.show()
        self.cancel.clear()
        self.busy = True
        self.message("새 버전을 확인하고 있습니다…")
        def work():
            try:
                release = ReleaseClient().latest()
                self.queue.put(("checked", release))
            except Exception as error:
                self.queue.put(("error", str(error) if isinstance(error, UpdateError) else "업데이트 정보를 읽을 수 없습니다. 잠시 후 다시 확인하세요."))
        threading.Thread(target=work, daemon=True, name="crossdesk-update-check").start()

    def download(self):
        if self.closed or self.busy or self.release is None:
            return
        self.busy = True
        self.cancel.clear()
        self.message("업데이트를 다운로드하고 검증합니다…")
        release = self.release
        def work():
            try:
                job = self.data / "updates" / "jobs" / uuid.uuid4().hex
                if (self.data / "updates").is_symlink() or job.parent.is_symlink():
                    raise UpdateError("업데이트 저장 폴더를 확인해주세요.")
                job.mkdir(parents=True)
                ReleaseClient().download(release, job / "download.zip", self.cancel)
                stage = unpack_bundle(job / "download.zip", job / "runtime", release.version)
                if dependency_profile(self.runtime) != dependency_profile(stage):
                    raise UpdateError("필수 구성 요소가 변경되었습니다. 이번 버전은 새 설치 파일로 업데이트해주세요.")
                self.queue.put(("staged", (job, release.version)))
            except Exception as error:
                self.queue.put(("error", str(error) if isinstance(error, UpdateError) else "다운로드 또는 검증에 실패했습니다. 기존 앱은 변경되지 않았습니다."))
        threading.Thread(target=work, daemon=True, name="crossdesk-update-download").start()

    def begin_install(self, job, version):
        for name in ("update_core.py", "update_helper.py"):
            shutil.copy2(self.runtime / "crossdesk" / name, job / name)
        parent = psutil.Process()
        write_json(job / "plan.json", {"root": str(self.runtime), "data": str(self.data), "version": version,
                   "parent_pid": parent.pid, "parent_started": parent.create_time(), "resume": self.app.running})
        self.helper = subprocess.Popen([sys.executable, str(job / "update_helper.py")], cwd=job,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}))
        self.install_job, self.install_deadline = job, time.monotonic() + 20
        self.message("앱을 안전하게 종료하고 새 버전으로 전환합니다…")

    def poll(self):
        if self.closed:
            return
        while not self.queue.empty():
            kind, value = self.queue.get_nowait()
            if kind == "checked":
                self.busy = False
                try:
                    write_json(self.data / "updates" / "checked.json", {"at": time.time()})
                except OSError:
                    pass
                self.release = value if version_tuple(value.version) > version_tuple(__version__) else None
                if self.release:
                    self.app.update_button.configure(text="새 버전 업데이트")
                    self.message(f"현재 {__version__} → 새 버전 {value.version}", value.notes, install=True)
                    self.app._record_log(f"업데이트 · {value.version} 배포 확인")
                else:
                    self.message(f"최신 버전을 사용 중입니다 · {__version__}")
            elif kind == "staged":
                if self.cancel.is_set():
                    self.busy = False
                    self.message("업데이트를 취소했습니다.")
                else:
                    try:
                        self.begin_install(*value)
                    except Exception:
                        self.busy = False
                        self.message("업데이트 준비에 실패했습니다. 기존 앱은 유지됩니다.")
            else:
                self.busy = False
                self.message(value)
                if self.manual:
                    self.app._record_log("업데이트 · " + value)
        if self.install_job:
            if self.helper.poll() is not None:
                message = "업데이트 도우미를 시작하지 못했습니다. 기존 앱은 유지됩니다."
                try:
                    message = read_json(self.install_job / "result.json", 4096).get("message", message)
                except (OSError, ValueError):
                    pass
                self.busy, self.install_job = False, None
                self.message(message)
            elif (self.install_job / "ready.json").exists():
                self.app.close()
                return
            elif time.monotonic() > self.install_deadline:
                # Parent stays open; helper has not been authorized to replace it.
                self.busy = False
                (self.install_job / "cancel").write_text("cancel", encoding="ascii")
                self.helper.terminate()
                self.install_job = None
                self.message("업데이트 도우미를 시작하지 못했습니다. 기존 앱은 유지됩니다.")
        self.poll_job = self.root.after(150, self.poll)

    def close(self):
        self.closed = True
        self.cancel.set()
        for job in (self.poll_job, self.auto_job):
            if job:
                self.root.after_cancel(job)
        if self.window and self.window.winfo_exists():
            self.window.destroy()
