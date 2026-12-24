"""Rounded desktop workspace built with CustomTkinter, not native ttk controls."""

import platform
import socket
import sys
import tkinter as tk
import customtkinter as ctk

from . import __version__
from .input_settings import MIN_MULTIPLIER, MAX_SENSITIVITY, MAX_SCROLL_SPEED
from .ui_widgets import RecentList, SwitchRow, icon

COLORS = {"background": "#F3F5FA", "panel": "#FFFFFF", "ink": "#20283F",
          "muted": "#818BA3", "line": "#E4E8F2", "accent": "#5263F3",
          "selected": "#EEF0FF", "error": "#CE5265", "warning": "#B88335", "success": "#159C79"}


def configure_window_size(root, platform_name=None):
    platform_name = platform_name or sys.platform
    if platform_name == "darwin":
        # Tk reports logical screen dimensions on Retina displays. Prefer the
        # current Cocoa work area so the Dock/menu bar and title bar also fit.
        available_width = root.winfo_screenwidth() - 40
        available_height = root.winfo_screenheight() - 100
        try:
            from AppKit import NSScreen
            screen = NSScreen.mainScreen()
            if screen is not None:
                area = screen.visibleFrame()
                available_width = int(area.size.width) - 32
                available_height = int(area.size.height) - 48
        except (ImportError, AttributeError, RuntimeError):
            pass
        width = max(1, min(1280, available_width))
        height = max(1, min(960, available_height))
        root.minsize(min(1040, width), min(740, height))
    else:
        width = 1120
        height = min(840, max(740, root.winfo_screenheight() - 100))
        root.minsize(1040, 740)
    root.geometry(f"{width}x{height}")
    return width, height


def draw_workspace_map(app):
    canvas, colors = app.layout, COLORS
    canvas.delete("all")
    width = max(canvas.winfo_width(), 450)
    height = canvas.winfo_height() if canvas.winfo_height() > 1 else 150
    receiver = app.mode.get() == "receiver"
    selected = app._side()
    names = {"left": "왼쪽", "right": "오른쪽", "top": "위쪽", "bottom": "아래쪽"}
    font = app.ui_fonts[0]
    if height < 110:
        if height >= 20:
            text = f"송신 컴퓨터 → {names[selected]}의 이 컴퓨터" if receiver else f"이 컴퓨터 · 연결된 컴퓨터 {len(app.peer_names)}대"
            canvas.create_text(width / 2, height / 2, text=text, fill="#8994B4", font=(font, -11))
        return

    def rounded(x1, y1, x2, y2, radius=14, **kwargs):
        return canvas.create_polygon(x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
            x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2, x1, y2,
            x1, y2 - radius, x1, y1 + radius, x1, y1, smooth=True, splinesteps=20, **kwargs)

    cx, cy = width / 2, height / 2
    locations = {"left": (cx - width * .33, cy), "right": (cx + width * .33, cy),
                 "top": (cx, cy - height * .35), "bottom": (cx, cy + height * .35)}
    # Floating neighbours connect to a literal monitor at the centre.
    for side, (x, y) in locations.items():
        active = side == selected if receiver else side in app.peer_names
        canvas.create_line(cx, cy, x, y, fill="#A7B3F7" if active else "#D7DDF2", width=2,
                           dash=() if active else (2, 5), capstyle="round")
        half_w, half_h = min(70, width * .13), min(18, height * .105)
        tag = "position-" + side
        rounded(x - half_w, y - half_h + 2, x + half_w, y + half_h + 2,
                radius=12, fill="#E1E6F9" if active else "#E7EBF9", outline="", tags=(tag,))
        rounded(x - half_w, y - half_h, x + half_w, y + half_h, radius=12,
                fill="white", outline="#C2CCFF" if active else "white", width=1, tags=(tag,))
        text = ("이 컴퓨터" if active else names[side]) if receiver else app.peer_names.get(side, names[side] + "에 연결")
        canvas.create_text(x, y, text=text[:16], fill=colors["accent"] if active else "#9AA5C2",
                           font=(font, -11, "bold" if active else "normal"), tags=(tag,))
        if receiver:
            canvas.tag_bind(tag, "<Button-1>", lambda event, value=side: app.choose_side(value))
            canvas.tag_bind(tag, "<Enter>", lambda event: canvas.configure(cursor="hand2" if not app.running else ""))
            canvas.tag_bind(tag, "<Leave>", lambda event: canvas.configure(cursor=""))

    # Scale the complete monitor in both axes, including its stand and pointer.
    # Previously only its height shrank, making it look flattened in short maps.
    scale = min(1.0, height / 215)
    def monitor_points(values):
        return [(cx if index % 2 == 0 else cy) + value * scale for index, value in enumerate(values)]
    def monitor_rect(bounds, radius, **kwargs):
        return rounded(*monitor_points(bounds), radius=radius * scale, **kwargs)
    monitor_rect((-62, -36, 62, 37), 14, fill="#DEE4FA", outline="")
    monitor_rect((-57, -37, 57, 33), 11, fill=colors["accent"], outline="", tags=("monitor-frame",))
    monitor_rect((-52, -32, 52, 28), 7, fill="#F8F9FF", outline="")
    canvas.create_text(*monitor_points((0, -2)), text="송신 컴퓨터" if receiver else "이 컴퓨터",
                       fill="#5565AC", font=(font, -max(8, round(11 * scale)), "bold"))
    canvas.create_line(*monitor_points((0, 35, 0, 43)), fill="#8997D9", width=max(1, 3 * scale))
    canvas.create_line(*monitor_points((-17, 44, 17, 44)), fill="#8997D9", width=max(1, 3 * scale), capstyle="round")
    # A small pointer crossing the monitor is the app's visual signature.
    canvas.create_polygon(*monitor_points((34, 5, 34, 26, 39, 21, 44, 30, 48, 27, 43, 19, 50, 18)),
                          fill="#3044C3", outline="white", width=1)


