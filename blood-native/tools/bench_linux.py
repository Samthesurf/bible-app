#!/usr/bin/env python3
"""Measure desktop readers through the same rendered-pixel gate on Linux/X11.

Requires Xvfb, xdotool, Pillow and psutil. Run --calibrate first, inspect the
screenshots, and set each app's crop to the first verse (not the header). The
second screenshot is the same crop after one Right arrow. Benchmarks match
these verified pixel templates rather than window creation or a sleep.
"""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import signal
import statistics
import subprocess
import time

from PIL import Image, ImageChops, ImageGrab
import psutil


def write_json(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, indent=2) + '\n')
    temp.replace(path)


def xdo(*args):
    return subprocess.run(['xdotool', *map(str, args)], capture_output=True, text=True, timeout=3)


def window_id(title):
    text = xdo('search', '--onlyvisible', '--name', '^' + re.escape(title) + '$').stdout.split()
    return int(text[0]) if text else None


def shot(_wid):
    # Keep the same root-window coordinates on every isolated Xvfb server.
    return ImageGrab.grab().convert('RGB')


def timed_frame(proc, title, before, timeout, area=None, ref=None, wid=None):
    while time.monotonic() - before < timeout:
        if proc.poll() is not None:
            raise RuntimeError(f'{title} exited with status {proc.returncode} before rendering')
        wid = wid or window_id(title)
        if wid:
            try:
                frame = shot(wid)
                if ref is None or (frame.size[0] >= area[2] and frame.size[1] >= area[3] and
                                   ImageChops.difference(frame.crop(area), ref).getbbox() is None):
                    return wid, frame, round((time.monotonic() - before) * 1_000, 2)
            except (OSError, RuntimeError):
                pass
        time.sleep(0.012)
    raise RuntimeError(f'{title} did not render the expected frame in {timeout}s')


def tree_memory(root):
    proc = psutil.Process(root)
    rss = pss = total = 0
    for child in [proc, *proc.children(recursive=True)]:
        try:
            info = child.memory_full_info()
            rss += info.rss
            pss += info.pss
            total += 1
        except (psutil.ZombieProcess, psutil.NoSuchProcess):
            continue
    if not total:
        raise RuntimeError('No reader processes to measure')
    return {'rss_bytes': rss, 'pss_bytes': pss, 'processes': total}


def clean_env(profile, overlay):
    profile.mkdir()
    for name in ('config', 'cache', 'data', 'run'):
        (profile / name).mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if not k.startswith('DEBUG_') and k not in
           {'WAYLAND_DISPLAY', 'OPENROUTER_API_KEY', 'BIBLE_BLOOD_CONFIG', 'BIBLE_BLOOD_ASSETS'}}
    env.update({'HOME': str(profile), 'XDG_CONFIG_HOME': str(profile / 'config'),
                'XDG_CACHE_HOME': str(profile / 'cache'), 'XDG_DATA_HOME': str(profile / 'data'),
                'XDG_RUNTIME_DIR': str(profile / 'run'), 'GDK_BACKEND': 'x11',
                'LIBGL_ALWAYS_SOFTWARE': '1', 'LP_NUM_THREADS': '2',
                'GTK_THEME': 'Adwaita', 'GSETTINGS_BACKEND': 'memory',
                'TZ': 'UTC', 'LC_ALL': 'C.UTF-8'})
    env.update(overlay)
    return env


def stop_group(proc):
    # Children belong to this launch's new session. Never signal a shared daemon.
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        if sig == signal.SIGTERM:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
    proc.wait(timeout=3)


