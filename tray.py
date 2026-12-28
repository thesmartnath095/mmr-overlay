"""Icon next to the clock, through Windows' own Shell_NotifyIcon. Runs in its own thread and only fills a queue."""
import ctypes
import threading
from ctypes import wintypes

WM_DESTROY, WM_CLOSE, WM_NULL, WM_LBUTTONUP, WM_RBUTTONUP, WM_TRAY = 0x2, 0x10, 0x0, 0x202, 0x205, 0x8001
NIM_ADD, NIM_DELETE, NIF_ALL = 0, 2, 0x1 | 0x2 | 0x4   # message, icon, tip
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("proc", WNDPROC), ("a", ctypes.c_int), ("b", ctypes.c_int), ("instance", wintypes.HINSTANCE),
                ("icon", wintypes.HICON), ("cursor", wintypes.HANDLE), ("brush", wintypes.HBRUSH), ("menu", wintypes.LPCWSTR), ("name", wintypes.LPCWSTR)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("hwnd", wintypes.HWND), ("id", wintypes.UINT), ("flags", wintypes.UINT), ("message", wintypes.UINT),
                ("icon", wintypes.HICON), ("tip", wintypes.WCHAR * 128), ("state", wintypes.DWORD), ("mask", wintypes.DWORD),
                ("info", wintypes.WCHAR * 256), ("version", wintypes.UINT), ("title", wintypes.WCHAR * 64), ("info_flags", wintypes.DWORD),
                ("guid", ctypes.c_byte * 16), ("balloon", wintypes.HICON)]


class Tray(threading.Thread):
    """`items()` gives the menu: (action, label, ticked), or None for a line. Actions go to the queue as ("key", action)."""

    def __init__(self, icon, tip, items, queue):
        super().__init__(daemon=True)
        self.icon, self.tip, self.items, self.queue = str(icon), tip, items, queue
        self.hwnd, self.added, self.ready = None, False, threading.Event()

    def run(self):
        u = self.user32 = ctypes.WinDLL("user32")
        self.shell = ctypes.WinDLL("shell32")
        h, i, l = wintypes.HWND, ctypes.c_int, wintypes.LPARAM
        u.DefWindowProcW.restype, u.DefWindowProcW.argtypes = LRESULT, [h, wintypes.UINT, wintypes.WPARAM, l]
        u.CreateWindowExW.restype = h
        u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, i, i, i, i, h, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        u.LoadImageW.restype, u.LoadImageW.argtypes = wintypes.HANDLE, [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, i, i, wintypes.UINT]
        u.CreatePopupMenu.restype = wintypes.HMENU
        u.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
        u.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, i, i, i, h, wintypes.LPVOID]
        u.DestroyMenu.argtypes, u.SetForegroundWindow.argtypes, u.DestroyWindow.argtypes = [wintypes.HMENU], [h], [h]
        u.PostMessageW.argtypes = [h, wintypes.UINT, wintypes.WPARAM, l]
        self.shell.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATA)]
        self.reborn = u.RegisterWindowMessageW("TaskbarCreated")   # sent when Windows restarts its taskbar
        self.proc = WNDPROC(self.on_message)                       # kept: Windows calls it for as long as the window lives
        u.RegisterClassW(ctypes.byref(WNDCLASS(proc=self.proc, name="RLMMROverlayTray")))
        self.hwnd = u.CreateWindowExW(0, "RLMMROverlayTray", "RL MMR tray", 0, 0, 0, 0, 0, None, None, None, None)
        self.add()
        self.ready.set()
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(msg))

    def data(self):
        return NOTIFYICONDATA(size=ctypes.sizeof(NOTIFYICONDATA), hwnd=self.hwnd, id=1, flags=NIF_ALL, message=WM_TRAY, tip=self.tip,
                              icon=self.user32.LoadImageW(None, self.icon, 1, self.user32.GetSystemMetrics(49), self.user32.GetSystemMetrics(50), 0x10))

    def add(self):
        self.added = bool(self.shell.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self.data())))

    def on_message(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY and lparam == WM_LBUTTONUP:
            self.queue.put(("key", "hide"))
        elif msg == WM_TRAY and lparam == WM_RBUTTONUP:
            self.menu()
        elif msg == self.reborn:
            self.add()
        elif msg == WM_CLOSE:
            self.shell.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self.data()))
            self.user32.DestroyWindow(hwnd)
        elif msg == WM_DESTROY:
            self.user32.PostQuitMessage(0)
        else:
            return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)
        return 0

    def menu(self):
        u, items, at = self.user32, self.items(), wintypes.POINT()
        menu = u.CreatePopupMenu()
        for n, item in enumerate(items, 1):
            if item:
                u.AppendMenuW(menu, 0x8 if item[2] else 0, n, item[1])
            else:
                u.AppendMenuW(menu, 0x800, 0, None)
        u.GetCursorPos(ctypes.byref(at))
        u.SetForegroundWindow(self.hwnd)   # otherwise a click elsewhere does not close the menu
        chosen = u.TrackPopupMenu(menu, 0x100 | 0x2, at.x, at.y, 0, self.hwnd, None)
        u.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        u.DestroyMenu(menu)
        if chosen:
            self.queue.put(("key", items[chosen - 1][0]))

    def close(self):
        """Without this the icon stays until the mouse passes over it."""
        if self.hwnd:
            self.user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self.join(2)
