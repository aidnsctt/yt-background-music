"""Serial unittest suite; real mpv integration uses silent local audio."""

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import struct

from library import DEFAULT_SOURCE, Library, STREAM_URL, is_radio, normalize_url
import playback


class StationHandler(BaseHTTPRequestHandler):
    """A fake radio server. /wav streams paced silent PCM, like a live station."""

    def log_message(self, *args):
        pass

    def _send(self, status, headers, body=b""):
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        try:
            if body:
                self.wfile.write(body)
        except OSError:
            pass

    def do_GET(self):
        path = self.path.split("?")[0]
        icy = {"Content-Type": "audio/mpeg", "icy-name": "  Test FM - Pure Dance!  ", "icy-br": "128"}
        if path == "/icy":
            self._send(200, icy, b"\xff\xfb" * 64)
        elif path == "/noname":
            self._send(200, {"Content-Type": "audio/mpeg"}, b"\xff\xfb" * 64)
        elif path == "/blankname":
            self._send(200, dict(icy, **{"icy-name": "   "}), b"\xff\xfb" * 64)
        elif path == "/html":
            self._send(200, {"Content-Type": "text/html; charset=UTF-8", "Content-Length": "13"}, b"<html></html>")
        elif path == "/file":
            self._send(200, {"Content-Type": "audio/mpeg", "Content-Length": "128"}, b"\0" * 128)
        elif path == "/list":
            self._send(200, {"Content-Type": "audio/x-mpegurl"}, b"http://x.test/a.mp3\n")
        elif path == "/video":
            self._send(200, {"Content-Type": "video/mp4"})
        elif path == "/missing":
            self._send(404, {"Content-Type": "text/plain", "Content-Length": "0"})
        elif path == "/redirect":
            self._send(302, {"Location": "/icy", "Content-Length": "0"})
        elif path == "/redirect-userinfo":
            self._send(302, {"Location": f"http://user@127.0.0.1:{self.server.server_port}/icy", "Content-Length": "0"})
        elif path == "/redirect-file":
            self._send(302, {"Location": "file:///etc/passwd", "Content-Length": "0"})
        elif path == "/loop":
            self._send(302, {"Location": "/loop", "Content-Length": "0"})
        elif path == "/slow":
            time.sleep(6)
            self._send(200, icy)
        elif path == "/wav":
            # 8 kHz mono 16-bit, open-ended size, sent at real-time pace.
            header = (b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt " +
                      struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16) + b"data" + struct.pack("<I", 0xFFFFFFFF))
            self._send(200, {"Content-Type": "audio/wav", "icy-name": "Paced WAV"})
            try:
                self.wfile.write(header + b"\0\0" * 8000)
                while not self.server.stopping.is_set():
                    self.wfile.write(b"\0\0" * 800)
                    self.wfile.flush()
                    time.sleep(.1)
            except OSError:
                pass
        else:
            self._send(404, {"Content-Length": "0"})


class Station:
    def __enter__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), StationHandler)
        self.server.daemon_threads = True
        self.server.stopping = threading.Event()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def url(self, path):
        return f"http://127.0.0.1:{self.server.server_port}{path}"

    def __exit__(self, *exc):
        self.server.stopping.set()
        self.server.shutdown()
        self.server.server_close()


