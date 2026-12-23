"""Small desktop components: rounded history cards and labelled switches."""

import tkinter as tk
import customtkinter as ctk
from PIL import Image, ImageDraw


def icon(name, color="#5968F2", size=20):
    scale = 3
    image = Image.new("RGBA", (size * scale, size * scale))
    draw = ImageDraw.Draw(image)
    unit = size * scale / 24
    def points(values):
        return tuple(round(value * unit) for value in values)
    width = max(2, round(1.7 * unit))
    def line(values):
        draw.line(points(values), fill=color, width=width, joint="curve")
    def rect(values, radius=2):
        draw.rounded_rectangle(points(values), radius=radius * unit, outline=color, width=width)
    if name in ("screen", "screens"):
        rect((3, 5, 21, 17))
        line((12, 17, 12, 21))
        line((8, 21, 16, 21))
        if name == "screens":
            rect((1, 2, 15, 12))
    elif name == "send":
        line((5, 19, 19, 5))
        line((8, 5, 19, 5, 19, 16))
    elif name == "receive":
        line((19, 5, 5, 19))
        line((5, 8, 5, 19, 16, 19))
    elif name == "copy":
        rect((8, 8, 21, 21))
        line((5, 16, 3, 16, 3, 3, 16, 3, 16, 5))
    elif name == "file":
        line((14, 3, 5, 3, 5, 21, 19, 21, 19, 8, 14, 3, 14, 8, 19, 8))
        line((8, 12, 15, 12))
        line((8, 16, 15, 16))
    elif name == "refresh":
        draw.arc(points((4, 4, 20, 20)), 35, 320, fill=color, width=width)
        line((20, 4, 20, 10, 14, 10))
    elif name == "code":
        line((8, 6, 3, 12, 8, 18))
        line((16, 6, 21, 12, 16, 18))
    elif name == "check":
        line((4, 12, 9, 17, 20, 6))
    else:
        line((5, 12, 19, 12))
        line((14, 7, 19, 12, 14, 17))
    image = image.resize((size * 2, size * 2), Image.Resampling.LANCZOS)
    return ctk.CTkImage(light_image=image, dark_image=image, size=(size, size))


class SwitchRow(ctk.CTkFrame):
    def __init__(self, master, *, text, variable, command=None, font=None, width=190, color="#5263F3", **kwargs):
        super().__init__(master, fg_color="transparent", **kwargs)
        self.columnconfigure(0, weight=1)
        self.label = ctk.CTkLabel(self, text=text, anchor="w", justify="left", wraplength=width,
                                   font=font, text_color="#65708B")
        self.label.grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.switch = ctk.CTkSwitch(self, text="", variable=variable, command=command, width=38,
                                     height=24, switch_width=34, switch_height=20,
                                     progress_color=color, fg_color="#DCE1EF", button_color="white",
                                     button_hover_color="#F7F8FD")
        self.switch.grid(row=0, column=1, sticky="e")

    def configure(self, **kwargs):
        if "text" in kwargs:
            self.label.configure(text=kwargs.pop("text"))
        if "state" in kwargs:
            state = kwargs.pop("state")
            self.switch.configure(state=state)
            self.label.configure(text_color="#A3ABC0" if state == "disabled" else "#65708B")
        super().configure(**kwargs)


