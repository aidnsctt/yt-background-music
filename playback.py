"""Serial, cancellable mpv playback; independent of AppKit.

One worker owns process creation, metadata lookup, IPC, recovery and teardown.
Changing the session invalidates all old work, including already queued UI events.
"""

import collections
import http.client
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urljoin, urlparse

from library import STREAM_URL, FALLBACK_STREAM_URL, is_radio, normalize_url

MPV_BIN = "/opt/homebrew/bin/mpv"
YTDLP_BIN = "/opt/homebrew/bin/yt-dlp"
MPV_SOCKET = os.path.join(tempfile.gettempdir(), "lofi-mpv.sock")
COOKIES_FILE = os.path.join(tempfile.gettempdir(), "lofi-yt-cookies.txt")
MAX_AUTO_RETRIES = 3
RETRY_BACKOFF_SECONDS = 1.5
STALL_TIMEOUT_SECONDS = 60
NO_DATA_TIMEOUT_SECONDS = 30
# Radio stream probe: per socket operation, overall, and redirect budget.
RADIO_SOCKET_TIMEOUT_SECONDS = 5
RADIO_PROBE_DEADLINE_SECONDS = 10
RADIO_MAX_REDIRECTS = 5
# Radio buffering. A pause for cache waits 5s, far below both stall timeouts
# above, and the 30s cushion refills while time-pos is stopped, so the no-data
# detector (which also needs the cache to stop growing) cannot trip on it.
RADIO_CACHE_SECS = 30
RADIO_CACHE_PAUSE_WAIT = 5
# Failures while the Mac sleeps, or this soon after it wakes, are the network
# and audio device coming back, not a broken stream: they never count against
# MAX_AUTO_RETRIES (DECISIONS.md, 2026-12-04).
WAKE_GRACE_SECONDS = 30
SLEEP_RETRY_BACKOFF_SECONDS = 3
# Internal monitor results, mapped to words the user can read. The raw word
# still goes to the log; only the popover/menu text changes.
USER_MESSAGES = {
    "died": "The player stopped unexpectedly.",
    "startup timed out": "The stream took too long to start.",
    "stalled: no data received": "The stream stopped sending audio.",
    "stalled: playback is not advancing": "Playback got stuck and could not recover.",
    "premature end of file": "The recording ended early and could not be resumed.",
}
PLAYLIST_TYPES = ("audio/x-mpegurl", "audio/mpegurl", "application/x-mpegurl",
                  "application/vnd.apple.mpegurl", "audio/x-scpls", "application/pls+xml",
                  "audio/scpls", "application/xspf+xml")
PLAYLIST_SUFFIXES = (".m3u", ".m3u8", ".pls", ".xspf", ".asx")
WEB_PAGE_MESSAGE = "This is a web page, not an audio stream. Paste the stream link (for example a .mp3 address)."
PLAYLIST_MESSAGE = "This is a playlist file (.m3u or .pls), not a stream. Open it and paste the stream address inside it."


def is_bot_challenge(message):
    return any(text in message.lower() for text in ("sign in to confirm", "not a bot", "use --cookies"))


def user_message(message):
    """Never show a bare internal result word such as "died" to the user."""
    text = (message or "").strip()
    return USER_MESSAGES.get(text, text or USER_MESSAGES["died"])


def _header_text(value):
    """http.client decodes headers as Latin-1; most stations send UTF-8."""
    if value is None:
        return None
    try:
        value = value.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return " ".join(value.split())[:200] or None


