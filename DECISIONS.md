# Decision Log

A running, chronological history of the meaningful decisions made on this
project — **what** we decided, **why**, and what we traded away. The point is
future context: if a later change contradicts an earlier one, this log explains
the original reason so the reversal is a conscious choice, not an accident
("we did this six months ago because X — is X still true?").

**Conventions**
- Newest entries go at the **bottom** (read top-to-bottom as a timeline).
- One entry per meaningful decision. Skip trivial mechanical changes.
- Keep **Why** honest and specific — that is the part future-you will need.
- When a new decision reverses an older one, link back to it by date + title.

---

## 2026-03-19 — Menu-bar player, not a full app
**Decision:** Build the player as a macOS menu-bar app using `rumps`, controlling
audio through a headless `mpv` subprocess that streams a YouTube live URL.
**Why:** The goal is unobtrusive background music. A menu-bar app stays out of the
way; `mpv` + `yt-dlp` is the most reliable way to pull audio from a YouTube
livestream without a browser tab.

## 2026-03-25 — Enable yt-dlp remote components
**Decision:** Pass `remote-components=ejs:github` in `--ytdl-raw-options`.
**Why:** YouTube playback broke without it; the remote components are needed for
yt-dlp to resolve the stream.

## 2026-04-28 — Handle YouTube bot-challenges with an in-app WKWebView
**Decision:** When mpv fails with a "sign in to confirm you're not a bot" style
error, surface a "Solve YouTube challenge…" menu item that opens a `WKWebView`;
on close, export the cookies and retry. Show the item **only** on those errors.
**Why:** YouTube intermittently gates the stream behind a bot check. Letting the
user solve it once and reusing the cookies keeps playback working without making
them leave the app. Hiding the item otherwise avoids clutter.

## 2026-06-05 — Self-healing playback
**Decision:** Resolve the live stream dynamically from the channel `/live` URL on
every launch, auto-retry on early failure (with backoff), and fall back to a
last-known-good watch URL on the final attempt.
**Why:** YouTube rotates the livestream's video id and streams end. Re-resolving
each time and auto-retrying means the player heals itself instead of needing a
URL edit every time the stream changes.

## 2026-06-28 — Stop = full teardown (no keep-alive pause)
**Decision:** Stop fully terminates mpv (process + stream). There is no
"resume" — Play always starts a fresh stream.
**Why:** A live radio stream can't be resumed mid-point, and a kept-alive/paused
mpv would leave a YouTube connection running in the background. Full teardown is
the honest behavior and avoids zombie connections.

## 2026-06-28 — Capture Play/Pause via CGEventTap, not a passive monitor
**Decision:** Intercept the keyboard's Play/Pause media key with a session-level
`CGEventTap` that returns `None` to swallow the event; fall back to a passive
`NSEvent` monitor only when Accessibility permission is missing.
**Why:** The old passive `addGlobalMonitor` could only *observe* the key, so macOS
still routed Play to Apple Music and launched it. An event tap consumes the key
first (the BeardedSpice/noTunes approach) so it toggles this player instead.
**Trade-off:** The event tap requires Accessibility permission for the Python
binary; without it we degrade to the (Music-opening) passive behavior.

## 2026-06-28 — Run as an accessory (menu-bar-only) app
**Decision:** Set `NSApplicationActivationPolicyAccessory` in `__init__` so there
is no Dock icon or app-switcher entry. The auth-window flow temporarily flips to
Regular and reverts on close.
**Why:** It's a background music controller — a Dock icon is noise. Accessory
policy matches the intent of an always-running menu-bar utility.

## 2026-07-04 — Anonymous yt-dlp by default; no more Chrome cookies
**Decision:** Stop passing `cookies-from-browser=chrome` to yt-dlp as the default.
Extraction now runs anonymously (JS challenges solved via `remote-components=
ejs:github` + deno); only the cookies exported by the in-app challenge solver
(2026-04-28 entry) are still used, when that file exists.
**Why:** Playback broke completely: with signed-in YouTube account cookies,
yt-dlp (2026.06.09, latest) switches to the "tv downgraded" player client, which
YouTube now serves zero formats — every attempt failed with "No video formats
found". The identical extraction without cookies succeeds. Chrome's cookies were
only ever a convenience fallback for bot checks; anonymous + the EJS challenge
solver is the path yt-dlp actually supports today.
**Trade-off:** If YouTube raises a bot challenge for anonymous traffic, the user
must solve it once via the "Solve YouTube challenge…" window (that flow is
unchanged).

## 2026-07-04 — Fix restart.sh kill pattern (`lofi.py`, not `python3.*lofi.py`)
**Decision:** `restart.sh` now kills old instances with `pkill -f "lofi.py"`.
**Why:** The venv's `python3` resolves to the framework binary
`…/Python.app/Contents/MacOS/Python`, so the old pattern `python3.*lofi.py`
never matched a running player. Restarts silently left old instances alive — a
ghost player from the project's previous directory (`yt-background-music`,
since deleted) had been running for days with its own menu-bar icon and
media-key handler.

## 2026-07-10 — Only capture the Play/Pause key while we are playing
**Decision:** The CGEventTap stays installed at all times, but it now swallows
the Play/Pause key only when `self.is_playing` is true (`_owns_media_keys()`).
When the player is stopped, the event is passed through untouched. The passive
fallback monitor follows the same rule.
**Why:** This reverses part of the original media-key design (2026-04-27 —
"Capture the media Play/Pause key with a CGEventTap"), which swallowed the key
unconditionally. That made the lofi player hog the binding system-wide: pressing
Play/Pause while watching YouTube or listening to Spotify did not pause them —
it started the lofi stream instead. Ownership of the transport key belongs to
whichever player is currently making sound, so we only claim it when we are that
player.
**Trade-off:** The Play/Pause key can no longer *start* lofi from a stopped
state — it can only stop it. Starting is done from the menu bar. This is the
right side of the trade: a background app that is silent should never intercept
a key meant for the app the user is actually listening to. There is no way to
have both, because the tap must decide to swallow or pass the event before
knowing the user's intent.