class RecentList:
    """Card list with the selection contract used by the desktop controller."""

    def __init__(self, master, *, fonts, colors):
        self.colors, self.fonts = colors, fonts
        self.frame = ctk.CTkFrame(master, fg_color="transparent", corner_radius=0)
        self.list = ctk.CTkScrollableFrame(self.frame, fg_color="transparent", corner_radius=0,
                                           scrollbar_button_color="#D8DDEA", scrollbar_button_hover_color="#AAB4D0",
                                           width=190, height=130)
        self.list.pack(fill="both", expand=True)
        self.rows, self.handlers, self.selected = {}, {}, ()
        self.pending, self.closed = set(), False
        self.list._parent_canvas.configure(yscrollcommand=self._scrollbar_update)
        self.empty = ctk.CTkFrame(self.frame, fg_color="#F7F8FC", corner_radius=16)
        ctk.CTkLabel(self.empty, text="", image=icon("screens", "#B5BED6", 30), height=42).pack(pady=(18, 5))
        ctk.CTkLabel(self.empty, text="아직 연결한 컴퓨터가 없어요", font=(fonts[0], 12), text_color="#65708B").pack()
        ctk.CTkLabel(self.empty, text="한 번 연결하면 다음부터\n여기에서 바로 연결할 수 있어요.",
                      font=(fonts[0], 11), text_color="#8A94AA", justify="center").pack(pady=(5, 18), padx=8)

    def pack(self, **kwargs):
        self.frame.pack(**kwargs)

    def grid(self, **kwargs):
        self.frame.grid(**kwargs)

    def show_empty(self, empty):
        if empty:
            self.list.pack_forget()
            self.empty.pack(fill="x", pady=(6, 0))
        else:
            self.empty.pack_forget()
            self.list.pack(fill="both", expand=True)

    def bind(self, sequence, callback):
        self.handlers[sequence] = callback

    def _emit(self, sequence):
        callback = self.handlers.get(sequence)
        if callback:
            self._later(lambda: callback(None))

    def _later(self, callback):
        def run():
            self.pending.discard(identifier)
            if not self.closed:
                callback()
        identifier = self.frame.after_idle(run)
        self.pending.add(identifier)

    def _scrollbar_update(self, first, last):
        if self.closed:
            return
        self.list._scrollbar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            self.list._scrollbar.grid_remove()
        else:
            self.list._scrollbar.grid()

    def get_children(self):
        return tuple(self.rows)

    def delete(self, *identifiers):
        for identifier in identifiers:
            row = self.rows.pop(identifier, None)
            if row:
                row.destroy()
        self.selected = tuple(key for key in self.selected if key in self.rows)

    def insert(self, parent, index, *, iid, text):
        name, _, address = text.partition("\n")
        row = ctk.CTkFrame(self.list, corner_radius=13, fg_color="#F7F8FC", border_width=1, border_color="#F7F8FC", height=66)
        row.pack(fill="x", pady=(0, 8))
        row.columnconfigure(1, weight=1)
        image = ctk.CTkLabel(row, text="", image=icon("screen", "#8D98B5", 20), width=28)
        image.grid(row=0, column=0, rowspan=2, padx=(10, 6), pady=10)
        title = ctk.CTkLabel(row, text=name[:21], font=(self.fonts[0], 12, "bold"), text_color=self.colors["ink"], anchor="w")
        title.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=(9, 0))
        detail = ctk.CTkLabel(row, text=address, font=(self.fonts[2], 10), text_color=self.colors["muted"], anchor="w")
        detail.grid(row=1, column=1, sticky="ew", padx=(0, 8), pady=(0, 9))
        self.rows[iid] = row
        for widget in (row, image, title, detail):
            widget.bind("<Button-1>", lambda event, identifier=iid: self._click(identifier))
            widget.bind("<Double-Button-1>", lambda event, identifier=iid: self._double_click(identifier))
            widget.bind("<Enter>", lambda event, identifier=iid: self._hover(identifier, True))
            widget.bind("<Leave>", lambda event, identifier=iid: self._hover(identifier, False))
        tk.Frame.configure(row, takefocus=True)
        tk.Frame.bind(row, "<Return>", lambda event: self._emit("<Return>"))
        tk.Frame.bind(row, "<Up>", lambda event: self._move(-1))
        tk.Frame.bind(row, "<Down>", lambda event: self._move(1))

    def _click(self, identifier):
        self.rows[identifier].focus_set()
        self.selection_set(identifier)

    def _double_click(self, identifier):
        self.selection_set(identifier)
        self._emit("<Double-1>")

    def _hover(self, identifier, enter):
        row = self.rows.get(identifier)
        if row and identifier not in self.selected:
            row.configure(fg_color="#F0F2FA" if enter else "#F7F8FC")

    def _move(self, delta):
        keys = list(self.rows)
        if keys:
            index = keys.index(self.selected[0]) if self.selected else 0
            self.selection_set(keys[max(0, min(len(keys) - 1, index + delta))])
            self.see(self.selected[0])

    def selection(self):
        return self.selected

    def selection_set(self, identifier):
        self.selected = (identifier,) if identifier in self.rows else ()
        self._redraw_selection()
        self._emit("<<TreeviewSelect>>")

    def selection_remove(self, *identifiers):
        self.selected = tuple(key for key in self.selected if key not in identifiers)
        self._redraw_selection()
        self._emit("<<TreeviewSelect>>")

    def _redraw_selection(self):
        for identifier, row in self.rows.items():
            active = identifier in self.selected
            row.configure(fg_color=self.colors["selected"] if active else "#F7F8FC",
                          border_color="#C8CFFE" if active else "#F7F8FC")

    def see(self, identifier):
        def scroll():
            row = self.rows.get(identifier)
            if row is None:
                return
            # CustomTkinter 6.0 exposes the scroll canvas through this adapter.
            canvas = self.list._parent_canvas
            total = max(1, self.list.winfo_height())
            top = canvas.yview()[0] * total
            y, height = row.winfo_y(), row.winfo_height()
            if y < top:
                canvas.yview_moveto(y / total)
            elif y + height > top + canvas.winfo_height():
                canvas.yview_moveto((y + height - canvas.winfo_height()) / total)
        self._later(scroll)

    def destroy(self):
        self.closed = True
        for identifier in self.pending:
            self.frame.after_cancel(identifier)
        self.pending.clear()
        self.frame.destroy()
