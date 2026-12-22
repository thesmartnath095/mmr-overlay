"""python -m unittest"""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import live
import tracker as t

ME, FRIEND = "a" * 32, "b" * 32
ME_ID = f"Epic|{ME}"


class Log:
    """Writes log lines the way the game does."""

    def __init__(self, me=ME):
        self.s, self.n = 0, 0
        self.lines = ["Log: Log file open, 21/12/2026 17:00:00", f"Init: Command line: -epicuserid={me} -epiclocale=en"]

    def add(self, text):
        self.s += 1
        self.lines.append(f"[{self.s:07.2f}] {text}")
        return self

    def leader(self, who):
        return self.add(f"Party: ServerSetPartyLeader PlayerID=Unknown|0|0 OldPartyLeader=Epic|{ME}|0 NewPartyLeader=Epic|{who}|0")

    def search(self, mmr, playlist=11, party=1):
        self.add(f"Matchmaking: Pre-divide PartyLeaderMMR: {(mmr - 100) / 20:.4f}")
        at = f"2026-12-21 16:{self.s // 60:02}:{self.s % 60:02}"
        self.add(f"Matchmaking: StartMatchmaking at {at} in USE1,USE3 for playlists {playlist} on game server ")
        return self.add(f"Matchmaking: PreferredRegions.Length=(2) PreferredPlaylists.Length=(1) Party.GetOrderedPartyMemberIDs().Length=({party})")

    def join(self, playlist=11):
        self.n += 1
        return self.add(f'JoinGame: StartJoin Reservation=((ServerName="X",Playlist={playlist},Region="USE",ReservationID="ID{self.n}",DSRToken="secret"')

    def end(self, score=300, me=ME):
        return self.add(f"XPProgression: GFxHUD_TA.HandleGameStateChanged Current player match score = {score}, UniqueId=(Epic|{me}|0), with")

    def events(self):
        p = t.LogParser()
        return [e for line in self.lines if (e := p.feed(line))]


def results(log):
    ev = log.events()
    return [(m.result, m.delta) for m in t.build_matches(ev, ev[-1].account)]


class Results(unittest.TestCase):
    def test_win_loss_and_pending(self):
        log = Log().search(1000).join().end().search(1009).join().end().search(1000).join().end()
        self.assertEqual(results(log), [("win", 9), ("loss", -9), ("pending", None)])

    def test_cancelled_match(self):
        self.assertEqual(results(Log().search(1000).join().search(1000).join().end().search(1009)), [("unplayed", None), ("win", 9)])

    def test_late_rating_after_leaving(self):
        self.assertEqual(results(Log().search(1000).join().search(1000).join().end().search(982)), [("loss", -9), ("loss", -9)])

    def test_left_then_won(self):
        self.assertEqual([r for r, _ in results(Log().search(1000).join().search(1000).join().end().search(1001))], ["loss", "win"])

    def test_ambiguous_is_not_guessed(self):
        log = Log().search(1000).join().end().search(1000).join().end().search(1009)
        self.assertEqual([r for r, _ in results(log)], ["unknown", "unknown"])

    def test_season_reset_is_not_a_loss(self):
        self.assertEqual(results(Log().search(1600).join().end().search(1200))[0][0], "unknown")

    def test_rejoining_and_private_matches_do_not_count(self):
        log = Log().search(1000).join()
        log.n -= 1
        log.join().end().join(playlist=6).end().search(1009)
        ev = log.events()
        store = t.Store(":memory:")
        store.add(ev)
        self.assertEqual([m.result for m in t.build_matches(store.events(), ev[0].account)], ["win"])

    def test_friend_leading_gives_result_not_mmr(self):
        log = Log().search(1000).leader(FRIEND).search(700, party=2).join().end().search(709, party=2)
        self.assertEqual(results(log), [("win", None)])
        ev = log.events()
        self.assertEqual(t.to_mmr(t.current_ratings(ev, ev[0].account)[11].value), 1000)

    def test_leading_a_party(self):
        self.assertEqual(results(Log().leader(ME).search(1000, party=2).join().end().search(1009, party=2)), [("win", 9)])

    def test_two_accounts_stay_apart(self):
        ev = Log().search(1000).join().end().search(1009).events() + Log(FRIEND).search(500).events()
        self.assertEqual(len(t.accounts(ev)), 2)
        self.assertNotIn(ME, repr(ev))
        self.assertNotIn("secret", repr(ev))


    def test_live_result_settles_what_the_rating_cannot(self):
        log = Log().search(1000).join().end().search(1000).join().end().search(1009)
        ev = log.events()
        ev.append(t.Event("result", ev[-1].at, value=1, account=ev[0].account, key="wID1"))
        self.assertEqual(t.build_matches(ev, ev[0].account)[0].result, "win")
        ev = Log().search(1000).join().events()
        ev.append(t.Event("result", ev[-1].at, value=-1, account=ev[0].account, key="wID1"))
        self.assertEqual(t.build_matches(ev, ev[0].account)[0].result, "loss")