## 2026-07-10 — Claim the Play/Pause key when no other app holds an audio session
**Decision:** `_owns_media_keys()` now answers three cases instead of two: if we
are playing, the key is ours (it stops us); if another process holds a CoreAudio
*output session*, the key is theirs and we pass the event through; if nobody
else holds one, the key is ours and it starts us. Ownership is read from the
public CoreAudio process-object API (`kAudioHardwarePropertyProcessObjectList` +
`kAudioProcessPropertyIsRunningOutput`, macOS 14.4+), via ctypes.
**Why:** This restores the ability to *start* lofi from the keyboard, which the
earlier entry today ("Only capture the Play/Pause key while we are playing")
gave up as an unavoidable trade-off. It turned out to be avoidable: we can ask
the OS who owns the transport key rather than guessing.
**Why not MediaRemote:** The obvious tool is the private MediaRemote framework
(`MRMediaRemoteGetNowPlayingApplicationIsPlaying`). Measured on macOS 26.5, its
symbols still load and its callbacks still fire, but it reports
`isPlaying=False` / `nowPlayingInfo=None` even while QuickTime is audibly
playing — Apple gated now-playing data behind an entitlement in macOS 15.4. It
is a dead end, not just a risky one. `kAudioDevicePropertyDeviceIsRunning-
Somewhere` was also rejected: it reads 1 whenever the output device is live, so
it cannot tell one app from another.
**A paused app still counts as an owner.** Verified: QuickTime keeps its output
session while paused. This is deliberate and correct — if a YouTube video is
paused, Play should resume *that video*, not start lofi over the top of it.
**Trade-off:** Any app holding an output session blocks the key from starting
lofi, including a Chrome tab that merely has a paused video (Chrome keeps the
stream open). On a Mac with such a tab open, Play/Pause will still not start
lofi; the menu bar always works. This is the conservative direction on purpose:
the failure mode is "lofi doesn't start", never "lofi hijacks someone else's
key". For the same reason the CoreAudio probe fails open — any error, or a
pre-14.4 macOS, degrades to the stop-only behavior rather than guessing.

## 2026-08-15 — Detect silent stalls, and let ffmpeg reconnect through them
**Decision:** Two layers against "the UI says playing but there is no sound":
1. mpv now runs with `--stream-lavf-o=reconnect=1,reconnect_streamed=1,
   reconnect_delay_max=5`, so ffmpeg re-opens the HTTP connection when the live
   stream drops mid-play.
2. `_poll_mpv_state` no longer watches only for process death. It polls
   `time-pos` over IPC every second and, if the playback clock has not moved for
   `STALL_TIMEOUT_SECONDS` (90), kills mpv and routes through
   `_handle_unexpected_exit(stalled=True)` to reconnect.
**Why:** The player kept going silent while the menu still showed it playing.
Reproduced live on a running instance: mpv was alive with `pause=false` but
`paused-for-cache=true`, `core-idle=true`, and `time-pos` frozen at the same
value for minutes. Every health signal the app had was tied to the mpv process
exiting (2026-06-28 — "Make playback self-healing"), and a wedged mpv never
exits, so nothing fired and the UI kept lying. This was not rare: a freshly
launched mpv reproduced the same terminal wedge within a minute.
**Why the reconnect flags are the primary fix:** measured on the LofiGirl
stream, a stall that was permanent without them instead froze for 46s and then
recovered on its own. Preventing the wedge beats restarting after it.
Restarting is only the backstop for wedges ffmpeg cannot recover from.
**Why 90s and not 20s:** the first version used 20s, on the assumption that a
genuine rebuffer recovers in a second or two. Measurement killed that
assumption — a healthy stream sat frozen for 46.4s and then resumed. A 20s
threshold would have destroyed a stream that was about to heal itself, and a
restart costs several seconds of silence plus a fresh yt-dlp resolve. 90s is
~2x the observed worst-case recovery.
**Trade-off:** in the wedge case the user hears up to 90s of silence before the
reconnect starts. That is the price of not fighting ffmpeg's own recovery; the
menu bar Stop/Play always works immediately.
**Detail:** a stall skips the bot-challenge check, because stderr can still hold
a stale challenge warning from an earlier attempt and that would wrongly block
the reconnect. `_stop` now escalates SIGTERM to SIGKILL on a background thread —
a stalled mpv can ignore SIGTERM, and waiting on the main thread would freeze
the menu bar.

## 2026-08-15 — Buffer behind the live edge (the actual stall fix)
**Decision:** mpv now starts ~60s behind the HLS live edge and keeps a deep
buffer: `--demuxer-lavf-o=live_start_index=-12`, `--cache=yes`,
`--cache-secs=180`, `--demuxer-readahead-secs=180`.
**Why:** This is the root cause of "the menu says playing but there is no
sound". At the live edge mpv has no cushion, so the first delivery hiccup
empties the buffer and it wedges in `paused-for-cache` permanently — alive,
`pause=false`, silent. Measured side by side on the same stream in the same
95s window: the live-edge player produced **0.0s of audio**, while the buffered
player produced **95.1s** and held its 60s cushion the whole time.
**Trade-off:** playback is ~60s behind live. For a radio stream nobody can tell,
so the cushion is nearly free. It also costs a few MB of memory.
**Reverses:** the `--stream-lavf-o=reconnect=...` flag added earlier today
(2026-08-15 — "Detect silent stalls…"). It is removed. It was added on a single
observation that a stall "recovered after 46s" with it. That was wrong: a
controlled concurrent A/B showed plain mpv at 0.050x and the reconnect build at
0.071x — i.e. no real difference, both starving. HLS fetches each segment as its
own short request, so connection-level retry has little to work with.
**Method note, worth keeping:** this stream's throughput swings wildly minute to
minute — the same config measured 1.000x and 0.000x minutes apart, and ffmpeg
showed the same swings on the same URL. Sequential A/B tests here are worthless;
they produced two confident and opposite wrong conclusions. Only run competing
configs **concurrently** against this stream.

