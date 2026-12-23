"""Portable physical keys. Destination's keyboard layout and IME do the typing."""

# Use native virtual keys at the destination instead of sending source Unicode.
WIN_KEYS = {chr(i).lower(): i for i in range(65, 91)}
WIN_KEYS.update({str(i): 48 + i for i in range(10)})
WIN_KEYS.update({f"f{i}": 111 + i for i in range(1, 25)})
WIN_KEYS.update({"backspace": 8, "tab": 9, "enter": 13, "esc": 27, "space": 32,
                 "shift_l": 160, "shift_r": 161, "ctrl_l": 162, "ctrl_r": 163,
                 "alt_l": 164, "alt_r": 165, "cmd_l": 91, "cmd_r": 92,
                 "caps_lock": 20, "page_up": 33, "page_down": 34, "end": 35,
                 "home": 36, "left": 37, "up": 38, "right": 39, "down": 40,
                 "insert": 45, "delete": 46, "menu": 93,
                 ";": 186, "=": 187, ",": 188, "-": 189, ".": 190, "/": 191,
                 "`": 192, "[": 219, "\\": 220, "]": 221, "'": 222,
                 "num_lock": 144, "scroll_lock": 145, "print_screen": 44,
                 "pause": 19, "hangul": 21, "hanja": 25,
                 "volume_mute": 173, "volume_down": 174, "volume_up": 175,
                 "media_next": 176, "media_previous": 177, "media_play_pause": 179})
WIN_KEYS.update({f"num{i}": 96 + i for i in range(10)})
WIN_KEYS.update({"multiply": 106, "add": 107, "subtract": 109, "decimal": 110,
                 "divide": 111})

_MAC_ORDER = {
    0: "a", 1: "s", 2: "d", 3: "f", 4: "h", 5: "g", 6: "z", 7: "x", 8: "c",
    9: "v", 11: "b", 12: "q", 13: "w", 14: "e", 15: "r", 16: "y", 17: "t",
    18: "1", 19: "2", 20: "3", 21: "4", 22: "6", 23: "5", 24: "=", 25: "9",
    26: "7", 27: "-", 28: "8", 29: "0", 30: "]", 31: "o", 32: "u", 33: "[",
    34: "i", 35: "p", 36: "enter", 37: "l", 38: "j", 39: "'", 40: "k", 41: ";",
    42: "\\", 43: ",", 44: "/", 45: "n", 46: "m", 47: ".", 48: "tab",
    49: "space", 50: "`", 51: "backspace", 53: "esc", 54: "cmd_r", 55: "cmd_l",
    56: "shift_l", 57: "caps_lock", 58: "alt_l", 59: "ctrl_l", 60: "shift_r",
    61: "alt_r", 62: "ctrl_r", 64: "f17", 65: "decimal", 67: "multiply",
    69: "add", 71: "num_lock", 72: "volume_up", 73: "volume_down", 74: "volume_mute",
    75: "divide", 76: "num_enter", 78: "subtract", 79: "f18", 80: "f19",
    81: "num_equal", 82: "num0", 83: "num1", 84: "num2", 85: "num3", 86: "num4",
    87: "num5", 88: "num6", 89: "num7", 91: "num8", 92: "num9", 96: "f5",
    97: "f6", 98: "f7", 99: "f3", 100: "f8", 101: "f9", 103: "f11", 105: "f13",
    106: "f16", 107: "f14", 109: "f10", 111: "f12", 113: "f15", 114: "insert",
    115: "home", 116: "page_up", 117: "delete", 118: "f4", 119: "end", 120: "f2",
    121: "page_down", 122: "f1", 123: "left", 124: "right", 125: "down", 126: "up",
}
MAC_KEYS = {name: code for code, name in _MAC_ORDER.items()}
WIN_CODES = {code: name for name, code in WIN_KEYS.items()}
MAC_CODES = _MAC_ORDER
ALL_KEYS = set(WIN_KEYS) | set(MAC_KEYS)
MODIFIERS = {f"{name}_{side}" for name in ("ctrl", "alt", "shift", "cmd")
             for side in ("l", "r")}


def native_key(code: int, platform: str, extended: bool = False) -> str | None:
    if platform == "win32" and code == 13 and extended:
        return "num_enter"
    return (WIN_CODES if platform == "win32" else MAC_CODES).get(code)


def remap(key: str, source: str, destination: str, enabled: bool) -> str:
    if enabled and source != destination:
        if key.startswith("ctrl_"):
            return key.replace("ctrl_", "cmd_")
        if key.startswith("cmd_"):
            return key.replace("cmd_", "ctrl_")
    return key