def probe_stream(url, timeout=RADIO_SOCKET_TIMEOUT_SECONDS, max_redirects=RADIO_MAX_REDIRECTS):
    """Read only the response headers of a direct radio stream.

    Returns {"url", "mime", "icy_name"}; raises RuntimeError with a message the
    user can act on. Every redirect target must pass the same URL validation.
    The response is always closed before returning, so no body is downloaded.
    """
    current = url
    for _ in range(max_redirects + 1):
        parsed = urlparse(current)
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        if parsed.scheme == "https":
            connection = http.client.HTTPSConnection(parsed.hostname, parsed.port, timeout=timeout,
                                                     context=ssl.create_default_context())
        else:
            connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=timeout)
        try:
            connection.request("GET", target, headers={
                "User-Agent": "LofiPlayer/1.0", "Accept": "*/*", "Icy-MetaData": "1"})
            response = connection.getresponse()
            try:
                status = response.status
                headers = {key.lower(): value for key, value in response.getheaders()}
            finally:
                response.close()
        except http.client.BadStatusLine as exc:
            # SHOUTcast v1 answers "ICY 200 OK" instead of HTTP. mpv plays it.
            if str(exc.args[0] if exc.args else "").startswith("ICY 200"):
                return {"url": current, "mime": "audio/mpeg", "icy_name": None}
            raise RuntimeError("The station sent a response that is not HTTP.") from None
        except socket.timeout:
            raise RuntimeError("The station did not answer in time. Try again later.") from None
        except ssl.SSLError as exc:
            raise RuntimeError(f"Secure connection to the station failed: {exc.reason or exc}") from None
        except socket.gaierror:
            raise RuntimeError(f"Could not find the station's server ({parsed.hostname}). Check the address.") from None
        except ConnectionRefusedError:
            raise RuntimeError("The station's server refused the connection. It may be offline.") from None
        except http.client.HTTPException as exc:
            raise RuntimeError(f"The station sent an invalid response ({type(exc).__name__}).") from None
        except OSError as exc:
            raise RuntimeError(f"Could not reach the station: {exc.strerror or exc}") from None
        finally:
            connection.close()
        if status in (301, 302, 303, 307, 308):
            location = headers.get("location")
            if not location:
                raise RuntimeError(f"The station returned HTTP {status} without a new address.")
            next_url = urljoin(current, location.strip())
            try:
                next_url = normalize_url(next_url)
            except ValueError:
                raise RuntimeError("The station redirected to an address that is not allowed.") from None
            if not is_radio(next_url):
                raise RuntimeError("The station redirected to an address that is not allowed.")
            current = next_url
            continue
        if not 200 <= status < 300:
            raise RuntimeError(f"The station returned HTTP {status}.")
        mime = (headers.get("content-type") or "").split(";")[0].strip().lower()
        if mime in PLAYLIST_TYPES or parsed.path.lower().endswith(PLAYLIST_SUFFIXES):
            raise RuntimeError(PLAYLIST_MESSAGE)
        if mime in ("text/html", "application/xhtml+xml"):
            raise RuntimeError(WEB_PAGE_MESSAGE)
        if not (mime.startswith("audio/") or mime == "application/ogg"):
            raise RuntimeError(f"Unsupported stream type: {mime or 'unknown'}")
        has_icy = any(key.startswith("icy-") for key in headers)
        if not has_icy and headers.get("content-length"):
            raise RuntimeError("This looks like a file, not a live stream.")
        return {"url": current, "mime": mime, "icy_name": _header_text(headers.get("icy-name"))}
    raise RuntimeError(f"The station redirected more than {max_redirects} times.")


def mpv_command(source, volume, position=0, socket_path=MPV_SOCKET, cookies=COOKIES_FILE):
    if is_radio(source["url"]):
        # Direct radio: mpv's own HTTP client, never yt-dlp, and no HLS-only
        # live_start_index. A short cushion; see RADIO_CACHE_* above.
        return [MPV_BIN, "--no-config", "--no-video", "--no-terminal", "--input-media-keys=no",
                "--cache=yes", f"--volume={volume}", f"--input-ipc-server={socket_path}",
                "--ytdl=no", f"--cache-secs={RADIO_CACHE_SECS}",
                f"--demuxer-readahead-secs={RADIO_CACHE_SECS}",
                f"--cache-pause-wait={RADIO_CACHE_PAUSE_WAIT}", source["url"]]
    live = source["is_live"]
    raw = "remote-components=ejs:github"
    if os.path.exists(cookies):
        raw += f",cookies={cookies}"
    args = [MPV_BIN, "--no-config", "--no-video", "--no-terminal", "--input-media-keys=no",
            "--cache=yes", f"--volume={volume}", f"--input-ipc-server={socket_path}",
            f"--ytdl-raw-options={raw}", "--ytdl=yes"]
    if live:
        # Preserve the proven live cushion and format preference (DECISIONS.md,
        # 2026-09-17). General fallback accommodates other channels' formats.
        args += ["--demuxer-lavf-o=live_start_index=-60", "--cache-secs=600",
                 "--demuxer-readahead-secs=600", "--cache-pause-wait=30",
                 "--ytdl-format=234/233/91/bestaudio/best"]
    else:
        args += ["--ytdl-format=bestaudio/best", "--keep-open=yes", "--cache-secs=120",
                 "--cache-pause-wait=3", f"--start={max(0, position):.3f}"]
    return args + [source["url"]]


