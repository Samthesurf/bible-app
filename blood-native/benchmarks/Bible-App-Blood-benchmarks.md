# Bible App: Blood vs Electron and Wails

## Results

Each timing and memory value is the median of seven fresh process launches. MB is decimal disk size; MiB is binary memory size.

| Metric | Blood 0.0.19 | Wails 2.17.1 | Electron 0.2.1 |
|---|---:|---:|---:|
| Main executable | 2.33 MB | 10.98 MB | 196.79 MB |
| Unpacked app files, no Bible corpus | 12.25 MB | 10.98 MB | 300.70 MB |
| Launch to first rendered verse | 459.41 ms | 550.23 ms | 620.02 ms |
| Right arrow to next chapter rendered | 87.09 ms | 74.71 ms | 73.84 ms |
| Idle process-tree PSS | 122.13 MiB | 371.09 MiB | 590.00 MiB |
| Idle process-tree RSS | 205.01 MiB | 572.15 MiB | 1,024.30 MiB |
| Idle processes | 1 | 3 | 6 |

Blood's executable is 98.82% smaller than Electron's and 78.79% smaller than Wails's. The whole Blood build is 95.93% smaller than Electron without Bible data, but 11.58% larger than Wails. Blood ships `libwgpu_native.so` (9.33 MB); Wails uses the system WebKitGTK and does not ship that runtime here.

Blood got to the first verse 25.90% sooner than Electron and 16.51% sooner than Wails, and used 79.30% and 67.09% less idle PSS, respectively. The measured next-chapter transition was 17.94% slower than Electron and 16.57% slower than Wails. That timing includes an XTest key event, durable settings writes, rendering, and detection, not just a language-level lookup.

| Timing spread across the seven runs | Blood | Wails | Electron |
|---|---:|---:|---:|
| Launch, min to max | 417.46 to 489.88 ms | 498.17 to 1,143.38 ms | 578.54 to 690.46 ms |
| Next chapter, min to max | 65.39 to 95.93 ms | 57.45 to 97.76 ms | 58.74 to 109.45 ms |

## Test setup

- Ubuntu 26.04.1 LTS x86-64 Azure VM, 2 logical CPUs, Intel Xeon 6973P-C, Xvfb X11 at 1440x1024x24. Apps used their default 1280x860 windows. Graphics rendered in software. Chromium sandbox/GPU and WebKit sandbox/DMABUF were disabled for the isolated root-run Xvfb comparison only, not recommended desktop settings.
- [Electron v0.2.1](https://github.com/Samthesurf/bible-app/releases/tag/v0.2.1) is the published Linux AppImage's unpacked original executable. The 183,162,069-byte AppImage is not size-comparable with the Blood archive because it also bundles Scripture data.
- Wails was rebuilt from `0b8f6aa49c598a97e5b35ac5c1e16ab9ec3f5c2f` using Go 1.26.0, its production Vite frontend, `desktop,webkit2_41,wv2runtime.download,production` tags, and `-w -s`. Its runtime count includes the Python Kokoro service.
- Blood is the stripped release build from `blood-native-port`, packaged with native UI libraries, fonts, and the optional Python sidecar. The delivered XZ archive is 3,656,192 bytes with neither the Bible corpus nor any speech model. System libraries are not counted for any reader.
- Same Scripture files, same KJV Genesis 1 starting passage, and no speech or network workload. All 57 corpus JSON files in the AppImage match the files used by Wails and Blood. Each run created a separate HOME and XDG profile. Launches were shuffled within each round; filesystem caches were not flushed.
- The harness matched a verified pixel crop of Genesis 1:1 for launch, then sent a real Right key and matched a crop of Genesis 2:1 for navigation. Memory was measured five seconds after first verse render, before navigation, from all descendants in the app process tree. PSS apportions shared pages; no global display server or GPU pools are separately included. Median comparisons are descriptive, not a prediction for a different machine.
- [Raw samples](Bible-App-Blood-benchmarks.json) include all 21 successful runs, exact byte counts and executable SHA-256 hashes. Harness: `blood-native/tools/bench_linux.py`.

## Parity status

All 56 translations passed the data validation pass. The actual extracted archive passed navigation, version filtering, search, compare, native clipboard, synced parallel modes, narrow layout, settings migration/restore, wrapped line spacing and character-precision drag selection inside a verse. The real local Kokoro model and mpv null output passed verse synthesis, chapter start/stop, range speech, and exact speech from a drag-selected part of a verse; online/hybrid conditions used synthetic providers. The native Blood suite passed 47 tests and the Python audio suite passed 17 tests.

This is a Linux preview, not a parity-complete replacement. A single drag cannot select parts of multiple verses; use the whole-verse range controls for now. Single-instance focus/restore is not implemented. Wayland, Windows, macOS, physical audio output and live OpenRouter were not verified. The previous readers were left unchanged.
