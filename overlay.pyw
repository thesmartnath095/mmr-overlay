"""
Rocket League MMR overlay: a small window on top of the screen, fed by the game's log files.

It is an ordinary window. It does not attach to the game, read its memory, send it keys or
change its files, so it also needs the game in Borderless mode to be visible while playing.
"""
import ctypes
import os
import queue
import subprocess
import sys
import time
import tkinter as tk
import webbrowser
import winreg
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tkinter import messagebox, simpledialog

import hotkeys
import live
import tracker as t
import tray

POLL_MS = 2000
INTRO = 20   # seconds at most to show who was met before, ahead of the kickoff
ACTIONS = {   # what a shortcut can do, and its default
    "hide": ("Show or hide the overlay", "Ctrl+H"),
    "next": ("Next playlist", "Ctrl+G"),
    "profiles": ("Open the opponents' profiles", "Ctrl+Shift+G"),
}
BG, PANEL, LINE = "#0f1424", "#182038", "#2a3556"
TEXT, MUTED, WIN, LOSS, ACCENT = "#f2f5ff", "#97a3c6", "#4ade80", "#fb7185", "#7cc4ff"
FONT = "Segoe UI"
BAR = "#3987e5"
FIRE = "#ff9a3c"
ICON = Path(__file__).with_name("icon.ico")
SIGN = {"win": WIN, "loss": LOSS}


RUN_KEY, RUN_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "RL MMR overlay"


def starts_with_windows() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, RUN_NAME)[0])
    except OSError:
        return False


def start_with_windows(on: bool):
    """--quiet: wait for the game without showing anything."""
    app = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(__file__)]
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, " ".join(f'"{part}"' for part in app) + " --quiet")
        elif starts_with_windows():
            winreg.DeleteValue(key, RUN_NAME)


def signed(n):
    return "±0" if not n else f"{n:+}"


def tone(n):
    return MUTED if not n else WIN if n > 0 else LOSS