class LibraryTests(unittest.TestCase):
    def test_share_links_are_the_same_favorite(self):
        for url in ("https://youtu.be/rFZHOHl-L8A?si=abc", STREAM_URL + "&list=abc&t=34",
                    "https://www.youtube.com/live/rFZHOHl-L8A", "https://m.youtube.com/watch?v=rFZHOHl-L8A"):
            self.assertEqual(normalize_url(url), STREAM_URL)

    def test_rejects_nonvideo_and_untrusted_urls(self):
        for url in ("file:///tmp/video", "https://evil.test@youtube.com/watch?v=rFZHOHl-L8A",
                    "https://youtube.com/playlist?list=abc", "https://youtube.com/@LofiGirl",
                    "--script=evil", "https://youtu.be/nope",
                    # Userinfo of any kind, even empty, no host, bad ports.
                    "https://@icepool.silvacast.com/GAYFM.mp3", "https://:@icepool.silvacast.com/GAYFM.mp3",
                    "https://user:pw@icepool.silvacast.com/GAYFM.mp3", "http:///GAYFM.mp3", "https://",
                    "https://icepool.silvacast.com:99999/GAYFM.mp3", "https://icepool.silvacast.com:abc/x",
                    "https://bad_host!.test/x", "ftp://icepool.silvacast.com/GAYFM.mp3",
                    "https://radio.test/a stream.mp3",
                    # Malformed YouTube hosts are rejected, never treated as radio.
                    "https://music.youtube.com/watch?v=rFZHOHl-L8A", "https://www.youtube.com:8443/watch?v=rFZHOHl-L8A",
                    "https://www.youtube-nocookie.com/embed/rFZHOHl-L8A", "https://youtube.com/watch?v=short"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                normalize_url(url)
            self.assertFalse(is_radio(url) and "youtu" in url, url)

    def test_radio_stream_urls_are_accepted_unchanged(self):
        url = "https://icepool.silvacast.com/GAYFM.mp3"
        self.assertEqual(normalize_url("  " + url + "  "), url)
        self.assertTrue(is_radio(url))
        self.assertEqual(normalize_url("HTTP://Radio.Example.test:8000/live?sid=1&x=Y#frag"),
                         "http://radio.example.test:8000/live?sid=1&x=Y")
        # A look-alike host is just another radio host: it never reaches yt-dlp.
        self.assertTrue(is_radio(normalize_url("https://youtube.com.evil.test/watch?v=rFZHOHl-L8A")))
        self.assertTrue(is_radio("http://127.0.0.1:8000/stream"))
        for url in (STREAM_URL, playback.FALLBACK_STREAM_URL, "https://youtu.be/rFZHOHl-L8A", "/tmp/x.wav"):
            self.assertFalse(is_radio(url), url)

    def test_mixed_favorites_file_loads(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "favorites.json"
            entries = [{"url": "https://www.youtube.com/watch?v=jfKfPfyJRdk", "title": "A mix"},
                       {"url": "https://icepool.silvacast.com/GAYFM.mp3", "title": "GAY FM"}]
            path.write_text(json.dumps({"version": 1, "favorites": entries}))
            library = Library(path)
            self.assertIsNone(library.error)
            self.assertEqual(library.items, entries)

    def test_add_refuses_an_empty_title(self):
        with tempfile.TemporaryDirectory() as directory:
            library = Library(Path(directory) / "favorites.json")
            with self.assertRaises(OSError):
                library.add({"url": "https://icepool.silvacast.com/GAYFM.mp3", "title": "  "})
            self.assertFalse((Path(directory) / "favorites.json").exists())

    def test_channel_live(self):
        self.assertEqual(normalize_url("https://youtube.com/@LofiGirl/live?si=abc"), playback.FALLBACK_STREAM_URL)

    def test_roundtrip_duplicate_default_and_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested/favorites.json"
            library = Library(path)
            library.add(DEFAULT_SOURCE)
            self.assertFalse(path.exists())
            source = {"url": "https://www.youtube.com/watch?v=jfKfPfyJRdk", "title": "A mix"}
            library.add(source)
            library.add(source)
            self.assertEqual(Library(path).items, [source])
            library.save([dict(source, title="Renamed")])
            self.assertEqual(Library(path).items[0]["title"], "Renamed")
            library.save([])
            self.assertEqual(Library(path).items, [])

    def test_corrupt_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "favorites.json"
            path.write_text("broken json")
            library = Library(path)
            self.assertIsNotNone(library.error)
            with self.assertRaises(OSError):
                library.save([])
            self.assertEqual(path.read_text(), "broken json")

    def test_failed_atomic_write_preserves_old_library(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "favorites.json"
            library = Library(path)
            library.save([])
            with patch("library.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    library.save([{"url": STREAM_URL, "title": "Changed"}])
            self.assertEqual(json.loads(path.read_text())["favorites"], [])
            self.assertEqual(library.items, [])
            self.assertEqual(len(list(path.parent.iterdir())), 1)


class PlaybackTests(unittest.TestCase):
    def test_live_playback_ignores_seek_requests(self):
        engine = playback.Playback(lambda *args: None)
        class Process:
            def poll(self):
                return None
        engine.seek(120)
        with patch.object(engine, "_property", return_value=1), patch("playback.ipc") as command, patch.object(engine, "_wait", return_value=False):
            engine._monitor(0, Process(), {"is_live": True}, 0)
            command.assert_not_called()
        engine.close()

    def test_live_and_recorded_profiles(self):
        live = playback.mpv_command(dict(DEFAULT_SOURCE, is_live=True), 70)
        vod = playback.mpv_command(dict(DEFAULT_SOURCE, is_live=False), 40, 512)
        self.assertIn("--demuxer-lavf-o=live_start_index=-60", live)
        self.assertIn("--ytdl-format=234/233/91/bestaudio/best", live)
        self.assertIn("--keep-open=yes", vod)
        self.assertIn("--start=512.000", vod)
        self.assertNotIn("--demuxer-lavf-o=live_start_index=-60", vod)

    def test_cancel_during_metadata_does_not_start_old_source(self):
        started, release, selected = threading.Event(), threading.Event(), []
        engine = playback.Playback(lambda *args: None)
        def resolve(generation, source):
            if source["title"] == "Old":
                started.set()
                release.wait(2)
            return dict(source, is_live=False)
        with patch.object(engine, "_resolve", side_effect=resolve), patch.object(engine, "_session", side_effect=lambda g, s: selected.append(s["title"])):
            engine.play(dict(DEFAULT_SOURCE, title="Old"))
            self.assertTrue(started.wait(2))
            engine.play(dict(DEFAULT_SOURCE, title="New"))
            release.set()
            deadline = time.monotonic() + 2
            while not selected and time.monotonic() < deadline:
                time.sleep(.01)
            engine.close()
        self.assertEqual(selected, ["New"])

    def test_custom_source_never_falls_back_and_retries_resume_position(self):
        engine = playback.Playback(lambda *args: None)
        source = {"url": "https://www.youtube.com/watch?v=jfKfPfyJRdk", "title": "Mix", "is_live": False}
        class Process:
            def __init__(self):
                import io
                self.stderr = io.BytesIO(b"ERROR: network\n")
            def poll(self):
                return 1
        with patch("playback.subprocess.Popen", side_effect=lambda *a, **k: Process()) as spawn, patch.object(engine, "_monitor", return_value=("died", 123)), patch.object(engine, "_wait", return_value=True):
            with self.assertRaises(RuntimeError):
                engine._session(engine.generation, source)
            self.assertEqual(len(spawn.call_args_list), 4)
            for call in spawn.call_args_list:
                self.assertEqual(call.args[0][-1], source["url"])
            self.assertIn("--start=123.000", spawn.call_args_list[1].args[0])
        engine.close()

    def test_internal_result_words_are_mapped_to_plain_text(self):
        self.assertEqual(playback.user_message("died"), "The player stopped unexpectedly.")
        self.assertEqual(playback.user_message(""), "The player stopped unexpectedly.")
        self.assertEqual(playback.user_message("startup timed out"), "The stream took too long to start.")
        # Real mpv/yt-dlp messages pass through unchanged.
        self.assertEqual(playback.user_message("ERROR: Video unavailable"), "ERROR: Video unavailable")

    def _dying_session(self, engine, results):
        import io
        class Process:
            returncode = 2
            def __init__(self):
                self.stderr = io.BytesIO(b"")
            def poll(self):
                return 2
        log = io.StringIO()
        with patch("playback.subprocess.Popen", side_effect=lambda *a, **k: Process()) as spawn, \
             patch.object(engine, "_monitor", side_effect=results), \
             patch.object(engine, "_wait", return_value=True), patch("sys.stderr", log):
            try:
                engine._session(engine.generation, dict(DEFAULT_SOURCE, is_live=True))
                error = None
            except RuntimeError as exc:
                error = exc
        return error, len(spawn.call_args_list), log.getvalue()

    def test_empty_stderr_death_shows_plain_text_and_logs_exit_code(self):
        engine = playback.Playback(lambda *args: None)
        try:
            error, spawns, log = self._dying_session(engine, [("died", 0)] * 4)
        finally:
            engine.close()
        self.assertEqual(str(error), "The player stopped unexpectedly.")
        self.assertEqual(spawns, 4)
        self.assertIn("mpv exited (died, exit code 2), attempt 4/4: died", log)

    def test_failures_during_sleep_or_wake_grace_do_not_use_the_budget(self):
        engine = playback.Playback(lambda *args: None)
        try:
            engine.system_did_wake()
            error, spawns, log = self._dying_session(engine, [("died", 0)] * 6 + [("finished", 0)])
            self.assertIsNone(error)
            self.assertEqual(spawns, 7)
            self.assertEqual(log.count("not counted"), 6)
            self.assertNotIn("Falling back", log)
            # Past the grace window, failures count again.
            engine.system_did_wake(now=time.monotonic() - playback.WAKE_GRACE_SECONDS - 1)
            self.assertFalse(engine.sleep_excused())
            engine.system_will_sleep()
            self.assertTrue(engine.sleep_excused())
        finally:
            engine.close()

    def test_healthy_reset_is_logged_with_the_real_attempt(self):
        engine = playback.Playback(lambda *args: None)
        def monitor(*_):
            engine._healthy_playback = True
            return ("died", 0)
        try:
            with patch.object(engine, "_wait", side_effect=[True, False]):
                import io
                class Process:
                    returncode = 1
                    def __init__(self):
                        self.stderr = io.BytesIO(b"")
                    def poll(self):
                        return 1
                log = io.StringIO()
                with patch("playback.subprocess.Popen", side_effect=lambda *a, **k: Process()), patch.object(engine, "_monitor", side_effect=monitor), patch("sys.stderr", log):
                    engine._session(engine.generation, dict(DEFAULT_SOURCE, is_live=True))
        finally:
            engine.close()
        self.assertIn("attempt 1/4 (after 60s+ of healthy playback, retry budget reset)", log.getvalue())

    def test_paused_clock_is_not_a_stall(self):
        engine = playback.Playback(lambda *args: None)
        engine.paused = True
        class Process:
            def poll(self):
                return None
        def prop(name):
            return {"time-pos": 10, "eof-reached": False, "demuxer-cache-time": 10}.get(name)
        with patch.object(engine, "_property", side_effect=prop), patch("playback.ipc", return_value={"error":"success"}), patch.object(engine, "_wait", side_effect=[True, True, False]), patch("playback.NO_DATA_TIMEOUT_SECONDS", 0), patch("playback.STALL_TIMEOUT_SECONDS", 0):
            self.assertEqual(engine._monitor(0, Process(), {"is_live": False}, 10), ("cancelled", 10))
        engine.close()

    def test_premature_eof_is_recoverable(self):
        engine = playback.Playback(lambda *args: None)
        class Process:
            def poll(self):
                return None
        with patch.object(engine, "_property", side_effect=lambda name: {"time-pos": 50, "eof-reached": True, "duration": 3600}.get(name)):
            result, position = engine._monitor(0, Process(), {"is_live": False}, 49)
            self.assertEqual(result, "premature end of file")
            self.assertEqual(position, 49)
        engine.close()


class RadioTests(unittest.TestCase):
    def resolve(self, url, title=""):
        engine = playback.Playback(lambda *args: None)
        try:
            # Radio must never start a subprocess (yt-dlp) while resolving.
            with patch("playback.subprocess.Popen", side_effect=AssertionError("spawned a process")) as spawn:
                result = engine._resolve(engine.generation, {"url": url, "title": title})
                spawn.assert_not_called()
            return result
        finally:
            engine.close()

    def test_radio_mpv_args(self):
        command = playback.mpv_command({"url": "https://icepool.silvacast.com/GAYFM.mp3", "is_live": True}, 0)
        self.assertIn("--ytdl=no", command)
        self.assertIn("--cache-secs=30", command)
        self.assertIn("--cache-pause-wait=5", command)
        self.assertEqual(command[-1], "https://icepool.silvacast.com/GAYFM.mp3")
        for arg in command:
            self.assertFalse(arg.startswith(("--ytdl-format", "--ytdl-raw-options", "--demuxer-lavf-o")), arg)
        # The radio pause-for-cache wait must stay well inside both stall timers.
        self.assertLess(playback.RADIO_CACHE_PAUSE_WAIT * 2, playback.NO_DATA_TIMEOUT_SECONDS)
        self.assertLess(playback.RADIO_CACHE_PAUSE_WAIT * 2, playback.STALL_TIMEOUT_SECONDS)
        youtube = playback.mpv_command(dict(DEFAULT_SOURCE, is_live=True), 70)
        self.assertIn("--ytdl=yes", youtube)

    def test_icy_stream_is_accepted_and_named(self):
        with Station() as station:
            resolved = self.resolve(station.url("/icy"))
            self.assertEqual(resolved["title"], "Test FM - Pure Dance!")
            self.assertEqual(resolved["original_title"], "Test FM - Pure Dance!")
            self.assertTrue(resolved["is_live"])
            # A saved name wins over icy-name; original_title is still kept.
            saved = self.resolve(station.url("/icy"), "My station")
            self.assertEqual((saved["title"], saved["original_title"]), ("My station", "Test FM - Pure Dance!"))

    def test_title_falls_back_to_hostname_never_empty(self):
        with Station() as station:
            for path in ("/noname", "/blankname"):
                resolved = self.resolve(station.url(path))
                self.assertEqual(resolved["title"], "127.0.0.1")
                self.assertIsNone(resolved["original_title"])

    def test_rejected_responses(self):
        cases = {"/html": playback.WEB_PAGE_MESSAGE, "/file": "This looks like a file, not a live stream.",
                 "/list": playback.PLAYLIST_MESSAGE, "/video": "Unsupported stream type: video/mp4",
                 "/missing": "The station returned HTTP 404.",
                 "/redirect-userinfo": "The station redirected to an address that is not allowed.",
                 "/redirect-file": "The station redirected to an address that is not allowed.",
                 "/loop": "The station redirected more than 5 times."}
        with Station() as station:
            for path, text in cases.items():
                with self.subTest(path=path), self.assertRaises(RuntimeError) as caught:
                    self.resolve(station.url(path))
                self.assertEqual(str(caught.exception), text)
        with self.assertRaises(RuntimeError) as caught:
            self.resolve(station.url("/icy"))  # server is gone now
        self.assertIn("refused", str(caught.exception))

    def test_redirect_is_followed_and_validated(self):
        with Station() as station:
            self.assertEqual(playback.probe_stream(station.url("/redirect"))["url"], station.url("/icy"))
            self.assertEqual(self.resolve(station.url("/redirect"))["title"], "Test FM - Pure Dance!")

    def test_save_and_reload_round_trip(self):
        with Station() as station, tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "favorites.json"
            for url in (station.url("/icy"), station.url("/noname")):
                Library(path).add(self.resolve(url))
            reloaded = Library(path)
            self.assertIsNone(reloaded.error)
            self.assertEqual(reloaded.items, [{"url": station.url("/icy"), "title": "Test FM - Pure Dance!"},
                                              {"url": station.url("/noname"), "title": "127.0.0.1"}])

    def test_stop_during_slow_station_returns_promptly(self):
        events = []
        with Station() as station:
            engine = playback.Playback(lambda g, s, d: events.append(s))
            with patch("playback.subprocess.Popen", side_effect=AssertionError("spawned a process")):
                engine.play({"url": station.url("/slow"), "title": ""})
                deadline = time.monotonic() + 2
                while "loading" not in events and time.monotonic() < deadline:
                    time.sleep(.02)
                time.sleep(.3)
                started = time.monotonic()
                engine.stop()
                engine.close()
                elapsed = time.monotonic() - started
            self.assertLess(elapsed, 1.5)
            self.assertFalse(engine._thread.is_alive())
            self.assertNotIn("metadata", events)
            self.assertNotIn("error", events)


class NativeUITests(unittest.TestCase):
    def test_native_dialogs_and_checkbox(self):
        import dialogs
        def inspect_alert(alert):
            self.assertEqual(alert.messageText(), "Play a YouTube link")
            self.assertIsInstance(alert.accessoryView(), dialogs.EditingField)
            self.assertEqual(alert.suppressionButton().state(), 0)
            alert.accessoryView().setStringValue_(STREAM_URL)
            alert.suppressionButton().setState_(1)
            return 0
        with patch("dialogs.run_alert", side_effect=inspect_alert):
            self.assertEqual(dialogs.text_dialog("Play a YouTube link", "Paste", save_option=True), (STREAM_URL, True))
        with patch("dialogs.run_alert", return_value=1):
            self.assertEqual(dialogs.manage_dialog([DEFAULT_SOURCE])[0], "rename")

    def test_menu_duplicates_and_stale_callbacks(self):
        from lofi import LofiPlayer
        with tempfile.TemporaryDirectory() as directory, patch.object(LofiPlayer, "_setup_media_keys"), patch.object(LofiPlayer, "_make_audio_sessions", return_value=None), patch("lofi.Library", return_value=Library(Path(directory) / "favorites.json")):
            app = LofiPlayer()
            try:
                app.library.save([
                    {"url": "https://www.youtube.com/watch?v=jfKfPfyJRdk", "title": "Same name"},
                    {"url": "https://www.youtube.com/watch?v=CFGLoQIhmow", "title": "Same name"},
                ])
                app._rebuild_menu()
                self.assertEqual(len(app._favorite_items), 3)
                queued, opened = [], []
                with patch("lofi.AppHelper.callAfter", side_effect=queued.append):
                    app._schedule_dialog(lambda: opened.append(True))
                    app._schedule_dialog(lambda: opened.append(False))
                    self.assertEqual(opened, [])
                    self.assertEqual(len(queued), 1)
                    queued.pop()()
                    self.assertEqual(opened, [True])
                    self.assertFalse(app._dialog_open)
                with patch.object(app, "_update_ui", side_effect=lambda fn: fn()):
                    app._playback_event(app.player.generation - 1, "error", {"message": "Old failure"})
                    self.assertEqual(app.status, "stopped")
                    app._playback_event(app.player.generation, "metadata", {"source": {"url": "https://www.youtube.com/watch?v=CFGLoQIhmow", "title": "YouTube title", "is_live": False}})
                    self.assertEqual(app.source["title"], "Same name")
                    app.status = "playing"
                    app._refresh_ui()
                    app.source["duration"] = 3700
                    app._playback_event(app.player.generation, "progress", {"position": 81})
                    self.assertEqual(app.status, "playing")
                    self.assertEqual(app.popover.time_label.stringValue(), "1:21 / 1:01:40")
                    app.toggle(None)
                    self.assertTrue(app.player.paused)
                    self.assertEqual(app.play_pause_button.title, "▶  Resume")
                    app.toggle(None)
                    self.assertFalse(app.player.paused)
            finally:
                app.player.close()

    def test_will_sleep_stops_playback_and_wake_does_not_resume(self):
        from lofi import LofiPlayer
        mix = {"url": "https://www.youtube.com/watch?v=CFGLoQIhmow", "title": "Mix", "is_live": False, "duration": 3600}
        with tempfile.TemporaryDirectory() as directory, patch.object(LofiPlayer, "_setup_media_keys"), patch.object(LofiPlayer, "_make_audio_sessions", return_value=None), patch("lofi.Library", return_value=Library(Path(directory) / "favorites.json")):
            app = LofiPlayer()
            try:
                with patch.object(app.player, "stop") as stop, patch.object(app.player, "play") as play, patch.object(app, "_log") as log:
                    # Nothing playing: nothing to stop.
                    app._on_will_sleep()
                    stop.assert_not_called()
                    self.assertEqual(app.status, "stopped")
                    app._on_did_wake()

                    app.source = dict(mix)
                    app.status = "playing"
                    app.position = 300
                    app._refresh_ui()
                    app._on_will_sleep()
                    stop.assert_called_once()
                    self.assertTrue(app.player._asleep)
                    self.assertEqual(app.status, "sleep")
                    self.assertFalse(app.is_playing)
                    lines = [call.args[0] for call in log.call_args_list]
                    self.assertTrue(any(line.startswith("playback: stopped for sleep (was playing, position 300s)") for line in lines))

                    # Wake shows Resume, never an error, and plays nothing.
                    app._on_did_wake()
                    play.assert_not_called()
                    self.assertFalse(app.player._asleep)
                    self.assertTrue(app.player.sleep_excused())
                    self.assertEqual(app.status, "sleep")
                    self.assertEqual(app.play_pause_button.title, "▶  Resume")
                    self.assertEqual(app._detail.title, "Recorded mix · Paused for sleep")
                    self.assertTrue(app._error_item._menuitem.isHidden())
                    texts = {view.stringValue() for view in app.popover.content.subviews() if hasattr(view, "stringValue")}
                    self.assertIn("Paused for sleep", texts)
                    self.assertNotIn("Playback unavailable", texts)

                    # Resume continues the mix where it stopped.
                    app.toggle(None)
                    self.assertEqual(play.call_args.args[0]["resume_position"], 300)
                    self.assertEqual(app.status, "loading")

                    # A later normal play does not carry the old position.
                    app._select_source(dict(mix))
                    self.assertNotIn("resume_position", play.call_args.args[0])

                    # A failure reaching the UI never shows the bare word.
                    with patch.object(app, "_update_ui", side_effect=lambda fn: fn()):
                        app._playback_event(app.player.generation, "error", {"message": playback.user_message("died")})
                    self.assertEqual(app._error_item.title, "The player stopped unexpectedly.")
            finally:
                app.player.close()

    def test_favorite_row_count_rules(self):
        from popover import list_visible_rows
        self.assertEqual(list_visible_rows(4, 400), 4)
        self.assertEqual(list_visible_rows(8, 400, 2000), 8)
        self.assertEqual(list_visible_rows(12, 400, 2000), 8)
        # Small screen: fewer whole rows, never below two.
        self.assertEqual(list_visible_rows(8, 400, 600), 4)
        self.assertEqual(list_visible_rows(8, 400, 300), 2)
        self.assertEqual(list_visible_rows(1, 400, 300), 1)

    def test_favorites_list_shows_whole_rows_and_error_does_not_shrink_it(self):
        from lofi import LofiPlayer
        from AppKit import NSScrollView
        import popover
        def favorites(n):
            return [{"url": f"https://www.youtube.com/watch?v=aaaaaaaaa{i:02}", "title": f"Mix {i}"} for i in range(n)]
        with tempfile.TemporaryDirectory() as directory, patch.object(LofiPlayer, "_setup_media_keys"), patch.object(LofiPlayer, "_make_audio_sessions", return_value=None), patch("lofi.Library", return_value=Library(Path(directory) / "favorites.json")), patch.object(popover.PlayerPopover, "screen_height", return_value=2000):
            app = LofiPlayer()
            try:
                def layout():
                    app.popover.signature = None
                    app.popover.render()
                    content = app.popover.content
                    scrolls = [v for v in content.subviews() if isinstance(v, NSScrollView)]
                    rows = [v for v in content.subviews() if v.accessibilityLabel() and v.accessibilityLabel().startswith(("Mix ", "Lofi Girl"))]
                    return scrolls, rows, content.frame().size.height
                # 7 favorites + Lofi Girl = 8: all rows, no scroll area.
                app.library.save(favorites(7))
                scrolls, rows, height = layout()
                self.assertEqual(scrolls, [])
                self.assertEqual(len(rows), 8)
                self.assertEqual([r.frame().origin.y - rows[0].frame().origin.y for r in rows], [i * 38 for i in range(8)])
                # Error state keeps every row; the popover only grows.
                app._error_item.title = "The player stopped unexpectedly."
                app.status = "error"
                scrolls, rows, error_height = layout()
                self.assertEqual((scrolls, len(rows)), ([], 8))
                self.assertGreater(error_height, height)
                # Above 8: a scroll area exactly 8 whole rows tall.
                app.status = "stopped"
                app.library.save(favorites(11))
                scrolls, rows, _ = layout()
                self.assertEqual(len(scrolls), 1)
                self.assertEqual(scrolls[0].frame().size.height, 8 * 38)
                self.assertEqual(scrolls[0].documentView().frame().size.height, 12 * 38)
                self.assertEqual(len(scrolls[0].documentView().subviews()), 12)
                # The popover is clamped to a small screen with whole rows.
                with patch.object(popover.PlayerPopover, "screen_height", return_value=700):
                    scrolls, _, small_height = layout()
                    self.assertLessEqual(small_height, 700 - popover.SCREEN_MARGIN)
                    self.assertEqual(scrolls[0].frame().size.height % 38, 0)
            finally:
                app.player.close()

    def test_rename_current_favorite(self):
        from lofi import LofiPlayer
        saved_url, other_url = "https://www.youtube.com/watch?v=jfKfPfyJRdk", "https://www.youtube.com/watch?v=CFGLoQIhmow"
        with tempfile.TemporaryDirectory() as directory, patch.object(LofiPlayer, "_setup_media_keys"), patch.object(LofiPlayer, "_make_audio_sessions", return_value=None), patch("lofi.Library", return_value=Library(Path(directory) / "favorites.json")):
            app = LofiPlayer()
            path = Path(directory) / "favorites.json"
            def row_state():
                app._refresh_ui()
                row = app.popover.save_row
                return row.accessibilityLabel(), bool(row.isEnabled()), app._save_item.title, app._save_item.callback
            def metadata(url, original_title):
                app._playback_event(app.player.generation, "metadata", {"source": {"url": url, "title": "ignored", "original_title": original_title, "is_live": False}})
            try:
                app.library.save([{"url": saved_url, "title": "YouTube name"}])
                app._rebuild_menu()
                with patch.object(app, "_update_ui", side_effect=lambda fn: fn()), patch.object(app.player, "play"):
                    # Lofi Girl keeps the disabled pinned status in both UIs.
                    self.assertEqual(row_state(), ("Saved to Favorites", False, "Saved to Favorites", None))
                    app._select_source({"url": other_url, "title": ""})
                    self.assertEqual(row_state(), ("Save Current to Favorites…", True, "Save Current to Favorites…", app._save_current))
                    app._select_source(app.library.items[0])
                    self.assertEqual(row_state(), ("Rename Favorite…", True, "Rename Favorite…", app._rename_current))
                    metadata(saved_url, "YouTube name")

                    # A rename is saved, and later metadata keeps it.
                    with patch("lofi.text_dialog", return_value=("My mix", False)) as dialog:
                        app._rename_current_dialog()
                    self.assertIn("Leave empty", dialog.call_args.args[1])
                    self.assertEqual(dialog.call_args.args[2], "YouTube name")
                    self.assertEqual(json.loads(path.read_text())["favorites"], [{"url": saved_url, "title": "My mix"}])
                    self.assertEqual(app.source["title"], "My mix")
                    metadata(saved_url, "YouTube name")
                    self.assertEqual(app.source["title"], "My mix")

                    # Cancel changes nothing; an empty name restores the YouTube title.
                    with patch("lofi.text_dialog", return_value=None):
                        app._rename_current_dialog()
                    self.assertEqual(app.library.items[0]["title"], "My mix")
                    with patch("lofi.text_dialog", return_value=("", False)):
                        app._rename_current_dialog()
                    self.assertEqual(Library(path).items[0]["title"], "YouTube name")
                    self.assertEqual(app.source["title"], "YouTube name")

                    # Without a known original title, an empty name is refused.
                    app._select_source(app.library.items[0] | {"url": other_url})
                    app._select_source(app.library.items[0])
                    self.assertIsNone(app._original_title)
                    with patch("lofi.text_dialog", return_value=("", False)) as dialog, patch("lofi.message") as refused:
                        app._rename_current_dialog()
                    self.assertNotIn("Leave empty", dialog.call_args.args[1])
                    refused.assert_called_once()
                    self.assertEqual(refused.call_args.args[0], "A name is required")
                    self.assertEqual(Library(path).items[0]["title"], "YouTube name")
            finally:
                app.player.close()


@unittest.skipUnless(Path(playback.MPV_BIN).exists(), "mpv is required")
class FakeAudio:
    """Stands in for AudioSessions.output_pids: a set of pids, or a failure."""

    def __init__(self):
        self.pids = set()
        self.fail = False

    def __call__(self):
        if self.fail:
            raise OSError("AudioObjectGetPropertyData(sel=1885958767) err=560947818")
        return set(self.pids)


class FakeProc:
    def __init__(self, pid):
        self.pid = pid
        self.returncode = None

    def poll(self):
        return self.returncode


OWN = 100        # this app
SPOTIFY = 4242   # "Spotify Helper"


class MediaKeyTests(unittest.TestCase):
    def make(self):
        import mediakeys
        audio = FakeAudio()
        state = mediakeys.MediaKeyState(sample_fn=audio, own_pids_fn=lambda: {OWN},
                                        name_fn=lambda pid: "Spotify Helper")
        return mediakeys, audio, state

    def play_and_stop(self, state, t, reached=True):
        state.on_play_started()
        state.tick(t, True)
        if reached:
            state.on_playback_reached()
        state.tick(t + .5, True)
        return state.on_stopped()

    def test_decide_play_key(self):
        from mediakeys import decide_play_key, REASON_SAMPLE, REASON_OTHER_AUDIO, REASON_NEVER_PLAYED
        self.assertEqual(decide_play_key(True, False, False, None, True), (True, "stop", "stopped lofi"))
        self.assertEqual(decide_play_key(False, True, True, .4, False), (True, "start", "lofi was last playing"))
        self.assertEqual(decide_play_key(False, False, True, .4, False), (False, None, REASON_NEVER_PLAYED))
        self.assertEqual(decide_play_key(False, True, True, .4, True), (False, None, REASON_OTHER_AUDIO))
        self.assertEqual(decide_play_key(False, True, False, .4, False), (False, None, REASON_SAMPLE))
        self.assertEqual(decide_play_key(False, True, True, 1.6, False), (False, None, REASON_SAMPLE))
        self.assertEqual(decide_play_key(False, True, True, None, False), (False, None, REASON_SAMPLE))

    def test_normal_stop_then_play_is_claimed(self):
        mk, audio, state = self.make()
        line = self.play_and_stop(state, 0)
        self.assertTrue(state.armed)
        self.assertIn("Play will resume lofi", line)
        state.tick(1.0, False)
        self.assertEqual(state.decide(1.2, False), (True, "start", "lofi was last playing"))

    def test_bug_spotify_paused_after_lofi_stopped_passes(self):
        mk, audio, state = self.make()
        self.play_and_stop(state, 0)
        audio.pids = {SPOTIFY}
        lines = state.tick(1.0, False)
        self.assertEqual(lines, ["media-keys: other audio seen (Spotify Helper) — Play now goes to macOS"])
        self.assertFalse(state.armed)
        audio.pids = set()  # Spotify paused: its output drops to 0
        self.assertEqual(state.tick(1.5, False), ["media-keys: other audio stopped"])
        self.assertTrue(state.sample_valid)
        self.assertFalse(state.armed)  # absence of output never re-arms
        self.assertEqual(state.decide(1.6, False), (False, None, mk.REASON_OTHER_AUDIO))

    def test_startup_with_spotify_already_paused_passes(self):
        mk, audio, state = self.make()
        state.tick(0, False)
        self.assertTrue(state.sample_valid)
        self.assertEqual(state.decide(.2, False), (False, None, mk.REASON_NEVER_PLAYED))

    def test_overlap_spotify_pauses_before_lofi_stops(self):
        mk, audio, state = self.make()
        state.on_play_started()
        state.on_playback_reached()
        state.tick(0, True)
        audio.pids = {SPOTIFY}
        state.tick(.5, True)
        self.assertTrue(state.tainted)
        audio.pids = set()
        state.tick(1.0, True)
        line = state.on_stopped()
        self.assertFalse(state.armed)
        self.assertIn(mk.REASON_OVERLAP, line)
        state.tick(1.5, False)
        self.assertEqual(state.decide(1.6, False), (False, None, mk.REASON_OVERLAP))

    def test_stale_sample_passes(self):
        mk, audio, state = self.make()
        self.play_and_stop(state, 0)
        self.assertTrue(state.armed)
        self.assertEqual(state.decide(2.6, False), (False, None, mk.REASON_SAMPLE))

    def test_tick_gap_disarms(self):
        mk, audio, state = self.make()
        self.play_and_stop(state, 0)
        lines = state.tick(2.1, False)
        self.assertFalse(state.armed)
        self.assertIn("main thread stalled or the Mac slept", lines[0])
        self.assertEqual(state.decide(2.2, False), (False, None, mk.REASON_GAP))

    def test_tick_gap_while_playing_taints(self):
        mk, audio, state = self.make()
        state.on_play_started()
        state.on_playback_reached()
        state.tick(0, True)
        state.tick(5, True)
        self.assertTrue(state.tainted)
        state.on_stopped()
        self.assertFalse(state.armed)

    def test_wake_disarms(self):
        mk, audio, state = self.make()
        self.play_and_stop(state, 0)
        state.on_wake(False)
        self.assertFalse(state.armed)
        self.assertFalse(state.sample_valid)

    def test_stop_during_loading_does_not_arm(self):
        mk, audio, state = self.make()
        line = self.play_and_stop(state, 0, reached=False)
        self.assertFalse(state.armed)
        self.assertIn(mk.REASON_NOT_REACHED, line)

    def test_sample_failure_disarms_and_logs_once_per_streak(self):
        mk, audio, state = self.make()
        self.play_and_stop(state, 0)
        audio.fail = True
        first = state.tick(1.0, False)
        self.assertEqual(len(first), 1)
        self.assertIn("CoreAudio sample failed", first[0])
        self.assertFalse(state.sample_valid)
        self.assertFalse(state.armed)
        self.assertEqual(state.tick(1.5, False), [])
        audio.fail = False
        self.assertEqual(state.tick(2.0, False), ["media-keys: CoreAudio sample works again"])
        self.assertFalse(state.armed)  # recovery does not re-arm

    def test_failure_while_playing_taints(self):
        mk, audio, state = self.make()
        state.on_play_started()
        state.on_playback_reached()
        audio.fail = True
        state.tick(0, True)
        audio.fail = False
        state.tick(.5, True)
        state.on_stopped()
        self.assertFalse(state.armed)
        self.assertEqual(state.disarm_reason, mk.REASON_SAMPLE)

    def test_own_pid_audio_is_ignored(self):
        mk, audio, state = self.make()
        self.play_and_stop(state, 0)
        audio.pids = {OWN}
        self.assertEqual(state.tick(1.0, False), [])
        self.assertTrue(state.armed)
        self.assertFalse(state.other_now)

    def test_no_probe_never_starts(self):
        import mediakeys
        state = mediakeys.MediaKeyState(sample_fn=None)
        state.on_play_started()
        state.on_playback_reached()
        state.tick(0, True)
        state.on_stopped()
        state.tick(.5, False)
        self.assertFalse(state.decide(.6, False)[0])

    def test_own_pids_leave_only_after_reaped(self):
        from mediakeys import OwnPids
        registry = OwnPids(self_pid=OWN)
        proc = FakeProc(555)
        registry.register(proc)
        self.assertEqual(registry.pids(), {OWN, 555})
        self.assertEqual(registry.pids(), {OWN, 555})  # still alive: stays
        proc.returncode = 0
        self.assertEqual(registry.pids(), {OWN})

    def test_latch_down_up_and_repeat(self):
        from mediakeys import KeyLatch, KEY_DOWN, KEY_UP
        latch, calls = KeyLatch(), []
        def decide():
            calls.append(1)
            return (True, "start", "lofi was last playing")
        self.assertEqual(latch.on_event(KEY_DOWN, False, decide), (True, "start", "lofi was last playing"))
        self.assertEqual(latch.on_event(KEY_DOWN, True, decide), (True, None, None))   # auto-repeat
        self.assertEqual(latch.on_event(KEY_UP, False, decide), (True, None, None))
        self.assertEqual(len(calls), 1)
        self.assertEqual(latch.on_event(KEY_UP, False, decide), (False, None, None))   # orphan up
        self.assertEqual(latch.on_event(KEY_DOWN, True, decide), (False, None, None))  # orphan repeat
        latch.on_event(KEY_DOWN, False, lambda: (False, None, "x"))
        latch.reset()
        self.assertEqual(latch.on_event(KEY_UP, False, decide), (False, None, None))
        self.assertEqual(len(calls), 1)

    def test_app_tap_callback_end_to_end(self):
        """Real LofiPlayer + real NSEvent through the tap callback."""
        from AppKit import NSEvent
        import lofi
        from lofi import LofiPlayer
        audio = FakeAudio()
        fake_sessions = type("S", (), {"output_pids": staticmethod(audio)})()

        def key(state):
            event = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                14, (0, 0), 0xA00, 0, 0, None, 8, (16 << 16) | (state << 8), -1)
            return event.CGEvent()

        with tempfile.TemporaryDirectory() as directory, patch.object(LofiPlayer, "_setup_media_keys"), patch.object(LofiPlayer, "_make_audio_sessions", return_value=fake_sessions), patch("lofi.Library", return_value=Library(Path(directory) / "favorites.json")):
            app = LofiPlayer()
            queued = []
            clock = [100.0]
            try:
                with patch("lofi.AppHelper.callAfter", side_effect=lambda fn, *a: queued.append((fn, a))), \
                     patch("lofi.time.monotonic", side_effect=lambda: clock[0]), \
                     patch.object(app.player, "play"), patch.object(app.player, "stop"), \
                     patch.object(app, "_update_ui", side_effect=lambda fn: fn()):
                    def press():
                        down = app._media_key_tap_callback(None, lofi.NX_SYSDEFINED, key(0x0A), None)
                        up = app._media_key_tap_callback(None, lofi.NX_SYSDEFINED, key(0x0B), None)
                        actions = [fn for fn, _ in queued if fn == app.toggle]
                        logs = [a[0] for fn, a in queued if fn == app._log]
                        queued.clear()
                        for _ in actions:
                            app.toggle(None)
                        return down is None, up is None, len(actions), logs
                    def tick():
                        clock[0] += .5
                        app._media_key_tick()

                    tick()
                    # Launch: Play goes to macOS.
                    self.assertEqual(press(), (False, False, 0, ["media-keys: passed to macOS (lofi has not played since launch)"]))
                    # Start from the menu; stop during loading: no arm.
                    app._play()
                    tick()
                    self.assertEqual(press()[:3], (True, True, 1))
                    self.assertEqual(app.status, "stopped")
                    tick()
                    self.assertEqual(press()[:3], (False, False, 0))
                    # Start, reach playback, stop with the key: armed.
                    app._play()
                    app._playback_event(app.player.generation, "playing", {})
                    app._playback_event(app.player.generation, "advancing", {})
                    tick()
                    self.assertEqual(press(), (True, True, 1, ["media-keys: claimed (stopped lofi)"]))
                    tick()
                    self.assertEqual(press(), (True, True, 1, ["media-keys: claimed (lofi was last playing)"]))
                    self.assertEqual(app.status, "loading")
                    app._playback_event(app.player.generation, "playing", {})
                    app._playback_event(app.player.generation, "advancing", {})
                    tick()
                    press()  # stop again: armed
                    self.assertTrue(app._media_keys.armed)
                    # The bug: Spotify plays, then pauses. Play must go to macOS.
                    audio.pids = {SPOTIFY}
                    tick()
                    audio.pids = set()
                    tick()
                    self.assertEqual(press(), (False, False, 0, ["media-keys: passed to macOS (other audio seen after lofi stopped)"]))
                    self.assertEqual(app.status, "stopped")
            finally:
                app.player.close()


class MpvIntegrationTests(unittest.TestCase):
    def test_real_mpv_pause_resume_and_natural_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "silence.wav")
            with wave.open(path, "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(8000)
                audio.writeframes(b"\0\0" * 8000 * 8)
            events = []
            engine = playback.Playback(lambda g, s, d: events.append(s), str(Path(directory) / "mpv.sock"))
            original = playback.mpv_command
            def silent_command(*args):
                command = original(*args)
                return command[:-1] + ["--ao=null", command[-1]]
            def wait_for(status, timeout=8):
                deadline = time.monotonic() + timeout
                while status not in events and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertIn(status, events)
            try:
                with patch.object(engine, "_resolve", side_effect=lambda g, s: dict(s, is_live=False, duration=8)), patch("playback.mpv_command", side_effect=silent_command):
                    engine.play({"url": path, "title": "Silent test"})
                    wait_for("playing")
                    engine.paused = True
                    wait_for("paused")
                    pos = engine._property("time-pos")
                    time.sleep(.8)
                    self.assertAlmostEqual(pos, engine._property("time-pos"), delta=.05)
                    for destination in (5, 1):
                        engine.seek(destination)
                        deadline = time.monotonic() + 3
                        while time.monotonic() < deadline:
                            actual = engine._property("time-pos")
                            if actual is not None and abs(actual - destination) < .25:
                                break
                            time.sleep(.05)
                        self.assertAlmostEqual(engine._property("time-pos"), destination, delta=.25)
                        self.assertTrue(engine._property("pause"))
                    engine.paused = False
                    time.sleep(.7)
                    engine.seek(7)
                    wait_for("finished")
                    self.assertNotIn("error", events)
                    self.assertNotIn("reconnecting", events)
            finally:
                engine.close()

    def test_real_mpv_plays_paced_live_radio_and_pid_holds(self):
        with Station() as station, tempfile.TemporaryDirectory() as directory:
            events, commands, spawned = [], [], []
            engine = playback.Playback(lambda g, s, d: events.append(s), str(Path(directory) / "mpv.sock"), on_spawn=spawned.append)
            original = playback.mpv_command
            def silent_command(*args):
                command = original(*args)
                commands.append(command)
                return command[:-1] + ["--ao=null", command[-1]]
            try:
                # The real resolve path runs: header probe, then mpv.
                with patch("playback.mpv_command", side_effect=silent_command):
                    engine.play({"url": station.url("/wav"), "title": ""})
                    deadline = time.monotonic() + 10
                    while "playing" not in events and time.monotonic() < deadline:
                        time.sleep(.05)
                    self.assertIn("playing", events)
                    self.assertIn("--ytdl=no", commands[0])
                    pid = engine.process.pid
                    first = engine._property("time-pos")
                    time.sleep(5)
                    last = engine._property("time-pos")
                    self.assertIsNotNone(first)
                    self.assertGreater(last, first + 3)
                    self.assertEqual(engine.process.pid, pid)
                    self.assertEqual([proc.pid for proc in spawned], [pid])
                    self.assertEqual(events.count("advancing"), 1)
                    self.assertFalse(engine._property("paused-for-cache"))
                    self.assertEqual(len(commands), 1)
                    self.assertNotIn("reconnecting", events)
                    self.assertNotIn("error", events)
            finally:
                engine.close()


if __name__ == "__main__":
    # unittest is deliberately single-process: no worker pool or watch mode.
    unittest.main()