## 2026-08-15 — Tune the stall detector to the kind of stall
**Decision:** `_poll_mpv_state` now watches two clocks, not one: `time-pos`
(is sound coming out) and `demuxer-cache-time` (are bytes arriving). Frozen
playback while the cache still fills is an ordinary rebuffer and gets
`STALL_TIMEOUT_SECONDS` (60). Frozen playback with a frozen cache means nothing
is arriving at all and gets `NO_DATA_TIMEOUT_SECONDS` (30).
**Why:** a single timer cannot tell "nearly refilled" from "connection is dead",
so it has to assume the hopeful case and make every dead stream wait out the
long timeout. Verified live in the running app: the first version restarted a
wedged mpv after ~100s; splitting the cases cuts the dead-connection path to
~33s while still letting a genuine rebuffer finish.
**Status:** with the buffering fix above, this should now rarely fire. It stays
as the backstop, since the wedge state is unrecoverable when it does happen.

## 2026-09-17 — Pin the stream video id; /live becomes the fallback
**Decision:** `STREAM_URL` is now the specific "beats to relax/study to" watch
URL and `@LofiGirl/live` is the last-resort fallback. This reverses the
2026-08 choice to resolve through `/live` first.
**Why:** Lofi Girl runs several livestreams at the same time (relax, sleep,
synthwave, ambience). `/live` returns whichever one YouTube picks, and today
it picked a city-ambience stream, so the player played background traffic
instead of music. A pinned id always plays the right stream; the cost is a
manual id update when YouTube rotates it, which `/live` still covers as the
final retry so the player never goes fully silent.

## 2026-09-17 — Deeper live cushion + rebuild it after a rebuffer
**Decision:** `live_start_index=-12` becomes `-60` (about 5 min behind live),
`--cache-secs`/`--demuxer-readahead-secs` go to 600, and
`--cache-pause-wait=30` is added.
**Why:** the user heard playback pause and resume by itself, many times an
hour. Sampling the running mpv over IPC showed the real cushion was only ~55s,
never the 180s the flags asked for: on a live stream mpv cannot read ahead of
what YouTube has published, so the cushion equals the start offset and no
more. YouTube's segment delivery stops for 30-60s at a time. When one gap
outlasted the 55s cushion, mpv's `cache-pause` drained, paused, resumed after
the default 1s of new data, and from then on sat at the live edge with no
cushion at all, so every later hiccup paused it again. That is why it went
from "sometimes" to "a lot" within one session. The playlist holds a 4h DVR
window, so a 5 min start offset is free. `cache-pause-wait=30` means a
rebuffer, if one ever happens, rebuilds a 30s cushion instead of 1s.
**Trade-off:** playback is 5 min behind live (still meaningless for radio),
and a genuine rebuffer now costs up to 30s of silence instead of many 1-2s
blips. Extends 2026-08-15 "Buffer behind the live edge".

## 2026-09-17 — The blips were 403s, not buffering: audio-only format + fresh yt-dlp
**Decision:** `--ytdl-format=91` becomes `234/233/91` (audio-only first, old
muxed format as fallback), yt-dlp is upgraded from 2026.06.09 to current, and
`_handle_unexpected_exit` now logs every automatic mpv restart to stderr.
**Why:** watching mpv pids showed a metronome: every ~90s mpv died and the app
restarted it silently, and the ~4s gap (1.5s backoff + yt-dlp resolve) is the
pause the user heard. Verbose ffmpeg output showed the cause: with the stale
yt-dlp (android_vr client, muxed formats only) YouTube returned HTTP 403 on
every media segment about 90s into each session while the playlist itself
still loaded. The cushion from the entry above does not prevent this, it only
delays the exit until the cushion drains. Concurrent A/B on the same stream:
old setup restarted 3 times in the window, yt-dlp 2026.08 + format 234 played
6.5 min continuously with no underrun. Bonus: 234 is audio-only, so the app
stops downloading and decoding a 144p video track it discards.
**Logging:** the log was one line long. The app restarted mpv all morning with
no trace, which turned a 30-second diagnosis into a 45-minute one.
**Do not retry:** ffmpeg `reconnect`/`seg_max_retry` options were tested again
and make it worse (mpv wedges in paused-for-cache instead of exiting in 2s).
Second time this idea was tried and dropped; see 2026-08-15.

## 2026-09-17 — Add a README, and adopt the self-documenting agent instructions
**Decision:** the repo gets a `README.md` (what the app is, how to run it, where
the log is, a symptom → cause → action troubleshooting table, and the read-only
mpv IPC one-liner), and `CLAUDE.md` gains the agent rules used in the other
repos here: decide and log instead of asking, investigate before fixing, verify
live before reporting done, keep the README troubleshooting table current, never
remove logging, and a "Known dead ends" list.
**Why:** today's 403 diagnosis took 45 minutes instead of 30 seconds, and most
of that was rediscovering things `DECISIONS.md` already knew — that the log was
empty, that sequential A/B tests on this stream are worthless, and that the
ffmpeg reconnect flags had already been rejected once. The log was good at
holding the *why* of past changes but nothing told a future session to read it
first, or gave an operator a place to look up a symptom. The README is that
place; the CLAUDE.md rules are what make a session use it.
**Wording source:** ported from `/Users/bot/apps/loadem/CLAUDE.md` (updated
2026-09-15, the newest and most complete of the set) — its "Documentation and
decision records (MANDATORY)", "Evidence Before Assertion" and "Task Completion
Convention" sections — with the compact declare-or-do shape from
`marketing-atso`, which suits a small repo better. Adapted: no `docs/` tree, no
ADR numbering, no MR gate and no test suite here, so the triggers point at the
two files that exist (`DECISIONS.md`, `README.md`) and "done" is a live soak
rather than a green suite.
**Trade-off:** more instruction text in a one-file project. Accepted because the
failures here are timing-dependent and only show up after minutes of playing,
which is exactly the kind of thing a fresh session gets wrong quickly.