class App:
    def __init__(self, folder: Path, data: Path, wake=None, quiet=False):
        data.mkdir(parents=True, exist_ok=True)
        self.store = t.Store(data / "history.db")
        self.watcher = t.LogWatcher(folder)
        self.store.add(self.watcher.backlog() + self.watcher.poll())
        self.save_names()
        self.history = None
        self.peek = None        # playlist shown by Ctrl+G, until the next search or match
        self.message = ""
        self.menu_open = False
        self.shown, self.wake = True, wake   # wake: set when the app is opened a second time
        self.game, self.waiting = hotkeys.game_open(), quiet   # waiting: stay hidden until the game opens
        self.closed = False
        self.by_hand = None     # what Ctrl+H asked for, until the next match starts or ends
        self.moment = None
        self.met, self.met_in = [], ""   # opponents met before: (name, wins, losses), and in which match
        self.pos, self.box = None, (0, 0)
        self.live = live.LiveMatch()
        self.settings = live.settings_file(folder)
        self.feed_on = live.read_settings(self.settings)[0]
        self.inbox = queue.SimpleQueue()

        user32 = self.user32 = ctypes.WinDLL("user32")
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        front = user32.GetForegroundWindow()
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("RL MMR overlay")
        if ICON.exists():
            self.root.iconbitmap(default=str(ICON))   # also used by the dashboard
        self.ui = self.root.winfo_fpixels("1i") / 96   # Windows display scaling
        self.size = float(self.store.get("size", 1))
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True, "-alpha", 0)   # invisible until it is known whether to show it
        self.root.configure(bg=BG)
        self.canvas = tk.Canvas(self.root, bg=BG, highlightthickness=0)
        self.canvas.pack()
        self.canvas.bind("<Button-1>", self.grab)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.drop)
        self.canvas.bind("<Double-Button-1>", lambda _: self.open_history())
        self.canvas.bind("<Button-3>", self.menu)
        self.compute()
        self.draw()
        # Top right of the main screen until it is moved.
        corner = user32.GetSystemMetrics(0) - self.canvas.winfo_reqwidth() - 12
        x, y = int(self.store.get("x", corner)), int(self.store.get("y", 12))
        # Back on screen if a monitor was unplugged.
        left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        x = min(max(x, left), left + user32.GetSystemMetrics(78) - 60)
        y = min(max(y, top), top + user32.GetSystemMetrics(79) - 40)
        self.move(x, y)
        self.root.update_idletasks()
        self.list_in_alt_tab()
        self.root.deiconify()
        self.root.update()
        self.arrange()
        self.root.attributes("-alpha", float(self.store.get("alpha", 0.9)))
        # Tk takes the focus when it opens a window: give it back, to the game for example.
        if front and user32.GetForegroundWindow() != front:
            user32.SetForegroundWindow(ctypes.c_void_p(front))
        self.root.after(POLL_MS, self.tick)
        self.root.after(100, self.listen)
        live.LiveFeed(self.settings, self.inbox).start()
        self.hot = hotkeys.Hotkeys(self.keys(), self.inbox)
        self.hot.start()
        self.tray = tray.Tray(ICON, "RL MMR overlay", self.tray_items, self.inbox)
        self.tray.start()

    def tray_items(self):
        """Read from the tray's thread: nothing here may touch Tk or the history."""
        return [("hide", "Hide the overlay" if self.shown else "Show the overlay", False), ("dashboard", "Dashboard", False), None,
                ("startup", "Start with Windows", starts_with_windows()), None, ("quit", "Quit", False)]

    def quit(self):
        self.closed = True
        self.tray.close()
        self.root.destroy()

    def keys(self):
        return {action: self.store.get(f"key_{action}", default) for action, (_, default) in ACTIONS.items()}

    def save_names(self):
        known = self.store.names()
        for player, name in self.watcher.names.items():
            if player not in known:
                self.store.name(player, name)

    def list_in_alt_tab(self):
        """In Alt+Tab and the taskbar like any window, but a click on it leaves the game in front."""
        user32 = self.user32
        user32.GetParent.restype = ctypes.c_void_p
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        self.hwnd = user32.GetParent(self.root.winfo_id())
        noactivate, appwindow, toolwindow, exstyle = 0x08000000, 0x00040000, 0x00000080, -20
        user32.SetWindowLongPtrW(self.hwnd, exstyle, user32.GetWindowLongPtrW(self.hwnd, exstyle) & ~toolwindow | appwindow | noactivate)

    def show(self, on):
        """Straight through Windows: Tk would take the focus from the game."""
        self.shown = on
        self.user32.ShowWindow(ctypes.c_void_p(self.hwnd), 4 if on else 0)   # show without activating, hide

    def playing(self):
        """In a match right now? The live feed knows at once, the log a little later."""
        if not self.feed_on:
            return self.watcher.parser.playing
        return self.live.playing and not self.intro()

    def intro(self):
        """Before the first kickoff, against someone met before."""
        return bool(self.met) and self.live.playing and not self.live.started and time.monotonic() - self.live.since < INTRO

    def wanted(self):
        if self.by_hand is not None:
            return self.by_hand
        if self.store.get("when", "between") == "always":
            return True
        return not self.moment[1] if self.game else not self.waiting

    def arrange(self):
        """Show between matches, hide during them. Ctrl+H holds until the next match starts or ends."""
        moment = self.game, self.playing(), self.live.playing
        if moment != self.moment:
            if self.moment and self.store.get("when", "between") != "always":
                self.by_hand = None
            self.moment = moment
            self.draw()
        if self.game:
            self.waiting = True   # once the game closes, wait for the next time
        if self.wanted() != self.shown and not self.menu_open:
            self.show(self.wanted())

    def by_shortcut(self, on):
        self.by_hand = on
        self.arrange()

    def screen(self, x, y):
        """Edges of the monitor at this point."""
        class Info(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("all", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]
        info = Info(size=ctypes.sizeof(Info))
        self.user32.MonitorFromPoint.restype = ctypes.c_void_p
        monitor = self.user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)
        self.user32.GetMonitorInfoW(ctypes.c_void_p(monitor), ctypes.byref(info))
        return info.all

    def move(self, x, y):
        self.pos = x, y
        self.root.geometry(f"+{x}+{y}")

    def fit(self, w, h):
        """Resize, keeping the corner closest to the corner of the screen where it is."""
        (old_w, old_h), self.box = self.box, (w, h)
        self.canvas.configure(width=w, height=h)
        if self.pos and (old_w, old_h) != (w, h):
            x, y = self.pos
            mid_x, mid_y = x + old_w // 2, y + old_h // 2
            edges = self.screen(mid_x, mid_y)
            self.move(x + old_w - w if mid_x > (edges.left + edges.right) / 2 else x,
                      y + old_h - h if mid_y > (edges.top + edges.bottom) / 2 else y)
            self.drop()

    # Data

    def compute(self):
        self.events = self.store.events()
        accounts = t.accounts(self.events)
        self.account = accounts[0] if accounts else "?"
        self.matches = t.build_matches(self.events, self.account)
        self.ratings = t.current_ratings(self.events, self.account)
        played = [m for m in self.matches if m.result != "unplayed"]
        searched = [e for e in self.events if e.kind == "rating" and e.account == self.account]
        latest = max([*played, *searched], key=lambda e: e.at, default=None)
        pinned = self.store.get("playlist", "auto")
        self.playlist = self.peek or (t.one_casual(int(pinned)) if pinned != "auto" else latest.playlist if latest else None)
        self.clock = self.read_clock()
        self.session = [m for m in self.today if m.playlist == self.playlist]

    def read_clock(self):
        """Start of the session and time played: both can change without anything new in the log."""
        now = datetime.now(timezone.utc)
        since = t.session_start(now, self.store.resets())
        self.today = [m for m in self.matches if m.at >= since]
        return since, t.duration(t.played_time(self.today, now))

    def new_session(self):
        self.store.add_reset(datetime.now(timezone.utc))
        self.update()

    def tick(self):
        try:
            new = self.watcher.poll()
            self.save_names()
            self.game = hotkeys.game_open()
            self.feed_on = live.read_settings(self.settings)[0]
            self.arrange()
            if self.store.add(new):
                if any(e.kind in ("rating", "join") for e in new):
                    self.peek = None
                self.update()
            elif self.clock != self.read_clock():
                self.update()
            if self.shown and not self.menu_open:   # it would cover its own menu
                self.root.attributes("-topmost", True)
        finally:
            self.root.after(POLL_MS, self.tick)

    def update(self):
        self.compute()
        self.draw()
        if self.history and self.history.winfo_exists():
            self.history.refresh()

    # Shortcuts and live feed

    def listen(self):
        try:
            if self.wake and ctypes.windll.kernel32.WaitForSingleObject(ctypes.c_void_p(self.wake), 0) == 0:
                self.by_shortcut(True)
            while not self.inbox.empty():
                kind, what = self.inbox.get()
                if kind == "live":
                    self.on_live(what)
                elif kind == "taken":
                    self.say(f"{what} is used by another app")
                elif what == "hide":
                    self.by_shortcut(not self.shown)
                elif what == "dashboard":
                    self.open_history()
                elif what == "startup":
                    start_with_windows(not starts_with_windows())
                elif what == "quit":
                    self.quit()
                    return
                elif what == "next":
                    self.next_playlist()
                else:
                    self.open_profiles()
        finally:
            if not self.closed:
                self.root.after(100, self.listen)

    def say(self, text):
        self.message = text
        self.draw()
        self.root.after(4000, self.quiet, text)

    def quiet(self, text):
        if self.message == text:
            self.message = ""
            self.draw()

    def next_playlist(self):
        self.peek = t.next_playlist(self.playlist)
        self.compute()
        self.draw()

    def open_profiles(self):
        """Public pages of the opponents, in the normal browser and only on request."""
        pages = [p.profile for p in self.live.side(self.watcher.parser.me, True) if p.profile]
        if not pages:
            self.say("no opponents to look up" if live.read_settings(self.settings)[0] else "live match info is off")
        for page in pages[:4]:
            webbrowser.open_new_tab(page)

    def on_live(self, message):
        me = self.watcher.parser.me
        change = self.live.feed(message, me)
        if self.live.guid != self.met_in:
            self.met, self.met_in = [], self.live.guid
        if change in ("win", "loss"):
            won = change == "win"
            self.store.meet(self.live.guid, [(p.id, opp) for opp in (True, False) for p in self.live.side(me, opp) if p.profile], won, datetime.now(timezone.utc))
            for p in self.live.side(me, True):
                if p.profile:
                    self.store.name(t.tag(p.id), p.name)
            self.store.add(self.watcher.poll())
            joins = [e for e in self.store.events() if e.kind == "join" and e.account == t.tag(me)]
            now = datetime.now(timezone.utc)
            if joins and joins[-1].playlist not in t.NOT_COUNTED and (now - joins[-1].at).total_seconds() < 3600:
                join = joins[-1]
                self.store.add([t.Event("result", now, value=1 if won else -1, account=t.tag(me), key="w" + join.key[1:])])
                if self.live.stats:
                    self.store.save_stats(join.key[1:], self.live.stats)
                mates = [p for p in self.live.side(me, False) if p.profile]
                for p in mates:
                    self.store.name(t.tag(p.id), p.name)
                if mates:
                    join.owner = ",".join(sorted(t.tag(p.id) for p in mates))
                    self.store.add([join])
            if self.live.left:
                self.live.clear()
            self.update()
        elif change:
            self.met = [(p.name, *record) for p in self.live.side(me, True)[:4] if p.profile and any(record := self.store.record_against(p.id))]
            self.draw()
        if self.moment and (self.playing(), self.live.playing) != self.moment[1:]:
            self.arrange()

    def turn_on_live(self):
        running = "RocketLeague.exe" in subprocess.run(["tasklist", "/FI", "IMAGENAME eq RocketLeague.exe"], capture_output=True, text=True, creationflags=0x08000000).stdout
        if running:
            messagebox.showinfo("Live match info", "Close Rocket League first, then try again.")
            return
        if messagebox.askokcancel("Live match info", "This turns on Rocket League's official Stats API, so the overlay can show opponents and instant results.\n\n"
                                  f"It changes one setting (PacketSendRate from 0 to 2) in:\n{self.settings}\n\nA copy of the file is kept next to it."):
            try:
                live.turn_on(self.settings)
                messagebox.showinfo("Live match info", "Done. Start Rocket League.")
            except (OSError, ValueError) as e:
                messagebox.showerror("Live match info", f"Nothing was changed: {e}")

    # Overlay

    def draw(self):
        if self.store.get("mini", "1") == "1":
            self.draw_mini()
            return
        c, k = self.canvas, self.ui * self.size
        px = lambda n: round(n * k)
        font = lambda n, bold=False: (FONT, -px(n), "bold" if bold else "normal")
        opponents = self.live.side(self.watcher.parser.me, True)[:4]
        w, h = 236, 104 + (30 + 20 * len(opponents) if opponents else 0)
        c.delete("all")
        bottom = px(h)
        reminder = self.reminder()
        if reminder:
            c.create_line(px(12), px(h), px(w - 12), px(h), fill=LINE)
            item = c.create_text(px(12), px(h + 9), text=reminder, fill=TEXT, font=font(13), anchor="nw", width=px(w - 24))
            bottom = c.bbox(item)[3] + px(9)
        self.fit(px(w), bottom)
        c.create_rectangle(0, 0, px(w) - 1, bottom - 1, outline=LINE)
        if self.playlist is None:
            c.create_text(px(w / 2), px(52), text="Queue for a match\nto see your MMR", fill=MUTED, font=font(14), justify="center")
            return
        s = t.summary(self.session)
        rating = self.ratings.get(self.playlist)
        shown_mmr, delta, about = self.rating_text()
        name = c.create_text(px(12), px(17), text=t.playlist_name(self.playlist), fill=MUTED, font=font(13, True), anchor="w")
        if self.today:
            c.create_text(c.bbox(name)[2] + px(7), px(18), text=self.clock[1], fill=MUTED, font=font(10), anchor="w")
        x = px(w - 12)
        for text, color in ((f"{s['losses']}L", LOSS), (f"{s['wins']}W", WIN)):
            item = c.create_text(x, px(17), text=text, fill=color, font=font(14, True), anchor="e")
            x = c.bbox(item)[0] - px(5)
        mmr = c.create_text(px(12), px(49), text=shown_mmr, fill=TEXT, font=font(34, True), anchor="w")
        best = t.peak(self.events, self.account, self.playlist)
        if best is not None:
            c.create_text(c.bbox(mmr)[2] + px(5), px(58), text=f"peak {best}", fill=ACCENT if best == t.to_mmr(rating.value) else MUTED, font=font(10), anchor="w")
        c.create_text(px(w - 12), px(44), text="" if delta is None else signed(delta), fill=tone(delta), font=font(20, True), anchor="e")
        c.create_text(px(w - 12), px(61), text="" if delta is None else "this session", fill=MUTED, font=font(10), anchor="e")
        # Last results: wins sit high and losses low, so they read without colour too.
        recent = [m for m in self.session if m.result in SIGN][-10:]
        for i, m in enumerate(recent):
            top = 78 if m.result == "win" else 86
            c.create_rectangle(px(12 + i * 11), px(top), px(20 + i * 11), px(top + 9), fill=SIGN[m.result], width=0)
        note = self.message or ("result at next search" if s["pending"] else f"{s['streak']}{'W' if s['streak_kind'] == 'win' else 'L'} streak" if s["streak"] >= 2 else about)
        c.create_text(px(w - 12), px(87), text=note, fill=MUTED, font=font(10), anchor="e")
        if not opponents:
            return
        c.create_line(px(12), px(104), px(w - 12), px(104), fill=LINE)
        c.create_text(px(12), px(117), text="Opponents", fill=MUTED, font=font(11, True), anchor="w")
        c.create_text(px(w - 12), px(117), text=f"ranks: {self.keys()['profiles']}", fill=MUTED, font=font(10), anchor="e")
        for i, p in enumerate(opponents):
            y = 137 + 20 * i
            won, lost = self.store.record_against(p.id) if p.profile else (0, 0)
            met = c.create_text(px(w - 12), px(y), text=f"met: {won}W {lost}L" if won + lost else "", fill=ACCENT, font=font(11, True), anchor="e")
            room, name = (c.bbox(met) or (px(w - 12),))[0] - px(20), p.name
            item = c.create_text(px(12), px(y), text=name, fill=TEXT, font=font(13), anchor="w")
            while name and c.bbox(item)[2] > room:
                name = name[:-1]
                c.itemconfigure(item, text=name + "...")

    def rating_text(self):
        """(MMR, change over the session, note): "~" marks an estimate, "?" a rating too old to tell."""
        guess, gained = t.estimate(self.events, self.account, self.matches, self.playlist, self.session)
        if not guess:
            return "...", 0, ""
        delta = t.session_change(self.events, self.account, self.session, self.playlist) + gained
        if not guess.usable:
            return f"{guess.mmr - guess.gain}?", None, "old MMR, search to update"
        return f"{'~' if guess.told else ''}{guess.mmr}", delta, "estimate" if guess.told else ""

    def draw_mini(self):
        """One line: MMR, change, wins and losses, streak. As wide as its content."""
        c, k = self.canvas, self.ui * self.size
        px = lambda n: round(n * k)
        c.delete("all")
        x, mid, high = px(11), px(16), px(32)

        def put(text, color, size, gap, bold=True):
            nonlocal x
            item = c.create_text(x, mid, text=text, fill=color, font=(FONT, -px(size), "bold" if bold else "normal"), anchor="w")
            x = c.bbox(item)[2] + px(gap)
            return item

        if self.message or self.playlist is None:
            put(self.message or "Queue to see your MMR", MUTED, 12, 0, False)
        else:
            mmr, delta, _ = self.rating_text()
            s = t.summary(self.session)
            put(t.short_name(self.playlist), MUTED, 12, 7, False)
            put(mmr, TEXT, 18, 7)
            if delta is not None and self.session:
                put(signed(delta), tone(delta), 13, 11)
            if s["wins"] + s["losses"]:
                put(f"{s['wins']}W", WIN, 12, 4)
                put(f"{s['losses']}L", LOSS, 12, 9)
            if s["streak"] >= 2 and s["streak_kind"] == "win":
                self.flame(x, px(7), px(13), px(17))
                x += px(16)
                put(f"{s['streak']}W", FIRE, 13, 6)
            elif s["streak"] >= 2:
                put(f"{s['streak']}L streak", MUTED, 12, 6, False)
        w = x + px(4)
        if self.intro():
            for name, won, lost in self.met:
                x, mid, high = px(11), high + px(8), high + px(20)
                put("vs", MUTED, 11, 5, False)
                put(name if len(name) <= 18 else name[:17] + "...", TEXT, 12, 9)
                put(f"{won}W", WIN, 12, 4)
                put(f"{lost}L", LOSS, 12, 9)
                w = max(w, x)
        self.fit(w, high)
        c.create_rectangle(0, 0, w - 1, high - 1, outline=LINE)

    def flame(self, x, y, w, h):
        """Drawn, because Tk shows the emoji without its colours."""
        for color, size, shape in ((FIRE, 1, ((50, 0), (60, 24), (88, 48), (92, 72), (74, 96), (50, 100), (26, 96), (8, 72), (14, 44), (30, 52), (34, 22))),
                                   ("#ffd75e", 1, ((52, 46), (66, 66), (68, 82), (50, 96), (34, 84), (36, 68)))):
            self.canvas.create_polygon([(x + px * w / 100, y + py * h / 100) for px, py in shape], fill=color, smooth=True)

    def reminder(self) -> str:
        """What the player wrote to keep in mind, short enough to stay out of the way."""
        if self.store.get("note_on", "1") != "1":
            return ""
        lines = [line.strip() for line in self.store.get("note", "").splitlines() if line.strip()][:6]
        text = "\n".join(lines)
        return text if len(text) <= 240 else text[:240].rstrip() + "..."

    def grab(self, e):
        self.offset = e.x, e.y

    def drag(self, e):
        edges, near = self.screen(e.x_root, e.y_root), round(16 * self.ui)
        self.move(t.snap(e.x_root - self.offset[0], self.box[0], edges.left, edges.right, near),
                  t.snap(e.y_root - self.offset[1], self.box[1], edges.top, edges.bottom, near))

    def drop(self, _=None):
        self.store.set("x", self.pos[0])
        self.store.set("y", self.pos[1])

    def option(self, name, value):
        self.store.set(name, value)
        self.peek = None
        if name == "when":
            self.by_hand = None
        self.size = float(self.store.get("size", 1))
        self.root.attributes("-alpha", float(self.store.get("alpha", 0.9)))
        self.compute()
        self.draw()

    def menu(self, e):
        style = dict(tearoff=0, bg=PANEL, fg=TEXT, activebackground=LINE, activeforeground=TEXT, font=(FONT, 10))
        m = tk.Menu(self.root, **style)
        m.add_command(label="Dashboard", command=self.open_history)
        m.add_command(label="Notes", command=lambda: self.open_history("Notes"))
        m.add_command(label="Start a new session", command=self.new_session)
        keys, mini = self.keys(), self.store.get("mini", "1") == "1"
        m.add_command(label="Next playlist", accelerator=keys["next"], command=self.next_playlist)
        m.add_command(label="Hide", accelerator=keys["hide"], command=lambda: self.by_shortcut(False))
        m.add_command(label="Detailed view" if mini else "Compact view", command=lambda: self.option("mini", int(not mini)))
        m.add_command(label="Change shortcuts", command=lambda: self.open_history("Shortcuts"))
        if live.read_settings(self.settings)[0]:
            m.add_command(label="Open opponents' ranks", accelerator=keys["profiles"], command=self.open_profiles)
        else:
            m.add_command(label="Turn on live match info...", command=self.turn_on_live)
        m.add_separator()

        def choices(label, name, default, values):
            sub = tk.Menu(m, **style)
            now = self.store.get(name, default)
            for text, value in values:
                sub.add_command(label=("•  " if str(value) == now else "    ") + text, command=lambda v=value: self.option(name, v))
            m.add_cascade(label=label, menu=sub)

        choices("Playlist", "playlist", "auto", [("Follow what I play", "auto")] + [(t.playlist_name(p), p) for p in t.MAIN])
        choices("Show it", "when", "between", [("Between matches", "between"), ("Always", "always")])
        choices("Size", "size", "1", [("Small", 0.8), ("Normal", 1), ("Large", 1.3)])
        choices("Opacity", "alpha", "0.9", [("60%", 0.6), ("75%", 0.75), ("90%", 0.9), ("100%", 1)])
        m.add_separator()
        auto = starts_with_windows()
        m.add_command(label=("•  " if auto else "    ") + "Start with Windows", command=lambda: start_with_windows(not auto))
        m.add_command(label="Quit", command=self.quit)
        self.menu_open = True
        try:
            m.tk_popup(e.x_root, e.y_root)   # returns once the menu is closed
        finally:
            self.menu_open = False

    def open_history(self, page=None):
        if self.history and self.history.winfo_exists():
            self.history.lift()
        else:
            self.history = Dashboard(self)
        if page:
            self.history.open(page)


