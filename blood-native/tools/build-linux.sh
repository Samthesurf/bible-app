#!/usr/bin/env bash
# Build against the official, reviewed local workspace members. Blood 0.0.19
# rejects its Linux UI host's inline assembly when UI is downloaded as an
# external package. Do not disable those external package checks.
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
out=${1:-"$here/out"}
mkdir -p -- "$out"
out=$(cd -- "$out" && pwd)
compiler=$(command -v "${BLOOD_COMPILER:-blood}")
compiler=$(realpath -- "$compiler")
version=$("$compiler" --version)
[[ "$version" == 'blood 0.0.19 '* ]] || { printf '%s\n' "Need Blood 0.0.19, found $version" >&2; exit 1; }
export BLOOD_CC=${BLOOD_CC:-clang-19}
revision=2d107f137191b2c89b36998034017627a48fbf34
sdk=${BLOOD_SDK_CHECKOUT:-"$out/blood-sdk"}
if [[ ! -d "$sdk/.git" ]] && [[ ! -f "$sdk/.git" ]]; then
    git clone --depth 1 --branch v0.0.19 https://github.com/anomalyco/blood.git "$sdk"
fi
[[ $(git -C "$sdk" rev-parse --verify 'v0.0.19^{commit}') == "$revision" ]] || {
    printf '%s\n' 'Blood SDK tag does not match the pinned source revision.' >&2; exit 1;
}
wgpu=${WGPU_NATIVE_DIST:?Set WGPU_NATIVE_DIST to the extracted wgpu-native v29.0.1.1 Linux SDK}
wgpu_lib="$wgpu/lib/libwgpu_native.so"
wgpu_sha=be0d8270dd9d78e1039eeb413ee21be8a89776a752e56d6b0f57eefbbc2d749c
printf '%s  %s\n' "$wgpu_sha" "$wgpu_lib" | sha256sum --check --status
printf '%s  %s\n' "$wgpu_sha" /usr/local/lib/libwgpu_native.so | sha256sum --check --status
work=$(mktemp -d "$out/build.XXXXXXXX")
stage="$work/dist"
mkdir -p "$work/app" "$stage/electron" "$stage/fonts" "$stage/lib" "$stage/licenses"
git -C "$sdk" archive "$revision" pkg/abi pkg/ui pkg/verify | tar -x -C "$work"
install -m 0644 "$here/tools/workspace.linux.blood.in" "$work/workspace.blood"
install -m 0644 "$here/package.blood" "$here/"*.blood "$work/app/"
(
    cd "$work/app"
    "$compiler" check ./
    "$compiler" test ./ --release
    "$compiler" build bibleapp.main --release -o "$stage/bible-app-blood"
)
strip --strip-unneeded "$stage/bible-app-blood"
install -m 0644 "$wgpu_lib" "$stage/lib/"
install -m 0644 "$wgpu/LICENSE.APACHE" "$stage/licenses/wgpu-native-Apache.txt"
install -m 0644 "$wgpu/LICENSE.MIT" "$stage/licenses/wgpu-native-MIT.txt"
for license in LICENSE THIRD-PARTY-NOTICES.md UNICODE-LICENSE.txt; do
    git -C "$sdk" show "$revision:$license" > "$stage/licenses/Blood-$license"
done
install -m 0644 "$here/audio_worker.py" "$here/START-HERE.txt" "$stage/"
install -m 0644 "$here/../electron/kokoro_service.py" "$stage/electron/kokoro_service.py"
install -m 0644 "$here/../src/assets/fonts/"*.woff2 "$stage/fonts/"
install -m 0644 "$here/../public/logo.png" "$stage/bible-app.png"
install -m 0644 "$here/licenses/"*.txt "$stage/licenses/"
"${PYTHON_FOR_ASSETS:-python3}" "$here/tools/make-logo.py" "$stage/bible-app.png" "$stage/logo.rgba"
install -m 0755 "$here/tools/launch-linux" "$stage/Bible-App"
if [[ -e "$out/dist" ]]; then mv -- "$out/dist" "$work/previous-dist"; fi
mv -- "$stage" "$out/dist"
printf 'Built %s\n' "$out/dist/bible-app-blood"