## 2026-10-25 — Native favorites and temporary YouTube playback
**Decision:** Keep the Classic Mac menu using `rumps`/AppKit. Add native paste-link
and save dialogs, a pinned Lofi Girl default, direct one-click favorites, and
native rename/remove/move controls. Store a versioned favorites JSON file under
`~/Library/Application Support/Lofi Player/` using atomic replacement. Invalid
files are preserved and writes blocked with a visible explanation. Temporary
links stay session-only; launch remains silent with the default selected.
**Why:** The user wants long YouTube mixes without a background Chrome tab and
explicitly wants native Mac controls, not Electron. Favorites require no account
or database. Normalize video/share/live links and strip playlist/tracking/time
parameters so alternate links to the same video don't create duplicate entries.
Explicit channel `/live` URLs remain distinct because their destination changes.
**Trade-off:** Manage Favorites uses a native picker plus Rename, Move Up, Move
Down, and Remove actions, rather than a separate library window. The paste dialog
has an unchecked Save option; Save Current is available later. Native text fields
explicitly route standard Command-key editing shortcuts without an Edit menu.

## 2026-10-25 — Separate live radio from recorded mix playback
**Decision:** Split UI, dialogs, storage and playback into small Python modules.
One playback worker serializes metadata extraction, process creation, IPC,
recovery and teardown. Every selection/stop invalidates the prior session; queued
UI callbacks also check that session. Metadata extraction runs off the main
thread, is cancellable, and has a deadline. Recorded mixes pause/resume, can
restart from the beginning, recover near their last position, and stop on EOF.
**Why:** Extends 2026-06-28 "Stop = full teardown (no keep-alive pause)": its
reasoning still applies to live radio, but destroying a recorded one-hour mix
every time the user pauses loses their place. mpv `keep-open` and `eof-reached`
let us distinguish a completed recording from an unexpected process exit. If EOF
is substantially before a known duration, treat it as a recoverable truncation.
Paused clocks are excluded from stall detection.
**Preserved:** Live start offset, deep buffering, format preference, cookie
challenge flow, media-key ownership rules, and recovery logging. General audio
format fallbacks support other YouTube sources. Only the built-in default may
use the channel fallback from 2026-09-17; it is now indicated in the menu. Custom
failures never substitute another source. Retry budgets reset after sustained
playback rather than merely surviving the first six seconds.
**Trade-offs:** Metadata adds a resolution step for custom links. Playlist-only
URLs are rejected. Positions are not saved across restarts. mpv runs without
user config so global looping, scripts or playlists cannot change these rules.
The restart script now detaches the session and standard streams explicitly:
bare background `nohup` was being reaped when this automation session ended.
**Validation:** 14 serial unittest checks passed, including real mpv against a
silent local WAV, URL normalization, persistence failures, stale selection
cancellation, retry position, paused-stall exclusion, truncated EOF, and native
menu/dialog construction. A muted YouTube soak held the default mpv PID for 180
seconds with an advancing clock and no reconnect. The recorded mix
`CFGLoQIhmow` resolved its title/duration, paused without clock drift, resumed,
and reached normal completion after seeking near its end. Native visual/click
verification through computer control was blocked by app lookup timeouts; these
checks do not claim that visual verification or a full multi-hour soak occurred.

## 2026-10-25 — Fix dialog focus and reap stale apps on restart
**Evidence:** On the reported freeze, sampling PID 34653 showed `NSAlert runModal`
nested under status-menu dismissal, with the playback worker idle and no mpv.
The paste dialog existed but looked inactive; Cancel dismissed it. Subsequent
process inspection found old and new app instances alive together despite TERM.
Python's signal handler was pending while the main thread stayed inside AppKit.
Duplicate apps sharing the Python bundle ID also explain the earlier unreliable
computer-control lookups; a timeout was not sufficient evidence of a tool-only
limitation.
**Decision:** Defer paste/save/manage dialogs until after menu tracking ends,
guard against duplicate dialog requests, keep accessory activation policy, and
explicitly bring the native modal panel forward as a key window. Log dialog
opening and closing. Restart now waits for old app processes and force-stops
survivors before launching a replacement, using a script-argument match rather
than a loose `lofi.py` substring.
**Why:** The native-controls choice above remains. Switching to Regular inside
a menu callback was unnecessary for an accessory app to own a key window and
introduced a focus transition while the menu was still dismissing. A detached
launch also does not guarantee the previous instance exited: that must be
checked. This corrects the incomplete restart handling in the preceding entry.
**Validation:** The corrected dialog was inspected through computer control:
its text field had a visible focus ring, native paste filled the URL, Play
closed it and started the chosen recorded mix, and a separate Cancel check
closed it without playback. The native regression checks pass, including
deferred opening and duplicate-request suppression.
An integration run through the actual AppKit event loop exercised the favorite
selection callback: the default played for 100 seconds with one mpv PID and
advancing time, then switching to a recorded mix, Pause, Resume, and Stop all
updated the native menu correctly. Two consecutive `restart.sh` invocations
confirmed the old idle app required the force-stop path and exactly one fresh
instance remained. These are callback/event-loop checks, not a claim of a
physical menu click for each control.

