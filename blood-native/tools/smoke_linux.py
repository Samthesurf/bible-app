#!/usr/bin/env python3
"""Exercise the built reader with the real corpus in an isolated Xvfb session.

Run with a Python environment providing Pillow and psutil. Requires tesseract,
xdotool and xclip. Does not use credentials or modify an existing profile.
"""
import argparse
from csv import DictReader
from io import StringIO
import json
from pathlib import Path
import subprocess
import time

from PIL import ImageChops

from bench_linux import clean_env, shot, stop_group, timed_frame, xdo


def wait(predicate, label, timeout=7):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        result = predicate()
        if result:
            return result
        time.sleep(.07)
    raise AssertionError(label)


def check_text(image, words, label, output, crop=None, psm=11):
    path = output / (label + '.png')
    if crop:
        image = image.crop(crop)
    image.save(path)
    text = subprocess.run(['tesseract', str(path), 'stdout', '--psm', str(psm)],
                          check=True, capture_output=True, text=True, timeout=8).stdout
    compact = ' '.join(text.lower().split())
    if not all(word.lower() in compact for word in words):
        raise AssertionError(f'{label}: expected {words!r}; OCR saw {text!r}')
    print('PASS', label, flush=True)
    return text


def locate_word(path, spellings):
    words = subprocess.run(['tesseract', str(path), 'stdout', '--psm', '11', 'tsv'],
                           capture_output=True, text=True, check=True, timeout=8).stdout
    word = next((item for item in DictReader(StringIO(words), delimiter='\t')
                 if item['text'].lower() in spellings), None)
    assert word, f'could not locate {spellings} in {path.name}'
    return (int(word['left']) + int(word['width']) // 2,
            int(word['top']) + int(word['height']) // 2)


def check_edge_chevron(image, center_x, center_y, previous):
    # Sample the interior only. A font baseline shift, invisible icon, or
    # wrong-facing glyph fails even when the button box is positioned correctly.
    bg = sum(image.getpixel((center_x - 10, center_y))[:3])
    ink = {(dx, dy) for dy in range(-9, 10) for dx in range(-8, 9)
           if abs(sum(image.getpixel((center_x + dx, center_y + dy))[:3]) - bg) >= 24}
    assert 12 <= len(ink) <= 85, (center_x, center_y, ink)
    assert abs(min(dy for _, dy in ink) + max(dy for _, dy in ink)) <= 1, ink
    middle = [dx for dx, dy in ink if abs(dy) <= 1]
    assert abs(min(dx for dx, _ in ink) + max(dx for dx, _ in ink)) <= 1, ink
    tips = [dx for dx, dy in ink if abs(dy + 0.5) >= 4.5]
    assert middle and tips, ink
    assert (min(middle) < min(tips)) if previous else (max(middle) > max(tips)), ink


def x(*args):
    result = xdo(*args)
    if result.returncode:
        raise RuntimeError(f'xdotool {args}: {result.stderr}')
    return result.stdout


def click(px, py):
    x('mousemove', px, py, 'click', 1)
    time.sleep(.20)


def press(*keys):
    x('key', '--clearmodifiers', *keys)
    time.sleep(.20)


def type_text(text):
    x('type', '--clearmodifiers', '--delay', 13, text)
    time.sleep(.70)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('binary', type=Path)
    ap.add_argument('bibles', type=Path)
    ap.add_argument('output', type=Path)
    ap.add_argument('--bundled', action='store_true', help='Load the bibles folder next to the launcher')
    args = ap.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    bin_path, data = args.binary.resolve(), args.bibles.resolve()
    profile = output / 'profile'
    env = clean_env(profile, {'BIBLE_DATA_DIR': str(data)} if not args.bundled else {})
    if args.bundled:
        env.pop('BIBLE_DATA_DIR', None)
        assert (bin_path.parent / 'bibles').resolve() == data
    for key in list(env):
        if key.startswith('BIBLE_TTS_') or key in ('KOKORO_MODEL', 'BIBLE_BLOOD_ASSETS'):
            del env[key]
    own = profile / 'config/bible-app-blood/settings.json'
    legacy = profile / 'config/bible-app/settings.json'
    legacy.parent.mkdir()
    sentinel = b'{"theme":"light","chapterIndex":0,"translationAbbr":"KJV"}\n'
    legacy.write_bytes(sentinel)

    def saved(**values):
        if not own.exists():
            return False
        current = json.loads(own.read_text())
        return all(current.get(key) == value for key, value in values.items())

    with (output / 'launch.log').open('wb') as log:
        def run():
            return subprocess.Popen([str(bin_path)], cwd=bin_path.parent, env=env,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)

        proc = run()
        try:
            wid, _, _ = timed_frame(proc, 'Bible App', time.monotonic(), 12)
            x('windowfocus', wid)
            x('mousemove', 1320, 920)
            time.sleep(.75)
            init = shot(wid).crop((0, 0, 1280, 860))
            idle_text = check_text(init, ('bible app', 'genesis 1', 'in the beginning god created'),
                                   '01-default-reader', output)
            assert not {'copy', 'select'} & set(idle_text.lower().split()), 'idle verses show Copy or Select chips'
            title_ink = sum(1 for px in init.crop((540, 140, 740, 190)).convert('L').getdata() if px < 150)
            assert title_ink >= 800, f'chapter title is not bold ({title_ink} ink px)'
            print('PASS chapter title is bold', flush=True)
            rail = (295, 221, 327, 252)
            x('mousemove', 610, 236)
            wait(lambda: ImageChops.difference(init.crop(rail), shot(wid).crop(rail)).getbbox(),
                 'hovering verse text did not reveal its Compare button')
            shot(wid).save(output / '01b-hover.png')
            for px in (352, 338, 326, 311):
                x('mousemove', px, 236)
                time.sleep(.14)
                assert ImageChops.difference(init.crop(rail), shot(wid).crop(rail)).getbbox(), f'action vanished inside verse at x={px}'
            x('mousemove', 1100, 165)
            time.sleep(.25)
            shot(wid).save(output / '01b-unhover.png')
            wait(lambda: not ImageChops.difference(init.crop(rail), shot(wid).crop(rail)).getbbox(),
                 'Compare button remained visible after leaving the verse')
            print('PASS 01b-hover-only-verse-actions', flush=True)
            assert legacy.read_bytes() == sentinel
            assert not own.exists(), 'import must not write on startup'
            x('windowunmap', wid)
            subprocess.run([str(bin_path)], cwd=bin_path.parent, env=env, check=True, timeout=4)
            wait(lambda: x('getwindowfocus').strip() == str(wid), 'second launch did not focus the first window')
            assert x('search', '--name', '^Bible App$').split() == [str(wid)], 'second launch opened another window'
            print('PASS second launch restores and focuses the existing window', flush=True)

            check_edge_chevron(init, 40, 430, previous=True)
            check_edge_chevron(init, 1240, 430, previous=False)
            click(40, 430)
            assert not own.exists(), 'disabled Previous chapter reacted'
            x('mousemove', 1240, 430)
            time.sleep(.25)
            hover = shot(wid)
            check_edge_chevron(hover, 1240, 430, previous=False)
            assert hover.getpixel((1230, 430)) != init.getpixel((1230, 430)), 'missing active hover state'
            click(1240, 430)
            wait(lambda: saved(chapterIndex=1), 'edge Next did not navigate')
            click(40, 430)
            wait(lambda: saved(chapterIndex=0), 'edge Previous did not navigate')
            print('PASS 01c-centered-edge-chevron-hover-and-navigation', flush=True)

            for center in (131, 219):
                icon = init.crop((center - 6, 85, center + 7, 99)).convert('L')
                ink = {(x, y) for x in range(icon.width) for y in range(icon.height)
                       if icon.getpixel((x, y)) < 210}
                assert 6 <= len(ink) <= 30, f'expected a thin chevron, got {ink}'
                assert min(y for x, y in ink if abs(x - 6) < 2) > min(y for _, y in ink), ink
                assert min(y for x, y in ink if x < 3) == min(y for x, y in ink if x >= 9), ink
            click(219, 92)
            check_text(shot(wid), ('search translations',), '01c-version-chevron-opens-picker', output)
            press('Escape')
            click(131, 92)
            picker_area = (47, 138, 200, 453)
            check_text(shot(wid), ('genesis', 'exodus'), '01d-picker-before-wheel', output, crop=picker_area)
            x('mousemove', 130, 270, 'click', 5)
            time.sleep(.25)
            after_wheel = check_text(shot(wid), ('leviticus', 'numbers'), '01e-picker-after-wheel', output, crop=picker_area)
            assert 'exodus' not in after_wheel.lower(), 'one wheel notch traveled less than two book rows'
            x('click', '--repeat', 8, '--delay', 16, 5)
            time.sleep(.25)
            books_path = output / '01f-picker-psalms.png'
            shot(wid).crop(picker_area).save(books_path)
            px, py = locate_word(books_path, ('psalm', 'psalms'))
            click(picker_area[0] + px, picker_area[1] + py)
            grid = (223, 163, 527, 451)
            chapters = shot(wid).crop(grid).convert('L')
            for x0 in (12, 50, 88):  # second row: one- and two-digit chapters
                body = chapters.crop((x0 + 1, 45, x0 + 32, 77))
                ink = body.point(lambda value: 255 if value < 150 else 0).getbbox()
                assert ink, 'missing chapter digit'
                assert abs(ink[0] + ink[2] - 31) <= 3 and abs(ink[1] + ink[3] - 32) <= 4, (x0, ink)
            check_text(shot(wid), ('12', '26'), '01g-psalms-chapters-at-top', output, crop=grid)
            x('mousemove', 340, 270, 'click', '--repeat', 18, '--delay', 16, 5)
            time.sleep(.25)
            last = shot(wid)
            check_text(last, ('149', '150'), '01h-psalms-chapters-at-bottom', output, crop=grid)
            px, py = locate_word(output / '01h-psalms-chapters-at-bottom.png', ('150',))
            click(grid[0] + px, grid[1] + py)
            wait(lambda: saved(bookIndex=18, chapterIndex=149), 'Psalm 150 could not be selected')
            click(80, 94)
            reopened = shot(wid)
            check_text(reopened, ('143', '149'), '01i-picker-reopens-at-current-chapter', output, crop=grid)
            point = (grid[0] + px, grid[1] + py + 8)
            assert sum(reopened.getpixel(point)[:3]) < sum(last.getpixel(point)[:3]) - 100, 'Psalm 150 was not highlighted'
            x('mousemove', 130, 270, 'click', '--repeat', 30, '--delay', 12, 4)
            time.sleep(.25)
            click(80, 155)
            click(249, 178)
            wait(lambda: saved(bookIndex=0, chapterIndex=0), 'could not return to Genesis 1 after scrolling up')

            press('Right')
            wait(lambda: saved(chapterIndex=1), 'Right did not persist Genesis 2')
            check_text(shot(wid), ('genesis 2', 'thus the heavens'), '02-next-chapter', output)
            press('Left')
            wait(lambda: saved(chapterIndex=0), 'Left did not persist Genesis 1')

            x('mousemove', 422, 236, 'mousedown', 1)
            time.sleep(.15)
            x('mousemove', 652, 236)
            time.sleep(.15)
            x('mouseup', 1)
            time.sleep(.2)
            shot(wid).crop((0, 0, 1280, 860)).save(output / '03b-partial-selection.png')
            press('ctrl+c')
            selected = subprocess.run(['xclip', '-o', '-selection', 'clipboard'],
                                      capture_output=True, text=True, timeout=3, check=True).stdout
            assert selected == 'beginning God created the', f'partial selection was {selected!r}'
            print('PASS 03b-character-precise-drag-and-copy', flush=True)
            press('Escape')

            for start, end in (((422, 236), (486, 289)), ((486, 289), (422, 236))):
                x('mousemove', *start, 'mousedown', 1)
                time.sleep(.15)
                x('mousemove', *end)
                time.sleep(.15)
                x('mouseup', 1)
                press('ctrl+c')
                selected = subprocess.run(['xclip', '-o', '-selection', 'clipboard'],
                                          capture_output=True, text=True, timeout=3, check=True).stdout
                assert selected == 'beginning God created the heaven and the earth.\nAnd the earth', selected
                press('Escape')
            print('PASS 03c-forward-and-reverse-multi-verse-selection', flush=True)

            click(311, 231)
            time.sleep(.9)
            x('mousemove', 1320, 920)
            check_text(shot(wid), ('genesis 1:1', 'akjv', 'asv'), '04-catalog-order-compare', output)
            click(905, 52)
            time.sleep(.3)
            click(640, 103)
            type_text('web')
            picker = shot(wid).crop((260, 80, 1020, 220)).resize((1520, 280))
            picker.save(output / '04b-compare-translation-search.png')
            picker_text = subprocess.run(['tesseract', str(output / '04b-compare-translation-search.png'), 'stdout', '--psm', '11'],
                                         capture_output=True, text=True, check=True, timeout=8).stdout.lower()
            assert 'web' in picker_text, picker_text
            # The selected row is brown-on-beige, which OCR misses; count text
            # rows instead. Filtered to "web" there must be exactly one.
            listing = shot(wid).crop((280, 125, 1000, 290)).convert('L')
            ink_rows = [y for y in range(listing.height)
                        if sum(1 for x in range(listing.width) if listing.getpixel((x, y)) < 170) > 20]
            clusters = 0
            prev = -10
            for y in ink_rows:
                if y - prev > 3:
                    clusters += 1
                prev = y
            assert clusters == 1, f'expected one filtered row, saw {clusters}'
            print('PASS compare translation search filters the list', flush=True)
            press('Escape')
            press('Escape')

            click(365, 93)
            time.sleep(.3)
            before = shot(wid)
            check_text(before, ('genesis 1', 'nkjv', 'in the beginning'), '05-translation-parallel', output)
            x('mousemove', 300, 510, 'click', '--repeat', 5, '5')
            time.sleep(.5)
            after = shot(wid)
            for area in ((130, 200, 600, 650), (690, 200, 1130, 650)):
                assert ImageChops.difference(before.crop(area), after.crop(area)).getbbox(), 'column did not scroll'
            after.crop((0, 0, 1280, 860)).save(output / '06-synced-scroll.png')
            print('PASS 06-synced-scroll', flush=True)

            click(1180, 140)
            time.sleep(.35)
            shot(wid).crop((600, 160, 1280, 520)).save(output / '06b-secondary-panel.png')
            fx, fy = locate_word(output / '06b-secondary-panel.png', ('search',))
            click(600 + fx, 160 + fy)
            type_text('web')
            check_text(shot(wid), ('world english bible',), '06c-secondary-translation-search', output)
            shot(wid).save(output / '06c-secondary-search.png')
            wx, wy = locate_word(output / '06c-secondary-search.png', ('world',))
            click(wx, wy)
            wait(lambda: saved(secondaryAbbr='WEB'), 'secondary WEB switch did not persist')
            print('PASS secondary translation search filters and selects', flush=True)

            click(264, 93)
            click(475, 93)
            wait(lambda: saved(parallelMode='chapters', secondaryChapterIndex=1), 'Chapters mode failed')
            check_text(shot(wid), ('genesis 1', 'genesis 2', 'thus the heavens'), '07-chapter-parallel', output)
            click(1120, 141)
            sec_books = (651, 165, 824, 365)
            check_text(shot(wid), ('genesis', 'exodus'), '07b-secondary-picker-before-wheel', output, crop=sec_books)
            x('mousemove', 729, 263, 'click', 5)
            time.sleep(.25)
            moved = check_text(shot(wid), ('leviticus', 'numbers'), '07c-secondary-picker-after-wheel', output, crop=sec_books)
            assert 'exodus' not in moved.lower(), 'secondary picker still scrolls slowly'
            press('Escape')
            x('windowsize', wid, 820, 720)
            time.sleep(.8)
            narrow = shot(wid)
            check_edge_chevron(narrow, 27, 360, previous=True)
            check_edge_chevron(narrow, 793, 360, previous=False)
            check_text(narrow.crop((0, 0, 820, 720)), ('bible app', 'genesis 1', 'primary'),
                       '08-narrow-stacked', output)
            x('windowsize', wid, 1280, 860)
            time.sleep(.6)
            click(264, 93)

            click(701, 33)
            type_text('for god so loved')
            check_text(shot(wid), ('john 3:16', 'for god so love'), '09-live-search', output)
            search_area = (450, 13, 790, 50)
            caret_heights = []
            for _ in range(8):
                image = shot(wid).crop(search_area).convert('L')
                heights = [sum(image.getpixel((px, py)) < 150 for py in range(5, 31))
                           for px in range(image.width)]
                caret_heights.append(max(heights))
                time.sleep(.10)
            assert 13 <= max(caret_heights) <= 18, f'oversize or missing search caret: {caret_heights}'
            image.save(output / '09-search-caret.png')
            press('Down', 'Return')
            wait(lambda: saved(bookIndex=42, chapterIndex=2), 'search did not jump to John 3')
            check_text(shot(wid), ('john 3', 'nicodemus'), '10-search-navigation', output)

            click(186, 94)
            x('mousemove', 260, 300, 'click', '--repeat', 8, '--delay', 16, 5)
            time.sleep(.25)
            click(260, 139)
            type_text('web')
            check_text(shot(wid), ('world english bible',), '11-version-filter', output)
            # First filtered result in the version panel is WEB.
            click(245, 192)
            wait(lambda: saved(translationAbbr='WEB', bookIndex=42, chapterIndex=2), 'WEB switch did not persist')
            click(1231, 92)
            img = shot(wid)
            check_text(img, ('text settings', 'line spacing', 'theme'), '12-text-settings', output,
                       crop=(940, 126, 1255, 286), psm=6)
            # The Dark chip has a distinct solid fill, even if OCR misses its small light label.
            mask = img.crop((940, 280, 1200, 334)).point(lambda c: 255 if c == 30 else 0)
            points = [(x, y) for y in range(mask.height) for x in range(mask.width)
                      if mask.getpixel((x, y)) == (255, 255, 255)]
            assert len(points) > 500, 'Dark theme chip is not painted'
            click(940 + (min(x for x, _ in points) + max(x for x, _ in points)) // 2,
                  280 + (min(y for _, y in points) + max(y for _, y in points)) // 2)
            wait(lambda: saved(theme='dark'), 'theme did not persist')
            press('Escape')
            x('mousemove', 1320, 920)
            shot(wid).crop((0, 0, 1280, 860)).save(output / '13-reader-dark.png')
        finally:
            stop_group(proc)

        proc = run()
        try:
            wid, _, _ = timed_frame(proc, 'Bible App', time.monotonic(), 12)
            time.sleep(.7)
            restored = shot(wid)
            check_text(restored, ('john 3', 'now there was a man of the pharisees named nicodemus'),
                       '14-restart-persistence', output)
            assert max(restored.getpixel((640, 140))) < 40, 'persisted dark theme is not painted'
            assert saved(theme='dark', translationAbbr='WEB', bookIndex=42, chapterIndex=2)
            assert legacy.read_bytes() == sentinel
        finally:
            stop_group(proc)


if __name__ == '__main__':
    main()
