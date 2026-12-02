"""Play/Pause key ownership: who should a Play press go to?

Pure Python, no PyObjC, so every rule here is unit-testable. lofi.py wires it to
the CGEventTap, an NSTimer and CoreAudio (DECISIONS.md, 2026-12-02 — "Play
resumes lofi only if lofi was the last thing playing").

The rule: Play starts lofi only if lofi was the last thing playing. CoreAudio is
used for one reliable fact only, "another process is producing output now".
Nothing is inferred from the *absence* of output, because a paused Spotify drops
its output within about 2s and then looks exactly like "nobody".
"""

import os
import threading

# A sample older than this is not trusted to start lofi.
MAX_SAMPLE_AGE = 1.5
# Ticks run every 0.5s. A longer gap means the main thread stalled or the Mac
# slept, and another app could have played and paused unseen in between.
MAX_TICK_GAP = 1.5
POLL_INTERVAL = 0.5

# Media-key event fields (NX_SYSDEFINED subtype 8, data1).
KEY_DOWN = 0x0A
KEY_UP = 0x0B

# Reasons a Play press is passed to macOS. They appear in the log verbatim.
REASON_NEVER_PLAYED = "lofi has not played since launch"
REASON_OTHER_AUDIO = "other audio seen after lofi stopped"
REASON_SAMPLE = "sample stale/failed"
REASON_NOT_REACHED = "lofi stopped before it reached playback"
REASON_OVERLAP = "other audio played while lofi was playing"
REASON_GAP = "main thread stalled or the Mac slept"
REASON_ENDED = "lofi ended without a stop"
REASON_NO_PROBE = "CoreAudio process objects unavailable"


def decide_play_key(lofi_playing, armed, sample_valid, sample_age, other_now,
                    disarm_reason=REASON_NEVER_PLAYED):
    """Decide one Play press. Returns (claim, action, reason).

    claim:  True = swallow the event, False = pass it to macOS.
    action: "stop", "start" or None.
    """
    if lofi_playing:
        return True, "stop", "stopped lofi"
    if not armed:
        return False, None, disarm_reason
    if other_now:
        return False, None, REASON_OTHER_AUDIO
    if not sample_valid or sample_age is None or sample_age > MAX_SAMPLE_AGE:
        return False, None, REASON_SAMPLE
    return True, "start", "lofi was last playing"


class OwnPids:
    """Pids whose audio is ours: this process plus every mpv we spawned.

    A pid leaves the set only after its Popen has been reaped (poll() is not
    None). A dying mpv therefore never looks like "another app", and a reaped
    pid cannot be reused by someone else while still in the set. No time-based
    grace period."""

    def __init__(self, self_pid=None):
        self._self_pid = os.getpid() if self_pid is None else self_pid
        self._procs = []
        self._lock = threading.Lock()

    def register(self, proc):
        with self._lock:
            self._procs.append(proc)

    def pids(self):
        with self._lock:
            self._procs = [proc for proc in self._procs if proc.poll() is None]
            return {self._self_pid} | {proc.pid for proc in self._procs}