## 2026-10-25 — Native popover presentation and recorded-video seeking
**Decision:** Replace the visible standard status menu with an AppKit
`NSPopover` using native buttons, SF Symbols, text fields, scroll views and
sliders. Use system appearance colors, a lavender accent, a larger two-line
now-playing title, elapsed/total time, highlighted favorites, and an accessible
Quit button. Keep the status icon's width/title stable so playback updates do
not invalidate the popover anchor. Dialogs close the popover first and reopen it
after completion or cancellation. Long libraries scroll inside the panel.
**Why:** The user explicitly approved the mockup and asked to get closer to its
visual layout while staying native. The earlier "Classic Mac" standard-menu
implementation could not reproduce its spacing and typography. AppKit supports
this layout without Electron, a web view, or any new dependency; the existing
playback/storage code remains in use.
**Seeking:** Add a native playback-position slider and 15-second back/forward
buttons for recorded videos only. Dragging previews the timestamp and commits
one seek on release; keyboard/accessibility changes also seek. Requests are
serialized on the playback worker, tied to the current generation, clamped to
the recording duration, cleared on source changes, and ignored for live streams.
Seeking preserves pause and resets stall timers to allow a fresh network fetch.
Progress events update timestamps without changing transport state or rebuilding
controls while dragging. The volume slider remains separate.
**Validation:** Inspected the real native popover and two-line long-title layout.
Used native controls to select a favorite, open/cancel the URL dialog and return,
paste/play a recording, pause, skip forward/back, set playback position to 120s,
and resume. mpv IPC then showed advancing time at 123.55s with pause=false.
Selecting the live default hid the seek/skip controls. Mouse-coordinate dragging
was unavailable through computer control for this popover; native accessibility
slider changes and real mpv seek behavior were verified instead. Temporary
preview favorites were isolated from the user's actual library and discarded.
The serial suite includes forward/backward seeks while paused using real mpv
with silent local audio, live-seek rejection, and progress/state regression checks.
All 15 checks passed in the final serial run.

