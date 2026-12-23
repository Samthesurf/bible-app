#!/usr/bin/env bash
# Build against the pinned official SDK as local workspace members.
# Keep external-package assembly and callback checks enabled.
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
out=${1:-"$here/out"}
mkdir -p -- "$out"
out=$(cd -- "$out" && pwd)
compiler=$(command -v "${BLOOD_COMPILER:-blood}")
compiler=$(realpath -- "$compiler")
version=$("$compiler" --version)
blood_version=0.0.20
revision=aca318dd3399d2e5fd63f1c4ac201eb34419c615
[[ "$version" == "blood $blood_version "* ]] || { printf '%s\n' "Need Blood $blood_version, found $version" >&2; exit 1; }
export BLOOD_CC=${BLOOD_CC:-clang-19}
sdk=${BLOOD_SDK_CHECKOUT:-"$out/blood-sdk"}
if [[ ! -d "$sdk/.git" ]] && [[ ! -f "$sdk/.git" ]]; then
    git clone --depth 1 --branch "v$blood_version" https://github.com/anomalyco/blood.git "$sdk"
fi
[[ $(git -C "$sdk" rev-parse --verify "v$blood_version^{commit}") == "$revision" ]] || {
    printf '%s\n' "Need the Blood v$blood_version SDK at $revision. Set BLOOD_SDK_CHECKOUT to a checkout with that tag, or build into a new output directory." >&2; exit 1;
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
# Only bundle a corpus explicitly supplied by the builder. The source checkout
# and the public default package do not redistribute translation JSONs.
if [[ -n ${BLOOD_BUNDLE_BIBLES:-} ]]; then
    if [[ ! -f "$BLOOD_BUNDLE_BIBLES/index.json" ]]; then
        printf '%s\n' 'BLOOD_BUNDLE_BIBLES must contain index.json.' >&2
        exit 1
    fi
    mkdir "$stage/bibles"
    install -m 0644 -- "$BLOOD_BUNDLE_BIBLES/"*.json "$stage/bibles/"
fi
if [[ -e "$out/dist" ]]; then mv -- "$out/dist" "$work/previous-dist"; fi
mv -- "$stage" "$out/dist"
printf 'Built %s\n' "$out/dist/bible-app-blood"