def state(*players, guid="G1"):
    return {"Event": "UpdateState", "Data": {"MatchGuid": guid, "Players": [{"Name": n, "PrimaryId": i, "TeamNum": team} for n, i, team in players]}}


class Teammates(unittest.TestCase):
    def lines(self, *members, size):
        p = t.LogParser(ME_ID)
        p.feed("[0001.00] Matchmaking: StartMatchmaking at 2026-12-18 03:16:11 in USE1 for playlists 11 on game server ")
        p.feed("[0002.00] Party: HandleJoinLobby bWasSuccessful=(True) LobbyUID:'PsyNet-X'")
        for m in members:
            p.feed(m)
        p.feed("[0009.00] Matchmaking: StartMatchmaking at 2026-12-18 03:16:19 in USE1 for playlists 11 on game server ")
        p.feed(f"[0010.00] Matchmaking: PreferredPlaylists.Length=(1) Party.GetOrderedPartyMemberIDs().Length=({size})")
        return p.feed('[0011.00] JoinGame: StartJoin Reservation=((ServerName="U",Playlist=11,Region="USE",ReservationID="AB",DSRToken="x"').owner

    def test_party_read_from_the_log(self):
        status = "[0003.00] Party: HandleLobbyMemberStatusUpdate LobbyUID=PsyNet-X Members=2 MemberIndex={} MemberID={}|0"
        data = "[0004.00] Party: HandleLobbyReceiveBinaryData LobbyUID=PsyNet-X MemberIndex=1 PlayerUID=Steam|77|0 Message=PartyMessage"
        left = "[0005.00] Party: HandleLobbyMemberStatusUpdate LobbyUID=PsyNet-X Members=1 MemberIndex=-1 MemberID= Status=Left"
        me, friend = status.format(0, ME_ID), status.format(1, "Steam|77")
        self.assertEqual(self.lines(me, friend, size=2), t.tag("Steam|77"))
        self.assertEqual(self.lines(me, data, size=2), t.tag("Steam|77"))
        self.assertEqual(self.lines(me, friend, left, size=1), "me")
        self.assertEqual(self.lines(me, friend, size=3), "me")   # someone unknown: not kept

    def test_results_and_names(self):
        at = datetime(2026, 12, 18, tzinfo=timezone.utc)
        M = lambda r, *mates, **k: t.Match(at, 11, result=r, mates=mates, **k)
        rows = t.by_mate([M("win", "a"), M("loss", "a", "b"), M("win", "a"), M("win"), M("pending", "b")], least=1)
        self.assertEqual(rows, [("a", 2, 1), ("b", 0, 1), (None, 1, 0)])
        self.assertEqual(t.by_mate([M("win", "a"), M("loss", "a", "b"), M("win", "a"), M("loss", "b")]), [("a", 2, 1), (None, 0, 1)])
        s = t.Store(":memory:")
        s.name("a", "Zed"); s.name("a", "Bro", given=True); s.name("a", "Zed2")
        self.assertEqual(s.names(), {"a": "Bro"})
        join = lambda owner: t.Event("join", at, 11, owner=owner, key="jX")
        s.add([join("me")]); s.add([join("aaaaaaaa")]); s.add([join("me")])   # learned later, never forgotten
        self.assertEqual(s.events()[0].owner, "aaaaaaaa")

    def test_averages(self):
        at = datetime(2026, 12, 18, tzinfo=timezone.utc)
        ms = [t.Match(at, 11, 300, "win", id="1"), t.Match(at, 11, 100, "win", id="2"), t.Match(at, 11, 50, "loss", id="3")]
        a = t.averages(ms, {"1": {"Score": 310, "Goals": 2}})
        self.assertEqual((a["Score"], a["Goals"]), ({"win": 205, "loss": 50}, {"win": 2, "loss": None}))


