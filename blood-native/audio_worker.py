#!/usr/bin/env python3
"""SDK-free audio sidecar: Kokoro chapter/verse/selection playback.

Port of the Electron/Go TTS engines in /root/bible-app (tts-hybrid.ts,
tts-kokoro.ts, tts-local.ts, tts-stub.ts, backend/tts/tts.go) to a single
stdlib-only Python process. The native UI owns all core logic; this
worker only synthesizes and plays audio, reporting progress through a
file the controller polls. Python is used nowhere else.

Contract (for the native controller)
-----------------------------------
Status (discovery only, no network, starts no service):
    python3 -I audio_worker.py status
    -> one line of JSON, e.g.
    {"available": true, "mode": "hybrid", "openrouter": true,
     "local": true, "mpv": true, "cached": 12}
    mode is one of hybrid | openrouter | local | unavailable.
    "available" means a synthesis provider AND mpv were found; the
    individual fields say which. No secret is printed.

Play:
    python3 -I audio_worker.py play JOB.json PROGRESS.json
    JOB.json is a private file: {"voice": "af_heart", "speed": 1.0,
    "verses": ["...", ...]}. Voice and speed default to af_heart / 1.0.
    PROGRESS.json is rewritten atomically (same-dir temp + replace):
    {"status": "...", "index": 0, "source": "...", "message": "..."}
    status: loading | playing | done | error | stopped
    index:  verse index in the ORIGINAL list, empties included, so UI
            highlighting never shifts. Empty verses advance the index
            without any synthesis or playback call.
    source: local | openrouter | none (provider for current verse)
    message: "" unless error/stopped; never contains credentials.

Exit codes: 0 done or stopped, 1 playback/synthesis error, 2 bad job
or usage. Progress file carries the same outcome for pollers.

Stop: send SIGTERM (or SIGINT) to the worker PID only - not the process
group. The handler terminates only the mpv and local-service child
processes this worker spawned, writes status "stopped", cleans temp
files and exits 0 promptly. Deterministic test: start play with a fake
mpv that records its PID and sleeps, wait for status "playing", SIGTERM
the worker, then assert worker exit 0 within seconds, progress
"stopped", fake mpv PID dead, and an unrelated process still alive.

Playback strategy (identical to HybridTTSEngine)
------------------------------------------------
1. Persistent local cache hit -> play cached WAV with mpv (free, offline).
2. Cache miss + OpenRouter key -> fetch via the OpenRouter
   /api/v1/audio/speech endpoint (model hexgrad/kokoro-82m, mp3), play
   with mpv, and warm the persistent local cache in the background.
   Prefetch runs 3 verses ahead, at most 3 concurrent fetches, at most
   6 prefetched files kept. Retry policy: 5 attempts total, exponential
   backoff from 500 ms with jitter, retries only on transport errors
   and HTTP 429/5xx; 30 s per attempt. Local warming intentionally does
   NOT run for prefetched verses (it would flood the single-threaded
   local service); only the verse being played is warmed.
3. Local only -> synthesize with the persistent Kokoro-onnx service
   (electron/kokoro_service.py, reused unmodified) and play the WAV.
4. Neither -> error "TTS engine not configured ...".

Paths (all overridable for tests via env, defaults match the originals)
-----------------------------------------------------------------------
- OpenRouter key: OPENROUTER_API_KEY env, else ~/.hermes/.env
  (OPENROUTER_API_KEY= line). Used only in the Authorization header,
  never in argv, logs, progress, or status output.
- Local python: <model_dir>/tts-venv/bin/python
- Local service: kokoro_service.py next to this file, or electron/
  next to this file or its parent (distribution layout), spawned as
  [python, "-u", "-E", service] with PYTHONPATH/VIRTUAL_ENV/PYTHONHOME/
  PYTHONSTARTUP removed, exactly as tts-local.ts does.
- Model dir: ~/.local/share/bible-app-kokoro (kokoro-v1.0.onnx,
  voices-v1.0.bin, tts-venv/). Env: BIBLE_TTS_MODEL_DIR.
- Persistent cache: $XDG_CACHE_HOME or ~/.cache, then
  bible-app-kokoro/cache/, files named
  sha1("<voice>|<speed>|<text>").wav with JS-style speed formatting
  (1.0 hashes as "1"), so existing caches match byte for byte. A cache
  file counts only when larger than 1000 bytes, as in the originals.
- Player: mpv --no-video --really-quiet <file>, no shell.
- Env overrides: BIBLE_TTS_OPENROUTER_URL, BIBLE_TTS_MPV,
  BIBLE_TTS_LOCAL_PYTHON, BIBLE_TTS_LOCAL_SERVICE, BIBLE_TTS_CACHE_DIR,
  BIBLE_TTS_MODEL_DIR.

Background warming is drained before the final "done" progress write so
that process exit implies the cache warm finished (or failed silently,
as in the original fire-and-forget warming). On stop, warnings are
abandoned: the local service is terminated and warming is dropped.

Uses only the Python standard library; OpenRouter requests go through
urllib with the default verified TLS context.
"""
import hashlib
import json
import math
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from pathlib import Path