class MediaKeyState:
    """Ownership state, updated by a 0.5s poller and by lofi's start/stop.

    armed         lofi is the player Play should resume. False at launch.
    sample_valid  the last CoreAudio enumeration fully succeeded.
    sample_ok_at  monotonic time of that last good enumeration.
    other_now     that sample saw another process producing output.
    tainted       during the current lofi play, something made it unsafe to
                  arm on stop (other audio, a stall, a failed sample).
    reached       the current lofi play reached real playback (time-pos moved).

    Methods return log lines instead of printing, so callers decide where and
    when they are written (never inside the event-tap callback).
    """

    def __init__(self, sample_fn=None, own_pids_fn=None, name_fn=None):
        self.sample_fn = sample_fn          # () -> set of pids with output; raises on failure
        self.own_pids_fn = own_pids_fn or (lambda: {os.getpid()})
        self.name_fn = name_fn or (lambda pid: f"pid {pid}")
        self.armed = False
        self.disarm_reason = REASON_NEVER_PLAYED if sample_fn else REASON_NO_PROBE
        self.sample_valid = False
        self.sample_ok_at = None
        self.other_now = False
        self.tainted = False
        self.taint_reason = None
        self.reached = False
        self.prev_tick_at = None
        self._failing = False

    def _disarm(self, reason, lofi_playing):
        """While lofi plays, taint this play; while stopped, drop the arm."""
        if lofi_playing:
            if not self.tainted:
                self.tainted = True
                self.taint_reason = reason
        elif self.armed:
            self.disarm_reason = reason
        self.armed = False

    def tick(self, now, lofi_playing):
        """One poll. Returns log lines."""
        lines = []
        if self.prev_tick_at is not None and now - self.prev_tick_at > MAX_TICK_GAP:
            if self.armed or lofi_playing:
                lines.append(
                    f"media-keys: {now - self.prev_tick_at:.1f}s since the last check "
                    "(main thread stalled or the Mac slept) — Play now goes to macOS"
                )
            self._disarm(REASON_GAP, lofi_playing)
        self.prev_tick_at = now
        if self.sample_fn is None:
            self.sample_valid = False
            return lines
        try:
            output_pids = set(self.sample_fn())
        except Exception as exc:
            self.sample_valid = False
            self._disarm(REASON_SAMPLE, lofi_playing)
            if not self._failing:
                self._failing = True
                lines.append(f"media-keys: CoreAudio sample failed ({exc}) — Play now goes to macOS")
            return lines
        if self._failing:
            self._failing = False
            lines.append("media-keys: CoreAudio sample works again")
        others = sorted(output_pids - self.own_pids_fn())
        self.sample_valid = True
        self.sample_ok_at = now
        if others:
            if not self.other_now:
                names = ", ".join(self._name(pid) for pid in others)
                lines.append(f"media-keys: other audio seen ({names}) — Play now goes to macOS")
            self.other_now = True
            self._disarm(REASON_OVERLAP if lofi_playing else REASON_OTHER_AUDIO, lofi_playing)
        else:
            if self.other_now:
                lines.append("media-keys: other audio stopped")
            self.other_now = False
        return lines

    def _name(self, pid):
        try:
            return self.name_fn(pid) or f"pid {pid}"
        except Exception:
            return f"pid {pid}"

    def on_wake(self, lofi_playing):
        """The Mac woke up: nothing sampled before sleep is trusted."""
        self.sample_valid = False
        self._disarm(REASON_GAP, lofi_playing)
        return ["media-keys: woke from sleep — Play now goes to macOS"]

    def on_play_started(self, resume=False):
        """lofi starts (or resumes). Starting never arms."""
        self.tainted = False
        self.taint_reason = None
        if not resume:
            self.reached = False
        # If this play ends on its own (error, end of a mix), Play goes to macOS.
        self.armed = False
        self.disarm_reason = REASON_ENDED

    def on_playback_reached(self):
        self.reached = True

    def on_stopped(self):
        """The user stopped or paused lofi. Returns one log line."""
        self.armed = False
        if not self.reached:
            self.disarm_reason = REASON_NOT_REACHED
        elif self.tainted:
            self.disarm_reason = self.taint_reason
        else:
            self.armed = True
        if self.armed:
            return "media-keys: lofi stopped — Play will resume lofi"
        return f"media-keys: lofi stopped — Play goes to macOS ({self.disarm_reason})"

    def decide(self, now, lofi_playing):
        age = None if self.sample_ok_at is None else now - self.sample_ok_at
        return decide_play_key(lofi_playing, self.armed, self.sample_valid, age,
                               self.other_now, self.disarm_reason)


class KeyLatch:
    """Decide once on key-down; the matching key-up follows that decision.

    Auto-repeat key-downs never act again. reset() drops the latch, used when
    the tap is re-enabled after macOS disabled it (an up may have been lost).
    """

    def __init__(self):
        self.latched = None  # (claim, action, reason) of the key-down in flight

    def reset(self):
        self.latched = None

    def on_event(self, key_state, repeat, decide):
        """Returns (claim, action, reason). action is only set on a fresh down."""
        if key_state == KEY_DOWN:
            if repeat:
                if self.latched is None:
                    return False, None, None
                return self.latched[0], None, None
            self.latched = decide()
            return self.latched
        if key_state == KEY_UP:
            latched, self.latched = self.latched, None
            if latched is None:
                return False, None, None
            return latched[0], None, None
        return False, None, None
