"""Modeless ping dialog; worker results reach Tk through a private queue."""

import queue
import threading
import tkinter as tk

import customtkinter as ctk

from .ping_test import run_test


class PingUI:
    def __init__(self, app):
        self.app, self.window = app, None
        self.cancel = threading.Event()
        self.thread = self.job = None
        self.events = queue.Queue()

    def targets(self):
        app = self.app
        if app.host:
            with app.host.lock:
                peers = list(app.host.peers.items())
        elif app.client and app.client.channel:
            peers = [("송신 컴퓨터", app.client.channel)]
        else:
            peers = []
        labels = {"left": "왼쪽", "right": "오른쪽", "top": "위쪽", "bottom": "아래쪽"}
        return {f"{labels.get(side, side)} · {channel.peer_address}": channel for side, channel in peers
                if channel.peer_address and not channel.closed.is_set()}

    def show(self):
        if self.window:
            self.window.deiconify()
            self.window.lift()
            if not self.thread or not self.thread.is_alive():
                self.refresh()
            return
        self.window = tk.Toplevel(self.app.root, background="#F3F5FA")
        self.window.title("CrossDesk · 연결 핑 테스트")
        self.window.geometry("640x480")
        self.window.minsize(520, 400)
        self.window.protocol("WM_DELETE_WINDOW", self.hide)
        ctk.CTkLabel(self.window, text="연결 품질 확인", font=(self.app.ui_fonts[0], 21, "bold")).pack(anchor="w", padx=24, pady=(20, 5))
        ctk.CTkLabel(self.window, text="상대 IP에 1초 간격으로 20회 측정합니다. 입력 공유는 계속됩니다.", wraplength=480).pack(anchor="w", padx=24)
        self.choice = ctk.CTkOptionMenu(self.window, values=["연결된 컴퓨터 없음"])
        self.choice.pack(fill="x", padx=24, pady=12)
        row = ctk.CTkFrame(self.window, fg_color="transparent")
        row.pack(fill="x", padx=24)
        self.start_button = ctk.CTkButton(row, text="테스트 시작", command=self.start)
        self.start_button.pack(side="left")
        self.stop_button = ctk.CTkButton(row, text="중지", command=self.cancel.set, state="disabled", width=80)
        self.stop_button.pack(side="left", padx=8)
        ctk.CTkButton(row, text="결과 복사", command=self.copy, width=90).pack(side="right")
        self.heading = ctk.CTkLabel(self.window, text="", wraplength=560, justify="left")
        self.heading.pack(fill="x", padx=24, pady=10)
        self.output = ctk.CTkTextbox(self.window, state="disabled")
        self.output.pack(fill="both", expand=True, padx=24, pady=(0, 10))
        ctk.CTkLabel(self.window, text="응답 없음은 ICMP 차단일 수도 있습니다. 화면 표시 지연과는 다릅니다.\nWindows의 <1ms 응답은 0.5ms로 추정합니다.", wraplength=560).pack(padx=24, pady=(0, 12))
        self.refresh()
        self.poll()

    def refresh(self):
        self.peers = self.targets()
        values = list(self.peers) or ["연결된 컴퓨터 없음"]
        self.choice.configure(values=values)
        self.choice.set(values[0])
        self.start_button.configure(state="normal" if self.peers else "disabled")
        self.heading.configure(text="대상을 선택하고 시작하세요." if self.peers else "먼저 입력 공유를 시작하고 상대 컴퓨터를 연결하세요.")

    def append(self, text):
        self.output.configure(state="normal")
        self.output.insert("end", text + "\n")
        self.output.see("end")
        self.output.configure(state="disabled")

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        channel = self.peers.get(self.choice.get())
        if channel is None or channel.closed.is_set():
            self.refresh()
            return
        address = channel.peer_address
        self.cancel = threading.Event()
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.choice.configure(state="disabled")
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.configure(state="disabled")
        self.append(f"ICMP ping · {address} · 20회")
        self.heading.configure(text="측정 중…")
        def worker():
            try:
                result = run_test(address, self.cancel,
                                  lambda number, value: self.events.put(("sample", (number, value))))
                self.events.put(("done", (address, result)))
            except Exception:
                self.events.put(("error", "ping 실행 실패 · 시스템 ping 명령과 네트워크 권한을 확인하세요."))
        self.thread = threading.Thread(target=worker, daemon=True, name="crossdesk-ping")
        self.thread.start()

    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "sample":
                number, ms = value
                self.append(f"{number:02d}/20 · " + (f"{ms:.2f}ms" if ms is not None else "응답 없음"))
                self.heading.configure(text=f"측정 중 · {number}/20")
            else:
                text = value if kind == "error" else f"{value[0]} · {value[1].summary()}"
                self.append(text)
                self.heading.configure(text=text)
                self.app._record_log("핑 테스트 · " + text)
                self.start_button.configure(state="normal")
                self.stop_button.configure(state="disabled")
                self.choice.configure(state="normal")
        self.job = self.app.root.after(100, self.poll)

    def copy(self):
        self.app.root.clipboard_clear()
        self.app.root.clipboard_append(self.output.get("1.0", "end").strip())

    def hide(self):
        self.cancel.set()
        if self.window:
            self.window.withdraw()

    def close(self):
        self.cancel.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=.5)
        if self.job:
            self.app.root.after_cancel(self.job)
            self.job = None
        if self.window:
            self.window.destroy()
            self.window = None