def ipc(command, socket_path=MPV_SOCKET):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(1)
            connection.connect(socket_path)
            connection.sendall((json.dumps({"command": command, "request_id": 1}) + "\n").encode())
            with connection.makefile("r") as response:
                for line in response:
                    message = json.loads(line)
                    if message.get("request_id") == 1:
                        return message
    except (OSError, ValueError):
        pass
    return None


class Playback:
    def __init__(self, callback, socket_path=MPV_SOCKET, on_spawn=None):
        self.callback = callback
        self.socket_path = socket_path
        # Called with every mpv Popen right after spawn, so the media-key code
        # knows its audio is ours (mediakeys.OwnPids).
        self.on_spawn = on_spawn
        self.generation = 0
        self.process = None
        self.metadata_process = None
        self.volume = 70
        self.paused = False
        self._request = None
        self._seek_request = None
        self._condition = threading.Condition()
        self._closed = False
        # System sleep state, set from the main thread (lofi.py).
        self._asleep = False
        self._woke_at = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def play(self, source):
        with self._condition:
            self.generation += 1
            self._request = (self.generation, dict(source))
            self.paused = False
            self._seek_request = None
            self._condition.notify_all()
            return self.generation

    def stop(self):
        with self._condition:
            self.generation += 1
            self._request = None
            self.paused = False
            self._seek_request = None
            self._condition.notify_all()

    def seek(self, seconds):
        """Queue an absolute seek; only the current session's worker applies it."""
        with self._condition:
            self._seek_request = (self.generation, max(0, float(seconds)))
            self._condition.notify_all()

    def close(self):
        self.stop()
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        self._thread.join(timeout=8)

    def system_will_sleep(self):
        with self._condition:
            self._asleep = True
            self._condition.notify_all()

    def system_did_wake(self, now=None):
        with self._condition:
            self._asleep = False
            self._woke_at = time.monotonic() if now is None else now
            self._condition.notify_all()

    def sleep_excused(self, now=None):
        """True while asleep or within WAKE_GRACE_SECONDS after a wake."""
        now = time.monotonic() if now is None else now
        return self._asleep or (self._woke_at is not None and now - self._woke_at < WAKE_GRACE_SECONDS)

    def _wait_for_wake(self, generation):
        with self._condition:
            while self._active(generation) and self._asleep:
                self._condition.wait(timeout=5)
        return self._active(generation)

    def _active(self, generation):
        return not self._closed and generation == self.generation

    def _emit(self, generation, status, **details):
        if self._active(generation):
            self.callback(generation, status, details)

    def _wait(self, generation, seconds):
        deadline = time.monotonic() + seconds
        with self._condition:
            while self._active(generation) and time.monotonic() < deadline:
                self._condition.wait(timeout=max(0, deadline - time.monotonic()))
        return self._active(generation)

    @staticmethod
    def _terminate(proc):
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)

    def _resolve_radio(self, generation, source):
        """Probe a radio URL off the worker thread so Stop/switch/Quit stay instant.

        The probe thread is a daemon: if the session changes, the worker stops
        waiting at once and the probe ends by itself within its socket timeout.
        """
        url = normalize_url(source["url"])
        if not is_radio(url):
            raise RuntimeError("Not a radio stream address.")
        outcome = {}
        done = threading.Event()
        def probe():
            try:
                outcome["info"] = probe_stream(url)
            except Exception as exc:
                outcome["error"] = exc
            finally:
                done.set()
        threading.Thread(target=probe, daemon=True, name="radio-probe").start()
        deadline = time.monotonic() + RADIO_PROBE_DEADLINE_SECONDS
        while self._active(generation):
            if done.wait(.1):
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("The station took too long to respond. Try again.")
        else:
            return None
        if "error" in outcome:
            raise outcome["error"]
        icy_name = outcome["info"]["icy_name"]
        # Never empty: metadata may be saved straight to favorites.json, and an
        # empty title there makes the whole library fail to load.
        title = (source.get("title") or "").strip() or icy_name or urlparse(url).hostname or "Radio stream"
        print(f"Radio stream ok: {outcome['info']['mime']}, icy-name={icy_name!r}", file=sys.stderr, flush=True)
        return dict(source, title=title[:200], original_title=icy_name, is_live=True, duration=None)

    def _resolve(self, generation, source):
        if source["url"] == STREAM_URL:
            return dict(source, is_live=True)
        if is_radio(source["url"]):
            # Radio never goes to yt-dlp (DECISIONS.md, 2026-10-25 and 2026-11-30).
            return self._resolve_radio(generation, source)
        args = [YTDLP_BIN, "--ignore-config", "--no-playlist", "--skip-download",
                "--dump-single-json", "--no-warnings", "--socket-timeout", "15",
                "--retries", "1", "--remote-components", "ejs:github"]
        if os.path.exists(COOKIES_FILE):
            args += ["--cookies", COOKIES_FILE]
        # communicate drains both pipes, including large format lists.
        # Not registered with on_spawn: yt-dlp with --skip-download never
        # opens an audio output, so it cannot be mistaken for another player.
        proc = self.metadata_process = subprocess.Popen(args + [source["url"]], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.monotonic() + 45
        try:
            while self._active(generation):
                try:
                    output, error = proc.communicate(timeout=.2)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("YouTube took too long to respond. Try again.")
            else:
                return None
            if proc.returncode:
                raise RuntimeError(error.decode(errors="replace").strip()[-1500:] or "Could not load this YouTube video.")
            info = json.loads(output)
            if info.get("live_status") == "is_upcoming":
                raise RuntimeError("This live stream has not started yet.")
            # original_title is kept apart from title: a saved favorite's own name
            # wins for display, but Rename Favorite can restore the original.
            return dict(source, title=source.get("title") or info.get("title") or "YouTube audio",
                        original_title=(info.get("title") or "").strip()[:200] or None,
                        is_live=bool(info.get("is_live")), duration=info.get("duration"))
        finally:
            self._terminate(proc)
            proc.stdout.close()
            proc.stderr.close()
            self.metadata_process = None

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._request is not None or self._closed)
                if self._closed:
                    return
                generation, source = self._request
                self._request = None
            try:
                self._emit(generation, "loading")
                resolved = self._resolve(generation, source)
                if resolved is not None and self._active(generation):
                    self._emit(generation, "metadata", source=resolved)
                    self._session(generation, resolved)
            except Exception as exc:
                print(f"Playback failed: {exc}", file=sys.stderr, flush=True)
                self._emit(generation, "error", message=user_message(str(exc)))
            finally:
                self._terminate(self.process)
                self.process = None
                try:
                    os.unlink(self.socket_path)
                except FileNotFoundError:
                    pass

    def _session(self, generation, source):
        # A recorded mix stopped for sleep resumes where it was (lofi.py).
        position = source.get("resume_position") or 0
        attempt = 0
        while attempt <= MAX_AUTO_RETRIES:
            if not self._active(generation):
                return
            effective = dict(source)
            if attempt == MAX_AUTO_RETRIES and source["url"] == STREAM_URL:
                effective["url"] = FALLBACK_STREAM_URL
                print(f"Falling back to {FALLBACK_STREAM_URL}", file=sys.stderr, flush=True)
                self._emit(generation, "fallback")
            errors = collections.deque(maxlen=30)
            proc = self.process = subprocess.Popen(
                mpv_command(effective, self.volume, position, self.socket_path),
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if self.on_spawn is not None:
                self.on_spawn(proc)
            def drain(stream, buffer):
                for line in iter(stream.readline, b""):
                    buffer.append(line.decode(errors="replace").strip())
            reader = threading.Thread(target=drain, args=(proc.stderr, errors), daemon=True)
            reader.start()
            self._healthy_playback = False
            try:
                result, position = self._monitor(generation, proc, source, position)
            finally:
                self._terminate(proc)
                reader.join(timeout=2)
                proc.stderr.close()
                self.process = None
            exit_code = getattr(proc, "returncode", None)
            if not self._active(generation):
                return
            if result == "finished":
                self._emit(generation, "finished")
                return
            message = next((line for line in reversed(errors) if "error" in line.lower() or is_bot_challenge(line)), None)
            message = message or (errors[-1] if errors else result)
            # Preserve long-running radio recovery: only consecutive failures
            # exhaust the budget. Merely surviving startup isn't proof of health.
            # Reset before logging, so the attempt number in the log is the
            # one this failure really used (it used to print the stale count).
            note = ""
            if self._healthy_playback:
                attempt = 0
                note = " (after 60s+ of healthy playback, retry budget reset)"
            excused = self.sleep_excused() and not is_bot_challenge(message)
            if excused:
                note += " (system asleep or just woke, not counted)"
            print(f"mpv exited ({result}, exit code {exit_code}), attempt {attempt + 1}/{MAX_AUTO_RETRIES + 1}{note}: {message}", file=sys.stderr, flush=True)
            if excused:
                # The network and audio device come back a few seconds after
                # wake. Wait for wake, then retry slowly without using the budget.
                self._emit(generation, "reconnecting", message=message)
                if not self._wait_for_wake(generation) or not self._wait(generation, SLEEP_RETRY_BACKOFF_SECONDS):
                    return
                continue
            if attempt == MAX_AUTO_RETRIES or is_bot_challenge(message):
                raise RuntimeError(user_message(message))
            self._emit(generation, "reconnecting", message=message)
            if not self._wait(generation, RETRY_BACKOFF_SECONDS):
                return
            attempt += 1

    def _property(self, name):
        response = ipc(["get_property", name], self.socket_path)
        return response.get("data") if response and response.get("error") == "success" else None

    def _monitor(self, generation, proc, source, position):
        started = time.monotonic()
        last_progress = last_data = started
        last_position = last_cache = None
        applied_pause = False
        applied_volume = self.volume
        announced = False
        advanced = False
        progress_second = None
        while self._active(generation):
            if proc.poll() is not None:
                return "died", position
            with self._condition:
                seek = self._seek_request
                self._seek_request = None
            if seek and seek[0] == generation and not source["is_live"]:
                destination = seek[1]
                duration = source.get("duration")
                if duration:
                    destination = min(destination, max(0, duration - .1))
                response = ipc(["seek", destination, "absolute+exact"], self.socket_path)
                if response and response.get("error") == "success":
                    position = destination
                    # Seeking may require a fresh network fetch. Give it the
                    # same recovery grace as normal playback, including pause.
                    last_position = None
                    last_progress = last_data = time.monotonic()
                    self._emit(generation, "progress", position=destination)
                else:
                    print("Seek could not be applied; playback continues", file=sys.stderr, flush=True)
            if applied_volume != self.volume:
                value = self.volume
                if ipc(["set_property", "volume", value], self.socket_path):
                    applied_volume = value
            if applied_pause != self.paused:
                value = self.paused
                response = ipc(["set_property", "pause", value], self.socket_path)
                if response and response.get("error") == "success":
                    applied_pause = value
                    self._emit(generation, "paused" if value else "playing")
            pos = self._property("time-pos")
            now = time.monotonic()
            if not source["is_live"] and self._property("eof-reached"):
                duration = self._property("duration") or source.get("duration")
                # Truncated network media can also report EOF. Recover if we
                # know there should still be more than a few seconds left.
                if duration and (pos if pos is not None else position) < duration - 3:
                    return "premature end of file", position
                return "finished", 0
            if pos is not None:
                if not source["is_live"]:
                    position = pos
                    if int(pos) != progress_second:
                        progress_second = int(pos)
                        self._emit(generation, "progress", position=pos)
                if not announced:
                    announced = True
                    self._emit(generation, "paused" if applied_pause else "playing")
                if pos != last_position:
                    if last_position is not None and not applied_pause and not advanced:
                        # Real playback, not just loading: time-pos moved
                        # between two polls. The media-key code arms on this.
                        advanced = True
                        self._emit(generation, "advancing")
                    last_position = pos
                    last_progress = now
                    if now - started >= 60:
                        self._healthy_playback = True
            if applied_pause:
                last_progress = last_data = now
            else:
                cache = self._property("demuxer-cache-time")
                if cache is None or cache != last_cache:
                    last_cache = cache
                    last_data = now
                if not announced and now - started >= 60:
                    return "startup timed out", position
                if announced and now - last_progress >= NO_DATA_TIMEOUT_SECONDS and now - last_data >= NO_DATA_TIMEOUT_SECONDS:
                    return "stalled: no data received", position
                if announced and now - last_progress >= STALL_TIMEOUT_SECONDS:
                    return "stalled: playback is not advancing", position
            if not self._wait(generation, .5):
                break
        return "cancelled", position