class Dashboard(tk.Toplevel):
    """Pages that each fit on one screen."""
    W, H, TABS = 980, 600, 44
    PAGES = ("MMR", "Stats", "Sessions", "Teammates", "Opponents", "Notes", "Shortcuts")

    def __init__(self, app: App):
        super().__init__(app.root, bg=BG)
        self.app, self.k = app, app.ui
        self.title("RL dashboard")
        self.resizable(False, False)
        self.account, self.playlist = app.account, app.playlist
        self.page, self.only = "MMR", None   # only: playlist shown on Stats and Teammates, None for all
        self.saving = None
        self.skip = 0                        # newer sessions left out, on Sessions
        self.capturing, self.hint = None, ""   # action waiting for its new shortcut
        self.tabs = tk.Canvas(self, width=self.px(self.W), height=self.px(self.TABS), bg=PANEL, highlightthickness=0)
        self.tabs.pack()
        self.canvas = tk.Canvas(self, width=self.px(self.W), height=self.px(self.H), bg=BG, highlightthickness=0)
        self.canvas.pack()
        self.canvas.bind("<Motion>", self.hover)
        self.canvas.bind("<Leave>", lambda _: self.canvas.delete("hover"))
        self.editor = tk.Text(self.canvas, bg=PANEL, fg=TEXT, insertbackground=TEXT, relief="flat", wrap="word", undo=True,
                              font=(FONT, -self.px(17)), padx=self.px(16), pady=self.px(14), highlightthickness=0)
        self.editor.insert("1.0", app.store.get("note", ""))
        self.editor.bind("<KeyRelease>", self.typed)
        self.search = tk.Entry(self.canvas, bg=PANEL, fg=TEXT, insertbackground=TEXT, relief="flat", font=(FONT, -self.px(15)), highlightthickness=0)
        self.search.bind("<KeyRelease>", lambda _: self.refresh())
        self.bind("<Escape>", lambda _: self.capture(None) if self.capturing else self.destroy())
        self.bind("<KeyPress>", self.pressed)
        self.bind("<FocusOut>", lambda e: self.capture(None) if self.capturing and e.widget is self else None)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.refresh()

    def destroy(self):
        self.save_note()
        self.app.hot.paused = False
        super().destroy()

    def open(self, page):
        self.page, self.skip = page, 0
        self.capture(None)
        if page == "Notes":
            self.editor.focus_force()

    def draw_tabs(self, names):
        c = self.tabs
        c.delete("all")
        x = 20
        for page in self.PAGES:
            on = page == self.page
            item = c.create_text(self.px(x), self.px(22), text=page, anchor="w", fill=TEXT if on else MUTED, font=(FONT, -self.px(15), "bold"), tags=page)
            right = c.bbox(item)[2] / self.k
            if on:
                c.create_rectangle(self.px(x), self.px(41), self.px(right), self.px(44), fill=ACCENT, width=0)
            c.tag_bind(page, "<Button-1>", lambda _, p=page: self.open(p))
            x = right + 28
        name = names.get(self.account)
        if name:
            c.create_text(self.px(self.W - 20), self.px(22), text="My Tracker page", anchor="e", fill=ACCENT, font=(FONT, -self.px(13), "bold"), tags="site")
            c.tag_bind("site", "<Button-1>", lambda _: webbrowser.open_new_tab(live.Player("Epic|me", name, 0).profile))
        c.tag_bind("all", "<Enter>", lambda _: c.configure(cursor="hand2"))
        c.tag_bind("all", "<Leave>", lambda _: c.configure(cursor=""))

    def px(self, n):
        return round(n * self.k)

    def text(self, x, y, text, size=13, color=TEXT, bold=False, anchor="w", **kw):
        return self.canvas.create_text(self.px(x), self.px(y), text=text, fill=color, anchor=anchor,
                                       font=(FONT, -self.px(size), "bold" if bold else "normal"), **kw)

    def box(self, x1, y1, x2, y2, fill=PANEL, **kw):
        return self.canvas.create_rectangle(*map(self.px, (x1, y1, x2, y2)), fill=fill, width=0, **kw)

    def button(self, x, label, selected, action):
        tag = f"b{x:.0f}"   # no spaces: Tk would read several tags
        item = self.text(x + 11, 31, label, 13, BG if selected else TEXT, True, tags=tag)
        right = self.canvas.bbox(item)[2] / self.k + 11
        self.canvas.tag_lower(self.box(x, 16, right, 46, ACCENT if selected else PANEL, tags=tag))
        self.canvas.tag_bind(tag, "<Button-1>", lambda _: action())
        self.canvas.tag_bind(tag, "<Enter>", lambda _: self.canvas.configure(cursor="hand2"))
        self.canvas.tag_bind(tag, "<Leave>", lambda _: self.canvas.configure(cursor=""))
        return right + 7

    def show(self, **what):
        for name, value in what.items():
            setattr(self, name, value)
        self.refresh()

    def refresh(self):
        a = self.app
        self.canvas.delete("all")
        self.points, self.tips = [], []
        names = a.store.names()
        self.draw_tabs(names)
        if self.page == "Notes":
            self.search.place_forget()
            self.notes()
            return
        self.editor.place_forget()
        if self.page == "Opponents":
            self.opponents()
            return
        self.search.place_forget()
        if self.page == "Shortcuts":
            self.shortcuts()
            return
        accounts = t.accounts(a.events)
        ratings = t.current_ratings(a.events, self.account)
        matches = t.build_matches(a.events, self.account)
        if self.page == "Sessions":
            self.sessions(matches)
            self.account_button(accounts, names)
            return
        matches = [m for m in matches if m.playlist in t.MAIN]   # no extra modes here
        if self.playlist not in t.MAIN:
            self.playlist = next((p for p in t.MAIN if p in ratings), t.MAIN[0])
        everything = self.page != "MMR"
        chosen = self.only if everything else self.playlist
        x = 20
        if everything:
            x = self.button(x, "All", chosen is None, lambda: self.show(only=None))
        for p in t.MAIN:
            x = self.button(x, t.playlist_name(p), p == chosen, lambda p=p: self.show(only=p) if everything else self.show(playlist=p))
        self.account_button(accounts, names)
        if everything:
            mine = [m for m in matches if chosen is None or m.playlist == chosen]
            self.stats(mine) if self.page == "Stats" else self.teammates(mine, names)
            return

        number, since = t.season(a.events)
        mine = [m for m in matches if m.playlist == self.playlist and m.result != "unplayed" and m.at >= since]
        own = [e for e in a.events if e.kind == "rating" and e.owner == "me" and e.account == self.account and e.playlist == self.playlist and e.at >= since]
        if not own:
            self.text(self.W / 2, self.H / 2 - 14, f"No {t.playlist_name(self.playlist)} MMR yet in season {number}.", 16, MUTED, anchor="center")
            self.text(self.W / 2, self.H / 2 + 14, "It appears when you start a search in this mode yourself.", 13, MUTED, anchor="center")
            return
        values = [t.to_mmr(e.value) for e in own]
        s = t.summary(mine)
        change = values[-1] - values[0]
        tiles = [
            ("MMR now", str(values[-1]), TEXT), (f"Change, season {number}", signed(change), tone(change)),
            (f"Best, season {number}", str(max(values)), TEXT), (f"Won and lost, season {number}", f"{s['wins']} - {s['losses']}", TEXT),
            (f"Win rate, season {number}", f"{s['rate']}%" if s["rate"] is not None else "...", TEXT),
        ]
        w = (self.W - 40 - 4 * 12) / 5
        for i, (label, value, color) in enumerate(tiles):
            left = 20 + i * (w + 12)
            self.box(left, 62, left + w, 134)
            self.text(left + 14, 81, label, 12, MUTED)
            self.text(left + 14, 110, value, 25, color, True)
        self.chart(own, values)
        self.recent(mine, s)

    def account_button(self, accounts, names):
        if len(accounts) > 1:
            n = accounts.index(self.account)
            other = accounts[(n + 1) % len(accounts)]
            name = names.get(self.account, f"Account {n + 1}")[:14]
            right = self.button(0, name, False, lambda: self.show(account=other, only=None, skip=0)) - 7
            self.canvas.move("b0", self.px(self.W - 20 - right), 0)

    def sessions(self, matches):
        a, now, rows = self.app, datetime.now(timezone.utc), 13
        resets, main = a.store.resets(), t.MAIN
        every = [s for s in reversed(t.sessions(matches, resets)) if any(m.playlist in main for m in s)]
        x = self.button(20, "Start a new session", False, a.new_session)
        if self.skip:
            x = self.button(x, "Newer", False, lambda: self.show(skip=self.skip - rows))
        if len(every) > self.skip + rows:
            self.button(x, "Older", False, lambda: self.show(skip=self.skip + rows))
        self.box(20, 62, 960, 580)
        if not every:
            self.text(self.W / 2, self.H / 2, "No session yet.", 16, MUTED, anchor="center")
            return
        for x, label in ((36, "Session"), (170, "From and to"), (300, "Played"), (380, "Won and lost"), (490, "Win rate"), (580, "MMR change")):
            self.text(x, 82, label, 11, MUTED)
        clock = lambda at: at.astimezone().strftime("%H:%M")
        for i, session in enumerate(every[self.skip:self.skip + rows]):
            y, first = 112 + i * 35, session[0].at
            current = first >= t.session_start(now, resets)
            self.canvas.create_line(*map(self.px, (36, y - 17, 944, y - 17)), fill=LINE)
            played = [m for m in session if m.playlist in main]
            s = t.summary(played)
            self.text(36, y, "Now" if current else f"{first.astimezone() - timedelta(hours=t.DAY_STARTS):%a %d %b}", 14, ACCENT if current else TEXT, True)
            self.text(170, y, f"{clock(first)} to {clock(session[-1].at)}", 12, MUTED)
            self.text(300, y, t.duration(t.played_time(session, now)), 13)
            self.text(380, y, f"{s['wins']} - {s['losses']}", 14, TEXT, True)
            self.text(490, y, f"{s['rate']}%" if s["rate"] is not None else "...", 13)
            x = 580
            for p in main:
                if any(m.playlist == p for m in played) and x < 880:
                    change = t.session_change(a.events, self.account, session, p)
                    for word, color, gap in ((t.short_name(p), MUTED, 5), (signed(change), tone(change), 16)):
                        x = self.canvas.bbox(self.text(x, y, word, 13, color, color != MUTED))[2] / self.k + gap

    # Shortcuts

    def capture(self, action):
        """Wait for the keys of this action. The current shortcuts are off meanwhile."""
        self.capturing, self.hint = action, ""
        self.app.hot.paused = bool(action)
        if action:
            self.focus_force()
        self.refresh()

    def pressed(self, e):
        shortcut = hotkeys.combo(e.state, e.keycode) if self.capturing else None
        if not shortcut:
            return
        a = self.app
        if shortcut in [k for action, k in a.keys().items() if action != self.capturing]:
            self.hint = f"{shortcut} is already used here"
            self.refresh()
            return
        a.store.set(f"key_{self.capturing}", shortcut)
        a.hot.keys = a.keys()
        self.capture(None)
        a.draw()

    def shortcuts(self):
        self.text(20, 31, "Click a shortcut, then press the new keys", 13, MUTED)
        self.box(20, 62, 960, 62 + 56 * len(ACTIONS))
        for i, (action, shortcut) in enumerate(self.app.keys().items()):
            y, waiting = 90 + 56 * i, action == self.capturing
            self.text(40, y, ACTIONS[action][0], 15)
            self.box(700, y - 17, 940, y + 17, ACCENT if waiting else LINE, tags=action)
            self.text(820, y, "Press the keys..." if waiting else shortcut, 14, BG if waiting else TEXT, True, "center", tags=action)
            self.canvas.tag_bind(action, "<Button-1>", lambda _, x=action: self.capture(x))
            self.canvas.tag_bind(action, "<Enter>", lambda _: self.canvas.configure(cursor="hand2"))
            self.canvas.tag_bind(action, "<Leave>", lambda _: self.canvas.configure(cursor=""))
        below = 62 + 56 * len(ACTIONS) + 24
        self.text(20, below, self.hint or "Ctrl or Alt with a letter or a number, or a key like F5 or Home. Escape cancels.", 13, LOSS if self.hint else MUTED)
        self.text(20, below + 24, "They work while Rocket League or the overlay is in front. If you hid the overlay, opening the app again also shows it.", 13, MUTED)

    def chart(self, own, values):
        self.box(20, 148, 640, 580)
        self.text(36, 169, "MMR over time", 13, MUTED, True)
        # One point per change, so searching again without playing does not stretch the curve.
        points = [(e, v) for i, (e, v) in enumerate(zip(own, values)) if i == 0 or e.value != own[i - 1].value]
        lo, hi = min(values), max(values)
        step = next(n for n in (5, 10, 20, 25, 50, 100, 200, 500, 1000) if (hi - lo) / n <= 5)
        lo, hi = lo // step * step, (hi // step + 1) * step
        x1, y1, x2, y2 = 84, 196, 618, 540
        ypos = lambda v: y2 - (v - lo) / (hi - lo) * (y2 - y1)
        for v in range(lo, hi + 1, step):
            self.canvas.create_line(*map(self.px, (x1, ypos(v), x2, ypos(v))), fill=LINE)
            self.text(x1 - 10, ypos(v), str(v), 11, MUTED, anchor="e")
        for i, (e, v) in enumerate(points):
            self.points.append((x1 + (i / (len(points) - 1) if len(points) > 1 else 0.5) * (x2 - x1), ypos(v), e, v))
        if len(points) > 1:
            self.canvas.create_line(*[self.px(n) for p in self.points for n in p[:2]], fill=ACCENT, width=self.px(2))
        x, y, *_ = self.points[-1]
        self.canvas.create_oval(*map(self.px, (x - 4, y - 4, x + 4, y + 4)), fill=ACCENT, outline=BG, width=self.px(2))
        day = lambda e: e.at.astimezone().strftime("%d %b")
        self.text(x1, 560, day(points[0][0]), 11, MUTED)
        self.text(x2, 560, day(points[-1][0]), 11, MUTED, anchor="e")

    # Stats and teammates

    def panel(self, x1, y1, x2, y2, title, legend=False):
        self.box(x1, y1, x2, y2)
        self.text(x1 + 16, y1 + 21, title, 13, MUTED, True)
        if legend:
            for label, color, x in (("wins", WIN, x2 - 112), ("losses", LOSS, x2 - 62)):
                self.box(x - 13, y1 + 17, x - 5, y1 + 25, color)
                self.text(x, y1 + 21, label, 11, MUTED)

    def tip(self, x1, y1, x2, y2, text):
        self.tips.append((x1, y1, x2, y2, text))

    def stats(self, matches):
        done = [m for m in matches if m.result in SIGN]
        if not done:
            self.text(self.W / 2, self.H / 2, "No finished match here yet.", 16, MUTED, anchor="center")
            return
        # Wins above the line, losses below: readable without telling the colors apart.
        self.panel(20, 62, 484, 314, "Wins and losses by day", True)
        days = t.by_day(matches, 14)
        most = max(max(w, l) for _, w, l in days)
        slot, unit, zero = 432 / len(days), 76 / most, 190
        for i, (day, w, l) in enumerate(days):
            mid = 36 + slot * (i + 0.5)
            half = min(11, slot * 0.36)
            if w:
                self.box(mid - half, zero - 1 - w * unit, mid + half, zero - 1, WIN)
                self.text(mid, zero - 9 - w * unit, str(w), 11, TEXT, anchor="center")
            if l:
                self.box(mid - half, zero + 1, mid + half, zero + 1 + l * unit, LOSS)
                self.text(mid, zero + 9 + l * unit, str(l), 11, TEXT, anchor="center")
            if len(days) <= 8 or i % 2 == (len(days) - 1) % 2:
                self.text(mid, 298, f"{day.day} {day:%b}", 11, MUTED, anchor="center")
            self.tip(mid - slot / 2, 90, mid + slot / 2, 290, f"{day.day} {day:%b}: {w} won, {l} lost")
        self.canvas.create_line(*map(self.px, (36, zero, 468, zero)), fill=MUTED)

        self.panel(496, 62, 960, 314, "Win rate by time of day")
        base, tall = 278, 160
        half_y = base - tall / 2
        slots = t.by_hour(matches)
        for i, (hour, w, l) in enumerate(slots):
            x = 512 + i * 49
            self.text(x + 24, 296, f"{hour}h", 11, MUTED, anchor="center")
            if w + l == 0:
                continue
            rate = w / (w + l)
            # Few matches say little: shown, but dimmed.
            self.box(x + 13, base - max(2, rate * tall), x + 35, base, BAR if w + l >= 5 else LINE)
            self.text(x + 24, base - max(2, rate * tall) - 10, f"{100 * rate:.0f}%", 11, TEXT, anchor="center")
            self.tip(x, 90, x + 49, base, f"{hour}h to {hour + 3}h: {w} won, {l} lost")
        self.canvas.create_line(*map(self.px, (512, base, 904, base)), fill=MUTED)
        self.canvas.create_line(*map(self.px, (512, half_y, 904, half_y)), fill=MUTED, dash=(6, 4))
        self.text(910, half_y, "50%", 11, MUTED)

        self.panel(20, 326, 484, 580, "Score, last matches", True)
        scored = [m for m in done if m.score is not None][-24:]
        if scored:
            top = max(max(m.score for m in scored), 1)
            slot, base, tall = 432 / len(scored), 552, 170
            for i, m in enumerate(scored):
                x, high = 36 + i * slot, max(2, m.score / top * tall)
                self.box(x + 1, base - high, x + min(slot - 1, 23), base, SIGN[m.result])
                self.tip(x, 360, x + slot, base, f"{m.score} points, {'won' if m.result == 'win' else 'lost'}, {m.at.astimezone():%d %b %H:%M}")
            mean = sum(m.score for m in scored) / len(scored)
            y = base - mean / top * tall
            self.canvas.create_line(*map(self.px, (36, y, 468, y)), fill=MUTED, dash=(6, 4))
            self.canvas.create_line(*map(self.px, (36, base, 468, base)), fill=MUTED)
            self.text(36, 567, f"average {mean:.0f}", 11, MUTED)

        self.panel(496, 326, 960, 580, "Average per match")
        self.text(800, 347, "in wins", 11, MUTED, anchor="e")
        self.text(940, 347, "in losses", 11, MUTED, anchor="e")
        table = t.averages(matches, self.app.store.stats())
        for i, (name, row) in enumerate(table.items()):
            y = 378 + i * 30
            self.canvas.create_line(*map(self.px, (512, y - 15, 944, y - 15)), fill=LINE)
            self.text(512, y, name, 13)
            for x, result in ((800, "win"), (940, "loss")):
                v = row[result]
                self.text(x, y, "-" if v is None else f"{v:.0f}" if name == "Score" else f"{v:.1f}", 14, MUTED if v is None else TEXT, v is not None, "e")
        if all(v is None for name, row in table.items() if name != "Score" for v in row.values()):
            self.text(512, 565, "Goals, saves and the rest start with your next match.", 11, MUTED)

    def teammates(self, matches, names):
        self.panel(20, 62, 960, 580, "Win rate by teammate")
        rows = t.by_mate(matches, names)
        alone = next((r for r in rows if r[0] is None), None)
        mates = [r for r in rows if r[0] is not None][:11]
        shown = [*mates, *([alone] if alone else [])]
        if not mates:
            self.text(36, 566, "Teammates appear after 3 matches together, with live match info on.", 11, MUTED)
        x1, x2 = 250, 760
        half = (x1 + x2) / 2
        bottom = 100 + len(shown) * 38
        self.canvas.create_line(*map(self.px, (half, 92, half, bottom)), fill=MUTED, dash=(6, 4))
        self.text(half, 84, "50%", 11, MUTED, anchor="center")
        for i, (mate, w, l) in enumerate(shown):
            y, rate = 116 + i * 38, w / (w + l)
            if mate is None:
                self.text(36, y, "Everyone else", 14, MUTED)
            else:
                name = names[mate]
                item = self.text(36, y, name if len(name) <= 22 else name[:21] + "...", 14, TEXT, True, tags=f"m{mate}")
                self.canvas.tag_bind(f"m{mate}", "<Button-1>", lambda _, p=mate, n=name: self.rename(p, n))
                self.canvas.tag_bind(f"m{mate}", "<Enter>", lambda _: self.canvas.configure(cursor="hand2"))
                self.canvas.tag_bind(f"m{mate}", "<Leave>", lambda _: self.canvas.configure(cursor=""))
            self.box(x1, y - 9, x1 + max(2, rate * (x2 - x1)), y + 9, LINE if mate is None or w + l < 5 else BAR)
            self.text(x2 + 60, y, f"{100 * rate:.0f}%", 15, TEXT, True, "e")
            self.text(940, y, f"{w} won, {l} lost", 13, MUTED, anchor="e")
        if mates:
            self.text(36, 566, "Click a name to change it.", 11, MUTED)

    def opponents(self):
        """Own record against each player met, two columns, most met first."""
        self.text(20, 31, "Search", 13, MUTED, True)
        self.search.place(x=self.px(80), y=self.px(16), width=self.px(260), height=self.px(30))
        rows, high = self.app.store.opponents(self.search.get().strip()), 13
        self.text(self.W - 20, 31, f"{len(rows)} player{'s' if len(rows) != 1 else ''}", 12, MUTED, anchor="e")
        self.box(20, 62, 960, 580)
        if not rows:
            on = live.read_settings(self.app.settings)[0]
            self.text(self.W / 2, self.H / 2, "Nobody by that name." if self.search.get().strip() else "Opponents appear after your next match." if on
                      else "Turn on live match info to see who you play against.", 16, MUTED, anchor="center")
            return
        for side in range(2 if len(rows) > high else 1):
            x = 36 + side * 470
            self.text(x, 82, "Opponent", 12, MUTED, True)
            self.text(x + 290, 82, "Won / lost", 12, MUTED, True, "e")
            self.text(x + 430, 82, "Last met", 12, MUTED, True, "e")
        for i, (name, won, lost, at) in enumerate(rows[:2 * high]):
            x, y = 36 + i // high * 470, 112 + i % high * 35
            self.text(x, y, name if len(name) <= 22 else name[:21] + "...", 14, TEXT, True)
            self.text(x + 252, y, f"{won}W", 14, WIN, True, "e")
            self.text(x + 290, y, f"{lost}L", 14, LOSS, True, "e")
            self.text(x + 430, y, f"{at.astimezone():%d %b, %H:%M}" if at else "", 12, MUTED, anchor="e")
        if len(rows) > 2 * high:
            self.text(36, 568, f"The {2 * high} players you met the most. Search to find the others.", 11, MUTED)

    def rename(self, player, name):
        new = simpledialog.askstring("Teammate", "Name:", initialvalue=name, parent=self)
        if new and new.strip():
            self.app.store.name(player, new.strip()[:40], given=True)
            self.refresh()

    # Notes

    def notes(self):
        on = self.app.store.get("note_on", "1") == "1"
        self.button(20, "Shown on overlay" if on else "Hidden from overlay", on, lambda: self.show_note(not on))
        self.text(self.W - 20, 31, "The first 6 lines are shown", 12, MUTED, anchor="e")
        self.editor.place(x=self.px(20), y=self.px(62), width=self.px(self.W - 40), height=self.px(518))

    def show_note(self, on):
        self.app.store.set("note_on", int(on))
        self.app.draw()
        self.refresh()

    def typed(self, _):
        if self.saving:
            self.after_cancel(self.saving)
        self.saving = self.after(400, self.save_note)

    def save_note(self):
        if self.saving:
            self.after_cancel(self.saving)
            self.saving = None
            self.app.store.set("note", self.editor.get("1.0", "end").strip())
            self.app.draw()

    def hover(self, e):
        self.canvas.delete("hover")
        x, y = e.x / self.k, e.y / self.k
        for x1, y1, x2, y2, text in self.tips:
            if x1 <= x < x2 and y1 <= y <= y2:
                item = self.text(min(max(x, 110), self.W - 110), y1 - 1, text, 12, TEXT, True, "center", tags="hover")
                a, b, c, d = (n / self.k for n in self.canvas.bbox(item))
                self.box(a - 8, b - 4, c + 8, d + 4, LINE, tags="hover")
                self.canvas.tag_raise(item)
                return
        if not self.points or not (84 <= x <= 630 and 190 <= y <= 545):
            return
        px, py, event, v = min(self.points, key=lambda p: abs(p[0] - x))
        self.canvas.create_line(*map(self.px, (px, 196, px, 540)), fill=MUTED, tags="hover")
        self.canvas.create_oval(*map(self.px, (px - 4, py - 4, px + 4, py + 4)), fill=TEXT, width=0, tags="hover")
        side = "e" if px > 480 else "w"
        self.text(px + (-10 if side == "e" else 10), 206, f"{v}   {event.at.astimezone():%d %b, %H:%M}", 12, TEXT, True, side, tags="hover")

    def recent(self, mine, s):
        self.box(654, 148, self.W - 20, 580)
        self.text(670, 169, "Last matches", 13, MUTED, True)
        self.text(self.W - 36, 169, "score", 11, MUTED, anchor="e")
        names = {"win": ("Win", WIN), "loss": ("Loss", LOSS), "pending": ("Pending", MUTED), "unknown": ("Not sure", MUTED)}
        for i, m in enumerate(reversed(mine[-12:])):
            y = 199 + i * 29
            label, color = names[m.result]
            self.box(670, y - 9, 674, y + 9, color)
            self.text(684, y, label, 13, color, True)
            self.text(790, y, signed(m.delta) if m.delta is not None else "", 13, color, anchor="e")
            self.text(806, y, m.at.astimezone().strftime("%d %b  %H:%M"), 12, MUTED)
            self.text(self.W - 36, y, str(m.score) if m.score is not None else "", 13, anchor="e")
        if s["unsure"]:
            self.text(670, 562, f"{s['unsure']} not sure, left out of won and lost", 11, MUTED)


def main():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW(None, False, "RLMMROverlay")
    already = ctypes.get_last_error() == 183
    kernel32.CreateEventW.restype = ctypes.c_void_p
    wake = kernel32.CreateEventW(None, False, False, "RLMMROverlayShow")
    quiet = "--quiet" in sys.argv[1:]
    if already:   # show the one that runs, it may be hidden
        if quiet:
            return
        kernel32.SetEvent(ctypes.c_void_p(wake))
        return
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("RLMMROverlay")   # own taskbar icon, not Python's
    App(t.log_dir(), Path(os.environ["LOCALAPPDATA"]) / "RLMMROverlay", wake, quiet).root.mainloop()


if __name__ == "__main__":
    main()
