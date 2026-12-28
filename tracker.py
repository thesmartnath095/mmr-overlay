"""Reads Rocket League's own log files and turns them into matches and ratings.

Read-only: this module opens the text logs the game writes to Documents and nothing else.
It never touches the game's process, memory, files or network traffic.
"""
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from itertools import product
from pathlib import Path
from statistics import median

PLAYLISTS = {
    1: "Casual", 2: "Casual", 3: "Casual", 4: "Casual", 6: "Private match",
    10: "Ranked 1S", 11: "Ranked 2S", 13: "Ranked 3S", 22: "Tournament",
    27: "Hoops", 28: "Rumble", 29: "Dropshot", 30: "Snow Day", 34: "Tournament",
}
RANKED, CASUAL = (10, 11, 13), (2, 3, 1, 4)   # casual counts as one mode, under its first number
# Season 25 began on this date. Later ones: the first time the game's log shows the new season's banner.
SEASON = (25, datetime(2026, 12, 14, 17, tzinfo=timezone.utc))
NOT_COUNTED = {6}  # private matches have no rating and no matchmaking result
DAY_STARTS = 6  # o'clock: playing past midnight stays in the same session
# Playing time: between two matches a longer break than this is not counted, nor much after the last one.
LONGEST_WAIT, LAST_MATCH = timedelta(minutes=15), timedelta(minutes=10)
# A bigger jump than this between two searches is a season reset or placements, not one match.
MAX_ONE_MATCH = 150

OFFSET = re.compile(r"^\[(\d+\.\d+)\] ")
RATING = re.compile(r"Matchmaking: Pre-divide PartyLeaderMMR: (-?[\d.]+)")
PARTY = re.compile(r"GetOrderedPartyMemberIDs\(\)\.Length=\((\d+)\)")
LEADER = re.compile(r"ServerSetPartyLeader .*NewPartyLeader=(\w+\|\w+)")
ME = re.compile(r"HandleGameStateChanged .*UniqueId=\((\w+\|\w+)")
EPIC_ME = re.compile(r"-epicuserid=(\w+)")
SEARCH = re.compile(r"Matchmaking: StartMatchmaking at (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) in .*? for playlists ([\d, ]+?) on")
JOIN = re.compile(r'JoinGame: StartJoin Reservation=\(\(.*?Playlist=(\d+),.*?ReservationID="(\w+)"')
END = re.compile(r"HandleGameStateChanged Current player match score = (\d+)")
MEMBER = re.compile(r"Party: (?:HandleLobbyMemberStatusUpdate|HandleLobbyReceiveBinaryData) .*?(?:MemberID|PlayerUID)=(\w+\|\w+)")
PARTY_RESET = re.compile(r"Party: (?:HandleJoinLobby|HandleLobbyDestroyed)|HandleLobbyMemberStatusUpdate .*Status=(?:Left|Disconnected)")
LOGIN = re.compile(r"HandleLocalPlayerLoginStatusChanged PlayerName=(.+?) PlayerID=(\w+\|\w+)")
AWAY = re.compile(r"DevNet: Browse: (?!JoinGameTransition)[A-Za-z]\w*(?:\?|$)")   # menu or freeplay; a match has an IP address
BANNER = re.compile(r"/Season(\d+)_ChallengeDashboard")
OPENED = re.compile(r"Log file open, (\d\d)/(\d\d)/(\d{4}) (\d\d):(\d\d):(\d\d)")


def log_dir() -> Path:
    """The game's log folder, also when Documents is redirected to OneDrive."""
    tail = Path("My Games/Rocket League/TAGame/Logs")
    home = Path.home()
    roots = [home / "Documents", home / "OneDrive/Documents"]
    found = [r / tail for r in roots if (r / tail).is_dir()]
    return max(found, key=lambda p: p.stat().st_mtime) if found else roots[0] / tail


def to_mmr(raw: float) -> int:
    """The log stores the internal skill value; the MMR players know is 20 x skill + 100."""
    return round(raw * 20 + 100)


@dataclass
class Event:
    kind: str          # "rating", "join", "end", "season" (value: its number) or "result" (told by the live feed: value 1 or -1)
    at: datetime       # UTC
    playlist: int | None = None
    value: float | None = None   # rating: raw skill, end: score
    # rating: whose it is, "me" or an anonymous tag for a friend leading the party.
    # join: anonymous tags of the teammates known for that match, separated by commas, or "me".
    owner: str = "me"
    account: str = ""  # anonymous tag of the player's own account (some people have two)
    key: str = ""      # unique, so reading the same log twice never counts twice


