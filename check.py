"""Prints what the tracker understands from this PC's logs: python check.py"""
import collections
import tracker as t

watcher = t.LogWatcher(t.log_dir())
events = watcher.backlog() + watcher.poll()
store = t.Store(":memory:")
store.add(events)
assert not store.add(events), "reading the same logs twice must change nothing"
events = store.events()
for n, account in enumerate(t.accounts(events), 1):
    matches = t.build_matches(events, account)
    print(f"Account {n}: {len(matches)} matches", dict(collections.Counter(m.result for m in matches)))
    for playlist, e in t.current_ratings(events, account).items():
        s = t.summary([m for m in matches if m.playlist == playlist])
        print(f"  {t.playlist_name(playlist):14} {t.to_mmr(e.value):5}  W{s['wins']} L{s['losses']}  {t.rating_change(events, account, playlist, None):+}  not sure: {s['unsure']}")
