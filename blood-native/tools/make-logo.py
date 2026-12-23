#!/usr/bin/env python3
"""Convert the existing Bible App logo into the native UI's RGBA texture."""

import argparse
from pathlib import Path
from PIL import Image

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('source', type=Path)
p.add_argument('target', type=Path)
a = p.parse_args()
with Image.open(a.source) as img:
    pixels = img.convert('RGBA').resize((128, 128), Image.Resampling.LANCZOS).tobytes()
assert len(pixels) == 128 * 128 * 4
with a.target.open('wb') as out:
    out.write(pixels)
