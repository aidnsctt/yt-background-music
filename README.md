# lofi-player

A native macOS menu-bar audio player for YouTube livestreams, recorded mixes and
direct internet radio streams.
Lofi Girl remains the pinned default; your saved favorites appear directly in
the menu-bar popover for one-click playback. Uses AppKit and `rumps`, with no Electron or
browser-based player UI.

`lofi.py` owns app state and media keys; `popover.py` builds the native
`NSPopover`, SF Symbols, controls, and favorite rows; `dialogs.py` contains AppKit
dialogs, `library.py` handles favorites, and `playback.py` runs `mpv` (with
`yt-dlp` behind it). A single background worker resolves links, watches playback
over mpv's JSON IPC socket, and recovers from failures.

## Using the player

Click the music note in the menu bar to open the player. The popover follows
macOS light/dark appearance and closes on outside click or Escape. The large
header shows the current source and elapsed/total time for recordings; the
lavender volume slider is separate from the recording's playback-position slider.
Long favorites lists scroll within the popover. The power button at the bottom
quits the player.

- **Play URL…** accepts YouTube watch URLs, `youtu.be` share links,
  `/live/VIDEO` links, and explicit channel `/live` URLs. The title loads
  automatically. Playlist-only YouTube URLs are rejected. A video link with
  playlist or timestamp parameters plays just that video, from the beginning.
- **Play URL…** also accepts a direct radio stream address, for example
  `https://icepool.silvacast.com/GAYFM.mp3`. This must be the audio stream
  itself, not the station's web page. Before playback the app reads only the
  stream's response headers. It rejects web pages (`text/html`), playlist files
  (`.m3u`, `.pls`), finite files, and addresses with a user name or password.
  The station's `icy-name` becomes the title; without one, the host name is
  used. Radio links go straight to mpv and never to `yt-dlp`.
- Check **Save to favorites** in the dialog to save after the link resolves,
  or leave it unchecked for temporary playback. **Save Current to Favorites…**
  lets you save and name a temporary mix later.
- Select a favorite directly in the menu to start it. **Manage Favorites…**
  lets you choose a saved entry, rename it, move it up/down, or remove it.
  Removing a currently playing favorite does not interrupt playback.
- Recorded videos support **Pause / Resume** and **Restart from Beginning**.
  Drag the playback-position slider to preview a timestamp, then release to
  seek. Use the **15-second back/forward** buttons for smaller jumps. Seeking
  while paused keeps the video paused. These controls are hidden for live radio
  and unavailable until the recording has loaded.
  A completed mix stops; it does not loop or switch to radio. Automatic recovery
  resumes near the last observed position.
- Live streams retain **Stop / Play**, deep buffering, and reconnect behavior.
  Only the pinned default can fall back to Lofi Girl's channel `/live` URL; the
  menu indicates when this happens. Custom links always retry the selected URL.
- Radio streams are live too (**Stop / Play**, no seeking, same stall detection
  and automatic restarts). They do not use the deep YouTube buffer. mpv asks for
  a 30-second cache, but the real cushion is whatever the station sends on
  connect: about 12 seconds for GAY FM. `demuxer-cache-duration` near 12 is
  normal for radio.
- Startup remains silent with Lofi Girl selected. Temporary URLs and playback
  positions are session-only; favorites survive app restarts.

The row below **Play URL…** changes with the current source. The same
row appears in the classic menu:

- Unsaved source: **Save Current to Favorites…** saves it and lets you name it.
- Your own saved favorite: **Rename Favorite…** opens a dialog with the current
  name. Type a new name to replace the original title. Leave the field empty to
  go back to the original title (the YouTube title, or the station's
  `icy-name`). That option appears only after the source's details have loaded
  in this session. Before then, or for a station without `icy-name`, an empty
  name is refused.
- Lofi Girl (pinned default): **Saved to Favorites**, a disabled status. It
  cannot be renamed.

Dialogs return to the popover when closed.

