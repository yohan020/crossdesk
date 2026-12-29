"""Desktop settings, successful connection history, and background lifecycle."""

import argparse
from collections import deque
import json
from pathlib import Path
import queue
import socket
import sys
import time
import tkinter as tk
from tkinter import filedialog

from . import __version__
from .addresses import local_addresses
from .branding import apply_app_icon
from .clipboard import make_clipboard
from .clipboard_bridge import ClipboardBridge
from .engine import ReceiverSink, SourceRouter
from .input_settings import MAX_SENSITIVITY, MAX_SCROLL_SPEED, normalise_multiplier
from .motion_diagnostics import MotionDiagnostics
from .ping_ui import PingUI
from .native import NativeCapture, NativeOutput, check_permissions, prepare_platform, primary_screen
from .network import Client, Host
from .presentation import status_summary
from .profiles import ProfileStore, valid_address, write_json
from .security import export_pairing, identity, load_pairing
from .tray import create_tray
from .views import COLORS, build, draw_workspace_map
from .update_ui import UpdateUI

SIDE_LABELS = {"left": "왼쪽", "right": "오른쪽", "top": "위쪽", "bottom": "아래쪽"}
DEFAULT_PORT = 24890


class App:
    def __init__(self, root, directory, enable_tray=True, allow_autoconnect=True):
        self.root, self.directory = root, Path(directory)
        self.events, self.commands = queue.Queue(maxsize=200), queue.SimpleQueue()
        self.history = deque(maxlen=400)
        self.host = self.client = self.capture = self.router = self.sink = None
        self.clipboard_bridge = None
        self.motion_diagnostics = None
        self.running = self.closing = self.connection_ready = False
        self.tray = None
        self.generation = 0
        self.receiver_keys, self.peer_names = set(), {}
        self.settings = self._load_settings()
        self.store = ProfileStore(self.directory)
        startup_warning = ""
        try:
            self.store.migrate(self.settings)
        except OSError:
            startup_warning = "이전 연결 설정을 저장할 수 없습니다. 폴더의 쓰기 권한을 확인하세요."
        mode = self.settings.get("mode", "source")
        self.mode = tk.StringVar(value=mode if mode in ("source", "receiver") else "source")
        self.address = tk.StringVar(value=self.settings.get("address", ""))
        self.port = tk.StringVar(value=str(self.settings.get("port", DEFAULT_PORT)))
        self.source_port = tk.StringVar(value=str(self.settings.get("source_port", self.settings.get("port", DEFAULT_PORT))))
        self.side = tk.StringVar(value=SIDE_LABELS.get(self.settings.get("side"), "오른쪽"))
        self.pairing_path = tk.StringVar(value=self.settings.get("pairing_path", ""))
        self.pairing_display = tk.StringVar()
        self.profile_name = tk.StringVar(value=self.settings.get("name", ""))
        self.local_address = tk.StringVar()
        self.follow = tk.BooleanVar(value=bool(self.settings.get("follow", True)))
        self.share_clipboard = tk.BooleanVar(value=self.settings.get("share_clipboard", True) is True)
        self.swap = tk.BooleanVar(value=bool(self.settings.get("swap", True)))
        self.sensitivity = tk.DoubleVar(value=normalise_multiplier(self.settings.get("sensitivity", 1.0), MAX_SENSITIVITY))
        self.scroll_speed = tk.DoubleVar(value=normalise_multiplier(self.settings.get("scroll_speed", 1.0), MAX_SCROLL_SPEED))
        self.sensitivity_text, self.scroll_speed_text = tk.StringVar(), tk.StringVar()
        self._tuning_job = None
        self._update_tuning_labels()
        self.auto_connect = tk.BooleanVar(value=self.settings.get("auto_connect") is True)
        self.status_text = tk.StringVar(value="")
        self.status_title = tk.StringVar(value="연결 준비")
        self.status_detail = tk.StringVar(value="")
        self.selected_profile_id = self.settings.get("last_profile_id")
        selected = self.store.get(self.selected_profile_id)
        if selected is None and self.store.profiles:
            selected = self.store.profiles[0]
        if selected:
            self._fill_profile(selected)
        self.addresses, self.log_visible = [], False
        self._build()
        self.ping_ui = PingUI(self)
        self.updates = UpdateUI(self, auto_check=enable_tray and allow_autoconnect)
        try:
            icon_warning = apply_app_icon(self.root)
            if icon_warning:
                startup_warning = icon_warning
        except Exception as exc:
            # Missing or unsupported artwork must never block input sharing.
            startup_warning = f"앱 아이콘을 적용하지 못했습니다: {exc}"
        self.refresh_addresses()
        self._refresh_recent()
        self._update_pairing_display()
        self._mode_changed()
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        if sys.platform == "darwin":
            self.root.createcommand("tk::mac::Quit", self.close)
            self.root.createcommand("tk::mac::ReopenApplication", self.show)
        if enable_tray:
            self._start_tray()
        if startup_warning:
            self._show_status(startup_warning)
        self._drain_job = self.root.after(100, self._drain)
        self._watch_job = self.root.after(1000, self._watchdog)
        self._auto_job = None
        if allow_autoconnect and self.auto_connect.get():
            self._auto_job = self.root.after(450, self._restore_connection)

    def _build(self):
        build(self)

    def check_updates(self):
        self.updates.check()

    def _load_settings(self):
        try:
            path = self.directory / "settings.json"
            if path.stat().st_size > 65536:
                return {}
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_settings(self):
        try:
            port = int(self.port.get())
        except ValueError:
            port = self.settings.get("port", DEFAULT_PORT)
        try:
            source_port = int(self.source_port.get())
        except ValueError:
            source_port = self.settings.get("source_port", DEFAULT_PORT)
        value = {"schema_version": 2, "mode": self.mode.get(), "address": self.address.get().strip(),
                 "port": port, "source_port": source_port, "side": self._side(), "name": self.profile_name.get().strip(),
                 "pairing_path": self.pairing_path.get(), "follow": self.follow.get(),
                 "share_clipboard": self.share_clipboard.get(),
                 "swap": self.swap.get(), "auto_connect": self.auto_connect.get(),
                 "sensitivity": self.sensitivity.get(), "scroll_speed": self.scroll_speed.get(),
                 "last_profile_id": self.selected_profile_id}
        write_json(self.directory / "settings.json", value)
        self.settings = value

    def save_preferences(self):
        try:
            self._save_settings()
        except OSError:
            self._show_status("설정을 저장할 수 없습니다. 폴더의 쓰기 권한을 확인하세요.")

    def _update_tuning_labels(self):
        self.sensitivity_text.set(f"{self.sensitivity.get():.2f}×")
        self.scroll_speed_text.set(f"{self.scroll_speed.get():.2f}×")

    def tuning_changed(self, value=None):
        self.sensitivity.set(round(normalise_multiplier(self.sensitivity.get(), MAX_SENSITIVITY), 2))
        self.scroll_speed.set(round(normalise_multiplier(self.scroll_speed.get(), MAX_SCROLL_SPEED), 2))
        self._update_tuning_labels()
        if self.sink:
            self.sink.set_tuning(self.sensitivity.get(), self.scroll_speed.get())
        if self._tuning_job:
            self.root.after_cancel(self._tuning_job)
        self._tuning_job = self.root.after(350, self._persist_tuning)

    def reset_tuning(self):
        self.sensitivity.set(1.0)
        self.scroll_speed.set(1.0)
        self.tuning_changed()

    def _persist_tuning(self, report=True):
        self._tuning_job = None
        try:
            profile = self.store.get(self.selected_profile_id)
            if (profile and profile["address"].casefold() == self.address.get().strip().casefold()
                    and str(profile["port"]) == self.port.get().strip()):
                self.store.update_tuning(profile["id"], self.sensitivity.get(), self.scroll_speed.get())
            self._save_settings()
        except OSError:
            if report:
                self._show_status("연결됐지만 마우스 설정을 저장할 수 없습니다. 폴더의 쓰기 권한을 확인하세요." if self.running else
                                  "마우스 설정 저장 실패 · 폴더의 쓰기 권한을 확인하세요.")

    def _flush_tuning(self):
        if self._tuning_job:
            self.root.after_cancel(self._tuning_job)
            self._persist_tuning()

    def _restore_connection(self):
        self._auto_job = None
        if self.closing or self.running or not self.auto_connect.get():
            return
        if self.mode.get() == "receiver" and not self.address.get().strip():
            self._show_status("자동 복원할 연결이 없습니다. 최근 연결을 선택하거나 새 컴퓨터를 연결하세요.")
            return
        self.start(automatic=True)

    def _mode_changed(self):
        source = self.mode.get() == "source"
        self.source_panel.pack_forget()
        self.receiver_panel.pack_forget()
        (self.source_panel if source else self.receiver_panel).pack(fill="x")
        self.workspace_title.configure(text="내 입력을 다른 화면으로" if source else "다른 컴퓨터에 연결하기")
        self.workspace_subtitle.configure(text=(
            "마우스와 키보드 하나로, 작업 공간을 자유롭게 오가세요." if source else
            "최근 연결에서 고르거나, 새 컴퓨터의 주소를 입력하세요."))
        for index, widget in enumerate(self.role_buttons):
            active = source if index == 0 else not source
            widget.configure(fg_color=COLORS["selected"] if active else "transparent",
                             text_color=COLORS["accent"] if active else COLORS["muted"])
        self.map_hint.configure(text="화면 경계를 넘으면 자연스럽게 이동해요" if source else "이 컴퓨터가 놓인 방향을 선택하세요")
        self.auto_check.configure(text="앱 실행 시 입력 공유 자동 시작" if source else "앱 실행 시 이전 연결 자동 복원")
        self._draw_layout()
        self._sync_action_labels()
        if not self.running:
            self._show_status("공유 시작을 누른 뒤, 다른 컴퓨터에서 연결하세요." if source else
                              "주소를 확인하고 연결하세요. 저장된 기록은 더블클릭으로 바로 연결할 수 있습니다.")

    def _side(self):
        return next((key for key, label in SIDE_LABELS.items() if label == self.side.get()), "right")

    def _draw_layout(self, event=None):
        draw_workspace_map(self)

    def choose_side(self, side):
        if not self.running:
            self.side.set(SIDE_LABELS[side])
            self._draw_layout()

    def refresh_addresses(self):
        previous = self.local_address.get()
        self.addresses = local_addresses()
        labels = [item.label for item in self.addresses]
        self.local_address_entry.configure(values=labels)
        self.local_address.set(previous if previous in labels else labels[0] if labels else "사용할 LAN 주소를 찾지 못했습니다")
        self.address_selected()

    def address_selected(self, event=None):
        item = next((item for item in self.addresses if item.label == self.local_address.get()), None)
        self.copy_ip_button.configure(state="normal" if item else "disabled")
        self.local_address_hint.configure(text=(
            "VPN 주소입니다. 일반 Wi-Fi 연결에는 LAN 주소를 선택하세요." if item and item.kind == "VPN" else
            "가상 어댑터 주소입니다. 실제 Wi-Fi·유선 LAN 주소를 선택하세요." if item and item.kind == "가상" else
            "IP만 복사해 다른 컴퓨터에 입력하세요. 연결 포트는 아래 값과 맞춰주세요."))

    def copy_address(self):
        item = next((item for item in self.addresses if item.label == self.local_address.get()), None)
        if item:
            self.root.clipboard_clear()
            self.root.clipboard_append(item.address)
            self._show_status(f"IP 주소 복사 완료 · {item.address}")

    def _fill_profile(self, profile):
        self.selected_profile_id = profile["id"]
        self.profile_name.set(profile["name"])
        self.address.set(profile["address"])
        self.port.set(str(profile["port"]))
        self.side.set(SIDE_LABELS[profile["side"]])
        self.swap.set(profile["swap"])
        self.sensitivity.set(profile.get("sensitivity", 1.0))
        self.scroll_speed.set(profile.get("scroll_speed", 1.0))
        self._update_tuning_labels()
        self.pairing_path.set(profile["pairing_path"])

    def _refresh_recent(self):
        self.device_tree.delete(*self.device_tree.get_children())
        for profile in self.store.profiles:
            self.device_tree.insert("", "end", iid=profile["id"], text=f"{profile['name']}\n{profile['address']}:{profile['port']}")
        if self.store.get(self.selected_profile_id):
            self.device_tree.selection_set(self.selected_profile_id)
            self.device_tree.see(self.selected_profile_id)
        self.device_tree.show_empty(not self.store.profiles)
        self._recent_controls()

    def _recent_controls(self):
        enabled = not self.running and bool(self.device_tree.selection())
        self.recent_connect_button.configure(state="normal" if enabled else "disabled")
        self.forget_button.configure(state="normal" if enabled else "disabled")
        self.new_button.configure(state="disabled" if self.running else "normal")

    def select_recent(self, event=None):
        if self.running:
            return
        selection = self.device_tree.selection()
        if not selection or selection[0] == self.selected_profile_id:
            self._recent_controls()
            return
        self._flush_tuning()
        profile = self.store.get(selection[0])
        if profile:
            self._fill_profile(profile)
            self.mode.set("receiver")
            self._update_pairing_display()
            self._mode_changed()
            self._recent_controls()
            self.save_preferences()

    def connect_recent(self, event=None):
        if self.running:
            return
        self._flush_tuning()
        selection = self.device_tree.selection()
        profile = self.store.get(selection[0]) if selection else None
        if profile:
            self._fill_profile(profile)
            self.mode.set("receiver")
            self._update_pairing_display()
            self._mode_changed()
            self.start()

    def new_connection(self):
        if self.running:
            return
        self._flush_tuning()
        self.selected_profile_id = None
        self.device_tree.selection_remove(*self.device_tree.selection())
        self.mode.set("receiver")
        self.profile_name.set("")
        self.address.set("")
        self.port.set(str(DEFAULT_PORT))
        self.side.set("오른쪽")
        self.pairing_path.set("")
        self.sensitivity.set(1.0)
        self.scroll_speed.set(1.0)
        self._update_tuning_labels()
        self._update_pairing_display()
        self._mode_changed()
        self._recent_controls()
        self.address_entry.focus_set()

    def forget_recent(self):
        if self.running:
            return
        self._flush_tuning()
        selection = self.device_tree.selection()
        if not selection:
            return
        try:
            self.store.remove(selection[0])
            self.selected_profile_id = None
            if self.store.profiles:
                self._fill_profile(self.store.profiles[0])
            else:
                self.new_connection()
            self._refresh_recent()
            self._update_pairing_display()
            self.save_preferences()
        except OSError:
            self._show_status("연결 기록을 삭제할 수 없습니다. 폴더의 쓰기 권한을 확인하세요.")

    def _update_pairing_display(self):
        text = self.pairing_path.get()
        if not text:
            caption = "처음 연결할 때 파일을 선택하세요"
        else:
            path = Path(text)
            if not path.is_file():
                caption = "파일을 찾을 수 없어요 · 다시 선택하세요"
            elif path.parent.resolve() == self.store.cache:
                caption = "저장된 페어링 정보 사용"
            else:
                caption = path.name
        self.pairing_display.set(caption)

    def toggle_log(self):
        self.log_visible = not self.log_visible
        if self.log_visible:
            self.map_card.grid_remove()
            self.log_frame.grid()
        else:
            self.log_frame.grid_remove()
            self.map_card.grid()
        self.log_button.configure(text="진단 기록 닫기" if self.log_visible else "진단 기록 보기")

    def copy_log(self):
        if self.motion_diagnostics:
            summary = self.motion_diagnostics.report(force=True)
            if summary:
                self._record_log(summary)
        self.root.clipboard_clear()
        self.root.clipboard_append(f"CrossDesk {__version__} · {sys.platform}\n" + "\n".join(self.history))

    def status(self, text):
        self.post("status", text)

    def post(self, kind, value):
        self._post_for(self.generation, kind, value)

    def _post_for(self, generation, kind, value):
        try:
            self.events.put_nowait((generation, kind, value))
        except queue.Full:
            pass

    def _drain(self):
        if self.closing:
            return
        for _ in range(20):
            try:
                command = self.commands.get_nowait()
            except queue.Empty:
                break
            action = {"show": self.show, "start": self.start, "stop": self.stop, "quit": self.close}.get(command)
            if action:
                action()
            if self.closing:
                return
        for _ in range(100):
            try:
                generation, kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if generation != self.generation:
                continue
            if kind == "stop":
                self.stop()
            elif kind == "connected":
                self._connected(*value)
            elif kind == "join":
                side, name = value
                self.peer_names[side] = name
                self._draw_layout()
                self._show_status(f"{SIDE_LABELS[side]} 연결됨 · {name}")
                channel = self.host.get(side) if self.host else None
                self._clipboard_connection_log(bool(channel and channel.clipboard_enabled))
            elif kind == "leave":
                self.peer_names.pop(value, None)
                self._draw_layout()
            elif kind == "diagnostic":
                self._record_log(value)
            else:
                self._show_status(value)
        self._drain_job = self.root.after(100, self._drain)

    def _connected(self, configuration, pairing):
        self.connection_ready = True
        configuration = {**configuration, "sensitivity": self.sensitivity.get(), "scroll_speed": self.scroll_speed.get()}
        warning = ""
        try:
            profile = self.store.remember(configuration, pairing)
            self._fill_profile(profile)
            self._refresh_recent()
            self._update_pairing_display()
            self._save_settings()
        except (OSError, ValueError):
            warning = "연결됐지만 최근 기록을 저장할 수 없습니다. 폴더의 쓰기 권한을 확인하세요."
        self._sync_action_labels()
        self._show_status(warning or f"{configuration['name']}에 연결됨 · 화면 경계로 마우스를 이동하세요.")
        channel = self.client.channel if self.client else None
        self._clipboard_connection_log(bool(channel and channel.clipboard_enabled))

    def _clipboard_connection_log(self, enabled):
        self._record_log("클립보드 · 텍스트 공유 연결 준비 완료" if enabled else
                         "클립보드 · 텍스트 공유 꺼짐: 양쪽 앱의 ‘복사한 텍스트도 함께 이동’을 확인하세요.")

    def _record_log(self, text):
        self.history.append(f"{time.strftime('%H:%M:%S')}  {text}")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("end", "\n".join(self.history))
        self.log.see("end")
        self.log.configure(state="disabled")

    def _show_status(self, text):
        self.status_text.set(text)
        self._record_log(text)
        tone, title, detail = status_summary(text, self.running, self.mode.get(), len(self.peer_names))
        if self.running and self.mode.get() == "receiver":
            if tone in ("connecting", "error") or "끊겨" in text:
                self.connection_ready = False
            self._sync_action_labels()
        self.status_title.set(title)
        self.status_detail.set(detail)
        color = COLORS["error"] if tone == "error" else COLORS["warning"] if tone == "warning" else COLORS["success"] if tone == "connected" else COLORS["accent"]
        label = {"idle": "준비됨", "waiting": "연결 대기", "connecting": "연결 중", "connected": "연결됨",
                 "warning": "연결 확인", "error": "확인 필요"}[tone]
        self.state_badge.configure(text="●  " + label, text_color=color,
                                   fg_color="#EAF7F2" if tone == "connected" else COLORS["selected"])
        self.status_heading.configure(text_color=color)
        self._refresh_tray()

    def _start_tray(self):
        try:
            self.tray = create_tray(self.commands.put)
            self.tray.start()
            self.hide_button.configure(state="normal")
            self._refresh_tray()
        except Exception as exc:
            if self.tray:
                try:
                    self.tray.stop()
                except Exception:
                    pass
            self.tray = None
            self._show_status(f"백그라운드 아이콘 시작 실패: {exc} · 창을 닫으면 앱이 종료됩니다.")

    def _refresh_tray(self):
        if self.tray and not self.closing:
            try:
                text = self.status_title.get() if hasattr(self, "status_title") else self.status_text.get()
                self.tray.update(text, self.running)
            except Exception:
                self._tray_failed()

    def _tray_failed(self):
        failed_tray, self.tray = self.tray, None
        try:
            failed_tray.stop()
        except Exception:
            pass
        self.hide_button.configure(state="disabled")
        self.show()
        self._show_status("백그라운드 아이콘이 중단되어 설정 창을 다시 열었습니다. 입력 공유는 유지됩니다.")

    def hide(self):
        if self.tray and self.tray.available:
            self.root.withdraw()
        else:
            self.close()

    def show(self):
        if self.closing:
            return
        self.root.deiconify()
        if self.tray:
            try:
                self.tray.activate()
            except Exception:
                pass
        self.root.lift()
        self.root.focus_force()

    def export(self):
        path = filedialog.asksaveasfilename(title="수신 컴퓨터에 전달할 페어링 파일",
                                           initialfile="crossdesk.pairing.json", defaultextension=".json",
                                           filetypes=[("Pairing", "*.json")])
        if path:
            try:
                export_pairing(Path(path), identity(self.directory))
                self._show_status("페어링 파일 저장 완료")
            except Exception:
                self._show_status("페어링 파일 저장 실패 · 저장할 폴더의 쓰기 권한을 확인하세요.")

    def browse(self):
        path = filedialog.askopenfilename(title="송신 컴퓨터의 페어링 파일", filetypes=[("Pairing", "*.json")])
        if path:
            self.pairing_path.set(path)
            self._update_pairing_display()

    def _sync_action_labels(self):
        source = self.mode.get() == "source"
        text = ("공유 중" if source else "연결됨" if self.connection_ready else "연결 중…") if self.running else (
            "입력 공유 시작" if source else "다시 연결" if self.selected_profile_id else "연결하기")
        self.start_button.configure(text=text)
        self.stop_button.configure(text="공유 중지" if source else "연결 끊기")

    def _controls(self, running):
        self.running = running
        state = "disabled" if running else "normal"
        for widget in (self.start_button, self.export_button, self.address_entry, self.port_entry,
                       self.source_port_entry, self.name_entry, self.browse_button, self.follow_check,
                       self.swap_check, self.clipboard_check, *self.role_buttons, *self.direction_buttons):
            widget.configure(state=state)
        self.pair_entry.configure(state="disabled" if running else "readonly")
        self.stop_button.configure(state="normal" if running else "disabled")
        self._recent_controls()
        self._sync_action_labels()
        self._refresh_tray()

    def _receiver_key(self, name, down):
        (self.receiver_keys.add if down else self.receiver_keys.discard)(name)
        if (down and name == "esc" and self.receiver_keys & {"ctrl_l", "ctrl_r"}
                and self.receiver_keys & {"alt_l", "alt_r"}):
            if self.sink:
                self.sink.release()
            self.post("stop", None)

    def start(self, automatic=False):
        if self.running or self.closing:
            return
        try:
            try:
                port = int(self.source_port.get() if self.mode.get() == "source" else self.port.get())
            except ValueError:
                raise ValueError("연결 포트는 숫자로 입력하세요.") from None
            if not 1024 <= port <= 65535:
                raise ValueError("연결 포트는 1024~65535 사이의 숫자로 입력하세요.")
            pairing = None
            if self.mode.get() == "receiver":
                if not valid_address(self.address.get().strip()):
                    raise ValueError("송신 컴퓨터의 IP 또는 호스트명 한 개를 입력하세요. 포트는 별도 칸에 입력합니다.")
                if not self.pairing_path.get() or not Path(self.pairing_path.get()).is_file():
                    raise ValueError("페어링 파일을 찾을 수 없습니다. 송신 컴퓨터에서 받은 파일을 선택하세요.")
                pairing = load_pairing(Path(self.pairing_path.get()))
            check_permissions()
            output, screen = NativeOutput(), primary_screen()
            self.generation += 1
            generation = self.generation
            post = lambda kind, value: self._post_for(generation, kind, value)
            status = lambda text: post("status", text)
            diagnostics = MotionDiagnostics("송신" if self.mode.get() == "source" else "수신")
            self.motion_diagnostics = diagnostics
            post("diagnostic", "성능 진단 시작 · 5초 간격 요약 · 키/좌표/복사한 내용은 기록하지 않습니다.")
            timing = time.get_clock_info("perf_counter")
            post("diagnostic", f"성능 시계 · {timing.implementation} · 해상도 {timing.resolution * 1000:.6f}ms")
            bridge = None
            if self.share_clipboard.get():
                try:
                    bridge = ClipboardBridge(make_clipboard(self.root.winfo_id()), status,
                                             diagnostic=lambda text: post("diagnostic", text))
                    self.clipboard_bridge = bridge
                except Exception:
                    status("클립보드 · 텍스트 이동을 시작하지 못했습니다. 입력 공유는 계속 사용할 수 있습니다.")
            self.connection_ready = False
            if self.mode.get() == "source":
                own = identity(self.directory)
                self.router = SourceRouter(screen, output, status, self.follow.get(), diagnostics=diagnostics)
                r = self.router
                if bridge:
                    r.emit = lambda ch, msg: bridge.send(ch, msg, guard=(
                        lambda: r.owns(r.active, ch, msg)) if msg["type"] == "enter" else lambda: not r.stopped)
                def receive_source(side, channel, message):
                    if bridge:
                        bridge.receive(channel, message, lambda msg: r.message(side, channel, msg),
                                       guard=lambda: r.owns(side, channel, message))
                    else:
                        r.message(side, channel, message)
                def left(side, reason):
                    r.disconnected(side, reason)
                    post("leave", side)
                self.host = Host(self.directory, own["token"], port, sys.platform,
                                 lambda side, name: post("join", (side, name)), receive_source, left, status,
                                 clipboard_enabled=bridge is not None, diagnostics=diagnostics)
                r.host = self.host
                self.capture = NativeCapture(r.local_move, r.delta, r.button, r.scroll, r.key,
                                             r.mouse_remote, r.keyboard_remote)
                self.capture.start()
                self.host.start()
            else:
                holder = {}
                configuration = {"name": self.profile_name.get().strip(), "address": self.address.get().strip(),
                                 "port": port, "side": self._side(), "swap": self.swap.get(),
                                 "sensitivity": self.sensitivity.get(), "scroll_speed": self.scroll_speed.get(),
                                 "pairing_path": self.pairing_path.get()}
                def send_receiver(message):
                    client = holder["client"]
                    channel = client.channel
                    if bridge:
                        return bridge.send(channel, message, guard=lambda: (
                            not sink.stopped and sink.connected and client.channel is channel))
                    return client.send(message)
                self.sink = ReceiverSink(screen, output, send_receiver, status, self.swap.get(),
                                         sensitivity=self.sensitivity.get(), scroll_speed=self.scroll_speed.get())
                sink = self.sink
                def apply_receiver(message):
                    if message["type"] != "move":
                        return sink.message(message)
                    started = time.perf_counter()
                    diagnostics.sample("apply_queue", started - message["_motion_received"])
                    try:
                        return sink.message(message)
                    finally:
                        diagnostics.sample("apply", time.perf_counter() - started)
                def receive_receiver(message):
                    client = holder["client"]
                    channel = client.channel
                    if bridge:
                        bridge.receive(channel, message, apply_receiver, guard=lambda: (
                            not sink.stopped and sink.connected and client.channel is channel))
                    else:
                        apply_receiver(message)
                def ready(platform):
                    sink.ready(platform)
                    name = configuration["name"] or holder["client"].peer_name
                    post("connected", ({**configuration, "name": name}, pairing))
                self.client = Client(configuration["address"], port, pairing, configuration["side"],
                                     socket.gethostname()[:64], ready, receive_receiver, sink.disconnected, status,
                                     clipboard_enabled=bridge is not None, diagnostics=diagnostics)
                holder["client"] = self.client
                self.capture = NativeCapture(lambda *_: None, lambda *_: None, lambda *_: None,
                                             lambda *_: None, self._receiver_key, lambda: False,
                                             lambda: False, capture_mouse=False)
                self.capture.start()
                self.client.start()
            self._controls(True)
            try:
                self._save_settings()
            except OSError:
                status("연결은 시작됐지만 설정을 저장할 수 없습니다. 폴더 권한을 확인하세요.")
            self._show_status(f"송신 시작 · TCP {port} · 수신 컴퓨터 연결 대기" if self.mode.get() == "source" else "컴퓨터에 연결 중…")
        except Exception as exc:
            self.stop()
            self.show()
            self._show_status(f"연결 시작 실패 · {exc}")
            self._update_pairing_display()

    def stop(self):
        if hasattr(self, "ping_ui"):
            self.ping_ui.cancel.set()
        if self.motion_diagnostics:
            summary = self.motion_diagnostics.report(force=True)
            if summary:
                self._record_log(summary)
            self.motion_diagnostics = None
        if self.router:
            self.router.stop()
        if self.sink:
            self.sink.stop()
        if self.clipboard_bridge:
            self.clipboard_bridge.stop()
            self.clipboard_bridge = None
        if self.capture:
            self.capture.stop()
        if self.host:
            self.host.stop()
        if self.client:
            self.client.stop()
        self.host = self.client = self.capture = self.router = self.sink = None
        self.receiver_keys.clear()
        self.peer_names.clear()
        self.connection_ready = False
        self.generation += 1
        self._draw_layout()
        self._controls(False)
        self._show_status("공유 중지 · 이 컴퓨터의 마우스와 키보드로 복귀했습니다.")

    def _watchdog(self):
        if self.closing:
            return
        if self.motion_diagnostics:
            summary = self.motion_diagnostics.report()
            if summary:
                self._record_log(summary)
        if self.running and self.capture and not self.capture.alive():
            reason = self.capture.failure_reason() if hasattr(self.capture, "failure_reason") else "입력 감지가 중단되어 공유를 종료했습니다. 권한을 확인한 뒤 다시 시작하세요."
            self.stop()
            self._show_status(reason)
        if self.tray and not self.tray.available:
            self._tray_failed()
        self._watch_job = self.root.after(1000, self._watchdog)

    def close(self):
        if self.closing:
            return
        self.closing = True
        if hasattr(self, "updates"):
            self.updates.close()
        if hasattr(self, "ping_ui"):
            self.ping_ui.close()
        for name in ("_drain_job", "_watch_job", "_auto_job", "_tuning_job"):
            job = getattr(self, name, None)
            if job:
                self.root.after_cancel(job)
        try:
            if hasattr(self, "settings"):
                try:
                    self._persist_tuning(report=False)
                except OSError:
                    pass
            self.stop()
        finally:
            try:
                if self.tray:
                    self.tray.stop()
            finally:
                if hasattr(self, "device_tree"):
                    self.device_tree.destroy()
                self.root.destroy()


def main():
    from .update_core import redirect_if_needed
    redirect_if_needed()  # Also support the installed 'crossdesk' GUI entry point.
    parser = argparse.ArgumentParser(description="CrossDesk: Windows/macOS LAN input sharing")
    parser.add_argument("--data-dir", type=Path, default=Path.cwd() / ".crossdesk")
    parser.add_argument("--smoke-test", action="store_true", help="Open and close idle UI without input hooks or auto-connect")
    parser.add_argument("--no-update-redirect", action="store_true", help="Run this source tree instead of a downloaded runtime")
    parser.add_argument("--update-health", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--resume-sharing", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    prepare_platform()
    root = tk.Tk()
    app = App(root, args.data_dir, enable_tray=not args.smoke_test, allow_autoconnect=not args.smoke_test)
    if args.update_health:
        health = args.update_health.resolve()
        jobs = args.data_dir.resolve() / "updates" / "jobs"
        if health.parent.parent == jobs and health.name == "health.json":
            root.after(300, lambda: write_json(health, {"version": __version__}))
    if args.resume_sharing and not args.smoke_test:
        root.after(800, app.start)
    if args.smoke_test:
        root.update()
        print(f"CrossDesk {__version__}: idle UI OK; screen={primary_screen()}")
        app.close()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
