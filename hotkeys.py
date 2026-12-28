"""Shortcuts through Windows' own RegisterHotKey, active only while Rocket League or the overlay is in front."""
import ctypes
import threading
import time
from ctypes import wintypes

MOD_NOREPEAT, WM_HOTKEY = 0x4000, 0x0312
MODS = {"Ctrl": 0x2, "Alt": 0x1, "Shift": 0x4}
KEYS = {c: ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"} | {f"F{n}": 0x6F + n for n in range(1, 13)} | {
    "PageUp": 0x21, "PageDown": 0x22, "End": 0x23, "Home": 0x24, "Insert": 0x2D, "Delete": 0x2E}
GAME, OWN = "Rocket League (", ("RL MMR overlay", "RL dashboard")


def in_front(title: str) -> bool:
    return title.startswith(GAME) or title in OWN


def parse(combo: str) -> tuple[int, int]:
    """"Ctrl+Shift+G" -> what RegisterHotKey wants."""
    *mods, key = combo.split("+")
    return sum(MODS[m] for m in mods), KEYS[key]


def combo(state: int, keycode: int) -> str | None:
    """The shortcut for a Tk key press, or None when it cannot be one."""
    name = next((n for n, code in KEYS.items() if code == keycode), None)
    mods = [n for n, bit in (("Ctrl", 0x4), ("Alt", 0x20000), ("Shift", 0x1)) if state & bit]
    if not name or (len(name) == 1 and not {"Ctrl", "Alt"} & set(mods)) or (name == "F4" and "Alt" in mods):
        return None   # a plain letter would be lost for the game and the chat
    return "+".join([*mods, name])


def game_open() -> bool:
    """Is there a Rocket League window?"""
    user32, found, title = ctypes.WinDLL("user32"), [], ctypes.create_unicode_buffer(200)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def look(hwnd, _):
        user32.GetWindowTextW(wintypes.HWND(hwnd), title, 200)
        if title.value.startswith(GAME) and user32.IsWindowVisible(wintypes.HWND(hwnd)):
            found.append(hwnd)
        return not found
    user32.EnumWindows(look, 0)
    return bool(found)


class Hotkeys(threading.Thread):
    def __init__(self, keys: dict[str, str], queue):
        super().__init__(daemon=True)
        self.keys, self.queue = keys, queue   # action -> shortcut; replace the whole dict to change it
        self.paused = False

    def run(self):
        user32 = ctypes.WinDLL("user32")
        user32.GetForegroundWindow.restype = wintypes.HWND
        active, msg, title = [], wintypes.MSG(), ctypes.create_unicode_buffer(200)
        while True:
            user32.GetWindowTextW(wintypes.HWND(user32.GetForegroundWindow()), title, 200)
            wanted = list(self.keys.items()) if in_front(title.value) and not self.paused else []
            if wanted != active:
                for i in range(len(active)):
                    user32.UnregisterHotKey(None, i)
                for i, (_, shortcut) in enumerate(wanted):
                    mods, key = parse(shortcut)
                    if not user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, key):
                        self.queue.put(("taken", shortcut))
                active = wanted
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == WM_HOTKEY and msg.wParam < len(active):
                    self.queue.put(("key", active[msg.wParam][0]))
            time.sleep(0.05)