Favorites are stored at
`~/Library/Application Support/Lofi Player/favorites.json` using atomic writes.
If this file is unreadable or has an unsupported format, the app preserves it
and disables library writes rather than overwriting it. Copy it somewhere safe
before repairing it or moving it aside to start a new library.

**Rolling back to an older build:** builds before 2026-11-30 accept only
YouTube URLs. If `favorites.json` holds a radio entry, an older build cannot
read the file and hides **all** favorites (it does not overwrite the file).
Before you roll back, restore a backup without radio entries (for example
`favorites.json.bak-20261130`) or remove the radio entries by hand.

## Requirements

Homebrew packages:

```bash
brew install mpv yt-dlp
```

Keep `yt-dlp` fresh. An old `yt-dlp` still resolves the stream but YouTube then
returns HTTP 403 for the media segments (see Troubleshooting).

Python packages (`requirements.txt`): `rumps`, `pyobjc`.

## Run it

```bash
cd /path/to/lofi-player
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./restart.sh
```

`restart.sh` is the normal way to start and to restart. It stops running
`lofi.py` and its matching `mpv`, then starts a detached process. It picks Python in
this order: `.venv/bin/python3`, then an active `VIRTUAL_ENV`, then the system
`python3`.

## Log

```
/tmp/lofi-player.log
```

`restart.sh` sends stdout and stderr there. The app writes a line for every
automatic mpv restart, so this file is the first thing to read when playback
misbehaves. The file is replaced on every restart, not appended to.

## Check the live player over mpv IPC (read-only)

The app gives mpv a JSON IPC socket at `MPV_SOCKET` in `playback.py`
(`lofi-mpv.sock` in Python's temp dir, which on macOS is `$TMPDIR`, not
`/tmp`). You can read properties from outside the app. `get_property` does not
change playback.

```bash
SOCK=$(python3 -c 'import tempfile,os;print(os.path.join(tempfile.gettempdir(),"lofi-mpv.sock"))')
printf '{"command":["get_property","time-pos"]}\n{"command":["get_property","demuxer-cache-duration"]}\n{"command":["get_property","paused-for-cache"]}\n' \
  | nc -U -w1 "$SOCK"
```

How to read the answer:

- `time-pos` — the playback clock. Run the command twice, a few seconds apart.
  If the number does not move, no sound is coming out.
- `demuxer-cache-duration` — seconds of audio buffered ahead. Healthy is a few
  hundred seconds. A value near 0 means the cushion is gone.
- `paused-for-cache` — `true` means mpv ran out of data and is waiting.

If the socket file does not exist, mpv is not running.

## Troubleshooting

