#!/usr/bin/env python3
"""Contract tests for audio_worker.py. Synthetic providers only.

No real credentials, no live OpenRouter calls, no real mpv requirement:
a local HTTP stub stands in for OpenRouter, a fake mpv script records
playback, and a fake local Kokoro service speaks the line protocol of
electron/kokoro_service.py.
"""
import hashlib
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKER = HERE / "audio_worker.py"
FAKE_KEY = "sk-synthetic-test-key-not-real"

FAKE_MPV = """#!/usr/bin/env python3
import json, os, sys, time
rec = {"argv": sys.argv[1:]}
path = sys.argv[-1] if len(sys.argv) > 1 else ""
try:
    rec["bytes"] = open(path, "rb").read()[:200].decode("utf-8", "replace")
except Exception:
    rec["bytes"] = ""
prog = os.environ.get("FAKE_MPV_PROGRESS")
if prog:
    try:
        rec["progress_index"] = json.load(open(prog)).get("index")
        rec["progress_status"] = json.load(open(prog)).get("status")
    except Exception:
        rec["progress_index"] = None
log = os.environ.get("FAKE_MPV_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps(rec) + "\\n")
if os.environ.get("FAKE_MPV_SLEEP"):
    with open(os.environ["FAKE_MPV_PID_FILE"], "w") as f:
        f.write(str(os.getpid()))
    time.sleep(60)
"""

FAKE_LOCAL = """#!/usr/bin/env python3
import json, os, sys, tempfile
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    log = os.environ.get("FAKE_LOCAL_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps(req) + "\\n")
    fd, path = tempfile.mkstemp(suffix=".wav", prefix="fake-kokoro-")
    os.write(fd, b"RIFF" + b"x" * 2000)
    os.close(fd)
    print(json.dumps({"ok": True, "path": path}), flush=True)
"""


