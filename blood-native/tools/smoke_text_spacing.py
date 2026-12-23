#!/usr/bin/env python3
"""Check wrapped verse pitch in the rendered Linux reader, not just settings."""
import argparse
import csv
import io
import json
from pathlib import Path
import subprocess
import time

from bench_linux import clean_env, shot, stop_group, timed_frame


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('binary', 'bibles', 'output'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    binary, bibles, output = [p.resolve() for p in vars(args).values()]
    output.mkdir(parents=True)
    pitch = []
    for value in (1.4, 2.2):
        profile = output / f'profile-{value}'
        env = clean_env(profile, {'BIBLE_DATA_DIR': str(bibles)})
        env = {k: v for k, v in env.items() if not k.startswith('BIBLE_TTS_') and k != 'KOKORO_MODEL'}
        config = profile / 'config/bible-app-blood/settings.json'
        config.parent.mkdir()
        config.write_text(json.dumps({'lineHeight': value, 'fontSize': 18.0}))
        with (output / f'log-{value}.txt').open('wb') as log:
            proc = subprocess.Popen([str(binary)], cwd=binary.parent, env=env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                wid, _, _ = timed_frame(proc, 'Bible App', time.monotonic(), 12)
                time.sleep(.65)
                destination = output / f'wrapped-{value}.png'
                shot(wid).crop((365, 270, 990, 412)).save(destination)
                result = subprocess.run(['tesseract', str(destination), 'stdout', '--psm', '11', 'tsv'],
                                        capture_output=True, text=True, check=True, timeout=10)
                positions = {row['text'].lower(): int(row['top']) for row in
                             csv.DictReader(io.StringIO(result.stdout), delimiter='\t') if row['text']}
                assert positions.keys() >= {'without', 'spirit'}, positions
                pitch.append(positions['spirit'] - positions['without'])
            finally:
                stop_group(proc)
    assert abs(pitch[0] - 18 * 1.4) < 3, pitch
    assert abs(pitch[1] - 18 * 2.2) < 3, pitch
    print('PASS Genesis 1:2 wrapped line pitch', json.dumps({'1.4_px': pitch[0], '2.2_px': pitch[1]}))


if __name__ == '__main__':
    main()