| Symptom | Likely cause | What to do |
| --- | --- | --- |
| Menu appears frozen, a dialog is inactive, or more than one music icon appears | An old player may have survived restart, or a modal dialog opened before the status menu finished dismissing. | Run the current `./restart.sh`; it waits for old instances and force-stops survivors. Dialogs now open after menu dismissal, explicitly take focus, and log their opening/closing. |
| Audio pauses and resumes by itself, about every 90 seconds | Stale `yt-dlp`. YouTube returns HTTP 403 on media segments, mpv exits, and the app restarts it. | Update `yt-dlp`, then check `/tmp/lofi-player.log` for `mpv exited` lines. `playback.py` keeps the proven live format preference `234/233/91` before general audio fallbacks. |
| Long silence, but the menu still says it is playing | mpv is wedged in `paused-for-cache`: the live cushion drained and no new segments arrived. The stall detector should kill and restart it. | Read `paused-for-cache` and `time-pos` over IPC (above). The cushion comes from `--demuxer-lavf-o=live_start_index=-60` (about 5 minutes behind live) plus `--cache-pause-wait=30`. On a live stream the cushion can never be larger than that start offset, so raising `--cache-secs` alone does nothing. |
| Default radio plays city noise, sleep or synthwave instead of study music | `STREAM_URL` in `library.py` pins one video id. If that id fails, the final retry uses `@LofiGirl/live`, which may select a different stream. The menu says "Channel fallback". | Open the desired livestream and paste its URL, or update `STREAM_URL` in `library.py`. |
| Nothing plays, and the menu shows "Solve YouTube challenge…" | YouTube is asking for a bot check on this IP. | Click that menu item. It opens a web view; sign in or pass the check, then close the window. The cookies it exports are the only cookies the app uses. |
| A pasted link will not play | The video may be private, removed, restricted, upcoming, or extraction may have timed out. | Check the menu error and `/tmp/lofi-player.log`; use Retry or choose another URL. The player will not substitute a different source. |
| Radio station is silent or will not start | The station is offline, you pasted the station's web page instead of its stream, the link is a playlist file (`.m3u`/`.pls`), or the stream type is not audio. The menu error says which one. | Open the stream URL in a browser: a working stream plays audio or downloads, a web page shows a page. Use the direct stream address (often ending in `.mp3` or `.aac`, or found inside the `.m3u`/`.pls` file). Check `/tmp/lofi-player.log` for `Radio stream ok` or `Playback failed` and `mpv exited` lines. |
| Radio favorite restarts every few minutes | The station closes the connection (server restart, listener limit), mpv exits, and the app reconnects. | Look for `mpv exited` lines in `/tmp/lofi-player.log`. If they repeat often, the station is unstable; try its other stream address (another bitrate or mirror). |
| The Play key starts lofi instead of resuming Spotify (or another app) | Fixed 2026-12-02. A paused Spotify stops producing audio, so the old rule saw "nobody playing" and started lofi. Now the key starts lofi only if lofi was the last thing playing. | Read the `media-keys:` lines in `/tmp/lofi-player.log`. Each press logs `claimed (…)` or `passed to macOS (…)` with its reason, and the poller logs `other audio seen (<app>)`. If lofi still starts, the log shows which rule claimed the key. |
| The Play key does not start lofi | Expected after launch, after another app played sound (Spotify, a video, a notification sound, dictation), after sleep, or after lofi stopped while still loading. In those cases the key goes to macOS, so it cannot take over another app. | Start lofi once from the menu-bar popover. After you stop it with the key or the menu, the key starts it again. The log line `media-keys: passed to macOS (<reason>)` says why. |
| Menu shows "died" and Retry after the Mac slept | Fixed 2026-12-04. mpv died while the Mac slept (no network, no audio device), and the app used all its retries during the short dark wakes, so the menu showed an error. Now the app stops playback when the Mac goes to sleep and shows "Paused for sleep" with a Resume button. It does not start audio again by itself on wake. Failures in the first 30 seconds after wake do not use the retry budget. The menu shows plain text such as "The player stopped unexpectedly." instead of the internal word "died". | Press Resume. A recorded mix continues where it stopped. In `/tmp/lofi-player.log`, look for `playback: stopped for sleep` and `playback: woke from sleep`. `mpv exited` lines now show the mpv exit code, and failures near sleep end with `not counted`. |
| Favorites cannot be loaded or saved | The local favorites file is malformed, unsupported, or not writable. | Follow the dialog's path, preserve a backup, and repair the file or permissions. Playback and the pinned default remain available. |

For the full reasoning behind each of these settings, read `DECISIONS.md`.

## Local checks

```bash
.venv/bin/python3 -m unittest -v test_player
```

The standard-library test runner is single-process. The suite covers URL
normalization, atomic persistence, stale-source cancellation, retry position,
pause and EOF handling, native menu/dialog construction, and the Play/Pause key
ownership rules in `mediakeys.py` (with a fake CoreAudio, plus one test that
sends a real `NSEvent` through the tap callback). Its mpv integration
tests use a short local WAV, a local paced radio-like HTTP stream, and a null
audio output. The radio header-probe tests run against a local test server. The
suite does not access YouTube or real stations, and it does not modify your real
favorites. YouTube and radio playback still require a live soak.

## Testing stream changes

This stream's throughput swings a lot from minute to minute. The same config has
measured 1.000x and 0.000x a few minutes apart. **Never compare two mpv configs
one after the other** — run them at the same time, side by side, against the same
stream. Sequential tests here have twice produced confident and opposite wrong
conclusions.
