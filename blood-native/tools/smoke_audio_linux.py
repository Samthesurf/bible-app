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
from smoke_linux import check_text, click, press, wait, x


def drag(start, end):
    x('mousemove', *start, 'mousedown', 1)
    time.sleep(.15)
    x('mousemove', *end)
    time.sleep(.15)
    x('mouseup', 1)
    time.sleep(.25)


def play_selection(wid, output, label):
    from csv import DictReader
    from io import StringIO

    crop = (365, 248, 535, 420)
    path = output / f'{label}.png'
    image = shot(wid).crop(crop)
    image.resize((image.width * 4, image.height * 4)).save(path)
    tsv = subprocess.run(['tesseract', str(path), 'stdout', '--psm', '11', 'tsv'],
                         capture_output=True, text=True, check=True, timeout=8).stdout
    words = list(DictReader(StringIO(tsv), delimiter='\t'))
    for a, b in zip(words, words[1:]):
        if a['text'].lower() == 'play' and b['text'].lower() == 'text':
            click(crop[0] + (int(a['left']) + int(a['width']) // 2) // 4,
                  crop[1] + (int(a['top']) + int(a['height']) // 2) // 4)
            return
    raise AssertionError(f'{label}: no contextual Play text control')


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
            x('mousemove', 610, 236)
            time.sleep(.25)
            hover = shot(wid)
            hover.save(output / 'audio-verse-hover.png')
            # Play must be a filled, roughly equilateral triangle centered in
            # its circle; compare must be centered and large in its circle.
            for label, box, threshold in (('play', (294, 218, 330, 248), 560),
                                          ('compare', (294, 248, 330, 278), 720)):
                button = hover.crop(box)
                border = [(x, y) for y in range(button.height) for x in range(button.width)
                          if 560 <= sum(button.getpixel((x, y))) < 740]
                bx0, bx1 = min(x for x, _ in border), max(x for x, _ in border)
                by0, by1 = min(y for _, y in border), max(y for _, y in border)
                ink = [(x, y) for y in range(by0 + 2, by1 - 1) for x in range(bx0 + 2, bx1 - 1)
                       if sum(button.getpixel((x, y))) < threshold]
                assert ink, f'{label} icon is not rendered'
                x0, x1 = min(x for x, _ in ink), max(x for x, _ in ink)
                y0, y1 = min(y for _, y in ink), max(y for _, y in ink)
                assert abs((x0 + x1) - (bx0 + bx1)) <= 3, (label, ink)
                assert abs((y0 + y1) - (by0 + by1)) <= 3, (label, ink)
                assert x1 - x0 >= 10 and y1 - y0 >= 10, (label, ink)
                if label == 'play':
                    ratio = (y1 - y0 + 1) / (x1 - x0 + 1)
                    assert 1.0 <= ratio <= 1.35, f'play triangle is not equilateral-like: {ratio}'
            print('PASS verse play and compare icons centered and sized', flush=True)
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
            reader_pid = int(x("getwindowpid", wid))
            worker_children = psutil.Process(reader_pid).children(recursive=True)
            assert worker_children, 'No worker/player child found'
            shot(wid).crop((0, 0, 1280, 860)).save(output / 'audio-playing.png')
            click(1170, 92)
            wait(lambda: all(not p.is_running() or p.status() == psutil.STATUS_ZOMBIE
                             for p in worker_children), 'Stop did not terminate reader children')
            print('PASS chapter assembly, playing state and scoped Stop', flush=True)
            time.sleep(.3)

            drag((422, 236), (652, 236))
            play_selection(wid, output, 'audio-partial-selection')
            wait(lambda: with_text(['beginning God created the']), 'Partial TTS job differs from dragged text')
            wait(lambda: progress().get('status') == 'done', 'Partial selection did not complete local playback', timeout=35)
            print('PASS exact partial-verse speech', flush=True)
            press('Escape')

            drag((422, 236), (486, 315))
            play_selection(wid, output, 'audio-multi-verse-selection')
            wait(lambda: with_text(['beginning God created the heaven and the earth. And the earth']),
                 'Multi-verse TTS job differs from dragged text')
            wait(lambda: progress().get('status') == 'done', 'Multi-verse selection audio did not finish', timeout=35)
            print('PASS exact multi-verse speech', flush=True)
            press('Escape')
            drag((422, 236), (652, 236))
            before = shot(wid)
            check_text(before, ('play text',), 'popup-before-scroll', output, crop=(416, 250, 520, 284), psm=6)
            x('mousemove', 700, 310, 'click', 5)
            time.sleep(.35)
            after = shot(wid)
            path = output / 'popup-after-scroll.png'
            after.crop((365, 220, 535, 315)).save(path)
            text = subprocess.run(['tesseract', str(path), 'stdout', '--psm', '11'], capture_output=True,
                                  check=True, text=True, timeout=8).stdout.lower()
            assert 'play text' not in text, text
            assert before.crop((550, 220, 820, 430)).tobytes() != after.crop((550, 220, 820, 430)).tobytes(), 'wheel was swallowed'
            print('PASS selection popup dismisses without intercepting scrolling', flush=True)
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