def tag(player: str | None) -> str:
    """Ids are never stored or shown, only a short hash that tells players apart."""
    return hashlib.sha256(player.encode()).hexdigest()[:8] if player else "?"


class LogParser:
    """Feed it the lines of ONE log file, in order."""

    def __init__(self, me: str | None = None):
        self.me = me                          # own player id, kept in memory only
        self.leader: str | None = None
        self.start: datetime | None = None    # UTC time of offset 0
        self.raw: float | None = None
        self.search: tuple[datetime, int] | None = None
        self.match: str | None = None
        self.party: set[str] = set()          # members of the current party
        self.party_size = 1
        self.names: dict[str, str] = {}       # own accounts: tag -> name
        self.playing = False                  # in a match, as far as the log tells

    def feed(self, line: str) -> Event | None:
        event = self._read(line)
        if event:
            event.account = tag(self.me)
        return event

    def _owner(self, party_size: int) -> str | None:
        """The logged rating is the party leader's, who may be a friend."""
        if party_size <= 1 or (self.leader and self.leader == self.me):
            return "me"
        if self.leader and self.me:
            return tag(self.leader)
        return None

    def _read(self, line: str) -> Event | None:
        if m := OPENED.search(line):
            d, mo, y, h, mi, s = map(int, m.groups())
            try:
                self.start = datetime(y, mo, d, h, mi, s).astimezone(timezone.utc)
            except ValueError:   # month-first date format: the next search gives the time instead
                self.start = None
            return None
        if m := EPIC_ME.search(line):
            self.me = f"Epic|{m[1]}"
        off = OFFSET.match(line)
        if not off:
            return None
        offset = timedelta(seconds=float(off[1]))
        if m := LOGIN.search(line):
            self.names[tag(m[2])] = m[1]
        if PARTY_RESET.search(line):   # who left is not logged: members show up again with their next message
            self.party.clear()
        elif m := MEMBER.search(line):
            self.party.add(m[1])
        if AWAY.search(line):
            self.playing = False
        if m := LEADER.search(line):
            self.leader = m[1]
        elif m := RATING.search(line):
            self.raw, self.search = float(m[1]), None
        elif m := SEARCH.search(line):
            at = datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            self.start = at - offset   # exact, unlike the opening line (sleep, date format)
            ids = [int(p) for p in m[2].replace(" ", "").split(",") if p]
            # Searching several playlists logs one rating: no way to tell whose it is.
            self.search = (at, ids[0]) if len(ids) == 1 else None
        elif m := PARTY.search(line):
            raw, search, self.raw, self.search = self.raw, self.search, None, None
            self.party_size = int(m[1])
            owner = self._owner(self.party_size)
            if raw is not None and search and owner:
                at, playlist = search
                return Event("rating", at, playlist, raw, owner, key=f"r{at:%Y%m%d%H%M%S}-{playlist}")
        elif self.start is None:
            return None
        elif (m := BANNER.search(line)) and int(m[1]) > SEASON[0]:
            at = self.start + offset
            return Event("season", at, value=int(m[1]), key=f"s{m[1]}-{at:%Y%m%d}")
        elif m := JOIN.search(line):
            self.match, self.playing = m[2], int(m[1]) not in NOT_COUNTED
            mates = sorted(tag(p) for p in self.party - {self.me})
            # Only a complete list is kept: a missing friend would skew the results of the others.
            known = self.me and mates and len(mates) == self.party_size - 1
            return Event("join", self.start + offset, int(m[1]), owner=",".join(mates) if known else "me", key=f"j{m[2]}")
        elif m := END.search(line):
            self.playing = False
            if who := ME.search(line):
                self.me = who[1]
            if self.match:
                return Event("end", self.start + offset, value=int(m[1]), key=f"e{self.match}")
        return None