## 2026-11-28 — Rename the playing favorite from the popover
**Decision:** When the current source is one of the user's saved favorites, the
popover row that used to show a disabled "Saved to Favorites" now shows an
enabled "Rename Favorite…" (SF Symbol `pencil`). The classic rumps menu item
does the same, so both UIs match. Unsaved sources keep "Save Current to
Favorites…". Pinned Lofi Girl keeps the disabled "Saved to Favorites" status,
because it is not stored in `favorites.json` and has no user name.
**Why:** Manage Favorites → Rename already existed (2026-10-25 "Native favorites
and temporary YouTube playback"), but it needs a picker and several clicks to
rename the thing you are listening to. This adds a one-click path for the common
case. The existing rule stays: on each metadata event the library name replaces
the YouTube title, so a rename survives replays and recovery.
**YouTube-title fallback:** An empty name restores the YouTube title. To keep it,
`playback._resolve` now adds `youtube_title` (the raw yt-dlp title) next to
`title`, because `title` is already the favorite's name by the time the metadata
event arrives. The app holds it in `_youtube_title` for the current url only and
clears it when the url changes. It is runtime-only on purpose: storing it would
mean a new field in `favorites.json` version 1, and `Library` rejects any other
version, so a schema change needs a migration and makes older builds refuse the
file. The cost is small: before the details load in a session, the fallback is
unknown, so the dialog hides the "Leave empty" hint and an empty name is refused
with "A name is required", like the other dialogs.
**Validation:** Serial suite, 16 checks passed, including a new test for the row
and menu state (saved / unsaved / Lofi Girl), saving a rename, a later metadata
event keeping the renamed title, empty-name restore, and empty-name refusal.
The test uses a temporary library, never the user's real file.
Live: `./restart.sh` started one app instance, which still had the same PID
after almost three minutes (2:50). The new `/tmp/lofi-player.log` had no tracebacks
and no `mpv exited` lines. During that window the user (not the agent) started
a favorite and opened the real Rename Favorite dialog twice. The log shows two
`dialog opened/closed: Rename Favorite` pairs, and `favorites.json` was
rewritten as a valid version 1 file with the same two entries. The agent did not
click the popover; its own row check went through the rendered popover object
in the test.

## 2026-11-30 — Direct radio streams as favorites
**Decision:** **Play URL…** (renamed from "Play YouTube URL…") and favorites now
accept a direct internet radio stream, for example
`https://icepool.silvacast.com/GAYFM.mp3`. `library.normalize_url` keeps the
YouTube rules exactly. Every other host is "radio" if the scheme is http/https,
the host name or IP is real, the port is valid, and the authority holds no `@`
(even an empty user or password is refused). YouTube is classified by the parsed
host name (`youtube.com`, `youtu.be`, `youtube-nocookie.com` and their
subdomains), so a malformed YouTube link is rejected and is never treated as
radio. Radio URLs keep their query string. `favorites.json` stays version 1, and
the kind is inferred from the host (`library.is_radio`).
**Why:** The user wanted a dance station next to the lofi mixes. The 2026-10-25
entry "Native favorites and temporary YouTube playback" set the rule "Never pass
arbitrary URLs to yt-dlp". That rule still holds: radio bypasses yt-dlp
entirely. `_resolve` sends radio to a header probe, and `mpv_command` runs mpv
with `--ytdl=no` and no `--ytdl-*` options. A schema bump was rejected for the
same reason the 2026-11-28 rename entry gave: `Library` refuses any other
version, so older builds would hide everything.
**Probe:** a GET that reads only the response headers and then closes. It runs
on a daemon thread with a 5s socket timeout. The worker waits at most 10s and
checks the session generation every 0.1s, so Stop, switching and Quit never wait
on a slow station (`close()` still joins only 8s). The probe follows at most 5
redirects, and each target must pass the same radio validation. MIME is
normalized: `audio/*` and `application/ogg` pass. `text/html` gets "This is a
web page, not an audio stream…". Playlists (`.m3u`/`.pls`/mpegurl) are out of
scope and get a clear message. A response with `Content-Length` and no `icy-*`
headers is refused as a file. HTTP errors say "The station returned HTTP
<code>". The title is the saved name, then the trimmed `icy-name`, then the host
name. It is never empty, because metadata can be saved to `favorites.json` at
once, and an empty title there makes the whole library fail to load.
`Library.add` now refuses an empty title as a second guard.
**Rename (extends 2026-11-28 "Rename the playing favorite from the popover"):**
the runtime field `youtube_title` is now `original_title`. It holds the YouTube
title or the station's `icy-name`, so "leave empty to restore" works for both.
The dialog wording is now "original title". It is still runtime-only.
**Buffering:** radio uses `--cache=yes --cache-secs=30
--demuxer-readahead-secs=30 --cache-pause-wait=5`, not the YouTube deep buffer
or `live_start_index` (an HLS option). A 5s pause-for-cache wait is far below the
30s no-data and 60s no-progress stall timers. Stall detection, retries, and
recovery logging are unchanged. The `/live` fallback stays STREAM_URL-only. A
new stderr line, `Radio stream ok: <mime>, icy-name=…`, records each probe.
**Measured, not assumed:** the real cushion was about 12s, not 30s. A live
Icecast stream cannot be read ahead of real time, so the cushion is the
station's burst on connect. This is the same lesson as the `--cache-secs` dead
end of 2026-09-17. Raising `cache-secs` for radio would do nothing.
**Review:** Codex reviewed the plan and agreed, with changes. Those changes are
applied: strict userinfo, host and port rules; host-based YouTube
classification; the cancellable probe; redirect validation; the never-empty
title; and the `original_title` generalization.
**Trade-offs:** no playlist parsing, no HLS radio, and no SHOUTcast metadata
titles (current song). Legacy `ICY 200 OK` servers are accepted without a name.
Rolling back to an older build hides all favorites while a radio entry exists.
The README explains how to restore `favorites.json.bak-20261130`.
**Validation:** Serial suite: 27 tests passed. The new tests cover URL rules,
a mixed favorites file, radio mpv args, and a resolve that never spawns a
subprocess. They also cover the probe against a local server (icy accepted,
HTML/file/playlist/video/404 rejected, redirects followed, bad redirects and
loops refused, host-name fallback), save and reload, and Stop during a slow
station (returns in under 1.5s). A real mpv test plays a paced local WAV
stream, and its pid holds while time-pos advances.
Live: the user's `favorites.json` was backed up to `favorites.json.bak-20261130`.
GAY FM was added as "GAY FM" through the real probe and `Library.add`.
`./restart.sh` started the app, and its log had no favorites-load dialog. The
soak did **not** run inside the menu-bar app: the agent cannot click the menu,
and the app has no control IPC. A script drove the same `playback.Playback`
worker, with its real resolve, `mpv_command` and monitor, against the real
GAY FM URL. It used a separate socket and volume 0. Over 390s, sampled every
30s, the mpv pid held (one pid), time-pos went from 0.0 to 390.07,
`demuxer-cache-duration` stayed between 11.9 and 12.1, `paused-for-cache` was
never true, and there were no `mpv exited` lines or reconnect events. The real
paste dialog was not clicked.

**Follow-up (2026-11-30):** The user clicked GAY FM in the real menu-bar
popover and confirmed it plays. This was a short listen, not a timed soak. The
paste dialog is still not clicked by hand.

## 2026-12-02 — Play resumes lofi only if lofi was the last thing playing
**The bug:** the user paused Spotify with the keyboard Play/Pause key, pressed
Play again, and lofi started instead of Spotify resuming.
**What it reverses:** "2026-07-10 — Claim the Play/Pause key when no other app
holds an audio session". That entry rested on this premise: "**A paused app
still counts as an owner.** Verified: QuickTime keeps its output session while
paused." It was tested with QuickTime only, and it is false for Spotify.
Measured today: with Spotify playing, `osascript -e 'tell application "Spotify"
to pause'` at 10:22:38 made Spotify's `kAudioProcessPropertyIsRunningOutput`
drop to 0 within 2s, and it stayed 0 for 40s; after resume it came back. So a
paused Spotify looked like "nobody holds the key", case 3 fired, and lofi
started. The flag means "producing output now", not "holds a session".
**Decision:** Play starts lofi only if lofi was the last thing playing.
CoreAudio is used for one reliable fact only: "another process is producing
output now". Nothing is inferred from the absence of output. No timestamp
comparison and no time window. The logic is pure Python in `mediakeys.py`
(unit-testable without PyObjC); `lofi.py` wires it up.
- *State:* `armed` (False at launch) means "lofi is the player Play should
  resume". Plus `sample_valid`, `sample_ok_at`, `other_now`, and a per-play
  `tainted` flag.
- *Poller:* an NSTimer every 0.5s in `NSRunLoopCommonModes`, one sample at
  launch, and one after `NSWorkspaceDidWakeNotification` (wake disarms). A tick
  more than 1.5s after the previous one (main-thread stall or sleep) disarms
  and taints. A sample that sees a non-own pid producing output sets
  `other_now`, disarms, and taints a play in progress. A clean sample with
  nobody else never touches `armed`. Any failure, of the process list or of
  ANY per-object read, makes the sample invalid, disarms and taints. The old
  `other_app_holds_output` silently skipped per-object read errors; the new
  `AudioSessions.output_pids` raises instead, because a skipped object could
  be the app that is playing.
- *Arming:* a new lofi play clears `tainted` and does not arm. The user's stop
  (key or menu), or pausing a recorded mix, arms only if this play reached
  real playback and is not tainted. "Real playback" is a new one-time
  `advancing` event from `playback.py`: mpv's time-pos moved between two polls
  while not paused. `is_playing` is not enough, because it includes loading
  and reconnecting. A play that ends by itself (error, end of a mix) leaves
  the key unarmed.
- *Own pids:* every mpv Popen is registered at spawn (`Playback(on_spawn=…)`)
  and leaves the set only after it has been reaped (`poll()` is not None),
  plus `os.getpid()`. No time-based grace. The yt-dlp metadata process is not
  registered: with `--skip-download` it never opens audio output.
- *Key:* the CGEventTap callback reads cached state only: no CoreAudio calls
  and no direct logging (lines go to the main thread via `AppHelper.callAfter`,
  and so does the toggle). The decision is made once on key-down and latched
  for the matching key-up; auto-repeat downs (data1 bit 0) never act; the latch
  is cleared when macOS disables and we re-enable the tap. Rules: (1) lofi
  playing → claim, stop. (2) armed and a valid sample at most 1.5s old and no
  other audio → claim, start. (3) otherwise pass to macOS. Every press logs
  its verdict and reason, e.g. `media-keys: passed to macOS (other audio seen
  after lofi stopped)`.
- *Passive fallback* (no Accessibility): stop-only, never starts lofi, because
  it cannot swallow the key and would play over whatever the key resumed.
**Why not a time window** ("Play starts lofi only if lofi stopped more recently
than the other app went quiet", or "within N seconds"): it only delays the
hijack. Pause Spotify, wait past the window, press Play: same bug.
**Why not a CoreAudio property listener** instead of a poll: it needs ctypes C
callbacks, registration and teardown per process object as processes come and
go, and that is more fragile than a 0.5s poll. The poll's cost is measured:
about 24 ms median per sample (37 process objects), 112 ms on the very first
call, on the main thread.
**Why no name-based ignore list** (FluidVoice, notification sounds and so on):
those apps only make lofi *fail to start* from the key, which is the safe
direction. An ignore list would be one more thing to keep current.
**Residual limitations:**
- Another app that plays and pauses entirely between two 0.5s ticks is missed.
- After a stall, sleep, a failed sample, a notification sound or dictation,
  Play goes to macOS until lofi is played and stopped once more (from the menu,
  or the key while lofi plays).
- Cold start from the key is no longer possible: right after launch, Play goes
  to macOS. Start lofi from the menu. This partly brings back the trade-off of
  "2026-07-10 — Only capture the Play/Pause key while we are playing", but only
  for the first play.
- A process that exits between the list read and its per-object read makes
  that sample fail and disarms. Safe direction; 120 strict samples over 30s
  live had no failure.
**Review:** Codex reviewed the design over three rounds; its final verdict was
AGREE, and this is built as agreed. One addition beyond it: a new play also
clears `armed`, so a play that ends by itself never leaves a stale arm.
**Validation (ran):** suite 44 tests passed, 16 of them new: the pure decision
function, the poller with a fake CoreAudio (success, failure streak, other pid,
own pid), the own-pid registry with a fake Popen, the key latch (down, up,
auto-repeat, orphan up, reset), launch with Spotify already paused, the
overlap case, a stale sample, a tick gap, wake, stop during loading, and a real
`NSEvent` through `_media_key_tap_callback` on a real `LofiPlayer`. The real
mpv radio test now also checks one `advancing` event and spawn registration.
Live, after `./restart.sh` (log: `CGEventTap active`), with synthetic
NX_SYSDEFINED key events posted at `kCGHIDEventTap`:
- Bug, from launch: Spotify play, 5s, pause, 4s, Play key. Spotify went
  `paused` → `playing`, no mpv started, log `passed to macOS (lofi has not
  played since launch)`.
- Resume: Spotify paused; lofi started from the popover's Play button (pressed
  through Accessibility, the same action as a click); time-pos advanced; Play
  key → `claimed (stopped lofi)`, `lofi stopped — Play will resume lofi`;
  Play key → `claimed (lofi was last playing)`, new mpv started.
- Soak: 211s on that mpv. The pid held (one pid), time-pos advanced 210.5s,
  `paused-for-cache` was never true, no `mpv exited` lines.
- Bug, from armed: Play key stopped lofi (armed); Spotify play 5s, pause, 4s;
  Play key → `passed to macOS (other audio seen after lofi stopped)`, Spotify
  `paused` → `playing`, no mpv.
Not tested live: the real hardware key (only synthetic events), sleep/wake, a
stalled main thread, the passive fallback, and pausing a recorded mix.

## 2026-12-04 — Stop playback before the Mac sleeps; no hard error from sleep
**The bug:** after the Mac slept, the popover showed the word "died" and a
Retry button. `/tmp/lofi-player.log` held nine `mpv exited (died), attempt N/4:
died` lines, then `Falling back to …@LofiGirl/live`, `Playback failed: died`,
and right after that `media-keys: woke from sleep`. `pmset -g log` showed
Maintenance Sleep / DarkWake cycles. So mpv died while the network and the
audio device were gone, and the app used its whole retry budget during the
short dark wakes.
**Decision:**
1. The app observes `NSWorkspaceWillSleepNotification`. If lofi is loading,
   reconnecting, playing or paused, it stops mpv cleanly and sets a new status,
   `sleep` ("Paused for sleep", button "Resume"). It is not an error. A recorded
   mix keeps its position, and Resume continues from there
   (`resume_position`, used only for that one play).
2. On `NSWorkspaceDidWakeNotification` the app does **not** start audio. The
   user may be in a meeting when the lid opens. Resume is one click.
3. `Playback` knows the sleep state (`system_will_sleep` / `system_did_wake`).
   An mpv failure while asleep, or within `WAKE_GRACE_SECONDS` (30s) after wake,
   does not use the retry budget and never ends in an error. The worker waits
   for wake, then retries every 3s. After the 30s grace, failures count as
   before. A bot challenge is never excused.
4. The popover and menu never show an internal result word. `user_message`
   maps `died` to "The player stopped unexpectedly." (and `startup timed out`,
   the two `stalled:` results and `premature end of file` to plain text). The
   raw word still goes to the log.
5. Logging, added only: `playback: stopped for sleep (was <status>[, position
   Ns])`, `playback: woke from sleep — …`, `playback: resuming after sleep …`.
   `mpv exited` lines now carry `exit code N` and say `(… not counted)` for
   failures near sleep.
**Why stop instead of keeping mpv alive:** a live stream cannot be resumed
mid-point (2026-06-28 "Stop = full teardown"), and after sleep the HTTP
connection is dead anyway. Keeping mpv only turns sleep into a later failure.
Paused recorded mixes are included for the same reason: their connection also
dies, and the saved position makes the stop free for the user.
**Why a grace window and not only the will-sleep stop:** the stop covers the
normal case. The grace covers the rest: a will-sleep that arrives too late,
and a Resume pressed before Wi-Fi is back, which used to spend all four
attempts in about 6 seconds and show an error.
**The repeating "attempt 2/4" was a logging bug, not a counting bug.** When an
mpv had played for 60s or more, `_session` reset `attempt` to 0 **after**
printing the line, so the line showed the old count. The reset itself is
right (2026-10-25: only consecutive failures exhaust the budget). It now resets
first and says `(after 60s+ of healthy playback, retry budget reset)`.
**Found, not changed:** mpv runs with `--no-terminal`, which silences all of
its output. Checked: `mpv --no-config --no-terminal /nonexistent` writes 0 bytes
and exits 2; without the flag it writes 151 bytes. So the captured stderr is
always empty, every `mpv exited` message is the result word, and the bot
challenge check on mpv stderr can never fire. The new exit code is the only
signal from mpv. Changing the flags changes the stream invocation, so it is
left for a separate change with its own check.
**Validation (ran):** suite 49 tests passed, 5 new: message mapping; an empty
stderr death shows "The player stopped unexpectedly." and logs `exit code 2`;
six deaths inside the wake grace use no budget and no fallback; the healthy
reset logs the real attempt; and, on a real `LofiPlayer`, will-sleep stops a
playing mix (position kept), wake plays nothing and shows Resume and no error,
Resume passes the position, and a later play does not.
Live sleep handler (harness, not the menu-bar app): the agent cannot put the
Mac to sleep, and the running app has no control IPC. A script ran a real
`LofiPlayer` in a real AppKit run loop with its own mpv socket at volume 0,
played the live default, and posted the real NSWorkspace notifications to its
own workspace center. Will-sleep: status `sleep`, button "Resume", detail
"Live radio · Paused for sleep", mpv 55176 exited at once. Did-wake: after 5s
no mpv, no error, not resumed. Resume: new mpv playing. A SIGKILL of that mpv
inside the grace logged `mpv exited (died, exit code -9), attempt 1/4 (system
asleep or just woke, not counted): died` and a new mpv was playing 6s later.
Real app soak: `./restart.sh` started app pid 53413. The user then played a
recorded mix from the popover. Sampled every 30s from 10:29:09 to 10:35:10
(6 min): mpv pid 54648 held, time-pos went from 25.8 to 386.5,
`paused-for-cache` was never true, the log had 0 `mpv exited` lines, and the
app pid did not change.
**Not tested:** a real sleep, a real DarkWake, and the real network loss after
wake. The notifications were posted by the harness, not by macOS.

## 2026-12-04 — Favorites list shows whole rows
**The complaint:** the favorites list was "a tiny scroll window": only about
2.5 rows showed, rows were cut off in the middle of the text, and the error
state shrank it to 2 rows.
**Cause:** `popover.py` capped the list at 4 rows (2 in the error state) in an
`NSScrollView`. The scroll view kept the default automatic content insets,
which can move the content and cut a row. The 2-row error cap made the list
smallest exactly when the user needs to pick another source.
**Decision:** with up to 8 favorites (Lofi Girl included), the rows go straight
into the popover with no inner scroll, and the popover grows to fit. Above 8,
a scroll area exactly 8 rows tall (`ROW_HEIGHT` 38), with automatic insets
off, line scroll set to one row, and the selected favorite scrolled into view
on a row boundary. The error state no longer changes the list size. Last, the
row count is clamped to the visible height of the status item's screen (menu
bar and Dock excluded, 40pt margin), in whole rows, never below 2
(`list_visible_rows`). Row height, icons, badges (Playing / Paused / LIVE),
selection and Manage Favorites… are unchanged.
**Why 8:** the popover is about 330pt without the list, so 8 rows (304pt) give
about 640-790pt in total. That fits a 13-inch laptop's visible height (about
800pt or more) with room to spare, and most libraries here are under 8 anyway.
The screen clamp covers smaller or scaled displays.
**Extends:** 2026-10-25 "Native popover presentation and recorded-video
seeking", which said "Long libraries scroll inside the panel". They still
do, but only above 8, and only in whole rows.
**Validation (ran):** suite 51 tests passed, 2 new: the row-count rules
(including a small screen), and a real popover with 8 favorites (no scroll
view, 8 rows at 38pt pitch), the error state (still 8 rows, popover taller),
12 favorites (scroll area 8 x 38pt, document 12 x 38pt), and a 700pt screen
(popover fits, scroll height a whole number of rows). Live: `./restart.sh`
(app pid 63239), the real popover was opened through System Events and
screenshotted. It showed all 4 of the user's favorites as full rows with no
scroller. The error state and the over-8 case were rendered off-screen from the
real `PlayerPopover` with a temporary library (the user's favorites were not
changed). Both showed whole rows: 8 rows in the error state, and 8 rows plus a
scroller, scrolled to the selected row, for 12. Not seen live: the error state
and a list longer than 8 in the menu-bar popover itself, and a real small screen.
