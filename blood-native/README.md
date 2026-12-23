# Bible App: native Blood port

The Linux reader uses Blood v0.0.20 and its native `ui` and `ui.app` packages. It has no React, Electron, Wails, WebKit, or browser renderer. Python is only used for the optional audio worker and the existing Kokoro ONNX sidecar. The original Electron and Wails implementations remain in the repo.

## Run

Use `out/dist/Bible-App`, or extract the Linux archive and run `Bible-App` as described in [START-HERE.txt](START-HERE.txt). Point `BIBLE_DATA_DIR` at the existing folder containing `index.json` and the translation JSON files. The default archive does not include Bible data or audio models. For a local build that already includes your translations, set `BLOOD_BUNDLE_BIBLES=/path/to/bibles` when running the build script. Only distribute translations you have permission to redistribute.

## Verified scope

- All 56 translations load with their original names, chapter counts, verse counts, and notices. Navigation, filtering, literal search, clipboard copy, and settings restore were exercised on X11 with the full corpus.
- Verse comparison streams in catalog order. Parallel translation and chapter reading use a shared scroll viewport and stack at narrow widths. Partial editions match by book name; a missing book is not replaced with an unrelated verse.
- Light, sepia and dark themes, font sizing and wrapped line spacing. The X11 check measured Genesis 1:2 at 26 px and 40 px of line pitch for settings 1.40 and 2.20 at 18 pt, respectively.
- One drag can select parts of multiple verses in the same column. Copy with Ctrl+C or use the floating read-aloud control. Scrolling dismisses the control without swallowing the wheel event.
- Existing Wails or Electron settings can be imported. The Blood profile is separate; old settings files are left unchanged.
- On X11, a second launch restores the existing window for the same profile and display when `flock` and `xdotool` are installed.
- The packaged audio worker plays chapters, individual verses, and exact selections across verses. Tested with real Kokoro ONNX and mpv's null output on the Linux host. OpenRouter, hybrid warming and cache behavior have synthetic contract tests; no live OpenRouter request was made for this port.

This is not a parity-complete replacement. Linux x86-64 X11 is the only exercised platform. Native popovers, controls, and focus behavior are not pixel-identical to the web versions. Windows, macOS, Wayland, assistive technology, and physical audio output are not release-verified.

## Build on Linux x86-64

Install the [Blood 0.0.20 release compiler](https://github.com/anomalyco/blood/releases/tag/v0.0.20), Clang 19, binutils, Git, and a Python environment with Pillow. Install the development headers for Wayland, XCB, XCB RandR, xkbcommon, HarfBuzz, FreeType, fontconfig and Vulkan. A working Vulkan driver is also required to run the application. `libdbus-1-dev` enables optional native integration if available.

The [wgpu-native v29.0.1.1 release](https://github.com/gfx-rs/wgpu-native/releases/tag/v29.0.1.1) supplies Linux x86-64 headers and a shared library. Extract `wgpu-linux-x86_64-release.zip` into a folder and put `include/webgpu/*.h` under `/usr/local/include/webgpu/` and `lib/libwgpu_native.so` under `/usr/local/lib/`. Put the matching release's `LICENSE.APACHE` and `LICENSE.MIT` in the extracted folder. The release ZIP SHA-256 is `95a4d90c071005a98d03eab348beaa6b07e16eb00d1dcdb9f8348f75eb97ec5a`.

From this directory:

```sh
WGPU_NATIVE_DIST=/absolute/path/to/wgpu-native \
BLOOD_COMPILER=/absolute/path/to/blood \
PYTHON_FOR_ASSETS=/path/to/python-with-Pillow \
    ./tools/build-linux.sh
```

You can point `BLOOD_SDK_CHECKOUT` at a checkout with the pinned v0.0.20 tag at `aca318dd3399d2e5fd63f1c4ac201eb34419c615`. The builder stages the official SDK packages as local workspace members, runs the Blood release tests, and builds a stripped executable. It does not relax external package checks. If your output directory holds an older SDK clone, pass the new checkout explicitly or use a fresh output directory, for example `./tools/build-linux.sh out/v0.0.20`.

The builder copies the exact WebGPU runtime into `out/dist/lib` and preserves required license notices. The app uses only the reader's local data directory and separate profile during ordinary reading.

## QA

`python3 -m unittest -q test_audio_worker` runs the isolated synthetic audio suite. The X11 probes in `tools/` use real input and rendered frames. `smoke_linux.py` checks the reader with real corpus data; `smoke_text_spacing.py` verifies wrapped line spacing; `smoke_audio_linux.py` uses a supplied Kokoro model and installed `mpv`. Run them under `xvfb-run -a --server-args='-screen 0 1440x1024x24'` with Pillow and psutil installed in the Python environment. `smoke_linux.py` also needs `xdotool`, `tesseract`, and `xclip`.

`tools/bench_linux.py` measures fresh process launches to the first rendered verse, real Right-arrow chapter changes, process-tree memory, and on-disk sizes. It calibrates a separate first-verse pixel reference for each reader before timing, then interleaves the readers on the same machine. Warm filesystem caches, VM scheduling, and software graphics limit how far the times generalize. See the [Blood 0.0.19 benchmark results](benchmarks/Bible-App-Blood-benchmarks.md) for the original port comparison.