class Store:
    """History kept outside the game's folder, because the game deletes its old logs."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute("create table if not exists events (key text primary key, kind text, at text, playlist int, value real, owner text, account text)")
        # Players met, as hashes. Their names are in `names`, on this PC only.
        self.db.execute("create table if not exists met (match text, player text, opponent int, won int, primary key (match, player))")
        if "at" not in [c[1] for c in self.db.execute("pragma table_info(met)")]:   # before 1.2
            self.db.execute("alter table met add column at text")
        # Own numbers of a match, from the live feed, as JSON.
        self.db.execute("create table if not exists stats (match text primary key, data text)")
        self.db.execute("create table if not exists names (player text primary key, name text, given int default 0)")
        self.db.execute("create table if not exists meta (name text primary key, value text)")

    def add(self, events) -> bool:
        # The end-of-match line repeats with the final score: keep the last one.
        events = {e.key: e for e in events}.values()
        before = self.db.total_changes
        self.db.executemany(
            "insert into events values (?,?,?,?,?,?,?) on conflict(key) do update set value = excluded.value, owner = excluded.owner "
            "where (excluded.kind = 'end' and excluded.value <> events.value) "
            "or (excluded.kind = 'join' and length(excluded.owner) > length(events.owner))",
            [(e.key, e.kind, e.at.isoformat(), e.playlist, e.value, e.owner, e.account) for e in events],
        )
        self.db.commit()
        return self.db.total_changes != before

    def events(self) -> list[Event]:
        rows = self.db.execute("select kind, at, playlist, value, owner, account, key from events order by at, kind desc")
        return [Event(k, datetime.fromisoformat(a), one_casual(p), v, o, acc, key) for k, a, p, v, o, acc, key in rows]

    def meet(self, match: str, players: list[tuple[str, bool]], won: bool, at: datetime | None = None):
        self.db.executemany("insert or ignore into met (match, player, opponent, won, at) values (?,?,?,?,?)",
                            [(match, tag(p), int(opp), int(won), at and at.isoformat()) for p, opp in players])
        self.db.commit()

    def record_against(self, player: str) -> tuple[int, int]:
        """Own wins and losses against this player."""
        won, total = self.db.execute("select coalesce(sum(won), 0), count(*) from met where player = ? and opponent = 1", (tag(player),)).fetchone()
        return won, total - won

    def opponents(self, search="") -> list[tuple[str, int, int, datetime | None]]:
        """(name, own wins, own losses, last time) for each named opponent, most met first."""
        rows = self.db.execute("select name, sum(won), count(*), max(at) from met join names using (player) where opponent = 1 "
                               "group by player order by count(*) desc, max(at) desc, name")
        return [(name, won, total - won, datetime.fromisoformat(at) if at else None)
                for name, won, total, at in rows if search.casefold() in name.casefold()]

    def save_stats(self, match: str, stats: dict):
        self.db.execute("insert or replace into stats values (?,?)", (match, json.dumps(stats)))
        self.db.commit()

    def stats(self) -> dict[str, dict]:
        return {k: json.loads(v) for k, v in self.db.execute("select match, data from stats")}

    def name(self, player: str, name: str, given=False):
        """A name typed by the user (`given`) is never replaced by the one from the game."""
        self.db.execute("insert into names values (?,?,?) on conflict(player) do update set name = excluded.name, given = excluded.given "
                        "where excluded.given >= names.given", (player, name, int(given)))
        self.db.commit()

    def names(self) -> dict[str, str]:
        return dict(self.db.execute("select player, name from names"))

    def get(self, name, default=None):
        row = self.db.execute("select value from meta where name = ?", (name,)).fetchone()
        return row[0] if row else default

    def set(self, name, value):
        self.db.execute("insert or replace into meta values (?, ?)", (name, str(value)))
        self.db.commit()

    def resets(self) -> list[datetime]:
        """When the player started a new session by hand."""
        return [datetime.fromisoformat(x) for x in f"{self.get('reset', '')} {self.get('resets', '')}".split()]

    def add_reset(self, at: datetime):
        self.set("resets", f"{self.get('resets', '')} {at.isoformat()}".strip())


class LogWatcher:
    """Reads what was added to the logs. Files are opened for a moment, never kept open."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.me = None
        self.live = folder / "Launch.log"
        self.names: dict[str, str] = {}
        self._reset()

    def _reset(self):
        self.pos, self.rest, self.parser, self.head = 0, b"", LogParser(self.me), b""

    def backlog(self) -> list[Event]:
        events = []
        for f in sorted(self.folder.glob("Launch-backup-*.log")):
            parser = LogParser(self.me)
            try:
                with open(f, encoding="utf-8", errors="replace") as fh:
                    events += [e for line in fh if (e := parser.feed(line))]
            except OSError:
                continue
            self.me = parser.me or self.me
            self.names |= parser.names
        self.parser.me = self.parser.me or self.me
        return events

    def poll(self) -> list[Event]:
        try:
            size = os.stat(self.live).st_size
            if size == self.pos:
                return []
            with open(self.live, "rb") as fh:
                head = fh.read(64)
                # The game starts a new log at each launch.
                if size < self.pos or (self.head and head[: len(self.head)] != self.head):
                    self._reset()
                self.head = head
                fh.seek(self.pos)
                data = fh.read()
        except OSError:
            return []
        self.pos += len(data)
        lines = (self.rest + data).split(b"\n")
        self.rest = lines.pop()   # the last line may be half written
        events = [e for raw in lines if (e := self.parser.feed(raw.decode("utf-8", "replace").rstrip("\r")))]
        self.names |= self.parser.names
        return events


