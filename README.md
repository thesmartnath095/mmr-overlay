# MMR overlay

A small always-on-top window that shows your Rocket League MMR, session wins and losses, and recent results.

## Use it

1. In Rocket League: Settings > Video > Display Mode > **Borderless**.
2. Download `MMR-overlay-windows.zip` from the [latest release](https://github.com/thesmartnath095/mmr-overlay/releases/latest), extract all of it, and open `MMR overlay.exe`. Windows only, nothing to install.
3. The overlay opens at the top right. Drag it where you want it. It sticks to the edges of the screen. Right-click for the detailed view, playlist, size, opacity, a new session or quit. Double-click for the history page.

It shows one line: MMR, change over the session, wins and losses, streak. Right-click > **Detailed view** for the last results, peak and opponents.

It hides when a match starts and comes back when it ends. Right-click > **Show it** > **Always** to keep it during matches. Ctrl+H still shows or hides it, until the next match starts or ends. When the game closes, the overlay hides and waits for the next time.

The icon next to the clock (under the small arrow) works without the game: click it to show or hide the overlay, right-click for the dashboard, **Start with Windows** and **Quit**.

| Shortcut | What it does |
|---|---|
| Ctrl+H | Shows or hides the overlay. If it is hidden and the game is closed, open the app again |
| Ctrl+G | Switches between Ranked 1S, 2S, 3S and Casual. Goes back to the one you play at the next search |
| Ctrl+Shift+G | Opens the opponents' public profiles (ranks and best ranks) in your browser |

The overlay is a normal window: it is in Alt+Tab and the taskbar, and you can click it at any time. The mouse also moves while the game hides it, so hide the overlay if you click it by accident during a match.

To change the shortcuts: right-click > **Change shortcuts**.

The shortcuts work only while Rocket League or the overlay is in front.

To never think about it: right-click > **Start with Windows**. It then waits, hidden, until the game opens.

Windows may show a "Windows protected your PC" warning, because the app is not signed. If you would rather not run the `.exe`, run the code: install Python 3, download the source and double-click `start.bat`. `build.bat` makes the `.exe`.

## Sessions

There is one session a day, from 6 in the morning to 6 the next morning, all playlists together. Closing the game or the overlay does not end it. To start again at zero: right-click > **Start a new session**.

The small time next to the playlist is how long you have played in this session. Breaks are left out: the wait between two matches counts for 15 minutes at most.

"peak" is your best MMR in this playlist since the overlay started recording.

## How it works

Rocket League writes plain text logs in `Documents\My Games\Rocket League\TAGame\Logs`. When you search for a match, the log contains your current rating. The overlay reads that file every 2 seconds.

It does not attach to the game, read its memory, inject anything or send inputs. The only setting it can change is the optional one below, when you ask. History is saved in `%LOCALAPPDATA%\RLMMROverlay`, because the game deletes its old logs. Player ids are stored only as a short hash. The names of your teammates and opponents are stored with your history, on your PC only.

## Estimated MMR

The game logs your MMR only when **your** PC starts a search. It logs nothing after a match, and nothing at all while a friend starts the searches. With live match info, the overlay adds the usual change of each win or loss to the last logged MMR:

- `1467`: logged by the game
- `~1477`: estimate. The exact number replaces it the next time you start a search
- `1457?`: more than 2 results are missing since then, so there is no estimate. Start a search to update it

## Dashboard

Double-click the overlay. It covers Ranked 1S, 2S, 3S and Casual; the extra modes (Hoops, Rumble...) are left out. Pages:

- **MMR**: rating curve and last matches, by playlist
- **Stats**: wins and losses by day, win rate by time of day, score, averages in wins and in losses
- **Sessions**: time played, won and lost, and MMR change of each session
- **Teammates**: win rate with each regular teammate (3 matches or more), from the matches where live match info told their name. Click a name to change it
- **Opponents**: your wins and losses against each player you met, with a search. Needs live match info
- **Notes**: what you want to remember while playing. The first 6 lines show on the overlay

Party friends are read from the logs. Their names are filled in by live match info, or type them.

## Live match info (optional)

Right-click > **Turn on live match info**, with the game closed. This turns on Rocket League's official Stats API, a feed the game offers on your own PC. It changes one number (`PacketSendRate`) in your settings file `TAGame\Config\TAStatsAPI.ini`, and keeps a copy next to it. To undo, set it back to 0.

You then get:

- the names of your opponents, in ranked and casual
- your record against players you met before, on the overlay for a few seconds before the kickoff
- the win or loss as soon as the match ends, even if you leave at once
- the overlay hiding and showing at the right moment. Without it, the log tells, up to a minute late
- your goals, assists, saves, shots and demos, and the names of your teammates

The feed has no ranks. Tracker Network has no public Rocket League API and refuses automated requests, so the overlay opens the profile pages in your browser when you ask, and never fetches them by itself.

A game update can turn the setting off again.

## Limits

- **Without live match info, a result appears when you search again**, because that is when the game logs the new rating. Until then the match is "pending".
- The game writes its log in blocks, so an update usually takes about 5 seconds, sometimes up to a minute.
- When a friend leads the party, the log shows the friend's rating. You still get the win or loss, but your own MMR is an estimate until the next time you search alone or as leader.
- When several matches fit more than one explanation, they are marked "Not sure" and not counted.
- Tournaments and private matches have no rating.
- An update of the game could change its log format.

## Files

| File | Role |
|---|---|
| `tracker.py` | Reads the logs, works out results, stores history |
| `overlay.pyw` | The overlay and the history page |
| `live.py` | Opponents and results from the official Stats API |
| `icon.ico` | Logo of the desktop shortcut and the dashboard |
| `hotkeys.py` | The shortcuts |
| `tray.py` | The icon next to the clock |
| `test_tracker.py` | Tests: `python -m unittest` |
| `build.bat` | Builds the `.exe` with PyInstaller |
| `check.py` | Prints what the tracker finds in your logs |

## License

MIT, see `LICENSE`. This is a fan project, not affiliated with Psyonix or Epic Games.