OPENROUTER_URL = "https://openrouter.ai/api/v1/audio/speech"
OPENROUTER_MODEL = "hexgrad/kokoro-82m"
DEFAULT_VOICE = "af_heart"
DEFAULT_SPEED = 1.0
MAX_RETRIES = 4
RETRY_BASE_MS = 500
REQUEST_TIMEOUT_S = 30
SYNTH_TIMEOUT_S = 120
PREFETCH_AHEAD = 3
PREFETCH_MAX_FILES = 6
PREFETCH_MAX_CONCURRENT = 3
CACHE_MIN_BYTES = 1000


class _RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Do not forward a bearer credential to a redirected destination.
        return None


class _Stopped(Exception):
    pass


class _PlaybackError(Exception):
    pass


class _HttpStatusError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class _TransientError(Exception):
    pass


def format_speed_js(speed):
    """Format speed the way JS template literals do: 1.0 -> '1'."""
    if isinstance(speed, bool):
        raise ValueError("speed must be a number")
    if isinstance(speed, int):
        return str(speed)
    value = float(speed)
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return repr(value)


def cache_hash(voice, speed, text):
    """sha1 key matching tts-local.ts / tts.go hashCacheKey exactly."""
    raw = "%s|%s|%s" % (voice, format_speed_js(speed), text)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def model_dir():
    override = os.environ.get("BIBLE_TTS_MODEL_DIR")
    if override:
        return Path(override)
    return Path.home() / ".local" / "share" / "bible-app-kokoro"


def local_python_path():
    override = os.environ.get("BIBLE_TTS_LOCAL_PYTHON")
    if override:
        return Path(override)
    return model_dir() / "tts-venv" / "bin" / "python"