class Live(unittest.TestCase):
    ME = f"Epic|{ME}"
    LOBBY = state(("Me", f"{ME}|0", 0), ("Mate", "Steam|76561|0", 0), ("A b/c", "Epic|zz|0", 1), ("Bot", "Unknown|0|0", 1))

    def test_lobby_result_and_leaving(self):
        m = live.LiveMatch()
        self.assertEqual([m.feed(self.LOBBY, self.ME), m.feed(self.LOBBY, self.ME)], ["lobby", None])
        self.assertEqual([p.name for p in m.side(self.ME, True)], ["A b/c", "Bot"])
        self.assertEqual([p.name for p in m.side(self.ME, False)], ["Mate"])
        end = {"Event": "MatchEnded", "Data": '{"MatchGuid": "G1", "WinnerTeamNum": 1}'}   # Data as text works too
        self.assertEqual([m.feed(end, self.ME), m.feed(end, self.ME)], ["loss", None])
        self.assertEqual(m.feed({"Event": "MatchDestroyed", "Data": {}}, self.ME), "lobby")
        self.assertEqual(m.side(self.ME, True), [])

    def test_offline_is_ignored(self):
        self.assertIsNone(live.LiveMatch().feed(state(("Me", self.ME + "|0", 0), guid=""), self.ME))

    def test_profiles(self):
        m = live.LiveMatch()
        m.feed(self.LOBBY, self.ME)
        self.assertTrue(m.side(self.ME, True)[0].profile.endswith("/profile/epic/A%20b%2Fc/overview"))
        self.assertIsNone(m.side(self.ME, True)[1].profile)
        self.assertTrue(m.side(self.ME, False)[0].profile.endswith("/profile/steam/76561/overview"))

    def test_stream_cut_anywhere(self):
        raw = b'{"Event":"a","Data":{"x":"}{\\""}}\r\n{"Event":"b","Data":"\xc3\xa9"}\x00{"Event":"c"}'
        for size in (1, 3, 7, 100):
            s, got = live.JsonStream(), []
            for i in range(0, len(raw), size):
                got += s.feed(raw[i:i + size])
            self.assertEqual([g["Event"] for g in got], ["a", "b", "c"], size)

    def test_met_before(self):
        s = t.Store(":memory:")
        for _ in range(2):   # same match twice counts once
            s.meet("G1", [("Epic|zz", True), ("Steam|1", False)], True)
        s.meet("G2", [("Epic|zz", True)], False)
        self.assertEqual([s.record_against("Epic|zz"), s.record_against("Steam|1")], [(1, 1), (0, 0)])

    def test_turning_on_changes_one_number(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "TAStatsAPI.ini"
            before = b"[TAGame.MatchStatsExporter_TA]\r\nPort=49123\r\nWebPort=49124\r\nPacketSendRate=0\r\n"
            f.write_bytes(before)
            self.assertEqual(live.read_settings(f), (False, 49123))
            live.turn_on(f)
            self.assertEqual(live.read_settings(f), (True, 49123))
            self.assertEqual(f.read_bytes(), before.replace(b"Rate=0", b"Rate=2"))
            self.assertEqual((Path(d) / "TAStatsAPI.ini.before-overlay").read_bytes(), before)


class Overlay(unittest.TestCase):
    AT = datetime(2026, 12, 18, tzinfo=timezone.utc)

    def test_next_playlist(self):
        played = [t.Match(self.AT, p) for p in (2, 3, 28)]
        seen, p = [], 28
        for _ in range(5):
            p = t.next_playlist(p, played)
            seen.append(p)
        self.assertEqual(seen, [10, 11, 13, 3, 10])
        self.assertEqual(t.next_playlist(13, []), 2)
        self.assertEqual(t.next_playlist(None, []), 10)

    def test_session_over(self):
        matches, hours = [t.Match(self.AT, 11)], lambda n: self.AT + timedelta(hours=n)
        self.assertFalse(t.session_over(matches, self.AT, hours(2)))
        self.assertTrue(t.session_over(matches, self.AT, hours(4)))
        self.assertFalse(t.session_over(matches, hours(4), hours(5)))   # started again by hand
        self.assertFalse(t.session_over([], None, hours(4)))


class Files(unittest.TestCase):
    def test_live_log_partial_lines_and_relaunch(self):
        with tempfile.TemporaryDirectory() as d:
            live = Path(d) / "Launch.log"
            data = "\r\n".join(Log().search(1000).join().end().search(1009).lines).encode() + b"\r\n"
            w, got = t.LogWatcher(Path(d)), []
            self.assertEqual(w.poll(), [])
            for cut in range(100, len(data) + 100, 100):
                live.write_bytes(data[:cut])
                got += w.poll()
            self.assertEqual([e.kind for e in got], ["rating", "join", "end", "rating"])
            live.write_bytes("\r\n".join(["Log: Log file open, 22/12/2026 09:00:00", *Log().search(1100).lines[1:]]).encode() + b"\r\n")
            self.assertEqual([t.to_mmr(e.value) for e in w.poll()], [1100])


if __name__ == "__main__":
    unittest.main()