@dataclass
class Match:
    at: datetime
    playlist: int
    score: int | None = None
    result: str = "pending"      # win, loss, unknown, pending, or unplayed (left before it counted)
    delta: int | None = None     # own MMR change, None when only the result is known
    after: int | None = None     # own MMR once this match counted
    sure: int | None = None      # 1 or -1 when the live feed told the result
    id: str = ""
    mates: tuple[str, ...] = ()  # tags of the known teammates


def accounts(events: list[Event]) -> list[str]:
    """Own accounts, most recently used first."""
    return list(dict.fromkeys(e.account for e in reversed(events) if e.kind != "season"))


def season(events: list[Event]) -> tuple[int, datetime]:
    """Number and start of the current season."""
    seen = [(int(e.value), e.at) for e in events if e.kind == "season"]
    number = max((n for n, _ in seen), default=0)
    return (number, min(at for n, at in seen if n == number)) if number > SEASON[0] else SEASON


def build_matches(events: list[Event], account: str) -> list[Match]:
    """
    Deduce each result: the rating at the next search is higher after a win, lower after a loss.
    When a friend leads the party the log shows the friend's rating: it gives the result (same
    team), but not the player's own change.
    """
    events = [e for e in events if e.account == account]
    typical = _typical_changes(events)
    # Collected first: the score line can come after the next search has started.
    scores = {e.key[1:]: int(e.value) for e in events if e.kind == "end"}
    told = {e.key[1:]: int(e.value) for e in events if e.kind == "result"}
    matches: dict[str, Match] = {}
    since: dict[tuple, list[Match]] = {}    # (owner, playlist) -> matches since that rating
    last: dict[tuple, float] = {}
    for e in events:
        if e.kind == "join" and e.playlist not in NOT_COUNTED:
            m = matches[e.key[1:]] = Match(e.at, e.playlist, scores.get(e.key[1:]), sure=told.get(e.key[1:]), id=e.key[1:],
                                            mates=() if e.owner == "me" else tuple(e.owner.split(",")))
            for (_, playlist), group in since.items():
                if playlist == e.playlist:
                    group.append(m)
        elif e.kind == "rating":
            who = (e.owner, e.playlist)
            group = since.get(who, [])
            change = (e.value - last.get(who, e.value)) * 20
            # Rating unchanged after a match: it is late (typical after leaving a match early).
            # Keep the matches together, the next rating will cover them all.
            if group and abs(change) < 0.05:
                continue
            _settle(group, change, typical.get(e.playlist, 9.0), to_mmr(e.value) if e.owner == "me" else None)
            last[who], since[who] = e.value, []
    for m in matches.values():
        if m.sure:
            m.result = "win" if m.sure > 0 else "loss"
    return list(matches.values())


def _typical_changes(events) -> dict[int, float]:
    """Usual size of one match's change, per playlist (it is bigger during placements)."""
    last, sizes = {}, {}
    for e in events:
        if e.kind == "rating":
            who = (e.owner, e.playlist)
            if who in last and abs(e.value - last[who]) * 20 >= 1:
                sizes.setdefault(e.playlist, []).append(abs(e.value - last[who]) * 20)
            last[who] = e.value
    return {p: median(v) for p, v in sizes.items() if len(v) >= 5}