def local_service_path():
    override = os.environ.get("BIBLE_TTS_LOCAL_SERVICE")
    if override:
        return Path(override)
    here = Path(__file__).resolve().parent
    candidates = [
        here / "kokoro_service.py",
        here / "electron" / "kokoro_service.py",
        here.parent / "electron" / "kokoro_service.py",
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


def cache_dir():
    override = os.environ.get("BIBLE_TTS_CACHE_DIR")
    if override:
        return Path(override)
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "bible-app-kokoro" / "cache"


def mpv_command():
    return os.environ.get("BIBLE_TTS_MPV") or shutil.which("mpv") or "mpv"


def mpv_available():
    override = os.environ.get("BIBLE_TTS_MPV")
    if override:
        return Path(override).is_file()
    return shutil.which("mpv") is not None


def openrouter_url():
    return os.environ.get("BIBLE_TTS_OPENROUTER_URL") or OPENROUTER_URL


def resolve_api_key():
    """Env first, then ~/.hermes/.env. Never logged or printed."""
    key = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
    if key:
        return key
    env_path = Path.home() / ".hermes" / ".env"
    try:
        for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line.startswith("OPENROUTER_API_KEY="):
                continue
            val = line[len("OPENROUTER_API_KEY="):].strip()
            if val and not val.startswith("#"):
                return val
    except OSError:
        pass
    return ""


def local_prereq():
    """Discovery only: venv python, service script, model and voices."""
    if not local_python_path().is_file():
        return False
    if not local_service_path().is_file():
        return False
    model = os.environ.get("KOKORO_MODEL")
    model_path = Path(model) if model else model_dir() / "kokoro-v1.0.onnx"
    if not model_path.is_file():
        return False
    if not (model_dir() / "voices-v1.0.bin").is_file():
        return False
    return True


def cached_count():
    try:
        return sum(1 for p in cache_dir().iterdir()
                   if p.is_file() and p.suffix == ".wav")
    except OSError:
        return 0


def get_cached_path(text, voice, speed):
    path = cache_dir() / (cache_hash(voice, speed, text) + ".wav")
    try:
        if path.is_file() and path.stat().st_size > CACHE_MIN_BYTES:
            return path
    except OSError:
        pass
    return None


def write_progress(path, status, index, source, message):
    """Atomically replace the progress file (same-dir temp + replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / (".%s.tmp%d" % (path.name, os.getpid()))
    payload = json.dumps(
        {"status": status, "index": int(index), "source": source,
         "message": message},
        separators=(",", ":"),
    )
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def sanitize(message, api_key=""):
    text = str(message)
    if api_key:
        text = text.replace(api_key, "[redacted]")
    return " ".join(text.split())[:300]


def status_data():
    openrouter_ok = len(resolve_api_key()) > 10
    local_ok = local_prereq()
    player_ok = mpv_available()
    if openrouter_ok and local_ok:
        mode = "hybrid"
    elif openrouter_ok:
        mode = "openrouter"
    elif local_ok:
        mode = "local"
    else:
        mode = "unavailable"
    return {
        "available": bool((openrouter_ok or local_ok) and player_ok),
        "mode": mode,
        "openrouter": openrouter_ok,
        "local": local_ok,
        "mpv": player_ok,
        "cached": cached_count(),
    }


class LocalKokoroClient:
    """Persistent kokoro_service.py process, line protocol on pipes."""

    def __init__(self, stop_event):
        self.stop_event = stop_event
        self.proc = None
        self.lock = threading.Lock()

    def _ensure_started(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        if not local_prereq():
            raise _PlaybackError("local Kokoro service not available")
        env = {k: v for k, v in os.environ.items()
               if k not in ("PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME",
                            "PYTHONSTARTUP")}
        try:
            self.proc = subprocess.Popen(
                [str(local_python_path()), "-u", "-E",
                 str(local_service_path())],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
            )
        except OSError as exc:
            raise _PlaybackError(
                "failed to start local Kokoro service: %s" % exc)

    def _read_line(self, deadline):
        fd = self.proc.stdout.fileno()
        buf = bytearray()
        while time.time() < deadline:
            if self.stop_event.is_set():
                raise _Stopped()
            import select
            ready, _, _ = select.select([fd], [], [], 0.2)
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                raise _PlaybackError("local Kokoro service exited")
            buf.extend(chunk)
            nl = buf.find(b"\n")
            if nl >= 0:
                return bytes(buf[:nl]).decode("utf-8", "replace")
        raise _PlaybackError("local Kokoro synthesis timed out")

    def synth(self, text, voice, speed):
        with self.lock:
            self._ensure_started()
            req = json.dumps({"text": text, "voice": voice, "speed": speed})
            try:
                self.proc.stdin.write((req + "\n").encode("utf-8"))
                self.proc.stdin.flush()
            except (OSError, ValueError) as exc:
                raise _PlaybackError("local Kokoro service not running: %s" % exc)
            line = self._read_line(time.time() + SYNTH_TIMEOUT_S)
            try:
                msg = json.loads(line)
            except ValueError:
                raise _PlaybackError(
                    "malformed response from local Kokoro service")
            if not msg.get("ok"):
                raise _PlaybackError(
                    msg.get("error") or "Local Kokoro generation failed")
            return msg.get("path") or ""

    def terminate(self, wait=False):
        proc = self.proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
        except OSError:
            pass
        if wait:
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass


class _FetchEntry:
    __slots__ = ("event", "path", "error")

    def __init__(self):
        self.event = threading.Event()
        self.path = None
        self.error = None


class AudioWorker:
    def __init__(self, progress_path):
        self.progress_path = Path(progress_path)
        self.stop_event = threading.Event()
        self.api_key = resolve_api_key()
        self.openrouter_ok = len(self.api_key) > 10
        self.local_ok = local_prereq()
        self.local = LocalKokoroClient(self.stop_event)
        self.current_mpv = None
        self.current_index = 0
        self.voice = DEFAULT_VOICE
        self.speed = DEFAULT_SPEED
        # Prefetch state (daemon threads + semaphore bound concurrency).
        self.fetch_sem = threading.BoundedSemaphore(PREFETCH_MAX_CONCURRENT)
        self.fetch_lock = threading.Lock()
        self.fetch_entries = {}
        self.ready = OrderedDict()
        # Background warming: one daemon thread draining a list queue.
        self.warm_cond = threading.Condition()
        self.warm_queue = []
        self.warm_pending = 0
        self.warm_thread = None
        self.temp_dir = Path(tempfile.gettempdir()) / "bible-app-tts"

    # -- progress ---------------------------------------------------------
    def emit(self, status, index, source, message=""):
        self.current_index = index
        write_progress(self.progress_path, status, index, source,
                       sanitize(message, self.api_key) if message else "")

    def check_stopped(self):
        if self.stop_event.is_set():
            raise _Stopped()

    # -- signals ------------------------------------------------------------
    def install_signals(self):
        def handler(_signum, _frame):
            if self.stop_event.is_set():
                return
            self.stop_event.set()
            self._terminate_mpv()
            self.local.terminate(wait=False)
            raise _Stopped()

        signal.signal(signal.SIGTERM, handler)
        signal.signal(signal.SIGINT, handler)

    def _terminate_mpv(self):
        proc = self.current_mpv
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
            except OSError:
                pass

    # -- OpenRouter fetch with retries --------------------------------------
    def _call_api_single(self, text):
        body = json.dumps({
            "model": OPENROUTER_MODEL,
            "input": text,
            "voice": self.voice,
            "response_format": "mp3",
            "speed": self.speed,
        }).encode("utf-8")
        req = urllib.request.Request(openrouter_url(), data=body, method="POST")
        req.add_header("Authorization", "Bearer " + self.api_key)
        req.add_header("Content-Type", "application/json")
        req.add_header("HTTP-Referer", "https://github.com/Samthesurf/bible-app")
        req.add_header("X-Title", "Bible App TTS")
        try:
            opener = urllib.request.build_opener(_RejectRedirect())
            with opener.open(req, timeout=REQUEST_TIMEOUT_S) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                with exc:
                    detail = exc.read(300).decode("utf-8", "replace")
            except Exception:
                pass
            raise _HttpStatusError(
                exc.code,
                "OpenRouter TTS API error %d: %s" % (exc.code, detail.strip()))
        except Exception as exc:  # transport errors, timeouts, resets
            raise _TransientError(str(exc) or exc.__class__.__name__)

    def _call_api(self, text):
        last = None
        for attempt in range(MAX_RETRIES + 1):
            self.check_stopped()
            if attempt > 0:
                backoff = RETRY_BASE_MS * (2 ** (attempt - 1))
                delay = backoff * (0.8 + random.random() * 0.4) / 1000.0
                if self.stop_event.wait(delay):
                    raise _Stopped()
            try:
                return self._call_api_single(text)
            except _HttpStatusError as exc:
                last = exc
                if not (exc.status == 429 or exc.status >= 500):
                    raise
                if attempt == MAX_RETRIES:
                    raise
            except _TransientError as exc:
                last = exc
                if attempt == MAX_RETRIES:
                    raise _PlaybackError(
                        "OpenRouter TTS request failed: %s" % exc)
        raise _PlaybackError("OpenRouter TTS request failed: %s" % last)

    def _fetch_to_tempfile(self, text):
        audio = self._call_api(text)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=str(self.temp_dir),
                                     prefix="prefetch-", suffix=".mp3")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(audio)
        except BaseException:
            try:
                os.unlink(name)
            except OSError:
                pass
            raise
        return Path(name)

    # -- prefetch -------------------------------------------------------------
    def _launch_fetch(self, text):
        with self.fetch_lock:
            if text in self.ready or text in self.fetch_entries:
                return
            entry = _FetchEntry()
            self.fetch_entries[text] = entry
        thread = threading.Thread(target=self._fetch_task,
                                  args=(text, entry), daemon=True)
        thread.start()

    def _fetch_task(self, text, entry):
        try:
            with self.fetch_sem:
                path = self._fetch_to_tempfile(text)
            entry.path = path
            with self.fetch_lock:
                self.fetch_entries.pop(text, None)
                self.ready[text] = path
                while len(self.ready) > PREFETCH_MAX_FILES:
                    _old_text, old_path = self.ready.popitem(last=False)
                    try:
                        old_path.unlink()
                    except OSError:
                        pass
        except BaseException as exc:  # surfaced when the verse is consumed
            entry.error = exc
        finally:
            entry.event.set()

    def _prefetch_window(self, verses, index):
        if not self.openrouter_ok:
            return
        for j in range(index, min(index + 1 + PREFETCH_AHEAD, len(verses))):
            text = verses[j]
            if not text.strip():
                continue
            if get_cached_path(text, self.voice, self.speed):
                continue
            self._launch_fetch(text)

    def _next_audio(self, text):
        """Prefetched file if ready; wait for in-flight; else fetch."""
        while True:
            self.check_stopped()
            with self.fetch_lock:
                path = self.ready.pop(text, None)
                if path is not None:
                    return path
                entry = self.fetch_entries.get(text)
            if entry is None:
                self._launch_fetch(text)
                continue
            if entry.event.wait(0.05):
                if entry.error is not None:
                    raise entry.error
                with self.fetch_lock:
                    path = self.ready.pop(text, None)
                if path is not None:
                    return path
                # Entry finished but was evicted; loop and refetch.
                continue

    # -- background local warming ---------------------------------------------
    def _launch_warm(self, text):
        if not self.local_ok:
            return
        with self.warm_cond:
            self.warm_queue.append(text)
            self.warm_pending += 1
            if self.warm_thread is None:
                self.warm_thread = threading.Thread(
                    target=self._warm_loop, daemon=True)
                self.warm_thread.start()
            self.warm_cond.notify()

    def _warm_loop(self):
        while True:
            with self.warm_cond:
                while not self.warm_queue:
                    self.warm_cond.wait()
                text = self.warm_queue.pop(0)
            try:
                if not self.stop_event.is_set():
                    if not get_cached_path(text, self.voice, self.speed):
                        wav = self.local.synth(text, self.voice, self.speed)
                        dest = cache_dir() / (
                            cache_hash(self.voice, self.speed, text) + ".wav")
                        try:
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(wav, dest)
                        finally:
                            try:
                                os.unlink(wav)
                            except OSError:
                                pass
            except Exception:
                pass  # warming is best-effort, as in the originals
            finally:
                with self.warm_cond:
                    self.warm_pending -= 1
                    self.warm_cond.notify_all()

    def _drain_warm(self):
        with self.warm_cond:
            while self.warm_pending > 0:
                if self.stop_event.wait(0.1):
                    raise _Stopped()
                with self.warm_cond:
                    self.warm_cond.wait(timeout=0.1)

    # -- playback ---------------------------------------------------------------
    def play_file(self, path):
        self.check_stopped()
        try:
            proc = subprocess.Popen(
                [mpv_command(), "--no-video", "--really-quiet", str(path)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            raise _PlaybackError(
                "Audio player error: mpv not found. Is mpv installed?")
        except OSError as exc:
            raise _PlaybackError(
                "Audio player error: %s. Is mpv installed?" % exc)
        self.current_mpv = proc
        try:
            rc = proc.wait()
        finally:
            if self.current_mpv is proc:
                self.current_mpv = None
        self.check_stopped()
        if rc != 0:
            raise _PlaybackError("Audio player failed (exit %s)" % rc)

    # -- main play loop ------------------------------------------------------------
    def run(self, verses):
        last_source = "none"
        last_index = len(verses) - 1 if verses else 0
        stop_index = 0
        stop_source = "none"
        try:
            self.emit("loading", 0, "none")
            for i, text in enumerate(verses):
                stop_index = i
                self.check_stopped()
                if not text.strip():
                    self.emit("loading", i, last_source)
                    self.emit("playing", i, last_source)
                    continue
                cached = get_cached_path(text, self.voice, self.speed)
                if cached:
                    last_source = "local"
                    stop_source = last_source
                    self.emit("loading", i, last_source)
                    self.emit("playing", i, last_source)
                    self.play_file(cached)
                    continue
                if self.openrouter_ok:
                    last_source = "openrouter"
                    stop_source = last_source
                    self.emit("loading", i, last_source)
                    self._launch_warm(text)
                    self._prefetch_window(verses, i)
                    audio = self._next_audio(text)
                    try:
                        self.emit("playing", i, last_source)
                        self.play_file(audio)
                    finally:
                        try:
                            audio.unlink()
                        except OSError:
                            pass
                    continue
                if self.local_ok:
                    last_source = "local"
                    stop_source = last_source
                    self.emit("loading", i, last_source)
                    wav = self.local.synth(text, self.voice, self.speed)
                    try:
                        self.emit("playing", i, last_source)
                        self.play_file(wav)
                    finally:
                        try:
                            os.unlink(wav)
                        except OSError:
                            pass
                    continue
                raise _PlaybackError(
                    "TTS engine not configured: no OpenRouter API key "
                    "and local Kokoro unavailable")
            self._drain_warm()
            self.emit("done", last_index, last_source)
            return 0
        except _Stopped:
            try:
                self.emit("stopped", stop_index, stop_source)
            except Exception:
                pass
            return 0
        except _HttpStatusError as exc:
            self.emit("error", self.current_index, last_source, str(exc))
            return 1
        except _PlaybackError as exc:
            self.emit("error", self.current_index, last_source, str(exc))
            return 1
        except Exception as exc:
            self.emit("error", self.current_index, last_source,
                      "%s: %s" % (exc.__class__.__name__, exc))
            return 1
        finally:
            self._cleanup()

    def _cleanup(self):
        self._terminate_mpv()
        proc = self.current_mpv
        if proc is not None:
            try:
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass
        with self.fetch_lock:
            leftovers = list(self.ready.values())
            self.ready.clear()
            self.fetch_entries.clear()
        for path in leftovers:
            try:
                path.unlink()
            except OSError:
                pass
        self.local.terminate(wait=True)


def load_job(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("job must be a JSON object")
    verses = data.get("verses")
    if not isinstance(verses, list) or not all(
            isinstance(v, str) for v in verses):
        raise ValueError("job verses must be a list of strings")
    voice = data.get("voice", DEFAULT_VOICE)
    if not isinstance(voice, str) or not voice.strip():
        raise ValueError("job voice must be a non-empty string")
    speed = data.get("speed", DEFAULT_SPEED)
    if isinstance(speed, bool) or not isinstance(speed, (int, float)):
        raise ValueError("job speed must be a number")
    if not math.isfinite(float(speed)) or float(speed) <= 0:
        raise ValueError("job speed must be a positive number")
    return voice, float(speed), verses


def main(argv):
    if len(argv) == 2 and argv[1] == "status":
        print(json.dumps(status_data(), separators=(",", ":")))
        return 0
    if len(argv) == 4 and argv[1] == "play":
        job_path, progress_path = argv[2], argv[3]
        try:
            voice, speed, verses = load_job(job_path)
        except Exception as exc:
            try:
                write_progress(progress_path, "error", 0, "none",
                               sanitize("invalid job: %s" % exc))
            except Exception:
                pass
            print("invalid job: %s" % exc, file=sys.stderr)
            return 2
        worker = AudioWorker(progress_path)
        worker.voice = voice
        worker.speed = speed
        worker.install_signals()
        return worker.run(verses)
    print("usage: audio_worker.py status | play JOB.json PROGRESS.json",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