class StubOpenRouter:
    def __init__(self):
        self.hits = []
        self.cur = 0
        self.max_cur = 0
        self.lock = threading.Lock()
        self.fail_first = 0
        self.always_status = None
        self.delay = 0.0
        self.redirects_followed = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                with outer.lock:
                    outer.redirects_followed += 1
                self.send_response(200)
                self.send_header("Content-Length", "4")
                self.end_headers()
                self.wfile.write(b"TEST")

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                with outer.lock:
                    outer.hits.append(body)
                    outer.cur += 1
                    outer.max_cur = max(outer.max_cur, outer.cur)
                    hit_no = len(outer.hits)
                try:
                    if outer.delay:
                        time.sleep(outer.delay)
                    status = None
                    if outer.always_status:
                        status = outer.always_status
                    elif hit_no <= outer.fail_first:
                        status = 500
                    if status:
                        payload = b'{"error":"synthetic failure"}'
                        self.send_response(status)
                        if status == 302:
                            self.send_header("Location", "/unexpected-redirect")
                    else:
                        payload = ("MP3DATA:" + str(body.get("input", ""))).encode()
                        self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                finally:
                    with outer.lock:
                        outer.cur -= 1

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d/api/v1/audio/speech" % self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def load_worker_module():
    spec = importlib.util.spec_from_file_location("audio_worker_under_test", WORKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def wait_for(pred, timeout=10.0, desc="condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError("timed out waiting for %s" % desc)


class AudioWorkerContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp_obj = tempfile.TemporaryDirectory(prefix="audio-worker-test-")
        self.tmp = Path(self.tmp_obj.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.cache_dir = self.tmp / "cache" / "bible-app-kokoro" / "cache"
        self.mpv_log = self.tmp / "mpv.jsonl"
        self.local_log = self.tmp / "local.jsonl"
        self.progress = self.tmp / "progress.json"
        self.fake_mpv = self._write_exe("fake_mpv.py", FAKE_MPV)
        self.fake_local = self._write_exe("fake_kokoro_service.py", FAKE_LOCAL)
        self.stub = StubOpenRouter()

    def tearDown(self):
        self.stub.close()
        self.tmp_obj.cleanup()

    def _write_exe(self, name, content):
        p = self.tmp / name
        p.write_text(content)
        p.chmod(0o755)
        return p

    def base_env(self, **overrides):
        env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
        # Never let the developer machine config leak into tests.
        for k in list(env):
            if k.startswith("BIBLE_TTS_") or k.startswith("FAKE_"):
                del env[k]
        env["HOME"] = str(self.home)
        env["XDG_CACHE_HOME"] = str(self.tmp / "cache")
        env["BIBLE_TTS_MPV"] = str(self.fake_mpv)
        env["BIBLE_TTS_CACHE_DIR"] = str(self.cache_dir)
        env["BIBLE_TTS_OPENROUTER_URL"] = self.stub.url
        env["FAKE_MPV_LOG"] = str(self.mpv_log)
        env["FAKE_MPV_PROGRESS"] = str(self.progress)
        env["FAKE_LOCAL_LOG"] = str(self.local_log)
        env.update({k: str(v) for k, v in overrides.items()})
        return env

    def make_local_stack(self, env):
        """Synthetic local model dir + venv python + service files."""
        model_dir = self.tmp / "model"
        model_dir.mkdir(exist_ok=True)
        (model_dir / "kokoro-v1.0.onnx").write_bytes(b"synthetic-model")
        (model_dir / "voices-v1.0.bin").write_bytes(b"synthetic-voices")
        env["BIBLE_TTS_MODEL_DIR"] = str(model_dir)
        env["BIBLE_TTS_LOCAL_PYTHON"] = sys.executable
        env["BIBLE_TTS_LOCAL_SERVICE"] = str(self.fake_local)
        return env

    def run_worker(self, *args, env=None, timeout=30):
        return subprocess.run(
            [sys.executable, "-I", str(WORKER), *args],
            env=env or self.base_env(),
            capture_output=True, text=True, timeout=timeout,
        )

    def write_job(self, verses, voice="af_heart", speed=1.0):
        job = self.tmp / "job.json"
        job.write_text(json.dumps({"voice": voice, "speed": speed, "verses": verses}))
        job.chmod(0o600)
        return job

    def play(self, verses, env=None, timeout=30, **job_kw):
        job = self.write_job(verses, **job_kw)
        return self.run_worker("play", str(job), str(self.progress), env=env, timeout=timeout)

    def read_progress(self):
        return json.loads(self.progress.read_text())

    def mpv_records(self):
        if not self.mpv_log.exists():
            return []
        return [json.loads(l) for l in self.mpv_log.read_text().splitlines() if l.strip()]

    def local_requests(self):
        if not self.local_log.exists():
            return []
        return [json.loads(l) for l in self.local_log.read_text().splitlines() if l.strip()]

    def cache_path_for(self, text, voice="af_heart", speed=1.0):
        mod = load_worker_module()
        return self.cache_dir / (mod.cache_hash(voice, speed, text) + ".wav")

    def test_provider_redirect_is_rejected(self):
        self.stub.always_status = 302
        result = self.play(["One verse."], env=self.base_env(OPENROUTER_API_KEY=FAKE_KEY))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.stub.redirects_followed, 0)
        self.assertIn("302", self.read_progress()["message"])

    # -- unit: cache hash must match the TS/Go engines -------------------
    def test_hash_matches_existing_engines(self):
        mod = load_worker_module()
        # TS: sha1(`${voice}|${speed}|${text}`) with JS number formatting,
        # so speed 1.0 hashes as "1", not "1.0".
        self.assertEqual(
            mod.cache_hash("af_heart", 1.0, "hello"),
            hashlib.sha1(b"af_heart|1|hello").hexdigest(),
        )
        self.assertEqual(
            mod.cache_hash("af_heart", 1.5, "hello"),
            hashlib.sha1(b"af_heart|1.5|hello").hexdigest(),
        )
        self.assertEqual(
            mod.cache_hash("am_adam", 2, "x y"),
            hashlib.sha1(b"am_adam|2|x y").hexdigest(),
        )

    def test_progress_write_is_atomic_and_complete(self):
        mod = load_worker_module()
        target = self.tmp / "sub" / "progress.json"
        mod.write_progress(target, "playing", 3, "local", "")
        self.assertEqual(
            json.loads(target.read_text()),
            {"status": "playing", "index": 3, "source": "local", "message": ""},
        )
        leftovers = [p for p in target.parent.iterdir() if p != target]
        self.assertEqual(leftovers, [])

    # -- status ------------------------------------------------------------
    def test_status_unavailable_without_providers(self):
        env = self.base_env(BIBLE_TTS_MPV=str(self.tmp / "no-mpv"))
        env.pop("BIBLE_TTS_MODEL_DIR", None)
        r = self.run_worker("status", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [l for l in r.stdout.splitlines() if l.strip()]
        self.assertEqual(len(lines), 1, r.stdout)
        data = json.loads(lines[0])
        self.assertFalse(data["available"])
        self.assertFalse(data["openrouter"])
        self.assertFalse(data["local"])
        self.assertFalse(data["mpv"])
        self.assertEqual(data["mode"], "unavailable")
        self.assertEqual(self.stub.hits, [], "status must not use network")

    def test_status_hybrid_discovery_without_network_or_key_leak(self):
        env = self.make_local_stack(self.base_env(OPENROUTER_API_KEY=FAKE_KEY))
        r = self.run_worker("status", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout.strip())
        self.assertTrue(data["available"])
        self.assertTrue(data["openrouter"])
        self.assertTrue(data["local"])
        self.assertTrue(data["mpv"])
        self.assertEqual(data["mode"], "hybrid")
        self.assertNotIn(FAKE_KEY, r.stdout)
        self.assertNotIn(FAKE_KEY, r.stderr)
        self.assertEqual(self.stub.hits, [], "status must not use network")

    def test_status_openrouter_only_and_local_only(self):
        r = self.run_worker("status", env=self.base_env(OPENROUTER_API_KEY=FAKE_KEY))
        data = json.loads(r.stdout.strip())
        self.assertEqual(data["mode"], "openrouter")
        self.assertFalse(data["local"])

        env = self.make_local_stack(self.base_env())
        r = self.run_worker("status", env=env)
        data = json.loads(r.stdout.strip())
        self.assertEqual(data["mode"], "local")
        self.assertFalse(data["openrouter"])

    # -- playback paths ------------------------------------------------------
    def test_cache_hit_plays_local_without_network(self):
        env = self.base_env(OPENROUTER_API_KEY=FAKE_KEY)
        cached = self.cache_path_for("cached verse")
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(b"RIFF" + b"c" * 2000)
        r = self.play(["cached verse"], env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = self.read_progress()
        self.assertEqual(p["status"], "done")
        self.assertEqual(p["source"], "local")
        self.assertEqual(self.stub.hits, [])
        recs = self.mpv_records()
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["argv"][-1], str(cached))

    def test_openrouter_play_with_retry_on_500(self):
        self.stub.fail_first = 1
        env = self.base_env(OPENROUTER_API_KEY=FAKE_KEY)
        r = self.play(["retry verse"], env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = self.read_progress()
        self.assertEqual((p["status"], p["source"]), ("done", "openrouter"))
        self.assertEqual(len(self.stub.hits), 2, "one transient 500, one retry")
        self.assertEqual(self.stub.hits[0]["model"], "hexgrad/kokoro-82m")
        self.assertEqual(self.stub.hits[0]["voice"], "af_heart")
        self.assertEqual(self.stub.hits[0]["speed"], 1.0)
        self.assertEqual(self.stub.hits[0]["response_format"], "mp3")
        recs = self.mpv_records()
        self.assertEqual(recs[0]["bytes"], "MP3DATA:retry verse")
        self.assertNotIn(FAKE_KEY, r.stdout + r.stderr)

    def test_openrouter_401_fails_fast_without_retry(self):
        self.stub.always_status = 401
        env = self.base_env(OPENROUTER_API_KEY=FAKE_KEY)
        r = self.play(["nope"], env=env)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(len(self.stub.hits), 1)
        p = self.read_progress()
        self.assertEqual(p["status"], "error")
        self.assertIn("401", p["message"])
        self.assertNotIn(FAKE_KEY, p["message"])

    def test_prefetch_bounded_and_indices_include_empties(self):
        self.stub.delay = 0.5
        env = self.base_env(OPENROUTER_API_KEY=FAKE_KEY)
        r = self.play(["", "one", "two", "three", "four"], env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = self.read_progress()
        self.assertEqual(p["status"], "done")
        self.assertEqual(p["index"], 4)
        self.assertEqual(len(self.stub.hits), 4, "empty verse must not fetch")
        self.assertLessEqual(self.stub.max_cur, 3, "prefetch window is bounded")
        self.assertGreaterEqual(self.stub.max_cur, 2, "prefetch runs ahead in parallel")
        recs = self.mpv_records()
        self.assertEqual([r["bytes"] for r in recs],
                         ["MP3DATA:one", "MP3DATA:two", "MP3DATA:three", "MP3DATA:four"])
        # Highlight indices must stay aligned with the original list,
        # including the leading empty verse at index 0.
        self.assertEqual([r["progress_index"] for r in recs], [1, 2, 3, 4])

    def test_local_only_synthesizes_and_plays(self):
        env = self.make_local_stack(self.base_env())
        r = self.play(["local verse"], env=env, voice="am_adam", speed=1.25)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = self.read_progress()
        self.assertEqual((p["status"], p["source"]), ("done", "local"))
        reqs = self.local_requests()
        self.assertEqual(reqs, [{"text": "local verse", "voice": "am_adam", "speed": 1.25}])
        self.assertEqual(self.stub.hits, [])
        self.assertTrue(self.mpv_records()[0]["bytes"].startswith("RIFF"))

    def test_hybrid_warms_local_cache_in_background(self):
        env = self.make_local_stack(self.base_env(OPENROUTER_API_KEY=FAKE_KEY))
        r = self.play(["warm verse"], env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        p = self.read_progress()
        self.assertEqual((p["status"], p["source"]), ("done", "openrouter"))
        cached = self.cache_path_for("warm verse")
        self.assertTrue(cached.exists(), "background warming must populate cache")
        self.assertGreater(cached.stat().st_size, 1000)
        # Second run hits the persistent cache: no network.
        self.mpv_log.unlink(missing_ok=True)
        hits_before = len(self.stub.hits)
        r2 = self.play(["warm verse"], env=env)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.read_progress()["source"], "local")
        self.assertEqual(len(self.stub.hits), hits_before)

    def test_unavailable_is_a_clear_error(self):
        env = self.base_env(BIBLE_TTS_MPV=str(self.tmp / "no-mpv-either"))
        r = self.play(["hello"], env=env)
        self.assertEqual(r.returncode, 1)
        p = self.read_progress()
        self.assertEqual(p["status"], "error")
        self.assertIn("not configured", p["message"])
        self.assertEqual(p["index"], 0)

    def test_empty_verses_only_completes_without_provider(self):
        r = self.play(["", "  "], env=self.base_env())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read_progress()["status"], "done")
        self.assertEqual(self.stub.hits, [])
        self.assertEqual(self.mpv_records(), [])

    def test_invalid_job_reports_error(self):
        bad = self.tmp / "bad.json"
        bad.write_text('{"voice": "af_heart", "verses": "not-a-list"}')
        r = self.run_worker("play", str(bad), str(self.progress))
        self.assertEqual(r.returncode, 2)
        p = self.read_progress()
        self.assertEqual(p["status"], "error")

    def test_missing_mpv_is_clear_error(self):
        env = self.base_env(OPENROUTER_API_KEY=FAKE_KEY,
                            BIBLE_TTS_MPV=str(self.tmp / "definitely-no-mpv"))
        r = self.play(["hello"], env=env)
        self.assertEqual(r.returncode, 1)
        p = self.read_progress()
        self.assertEqual(p["status"], "error")
        self.assertIn("mpv", p["message"])

    # -- stop contract -------------------------------------------------------
    def test_sigterm_stops_player_and_spares_unrelated_processes(self):
        env = self.base_env(OPENROUTER_API_KEY=FAKE_KEY)
        env["FAKE_MPV_SLEEP"] = "1"
        pid_file = self.tmp / "fake-mpv.pid"
        env["FAKE_MPV_PID_FILE"] = str(pid_file)
        job = self.write_job(["long verse"])
        worker = subprocess.Popen(
            [sys.executable, "-I", str(WORKER), "play", str(job), str(self.progress)],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        unrelated = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            wait_for(lambda: pid_file.exists(), desc="fake mpv start")
            wait_for(lambda: self.read_progress()["status"] == "playing",
                     desc="playing progress")
            mpv_pid = int(pid_file.read_text())
            worker.send_signal(signal.SIGTERM)
            rc = worker.wait(timeout=6)
            self.assertEqual(rc, 0)
            p = self.read_progress()
            self.assertEqual(p["status"], "stopped")
            # Only our own children were terminated.
            with self.assertRaises(ProcessLookupError):
                os.kill(mpv_pid, 0)
            self.assertIsNone(unrelated.poll(), "unrelated process must survive")
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=5)
            if unrelated.poll() is None:
                unrelated.terminate()
                unrelated.wait(timeout=5)
            worker.stdout.close()
            worker.stderr.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