def _settle(group: list[Match], change: float, typical: float, mmr: int | None):
    """
    Give their results to the matches played between two ratings. Usually there is only one.
    Otherwise try every combination: a finished match is a win or a loss, a match without a final
    score was cancelled (no change) or abandoned (a loss). A result is kept only when all the
    combinations that fit the total change agree on it.
    """
    if not group:
        return
    if len(group) == 1 and abs(change) <= MAX_ONE_MATCH and group[0].sure in (None, 1 if change > 0 else -1):
        fits = [(1 if change > 0 else -1,)]
    elif len(group) <= 6:
        choices = [(m.sure,) if m.sure else (0, -1) if m.score is None else (1, -1) for m in group]
        fits = [c for c in product(*choices) if abs(sum(c) - change / typical) < 0.5]
    else:
        fits = []
    agreed = [c[0] if len(set(c)) == 1 else None for c in zip(*fits)] or [None] * len(group)
    for m, outcome in zip(group, agreed):
        if m.result in ("pending", "unknown"):
            m.result = {1: "win", -1: "loss", 0: "unplayed", None: "unknown"}[outcome]
        if mmr is not None and outcome and None not in agreed:
            m.delta = round(outcome * change / sum(agreed)) if sum(agreed) else round(outcome * typical)
    if mmr is not None:
        group[-1].after = mmr


def current_ratings(events: list[Event], account: str) -> dict[int, Event]:
    return {e.playlist: e for e in events if e.kind == "rating" and e.owner == "me" and e.account == account}


def rating_change(events: list[Event], account: str, playlist: int, since: datetime | None) -> int:
    """Own MMR change since a date, from the ratings themselves: exact even if a result is unknown."""
    own = [e for e in events if e.kind == "rating" and e.owner == "me" and e.account == account and e.playlist == playlist]
    if not own:
        return 0
    before = [e for e in own if since and e.at <= since]
    return to_mmr(own[-1].value) - to_mmr((before[-1] if before else own[0]).value)


def day_start(now: datetime) -> datetime:
    """6 in the morning, local time, of the day being played."""
    day = (now.astimezone() - timedelta(hours=DAY_STARTS)).date()
    return datetime(day.year, day.month, day.day, DAY_STARTS).astimezone(timezone.utc)


def session_start(now: datetime, resets: list[datetime]) -> datetime:
    """One session a day, unless the player starts a new one by hand."""
    return max([day_start(now), *(r for r in resets if r <= now)])


def sessions(matches: list[Match], resets: list[datetime]) -> list[list[Match]]:
    out: dict[datetime, list[Match]] = {}
    for m in matches:
        out.setdefault(session_start(m.at, resets), []).append(m)
    return list(out.values())


def played_time(session: list[Match], now: datetime) -> timedelta:
    """Time spent playing, from the starts of the matches. Long breaks are left out."""
    starts = [m.at for m in session]
    total = sum((min(b - a, LONGEST_WAIT) for a, b in zip(starts, starts[1:])), timedelta())
    return total + (max(min(now - starts[-1], LAST_MATCH), timedelta()) if starts else timedelta())


