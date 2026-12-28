"""
Live match info from Rocket League's official Stats API: a local feed the game itself offers
(127.0.0.1), off by default. Nothing here attaches to the game or reads its memory.
"""
import json
import re
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from tracker import STATS

RATE = re.compile(r"^(\s*PacketSendRate\s*=\s*)([\d.]+)", re.M)
PORT = re.compile(r"^\s*Port\s*=\s*(\d+)", re.M)
SITES = {"epic": "epic", "steam": "steam", "ps4": "psn", "ps5": "psn", "psn": "psn", "xboxone": "xbl", "xbox": "xbl", "dingo": "xbl", "switch": "switch"}


def settings_file(log_dir: Path) -> Path:
    return log_dir.parent / "Config" / "TAStatsAPI.ini"


def read_settings(path: Path) -> tuple[bool, int]:
    """(turned on, port)"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False, 49123
    rate, port = RATE.search(text), PORT.search(text)
    return bool(rate and float(rate[2]) > 0), int(port[1]) if port else 49123


def turn_on(path: Path):
    """Change one number in the player's own settings file, keeping a copy. Only called from the menu."""
    data = path.read_bytes()
    text, n = RATE.subn(r"\g<1>2", data.decode("utf-8"), count=1)
    if n != 1:
        raise ValueError("PacketSendRate not found")
    backup = path.with_suffix(".ini.before-overlay")
    if not backup.exists():
        backup.write_bytes(data)
    path.write_bytes(text.encode("utf-8"))


@dataclass
class Player:
    id: str      # "Epic|abc", without the split-screen number
    name: str
    team: int

    @property
    def profile(self) -> str | None:
        """Public profile page. Steam players are found by id, the others by name."""
        platform, _, uid = self.id.partition("|")
        site = SITES.get(platform.lower())
        if not site or uid in ("", "0"):   # bots
            return None
        return f"https://rocketleague.tracker.network/rocket-league/profile/{site}/{quote(uid if site == 'steam' else self.name, safe='')}/overview"


class LiveMatch:
    """State of the current online match, from the feed's messages."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.guid, self.players, self.ended, self.stats = "", {}, False, {}
        self.started, self.clock, self.since = False, None, time.monotonic()   # started: past the first kickoff
        self.board, self.left = None, False   # board: winning team if the match stopped now. left: gone from the match

    @property
    def playing(self) -> bool:
        return bool(self.guid) and not self.ended

    def feed(self, message: dict, me: str | None):
        """Returns "lobby" when the players changed, "win" or "loss" once at the end, else None."""
        event, data = message.get("Event"), message.get("Data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                return None
        if not isinstance(data, dict):
            return None
        if event == "MatchDestroyed":
            mine = self.players.get(me or "")
            if mine and not self.ended and self.board is not None:
                # Left so fast that the end was never sent, but the clock had run out: the score tells.
                self.ended = self.left = True
                return "win" if self.board == mine.team else "loss"
            had = bool(self.players)
            self.clear()
            return "lobby" if had else None
        guid = data.get("MatchGuid") or ""
        if not guid:   # freeplay, training, replays
            return None
        if guid != self.guid:
            self.clear()
            self.guid = guid
        if event in ("RoundStarted", "ClockUpdatedSeconds", "GoalScored"):
            self.started = True
        if event == "UpdateState" and not self.ended:
            clock = (data.get("Game") or {}).get("TimeSeconds")
            if self.clock is not None and clock != self.clock:
                self.started = True
            self.clock = clock
            changed, self.board = False, self.decided(data.get("Game"))
            for p in data.get("Players") or []:
                pid, team = "|".join(str(p.get("PrimaryId", "")).split("|")[:2]), p.get("TeamNum")
                name = str(p.get("Name", ""))
                if team not in (0, 1) or not name:
                    continue
                key = pid if not pid.endswith("|0") and pid else f"bot:{name}"
                if pid == me:
                    self.stats = {k: p[k] for k in STATS if isinstance(p.get(k), (int, float))}
                new = Player(pid, name, team)
                if self.players.get(key) != new:   # players who leave stay listed
                    self.players[key], changed = new, True
            return "lobby" if changed else None
        if event == "MatchEnded" and not self.ended:
            self.ended = True
            mine = self.players.get(me or "")
            if mine and data.get("WinnerTeamNum") in (0, 1):   # -1: no contest
                return "win" if data["WinnerTeamNum"] == mine.team else "loss"
        return None

    @staticmethod
    def decided(game) -> int | None:
        """The winning team once the clock is at zero or a golden goal is in, else None."""
        try:
            score = {team["TeamNum"]: team["Score"] for team in game["Teams"]}
            over = game.get("bHasWinner") or game.get("bOvertime") or game["TimeSeconds"] <= 0
            return None if not over or score[0] == score[1] else int(score[1] > score[0])
        except (KeyError, TypeError):
            return None

    def side(self, me: str | None, opponents: bool) -> list[Player]:
        mine = self.players.get(me or "")
        if not mine:
            return []
        return [p for p in self.players.values() if p is not mine and (p.team != mine.team) == opponents]


class JsonStream:
    """Cuts a byte stream into JSON objects, whatever separates them."""

    def __init__(self):
        self.buffer = b""

    def feed(self, data: bytes) -> list[dict]:
        self.buffer += data
        out, depth, start, quoted, escaped, used = [], 0, 0, False, False, 0
        for i, c in enumerate(self.buffer):
            if quoted:
                if escaped:
                    escaped = False
                elif c == 0x5C:
                    escaped = True
                elif c == 0x22:
                    quoted = False
            elif depth and c == 0x22:
                quoted = True
            elif c == 0x7B:
                if depth == 0:
                    start = i
                depth += 1
            elif c == 0x7D and depth:
                depth -= 1
                if depth == 0:
                    used = i + 1
                    try:
                        out.append(json.loads(self.buffer[start:used]))
                    except ValueError:
                        pass
        self.buffer = self.buffer[used:] if depth else b""
        if len(self.buffer) > 2_000_000:
            self.buffer = b""
        return out


class LiveFeed(threading.Thread):
    """Puts the game's messages in a queue. Waits quietly while the game or the feed is off."""

    def __init__(self, settings: Path, queue):
        super().__init__(daemon=True)
        self.settings, self.queue = settings, queue

    def run(self):
        while True:
            on, port = read_settings(self.settings)
            if on:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
                        s.settimeout(None)
                        stream = JsonStream()
                        while data := s.recv(65536):
                            for message in stream.feed(data):
                                self.queue.put(("live", message))
                except OSError:
                    pass
                self.queue.put(("live", {"Event": "MatchDestroyed", "Data": {}}))
            time.sleep(4)