def build(app):
    root, c = app.root, COLORS
    ctk.set_appearance_mode("light")
    root.title(f"CrossDesk · {__version__}")
    _, window_height = configure_window_size(root)
    compact = window_height < 740
    root.configure(background=c["background"])
    body = "Malgun Gothic" if sys.platform == "win32" else "Apple SD Gothic Neo"
    display = "Segoe UI" if sys.platform == "win32" else "Avenir Next"
    mono = "Consolas" if sys.platform == "win32" else "Menlo"
    app.ui_fonts = (body, display, mono)

    def frame(master, color="transparent", radius=0, **kwargs):
        return ctk.CTkFrame(master, fg_color=color, corner_radius=radius, **kwargs)

    def label(master, text="", size=13, color=None, weight="normal", **kwargs):
        kwargs.setdefault("height", max(18, size + 6))
        return ctk.CTkLabel(master, text=text, font=(body, size, weight), text_color=color or c["ink"], **kwargs)

    def button(master, text, command, *, primary=False, ghost=False, image=None, width=100, height=38):
        return ctk.CTkButton(master, text=text, command=command, image=image, width=width, height=height,
                             corner_radius=12, border_width=0, font=(body, 12, "bold" if primary else "normal"),
                             fg_color=c["accent"] if primary else "transparent" if ghost else c["selected"],
                             hover_color="#4053D9" if primary else "#E5E9FC",
                             text_color="white" if primary else c["accent"] if not ghost else "#78839B",
                             text_color_disabled="#A6AEC3")

    def entry(master, variable, **kwargs):
        return ctk.CTkEntry(master, textvariable=variable, height=40, corner_radius=11, border_width=0,
                            fg_color="#F5F6FB", text_color=c["ink"], font=(body, 13), **kwargs)

    shell = tk.Frame(root, bg=c["background"])
    shell.pack(fill="both", expand=True, padx=20, pady=12 if compact else 20)
    shell.columnconfigure(1, weight=1)
    shell.rowconfigure(0, weight=1)
    sidebar = frame(shell, c["panel"], 22, width=250)
    sidebar.grid(row=0, column=0, sticky="nsew", padx=(0, 20))
    sidebar.grid_propagate(False)
    sidebar.columnconfigure(0, weight=1)
    sidebar.rowconfigure(4, weight=1)

    brand = frame(sidebar)
    brand.grid(row=0, column=0, sticky="ew", padx=20, pady=(22, 23))
    logo = ctk.CTkLabel(brand, text="", image=icon("screens", "white", 22), width=36, height=36,
                         corner_radius=12, fg_color=c["accent"])
    logo.pack(side="left")
    ctk.CTkLabel(brand, text="CrossDesk", font=(display, 22, "bold"), text_color=c["ink"]).pack(side="left", padx=10)
    label(sidebar, "연결 모드", 11, c["muted"]).grid(row=1, column=0, sticky="w", padx=22, pady=(0, 8))
    role_box = frame(sidebar)
    role_box.grid(row=2, column=0, sticky="ew", padx=14)
    app.role_buttons = []
    for title, mode, symbol in (("입력 보내기", "source", "send"), ("입력 받기", "receiver", "receive")):
        def switch_role(value=mode):
            app.mode.set(value)
            app._mode_changed()
        widget = ctk.CTkButton(role_box, text=title, command=switch_role, image=icon(symbol, c["accent"], 20),
                                height=44, anchor="w", corner_radius=13, border_width=0, border_spacing=13,
                                fg_color="transparent", hover_color="#F3F4FD", text_color=c["muted"],
                                font=(body, 14, "bold"), text_color_disabled="#B5BDCF")
        widget.pack(fill="x", pady=(0, 6))
        app.role_buttons.append(widget)

    recent_head = frame(sidebar)
    recent_head.grid(row=3, column=0, sticky="ew", padx=22, pady=(22, 10))
    label(recent_head, "최근 연결", 14, weight="bold").pack(side="left")
    app.new_button = button(recent_head, "+", app.new_connection, width=30, height=28)
    app.new_button.configure(font=(display, 19))
    app.new_button.pack(side="right")
    app.device_tree = RecentList(sidebar, fonts=app.ui_fonts, colors=c)
    app.device_tree.grid(row=4, column=0, sticky="nsew", padx=14)
    app.device_tree.bind("<<TreeviewSelect>>", app.select_recent)
    app.device_tree.bind("<Double-1>", app.connect_recent)
    app.device_tree.bind("<Return>", app.connect_recent)
    recent_actions = frame(sidebar)
    recent_actions.grid(row=5, column=0, sticky="ew", padx=20, pady=(10, 16))
    app.recent_connect_button = button(recent_actions, "바로 연결", app.connect_recent, width=104, height=34)
    app.recent_connect_button.pack(side="left")
    app.forget_button = button(recent_actions, "기록 삭제", app.forget_recent, width=72, height=34, ghost=True)
    app.forget_button.pack(side="right")
    app.auto_check = SwitchRow(sidebar, text="앱 실행 시 이전 연결 자동 복원", variable=app.auto_connect,
                                command=app.save_preferences, font=(body, 11), width=145)
    app.auto_check.grid(row=6, column=0, sticky="ew", padx=22, pady=(0, 18))
    device = frame(sidebar, "#F6F7FC", 14)
    device.grid(row=7, column=0, sticky="ew", padx=16, pady=(0, 12))
    device.columnconfigure(1, weight=1)
    label(device, "", image=icon("screen", "#929DB9", 21), width=34).grid(row=0, column=0, rowspan=2, padx=(9, 3), pady=9)
    label(device, socket.gethostname()[:23], 11, weight="bold", anchor="w").grid(row=0, column=1, sticky="w", pady=(10, 0))
    label(device, f"{platform.system()} · 이 컴퓨터", 10, c["muted"], anchor="w").grid(row=1, column=1, sticky="w", pady=(0, 10))
    label(sidebar, f"창을 닫아도 연결 유지  ·  v{__version__}", 10, "#9CA5BA").grid(row=8, column=0, pady=(0, 17))

    main = frame(shell)
    main.grid(row=0, column=1, sticky="nsew")
    main.columnconfigure(0, weight=1)
    main.rowconfigure(2, weight=1)
    header = frame(main)
    header.grid(row=0, column=0, sticky="ew", pady=(4, 12 if compact else 18))
    header.columnconfigure(0, weight=1)
    app.workspace_title = label(header, "내 입력을 다른 화면으로", 26, weight="bold", anchor="w")
    app.workspace_title.grid(row=0, column=0, sticky="w")
    app.workspace_subtitle = label(header, "", 12, c["muted"], anchor="w")
    if not compact:
        app.workspace_subtitle.grid(row=1, column=0, sticky="w", pady=(5, 0))
    app.state_badge = ctk.CTkLabel(header, text="●  준비됨", font=(body, 11, "bold"), width=92, height=30,
                                   corner_radius=15, fg_color=c["selected"], text_color=c["accent"])
    app.state_badge.grid(row=0, column=1, sticky="e", padx=(10, 0))

    workspace = frame(main, c["panel"], 22)
    workspace.grid(row=1, column=0, sticky="ew", pady=(0, 12 if compact else 16))
    app.workspace = workspace
    workspace.columnconfigure(0, weight=1)
    settings_header = frame(workspace)
    settings_header.grid(row=0, column=0, sticky="ew", padx=24, pady=(18, 10))
    label(settings_header, "연결 설정", 14, weight="bold").pack(side="left")
    app.clipboard_check = SwitchRow(settings_header, text="복사한 텍스트도 함께 이동", variable=app.share_clipboard,
                                    command=app.save_preferences, font=(body, 12), width=240)
    app.clipboard_check.label.configure(height=20)
    app.clipboard_check.pack(side="right")
    app.content = frame(workspace)
    app.content.grid(row=1, column=0, sticky="ew", padx=24, pady=(0, 12 if compact else 20))
    app.source_panel = frame(app.content)
    label(app.source_panel, "다른 컴퓨터에 입력할 주소", 12, c["muted"]).pack(anchor="w", pady=(0, 6))
    address_row = frame(app.source_panel)
    address_row.pack(fill="x")
    address_row.columnconfigure(0, weight=1)
    app.local_address_entry = ctk.CTkComboBox(address_row, variable=app.local_address, state="readonly", height=44,
        corner_radius=12, border_width=0, fg_color="#F5F6FB", button_color="#F5F6FB", button_hover_color="#E9ECFA",
        text_color=c["ink"], font=(mono, 13), dropdown_font=(body, 12), dropdown_fg_color="white",
        dropdown_hover_color=c["selected"], dropdown_text_color=c["ink"], command=app.address_selected)
    app.local_address_entry.grid(row=0, column=0, sticky="ew")
    app.copy_ip_button = button(address_row, "IP 복사", app.copy_address, image=icon("copy", c["accent"], 16), width=105, height=44)
    app.copy_ip_button.grid(row=0, column=1, padx=(10, 0))
    button(address_row, "", app.refresh_addresses, image=icon("refresh", c["muted"], 18), width=42, height=44, ghost=True).grid(row=0, column=2, padx=(6, 0))
    app.local_address_hint = label(app.source_panel, "", 11, c["muted"], anchor="w", justify="left", wraplength=620)
    app.local_address_hint.pack(anchor="w", pady=(7, 14))
    pairing_row = frame(app.source_panel, "#F8F9FD", 13)
    pairing_row.pack(fill="x", pady=(0, 12))
    pairing_row.columnconfigure(0, weight=1)
    label(pairing_row, "처음 연결하는 컴퓨터인가요?", 12, weight="bold").grid(row=0, column=0, sticky="w", padx=14, pady=(10, 0))
    label(pairing_row, "페어링 파일을 한 번만 전달하세요.", 11, c["muted"]).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 10))
    app.export_button = button(pairing_row, "파일 저장", app.export, image=icon("file", c["accent"], 16), width=107, height=36)
    app.export_button.grid(row=0, column=1, rowspan=2, padx=12, pady=8)
    options_row = frame(app.source_panel)
    options_row.pack(fill="x")
    options_row.columnconfigure(1, weight=1)
    port_box = frame(options_row)
    port_box.grid(row=0, column=0, sticky="w", padx=(0, 24))
    label(port_box, "연결 포트", 11, c["muted"]).pack(side="left", padx=(0, 10))
    app.source_port_entry = entry(port_box, app.source_port, width=82)
    app.source_port_entry.pack(side="left")
    app.follow_check = SwitchRow(options_row, text="키보드도 함께 이동", variable=app.follow, font=(body, 12), width=200)
    app.follow_check.grid(row=0, column=1, sticky="e")
    label(app.source_panel, "마우스 감도와 휠 속도는 입력 받는 컴퓨터에서 조절하세요.", 10, c["muted"]).pack(anchor="w", pady=(9, 0))

    app.receiver_panel = frame(app.content)
    name_row = frame(app.receiver_panel)
    name_row.pack(fill="x", pady=(0, 10))
    name_row.columnconfigure(0, weight=1)
    name_row.columnconfigure(1, weight=1)
    left_name = frame(name_row)
    left_name.grid(row=0, column=0, sticky="ew", padx=(0, 12))
    label(left_name, "컴퓨터 이름 · 선택", 11, c["muted"]).pack(anchor="w", pady=(0, 4))
    app.name_entry = entry(left_name, app.profile_name)
    app.name_entry.pack(fill="x")
    right_port = frame(name_row)
    right_port.grid(row=0, column=1, sticky="ew")
    label(right_port, "연결 포트", 11, c["muted"]).pack(anchor="w", pady=(0, 4))
    app.port_entry = entry(right_port, app.port)
    app.port_entry.pack(fill="x")
    label(app.receiver_panel, "송신 컴퓨터 IP / 호스트명", 11, c["muted"]).pack(anchor="w", pady=(0, 4))
    app.address_entry = entry(app.receiver_panel, app.address, placeholder_text="예: 192.168.0.12")
    app.address_entry.pack(fill="x", pady=(0, 10))
    app.address_entry.bind("<Return>", lambda event: app.start())
    file_row = frame(app.receiver_panel)
    file_row.pack(fill="x", pady=(0, 10))
    file_row.columnconfigure(0, weight=1)
    app.pair_entry = entry(file_row, app.pairing_display, state="readonly")
    app.pair_entry.grid(row=0, column=0, sticky="ew")
    app.browse_button = button(file_row, "파일 선택", app.browse, image=icon("file", c["accent"], 16), width=107, height=40)
    app.browse_button.grid(row=0, column=1, padx=(10, 0))
    app.swap_check = SwitchRow(app.receiver_panel, text="Windows Ctrl ↔ Mac Command 자동 변환", variable=app.swap,
                                font=(body, 12), width=450)
    app.swap_check.pack(fill="x", pady=(0, 9))
    direction_row = frame(app.receiver_panel)
    direction_row.pack(fill="x")
    label(direction_row, "이 화면의 위치", 11, c["muted"]).pack(side="left", padx=(0, 15))
    app.direction_selector = ctk.CTkSegmentedButton(direction_row, values=["왼쪽", "오른쪽", "위쪽", "아래쪽"],
        variable=app.side, command=lambda value: app._draw_layout(), height=30, corner_radius=10,
        fg_color="#F1F3FA", selected_color="#DDE3FF", selected_hover_color="#D1DBFF",
        unselected_color="#F1F3FA", unselected_hover_color="#E5E9FA", font=(body, 11),
        text_color=c["ink"], dynamic_resizing=False)
    app.direction_selector.pack(side="left", fill="x", expand=True)
    app.direction_buttons = [app.direction_selector]

    tuning = frame(app.receiver_panel, "#F8F9FD", 12)
    tuning.pack(fill="x", pady=(12, 0))
    tuning.columnconfigure(0, weight=1)
    tuning.columnconfigure(1, weight=1)
    tuning_head = frame(tuning)
    tuning_head.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(7, 0))
    label(tuning_head, "마우스 조정 · 연결 중에도 바로 적용", 10, c["muted"]).pack(side="left")
    app.reset_tuning_button = button(tuning_head, "기본값", app.reset_tuning, ghost=True, width=48, height=22)
    app.reset_tuning_button.pack(side="right")
    for column, (title, variable, value_text, maximum, attr) in enumerate((
            ("마우스 감도", app.sensitivity, app.sensitivity_text, MAX_SENSITIVITY, "sensitivity_slider"),
            ("휠 속도", app.scroll_speed, app.scroll_speed_text, MAX_SCROLL_SPEED, "scroll_speed_slider"))):
        box = frame(tuning)
        box.grid(row=1, column=column, sticky="ew", padx=12, pady=(0, 9))
        caption = frame(box)
        caption.pack(fill="x")
        label(caption, title, 11).pack(side="left")
        label(caption, "", 11, c["accent"], textvariable=value_text).pack(side="right")
        slider = ctk.CTkSlider(box, from_=MIN_MULTIPLIER, to=maximum, number_of_steps=round((maximum - MIN_MULTIPLIER) / .05),
            variable=variable, command=app.tuning_changed, height=18, button_length=14,
            progress_color=c["accent"], button_color=c["accent"], button_hover_color="#4053D9", fg_color="#DFE4F3")
        slider.pack(fill="x", pady=(4, 0))
        setattr(app, attr, slider)

    map_card = frame(main, "#EDF0FC", 22)
    app.map_card = map_card
    map_card.grid(row=2, column=0, sticky="nsew", pady=(0, 16))
    map_card.columnconfigure(0, weight=1)
    map_card.rowconfigure(1, weight=1)
    map_header = frame(map_card)
    map_header.grid(row=0, column=0, sticky="ew", padx=22, pady=(14, 0))
    label(map_header, "화면 배치", 12, "#6D79A5", weight="bold").pack(side="left")
    app.map_hint = label(map_header, "", 10, "#8F99B8")
    app.map_hint.pack(side="right")
    app.layout = tk.Canvas(map_card, height=150, background="#EDF0FC", highlightthickness=0, bd=0)
    app.layout.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 10))
    app.layout.bind("<Configure>", app._draw_layout)

    actions = frame(main, c["panel"], 20)
    actions.grid(row=3, column=0, sticky="ew", pady=(0, 10))
    actions.columnconfigure(0, weight=1)
    status_box = frame(actions)
    status_box.grid(row=0, column=0, sticky="ew", padx=(20, 10), pady=15)
    app.status_heading = label(status_box, "", 13, weight="bold", textvariable=app.status_title, anchor="w")
    app.status_heading.pack(anchor="w")
    app.status_detail_label = label(status_box, "", 11, c["muted"], textvariable=app.status_detail,
                                     anchor="w", justify="left", wraplength=390)
    app.status_detail_label.pack(anchor="w", pady=(3, 0))
    app.stop_button = button(actions, "공유 중지", app.stop, width=88, height=44, ghost=True)
    app.stop_button.configure(state="disabled")
    app.stop_button.grid(row=0, column=1, padx=(0, 8))
    app.start_button = button(actions, "입력 공유 시작", app.start, primary=True, image=icon("send", "white", 17), width=158, height=44)
    app.start_button.grid(row=0, column=2, padx=(0, 16))

    footer = frame(main)
    footer.grid(row=4, column=0, sticky="ew")
    app.log_button = button(footer, "진단 기록", app.toggle_log, ghost=True, image=icon("code", "#8C96AF", 15), width=112, height=28)
    app.log_button.pack(side="left")
    label(footer, "Ctrl + Alt + Esc · 긴급 복귀", 10, "#9AA3B8").pack(side="left", padx=10)
    app.hide_button = button(footer, "백그라운드로", app.hide, ghost=True, width=102, height=28)
    app.hide_button.configure(state="disabled")
    app.hide_button.pack(side="right")
    button(footer, "종료", app.close, ghost=True, width=48, height=28).pack(side="right", padx=6)
    app.log_frame = frame(main, c["panel"], 16)
    app.log_frame.grid(row=5, column=0, sticky="ew", pady=(10, 0))
    app.log_frame.columnconfigure(0, weight=1)
    app.log = ctk.CTkTextbox(app.log_frame, height=48, corner_radius=10, border_width=0,
                             fg_color="#F7F8FC", text_color="#7D88A1", font=(mono, 11), wrap="word", state="disabled")
    app.log.grid(row=0, column=0, sticky="ew", padx=(10, 0), pady=10)
    button(app.log_frame, "진단 기록 복사", app.copy_log, ghost=True, width=120, height=26).grid(row=0, column=1, padx=10, pady=10)
    app.log_frame.grid_remove()