def duration(time: timedelta) -> str:
    hours, minutes = divmod(int(time.total_seconds()) // 60, 60)
    return f"{hours}h{minutes:02}" if hours else f"{minutes} min"


def session_change(events: list[Event], account: str, session: list[Match], playlist: int) -> int:
    """
    Own MMR change over a session: from the rating before its first match to the one after its last
    match, which the game only logs at the next search, maybe days later.
    """
    starts = [m.at for m in session if m.playlist == playlist]
    own = [e for e in events if e.kind == "rating" and e.owner == "me" and e.account == account and e.playlist == playlist]
    if not starts or not own:
        return 0
    seen = [e for e in own if e.at <= starts[-1]]
    first = next((e for e in reversed(own) if e.at <= starts[0]), own[0])
    last = seen[-1] if seen else own[0]
    after = next((e for e in own if e.at > starts[-1]), last)
    if abs(after.value - last.value) * 20 <= MAX_ONE_MATCH:   # more: a season reset came in between
        last = after
    return to_mmr(last.value) - to_mmr(first.value)


@dataclass
class Estimate:
    """Own MMR when the game has not logged it yet, from the results told by the live feed."""
    mmr: int
    gain: int = 0       # added to the last logged rating
    told: int = 0       # results used
    missing: int = 0    # earlier matches without a result: too many, and the estimate means nothing

    @property
    def usable(self) -> bool:
        return self.missing <= 2


def estimate(events: list[Event], account: str, matches: list[Match], playlist: int, session: list[Match] = ()) -> tuple[Estimate | None, int]:
    """
    The game logs a rating only when this PC starts a search: never while a friend does it. Until
    then each known result counts for the usual change. Also returns the part gained in the session.
    """
    rating = current_ratings(events, account).get(playlist)
    if not rating:
        return None, 0
    usual = _typical_changes([e for e in events if e.account == account]).get(playlist, 9.0)
    later = [m for m in matches if m.playlist == playlist and m.at > rating.at and m.result != "unplayed"]
    sign = {"win": 1, "loss": -1}
    gain = lambda ms: round(sum(sign.get(m.result, 0) for m in ms) * usual)
    ids = {m.id for m in session}
    return (Estimate(to_mmr(rating.value) + gain(later), gain(later), sum(m.result in sign for m in later), sum(m.result not in sign for m in later[:-1])),
            gain([m for m in later if m.id in ids]))


def peak(events: list[Event], account: str, playlist: int) -> int | None:
    """Best own MMR recorded in this playlist."""
    return max((to_mmr(e.value) for e in events if e.kind == "rating" and e.owner == "me" and e.account == account and e.playlist == playlist), default=None)


def snap(pos: int, size: int, low: int, high: int, near: int) -> int:
    """Stick to an edge of the screen when close to it."""
    return low if abs(pos - low) <= near else high - size if abs(pos + size - high) <= near else pos


# The ones offered everywhere.
MAIN = (*RANKED, CASUAL[0])


def one_casual(playlist: int | None) -> int | None:
    return CASUAL[0] if playlist in CASUAL else playlist


def next_playlist(current: int | None) -> int:
    """Ctrl+G. From any other mode it starts again at the first."""
    if current not in RANKED:
        return RANKED[0]
    return MAIN[RANKED.index(current) + 1]


def summary(matches: list[Match]) -> dict:
    done = [m for m in matches if m.result in ("win", "loss")]
    wins = sum(m.result == "win" for m in done)
    streak = 0
    for m in reversed(done):
        if m.result != done[-1].result:
            break
        streak += 1
    return {
        "wins": wins, "losses": len(done) - wins,
        "streak": streak, "streak_kind": done[-1].result if done else None,
        "rate": round(100 * wins / len(done)) if done else None,
        "unsure": sum(m.result == "unknown" for m in matches),
        "pending": bool(matches) and matches[-1].result == "pending",
    }


STATS = ("Score", "Goals", "Assists", "Saves", "Shots", "Demos")


def averages(matches: list[Match], stats: dict[str, dict]) -> dict[str, dict[str, float | None]]:
    """Average of each number in wins and in losses. The score is known without the live feed."""
    out = {}
    for name in STATS:
        out[name] = {}
        for result in ("win", "loss"):
            values = [stats.get(m.id, {}).get(name, m.score if name == "Score" else None) for m in matches if m.result == result]
            values = [v for v in values if v is not None]
            out[name][result] = sum(values) / len(values) if values else None
    return out


def by_day(matches: list[Match], days: int) -> list[tuple[date, int, int]]:
    """Wins and losses of the last days played."""
    out: dict[date, list[int]] = {}
    for m in matches:
        if m.result in ("win", "loss"):
            out.setdefault(m.at.astimezone().date(), [0, 0])[m.result == "loss"] += 1
    return [(d, w, l) for d, (w, l) in sorted(out.items())][-days:]


def by_hour(matches: list[Match], step=3) -> list[tuple[int, int, int]]:
    """Wins and losses by time of day, local time: (first hour, wins, losses)."""
    out = [[0, 0] for _ in range(24 // step)]
    for m in matches:
        if m.result in ("win", "loss"):
            out[m.at.astimezone().hour // step][m.result == "loss"] += 1
    return [(i * step, w, l) for i, (w, l) in enumerate(out)]


def by_mate(matches: list[Match], known, least=3) -> list[tuple[str | None, int, int]]:
    """
    Wins and losses with each regular teammate, most played first. None: matches without one
    (alone, or with players without a name in `known`, or met fewer than `least` times).
    """
    out: dict[str | None, list[int]] = {}
    met = Counter(mate for m in matches if m.result in ("win", "loss") for mate in m.mates)
    for m in matches:
        if m.result in ("win", "loss"):
            for mate in [mate for mate in m.mates if mate in known and met[mate] >= least] or (None,):
                out.setdefault(mate, [0, 0])[m.result == "loss"] += 1
    return sorted(((k, w, l) for k, (w, l) in out.items()), key=lambda r: -(r[1] + r[2]))


def short_name(playlist: int) -> str:
    return playlist_name(playlist).removeprefix("Ranked ")


def playlist_name(playlist: int) -> str:
    return PLAYLISTS.get(playlist, f"Playlist {playlist}")