def launch(name, spec, directory, calibrate, refs, idle, timeout):
    title = spec.get('title', 'Bible App')
    if window_id(title):
        raise RuntimeError(f'Window already exists: {title!r}; use an isolated X server')
    env = clean_env(directory / 'profile', spec.get('env', {}))
    area = tuple(spec['crop']) if 'crop' in spec else None
    refs_dir = refs / name
    if calibrate:
        refs_dir.mkdir(exist_ok=True, parents=True)
        start_ref = next_ref = None
    else:
        start_ref = Image.open(refs_dir / 'start.png').convert('RGB').crop(area)
        next_ref = Image.open(refs_dir / 'next.png').convert('RGB').crop(area)
        if not area or ImageChops.difference(start_ref, next_ref).getbbox() is None:
            raise RuntimeError(f'Invalid first-verse crop for {name}')
    with (directory / 'launch.log').open('wb') as log:
        t0 = time.monotonic()
        proc = subprocess.Popen(spec['cmd'], cwd=spec['cwd'], env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            wid, frame, ready_ms = timed_frame(proc, title, t0, timeout, area, start_ref)
            if calibrate:
                time.sleep(2)
                frame = shot(wid)
                frame.save(refs_dir / 'start.png')
            else:
                frame.save(directory / 'ready.png')
                time.sleep(idle)
            memory = tree_memory(proc.pid)
            if xdo('windowfocus', wid).returncode:
                raise RuntimeError(f'Cannot focus window {wid}')
            # XTest input to actual window, not directly into the controller.
            before_key = time.monotonic()
            if xdo('key', '--clearmodifiers', 'Right').returncode:
                raise RuntimeError('XTest Right arrow failed')
            if calibrate:
                time.sleep(1)
                shot(wid).save(refs_dir / 'next.png')
                return {'calibration': str(refs_dir)}
            _, frame_next, next_ms = timed_frame(proc, title, before_key, timeout, area, next_ref, wid)
            frame_next.save(directory / 'next.png')
            return {'first_verse_ms': ready_ms, 'next_chapter_ms': next_ms, **memory}
        finally:
            stop_group(proc)


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def runtime_sizes(spec):
    root = Path(spec['runtime_root'])
    data_root = Path(spec['data_root'])
    exe = Path(spec['exe'])
    files = [p for p in root.rglob('*') if not p.is_symlink() and p.is_file()
             and not p.is_relative_to(data_root)]
    return {'executable_bytes': exe.stat().st_size, 'executable_sha256': digest(exe),
            'runtime_bytes_excluding_corpus': sum(p.stat().st_size for p in files),
            'runtime_files': len(files),
            'download_bytes': Path(spec['package']).stat().st_size if spec.get('package') else None}


def summarize(rows):
    stats = {}
    for key in ('first_verse_ms', 'next_chapter_ms', 'rss_bytes', 'pss_bytes', 'processes'):
        values = sorted(r[key] for r in rows)
        stats[key] = {'median': statistics.median(values), 'min': values[0],
                      'max': values[-1], 'p95_nearest_rank': values[math.ceil(len(values) * .95) - 1]}
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('manifest', type=Path)
    ap.add_argument('output', type=Path)
    ap.add_argument('--refs', type=Path, required=True)
    ap.add_argument('--calibrate', action='store_true')
    ap.add_argument('--apps', nargs='+')
    ap.add_argument('--runs', type=int, default=7)
    ap.add_argument('--idle', type=float, default=12.)
    ap.add_argument('--timeout', type=float, default=12.)
    args = ap.parse_args()
    spec = json.loads(args.manifest.read_text())
    names = args.apps or list(spec)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    refs = args.refs.resolve()
    combined = {'idle_seconds_after_ready': args.idle, 'sizes': {}, 'runs': {name: [] for name in names}}
    rng = random.Random(20261223)
    for name in names:
        combined['sizes'][name] = runtime_sizes(spec[name])
    for repeat in range(1 if args.calibrate else args.runs):
        order = names.copy()
        rng.shuffle(order)
        for name in order:
            directory = output / f'{repeat + 1:02d}-{name}'
            directory.mkdir()
            row = launch(name, spec[name], directory, args.calibrate, refs, args.idle, args.timeout)
            combined['runs'][name].append(row)
            write_json(output / 'samples.json', combined)
            print(name, repeat + 1, json.dumps(row), flush=True)
    if not args.calibrate:
        combined['summary'] = {n: summarize(rows) for n, rows in combined['runs'].items()}
        write_json(output / 'samples.json', combined)
        assert all(len(rows) == args.runs for rows in combined['runs'].values())


if __name__ == '__main__':
    main()
