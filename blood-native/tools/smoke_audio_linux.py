#!/usr/bin/env python3
"""Prove built-reader TTS with local Kokoro and mpv's real null audio output.

Pass the installed model directory containing voices-v1.0.bin and tts-venv,
plus an ONNX model file. No API key is read and no network requests are sent.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import time
import wave

import psutil

from bench_linux import clean_env, shot, stop_group, timed_frame
from smoke_linux import check_text, click, wait, x


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for name in ('binary', 'bibles', 'output', 'model_dir', 'model'):
        ap.add_argument(name, type=Path)
    args = ap.parse_args()
    app, bibles, output, model_dir, model = [p.resolve() for p in vars(args).values()]
    output.mkdir(parents=True)
    profile = output / 'profile'
    env = clean_env(profile, {'BIBLE_DATA_DIR': str(bibles)})
    for key in list(env):
        if key.startswith('BIBLE_TTS_') or key in ('KOKORO_MODEL', 'BIBLE_BLOOD_ASSETS'):
            del env[key]
    capture = output / 'played.wav'
    real_mpv = shutil.which('mpv')
    assert real_mpv, 'mpv is required'
    wrapper = output / 'mpv-null'
    wrapper.write_text('#!/usr/bin/env python3\nimport os, shutil, sys\n'
                       'shutil.copyfile(sys.argv[-1], os.environ["QA_PLAYED_WAV"])\n'
                       'os.execv(os.environ["QA_REAL_MPV"], ["mpv", "--no-config", "--ao=null", *sys.argv[1:]])\n')
    wrapper.chmod(0o755)
    local = profile / '.local/share/bible-app-kokoro'
    local.parent.mkdir(parents=True)
    local.symlink_to(model_dir, target_is_directory=True)
    env.update({'KOKORO_MODEL': str(model), 'BIBLE_TTS_MPV': str(wrapper),
                'QA_PLAYED_WAV': str(capture), 'QA_REAL_MPV': real_mpv,
                'OMP_NUM_THREADS': '2', 'TMPDIR': str(profile / 'run')})
    status = subprocess.run(['python3', '-I', str(app.parent / 'audio_worker.py'), 'status'],
                            env=env, check=True, capture_output=True, text=True, timeout=5)
    mode = json.loads(status.stdout)
    assert mode['mode'] == 'local' and mode['available'] and not mode['openrouter'], mode
    print('PASS local discovery (no OpenRouter)', flush=True)

    def job():
        paths = list((profile / 'run').glob('bible-app-blood-*/job.json'))
        return json.loads(paths[0].read_text()) if paths else {}

    def progress():
        paths = list((profile / 'run').glob('bible-app-blood-*/progress.json'))
        return json.loads(paths[0].read_text()) if paths else {}

    def with_text(values):
        return job().get('verses') == values

    with (output / 'launch.log').open('wb') as log:
        proc = subprocess.Popen([str(app)], cwd=app.parent, env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            wid, _, _ = timed_frame(proc, 'Bible App', time.monotonic(), 12)
            x('windowfocus', wid)
            time.sleep(.65)
            before = shot(wid)
            check_text(before, ('play chapter',), 'audio-ready', output, crop=(975, 65, 1207, 114), psm=6)
            verses = [s.strip() for s in json.loads((bibles / 'KJV.json').read_text())['books'][0]['chapters'][0]]
            click(310, 231)
            wait(lambda: with_text(verses[:1]), 'Verse play did not create the expected job')
            wait(lambda: progress().get('status') == 'done', 'Local verse synthesis / mpv did not finish', timeout=35)
            info = progress()
            assert info['source'] == 'local' and info['index'] == 0, info
            with wave.open(str(capture), 'rb') as audio:
                metadata = {'channels': audio.getnchannels(), 'rate': audio.getframerate(),
                            'samples': audio.getnframes(), 'sample_width': audio.getsampwidth()}
                assert metadata['channels'] == 1 and metadata['rate'] == 24000
                assert metadata['samples'] > 8000 and len(set(audio.readframes(8000))) > 10
            print('PASS actual Kokoro verse synthesis and mpv decode', metadata, flush=True)
            time.sleep(.3)

            # Chapter audio should retain per-verse slots and respond to the global Stop button.
            click(1147, 92)
            wait(lambda: with_text(verses), 'Play chapter did not queue every verse')
            wait(lambda: progress().get('status') == 'playing', 'Chapter never began', timeout=35)
            worker_children = psutil.Process(proc.pid).children(recursive=True)
            assert worker_children, 'No worker/player child found'
            shot(wid).crop((0, 0, 1280, 860)).save(output / 'audio-playing.png')
            click(1170, 92)
            wait(lambda: all(not p.is_running() or p.status() == psutil.STATUS_ZOMBIE
                             for p in worker_children), 'Stop did not terminate reader children')
            print('PASS chapter assembly, playing state and scoped Stop', flush=True)
            time.sleep(.3)

            # Whole-verse range mode has one request, not one per verse.
            click(454, 261)
            click(530, 261)
            wait(lambda: with_text(verses[:1]), 'Play range control did not create the expected job')
            wait(lambda: progress().get('status') == 'done', 'Range audio did not finish', timeout=35)
            print('PASS whole-verse selection playback', flush=True)
            time.sleep(.3)

            x('mousemove', 422, 236, 'mousedown', 1)
            time.sleep(.15)
            x('mousemove', 652, 236)
            time.sleep(.15)
            x('mouseup', 1)
            time.sleep(.25)
            click(483, 269)
            wait(lambda: with_text(['beginning God created the']), 'Partial TTS job differs from dragged text')
            wait(lambda: progress().get('status') == 'done', 'Partial selection did not complete local playback', timeout=35)
            print('PASS exact partial-verse speech', flush=True)
        finally:
            children = psutil.Process(proc.pid).children(recursive=True) if proc.poll() is None else []
            stop_group(proc)
            for child in reversed(children):
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    pass


if __name__ == '__main__':
    main()
