"""
Rocket League MMR overlay: a small window on top of the screen, fed by the game's log files.

It is an ordinary window. It does not attach to the game, read its memory, send it keys or
change its files, so it also needs the game in Borderless mode to be visible while playing.
"""
import ctypes
import os
import queue
import subprocess
import tkinter as tk
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from tkinter import messagebox, simpledialog

import hotkeys
import live
import tracker as t

POLL_MS = 2000
KEYS = {
    "Ctrl+G": (hotkeys.MOD_CONTROL, ord("G")),                             # next playlist
    "Ctrl+Shift+G": (hotkeys.MOD_CONTROL | hotkeys.MOD_SHIFT, ord("G")),   # opponents' profiles
}
BG, PANEL, LINE = "#0f1424", "#182038", "#2a3556"
TEXT, MUTED, WIN, LOSS, ACCENT = "#f2f5ff", "#97a3c6", "#4ade80", "#fb7185", "#7cc4ff"
FONT = "Segoe UI"
BAR = "#3987e5"
ICON = Path(__file__).with_name("icon.ico")
SIGN = {"win": WIN, "loss": LOSS}


def signed(n):
    return "±0" if not n else f"{n:+}"


def tone(n):
    return MUTED if not n else WIN if n > 0 else LOSS


class App:
    def __init__(self, folder: Path, data: Path):
        data.mkdir(parents=True, exist_ok=True)
        self.store = t.Store(data / "history.db")
        self.watcher = t.LogWatcher(folder)
        self.store.add(self.watcher.backlog() + self.watcher.poll())
        self.save_names()
        self.history = None
        self.peek = None        # playlist shown by Ctrl+G, until the next search or match
        self.message = ""
        self.menu_open = False
        self.live = live.LiveMatch()
        self.settings = live.settings_file(folder)
        self.inbox = queue.SimpleQueue()

        user32 = ctypes.WinDLL("user32")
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
        self.root.attributes("-topmost", True, "-alpha", self.alpha())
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
        self.root.geometry(f"+{x}+{y}")
        self.root.update_idletasks()
        self.list_in_alt_tab()
        self.root.deiconify()
        self.root.update()
        # Tk takes the focus when it opens a window: give it back, to the game for example.
        if front and user32.GetForegroundWindow() != front:
            user32.SetForegroundWindow(ctypes.c_void_p(front))
        self.root.after(POLL_MS, self.tick)
        self.root.after(100, self.listen)
        live.LiveFeed(self.settings, self.inbox).start()
        hotkeys.Hotkeys(KEYS, self.inbox).start()

    def alpha(self):
        # Never quite 1: Windows lets clicks through see-through windows only.
        return min(float(self.store.get("alpha", 0.9)), 0.999)

    def save_names(self):
        known = self.store.names()
        for player, name in self.watcher.names.items():
            if player not in known:
                self.store.name(player, name)

    def list_in_alt_tab(self):
        """Windows leaves borderless windows out of Alt+Tab and the taskbar unless told otherwise."""
        user32 = self.user32 = ctypes.WinDLL("user32")
        user32.GetParent.restype = ctypes.c_void_p
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        hwnd = self.hwnd = user32.GetParent(self.root.winfo_id())
        appwindow, toolwindow, exstyle = 0x00040000, 0x00000080, -20
        user32.SetWindowLongPtrW(hwnd, exstyle, user32.GetWindowLongPtrW(hwnd, exstyle) & ~toolwindow | appwindow)

    def let_clicks_through(self, on):
        transparent, exstyle = 0x00000020, -20
        style = self.user32.GetWindowLongPtrW(self.hwnd, exstyle)
        wanted = style | transparent if on else style & ~transparent
        if wanted != style:
            self.user32.SetWindowLongPtrW(self.hwnd, exstyle, wanted)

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
        self.playlist = self.peek or (int(pinned) if pinned != "auto" else latest.playlist if latest else None)
        reset = self.store.get("reset")
        self.since = t.session_start(self.matches, datetime.fromisoformat(reset) if reset else None)
        self.session = [m for m in self.matches if self.since and m.at >= self.since and m.playlist == self.playlist]
        self.over = self.session_over()

    def session_over(self):
        return t.session_over(self.matches, self.since, datetime.now(timezone.utc))

    def tick(self):
        try:
            new = self.watcher.poll()
            self.save_names()
            if self.store.add(new):
                if any(e.kind in ("rating", "join") for e in new):
                    self.peek = None
                self.update()
            elif self.over != self.session_over():   # the long break has just passed
                self.update()
            if not self.menu_open:   # it would cover its own menu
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
            self.let_clicks_through(hotkeys.click_through())
            while not self.inbox.empty():
                kind, what = self.inbox.get()
                if kind == "live":
                    self.on_live(what)
                elif kind == "taken":
                    self.say(f"{what} is used by another app")
                elif what == "Ctrl+G":
                    self.next_playlist()
                else:
                    self.open_profiles()
        finally:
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
        self.peek = t.next_playlist(self.playlist, self.matches)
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
        if change in ("win", "loss"):
            won = change == "win"
            self.store.meet(self.live.guid, [(p.id, opp) for opp in (True, False) for p in self.live.side(me, opp) if p.profile], won)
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
            self.update()
        elif change:
            self.draw()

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
        c.configure(width=px(w), height=bottom)
        c.create_rectangle(0, 0, px(w) - 1, bottom - 1, outline=LINE)
        if self.playlist is None:
            c.create_text(px(w / 2), px(52), text="Queue for a match\nto see your MMR", fill=MUTED, font=font(14), justify="center")
            return
        s = t.summary(self.session)
        rating = self.ratings.get(self.playlist)
        delta = t.rating_change(self.events, self.account, self.playlist, self.since) if self.since else 0
        c.create_text(px(12), px(17), text=t.playlist_name(self.playlist), fill=MUTED, font=font(13, True), anchor="w")
        x = px(w - 12)
        for text, color in ((f"{s['losses']}L", LOSS), (f"{s['wins']}W", WIN)):
            item = c.create_text(x, px(17), text=text, fill=color, font=font(14, True), anchor="e")
            x = c.bbox(item)[0] - px(5)
        c.create_text(px(12), px(49), text=str(t.to_mmr(rating.value)) if rating else "...", fill=TEXT, font=font(34, True), anchor="w")
        c.create_text(px(w - 12), px(44), text=signed(delta), fill=tone(delta), font=font(20, True), anchor="e")
        c.create_text(px(w - 12), px(61), text="last session" if self.over else "this session", fill=MUTED, font=font(10), anchor="e")
        # Last results: wins sit high and losses low, so they read without colour too.
        recent = [m for m in self.session if m.result in SIGN][-10:]
        for i, m in enumerate(recent):
            top = 78 if m.result == "win" else 86
            c.create_rectangle(px(12 + i * 11), px(top), px(20 + i * 11), px(top + 9), fill=SIGN[m.result], width=0)
        note = self.message or ("result at next search" if s["pending"] else f"{s['streak']} {s['streak_kind']} streak" if s["streak"] >= 2 else "")
        c.create_text(px(w - 12), px(87), text=note, fill=MUTED, font=font(10), anchor="e")
        if not opponents:
            return
        c.create_line(px(12), px(104), px(w - 12), px(104), fill=LINE)
        c.create_text(px(12), px(117), text="Opponents", fill=MUTED, font=font(11, True), anchor="w")
        c.create_text(px(w - 12), px(117), text="ranks: Ctrl+Shift+G", fill=MUTED, font=font(10), anchor="e")
        for i, p in enumerate(opponents):
            y = 137 + 20 * i
            won, lost = self.store.record_against(p.id) if p.profile else (0, 0)
            met = c.create_text(px(w - 12), px(y), text=f"met: {won}W {lost}L" if won + lost else "", fill=ACCENT, font=font(11, True), anchor="e")
            room, name = (c.bbox(met) or (px(w - 12),))[0] - px(20), p.name
            item = c.create_text(px(12), px(y), text=name, fill=TEXT, font=font(13), anchor="w")
            while name and c.bbox(item)[2] > room:
                name = name[:-1]
                c.itemconfigure(item, text=name + "...")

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
        self.root.geometry(f"+{e.x_root - self.offset[0]}+{e.y_root - self.offset[1]}")

    def drop(self, _):
        self.store.set("x", self.root.winfo_x())
        self.store.set("y", self.root.winfo_y())

    def option(self, name, value):
        self.store.set(name, value)
        self.peek = None
        self.size = float(self.store.get("size", 1))
        self.root.attributes("-alpha", self.alpha())
        self.compute()
        x, width = self.root.winfo_x(), self.root.winfo_width()
        self.draw()
        grown = self.canvas.winfo_reqwidth() - width
        if grown and x + width / 2 > self.root.winfo_screenwidth() / 2:   # on the right: keep the right edge in place
            self.root.geometry(f"+{x - grown}+{self.root.winfo_y()}")
            self.store.set("x", x - grown)

    def menu(self, e):
        style = dict(tearoff=0, bg=PANEL, fg=TEXT, activebackground=LINE, activeforeground=TEXT, font=(FONT, 10))
        m = tk.Menu(self.root, **style)
        m.add_command(label="Dashboard", command=self.open_history)
        m.add_command(label="Notes", command=lambda: self.open_history("Notes"))
        m.add_command(label="Start a new session", command=lambda: self.option("reset", datetime.now(timezone.utc).isoformat()))
        m.add_command(label="Next playlist", accelerator="Ctrl+G", command=self.next_playlist)
        if live.read_settings(self.settings)[0]:
            m.add_command(label="Open opponents' ranks", accelerator="Ctrl+Shift+G", command=self.open_profiles)
        else:
            m.add_command(label="Turn on live match info...", command=self.turn_on_live)
        m.add_separator()

        def choices(label, name, default, values):
            sub = tk.Menu(m, **style)
            now = self.store.get(name, default)
            for text, value in values:
                sub.add_command(label=("•  " if str(value) == now else "    ") + text, command=lambda v=value: self.option(name, v))
            m.add_cascade(label=label, menu=sub)

        choices("Playlist", "playlist", "auto", [("Follow what I play", "auto")] + [(t.playlist_name(p), p) for p in t.main_playlists(self.matches)])
        choices("Size", "size", "1", [("Small", 0.8), ("Normal", 1), ("Large", 1.3)])
        choices("Opacity", "alpha", "0.9", [("60%", 0.6), ("75%", 0.75), ("90%", 0.9), ("100%", 1)])
        m.add_separator()
        m.add_command(label="Quit", command=self.root.destroy)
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
    """Four pages, each on one screen: rating, stats, teammates and notes."""
    W, H, TABS = 980, 600, 44
    PAGES = ("MMR", "Stats", "Teammates", "Notes")

    def __init__(self, app: App):
        super().__init__(app.root, bg=BG)
        self.app, self.k = app, app.ui
        self.title("RL dashboard")
        self.resizable(False, False)
        self.account, self.playlist = app.account, app.playlist
        self.page, self.only = "MMR", None   # only: playlist shown on Stats and Teammates, None for all
        self.saving = None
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
        self.bind("<Escape>", lambda _: self.destroy())
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.refresh()

    def destroy(self):
        self.save_note()
        super().destroy()

    def open(self, page):
        self.page = page
        self.refresh()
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
            self.notes()
            return
        self.editor.place_forget()
        accounts = t.accounts(a.events)
        ratings = t.current_ratings(a.events, self.account)
        matches = t.build_matches(a.events, self.account)
        matches = [m for m in matches if m.playlist in t.RANKED + t.CASUAL]   # no extra modes here
        order = [p for p in t.main_playlists(matches) if p in ratings]
        if not order:
            self.text(self.W / 2, self.H / 2, "Nothing yet. Play a match, then queue again.", 16, MUTED, anchor="center")
            return
        if self.playlist not in order:
            self.playlist = order[0]
        everything = self.page != "MMR"
        chosen = self.only if everything else self.playlist
        x = 20
        if everything:
            x = self.button(x, "All", chosen is None, lambda: self.show(only=None))
        for p in order:
            x = self.button(x, t.playlist_name(p), p == chosen, lambda p=p: self.show(only=p) if everything else self.show(playlist=p))
        if len(accounts) > 1:
            n = accounts.index(self.account)
            other = accounts[(n + 1) % len(accounts)]
            name = names.get(self.account, f"Account {n + 1}")[:14]
            right = self.button(0, name, False, lambda: self.show(account=other, only=None)) - 7
            self.canvas.move("b0", self.px(self.W - 20 - right), 0)
        if everything:
            mine = [m for m in matches if chosen is None or m.playlist == chosen]
            self.stats(mine) if self.page == "Stats" else self.teammates(mine, names)
            return

        mine = [m for m in matches if m.playlist == self.playlist and m.result != "unplayed"]
        own = [e for e in a.events if e.kind == "rating" and e.owner == "me" and e.account == self.account and e.playlist == self.playlist]
        values = [t.to_mmr(e.value) for e in own]
        s = t.summary(mine)
        change = values[-1] - values[0]
        tiles = [
            ("MMR now", str(values[-1]), TEXT), ("Change recorded", signed(change), tone(change)),
            ("Best", str(max(values)), TEXT), ("Won and lost", f"{s['wins']} - {s['losses']}", TEXT),
            ("Win rate", f"{s['rate']}%" if s["rate"] is not None else "...", TEXT),
        ]
        w = (self.W - 40 - 4 * 12) / 5
        for i, (label, value, color) in enumerate(tiles):
            left = 20 + i * (w + 12)
            self.box(left, 62, left + w, 134)
            self.text(left + 14, 81, label, 12, MUTED)
            self.text(left + 14, 110, value, 25, color, True)
        self.chart(own, values)
        self.recent(mine, s)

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
        rows = t.by_mate(matches)
        alone = next((r for r in rows if r[0] is None), None)
        mates = [r for r in rows if r[0] is not None][:11]
        shown = [*mates, *([alone] if alone else [])]
        if not mates:
            self.text(36, 566, "Teammates appear after 3 matches together.", 11, MUTED)
        x1, x2 = 250, 760
        half = (x1 + x2) / 2
        bottom = 100 + len(shown) * 38
        self.canvas.create_line(*map(self.px, (half, 92, half, bottom)), fill=MUTED, dash=(6, 4))
        self.text(half, 84, "50%", 11, MUTED, anchor="center")
        number = 0
        for i, (mate, w, l) in enumerate(shown):
            y, rate = 116 + i * 38, w / (w + l)
            if mate is None:
                self.text(36, y, "Everyone else", 14, MUTED)
            else:
                if mate not in names:
                    number += 1
                name = names.get(mate, f"Friend {number}")
                item = self.text(36, y, name if len(name) <= 22 else name[:21] + "...", 14, TEXT, True, tags=f"m{mate}")
                self.canvas.tag_bind(f"m{mate}", "<Button-1>", lambda _, p=mate, n=name: self.rename(p, n))
                self.canvas.tag_bind(f"m{mate}", "<Enter>", lambda _: self.canvas.configure(cursor="hand2"))
                self.canvas.tag_bind(f"m{mate}", "<Leave>", lambda _: self.canvas.configure(cursor=""))
            self.box(x1, y - 9, x1 + max(2, rate * (x2 - x1)), y + 9, LINE if mate is None or w + l < 5 else BAR)
            self.text(x2 + 60, y, f"{100 * rate:.0f}%", 15, TEXT, True, "e")
            self.text(940, y, f"{w} won, {l} lost", 13, MUTED, anchor="e")
        if mates:
            self.text(36, 566, "Click a name to change it.", 11, MUTED)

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
    if ctypes.get_last_error() == 183:   # already running
        return
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("RLMMROverlay")   # own taskbar icon, not Python's
    App(t.log_dir(), Path(os.environ["LOCALAPPDATA"]) / "RLMMROverlay").root.mainloop()


if __name__ == "__main__":
    main()
