"""Shortcuts through Windows' own RegisterHotKey, active only while Rocket League or the overlay is in front."""
import ctypes
import threading
import time
from ctypes import wintypes

MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT, WM_HOTKEY = 0x2, 0x4, 0x4000, 0x0312
GAME, OWN = "Rocket League (", ("RL MMR overlay", "RL dashboard")


def in_front(title: str) -> bool:
    return title.startswith(GAME) or title in OWN


def click_through() -> bool:
    """In game the hidden mouse still moves: clicks belong to the game while it is in front."""
    user32, title = ctypes.WinDLL("user32"), ctypes.create_unicode_buffer(200)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextW(wintypes.HWND(user32.GetForegroundWindow()), title, 200)
    return title.value.startswith(GAME)


class Hotkeys(threading.Thread):
    def __init__(self, keys: dict[str, tuple[int, int]], queue):
        super().__init__(daemon=True)
        self.keys, self.queue = keys, queue

    def run(self):
        user32 = ctypes.WinDLL("user32")
        user32.GetForegroundWindow.restype = wintypes.HWND
        names, active, msg, title = list(self.keys), False, wintypes.MSG(), ctypes.create_unicode_buffer(200)
        while True:
            user32.GetWindowTextW(user32.GetForegroundWindow(), title, 200)
            wanted = in_front(title.value)
            if wanted != active:
                for i, name in enumerate(names):
                    if wanted:
                        mods, key = self.keys[name]
                        if not user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, key):
                            self.queue.put(("taken", name))
                    else:
                        user32.UnregisterHotKey(None, i)
                active = wanted
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == WM_HOTKEY:
                    self.queue.put(("key", names[msg.wParam]))
            time.sleep(0.05)
