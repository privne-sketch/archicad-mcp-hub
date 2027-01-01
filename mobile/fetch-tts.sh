#!/usr/bin/env bash
# Bring in what the answering voice needs: the sherpa-onnx runtime (an Android archive with the
# native libraries) and the SuperTonic 3 model itself. Both are large, so the repository keeps
# only their addresses and sums; this script puts them where the build looks for them.
#
#     bash mobile/fetch-tts.sh          # once, before mobile/build.sh or Android Studio
#
# Needs: curl, unzip, tar, sha256sum. The downloads are kept in a cache directory and reused.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIBS="$ROOT/mobile/android/libs"
ASSETS="$ROOT/mobile/android/app/src/main/assets/tts"
CACHE="${ARCHICAD_HUB_TTS_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/archicad-hub-tts}"

VERSION="2.0.4"
AAR_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/v$VERSION/sherpa-onnx-$VERSION.aar"
AAR_SHA="1a0408dd0b315e20c2f7a340476c56e5581e923f44e0dc38e9f7750640905efc"
MODEL_NAME="sherpa-onnx-supertonic-3-tts-int8-2026-05-11"
MODEL_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/$MODEL_NAME.tar.bz2"
MODEL_SHA="82fa96f91c4ef8abaae3a14a3f4153facf88bed821d1f7331cec2700f432c427"

mkdir -p "$CACHE"

# fetch <address> <sha256> <file>: download into the cache unless a copy with the right sum is there
fetch() {
    local url="$1" sha="$2" file="$3"
    if [ -f "$CACHE/$file" ] && echo "$sha  $CACHE/$file" | sha256sum -c --status -; then
        echo "• $file — уже скачан"
        return
    fi
    echo "• $file — скачиваю"
    curl -L --fail --silent --show-error -o "$CACHE/$file" "$url"
    echo "$sha  $CACHE/$file" | sha256sum -c --status || {
        echo "Сумма не сошлась: $file" >&2
        rm -f "$CACHE/$file"
        exit 1
    }
}

fetch "$AAR_URL" "$AAR_SHA" "sherpa-onnx-$VERSION.aar"
fetch "$MODEL_URL" "$MODEL_SHA" "$MODEL_NAME.tar.bz2"

# The runtime: the Java classes and the arm64 libraries (the arm a modern phone runs).
rm -rf "$LIBS"
mkdir -p "$LIBS"
unzip -q -o -j "$CACHE/sherpa-onnx-$VERSION.aar" classes.jar -d "$LIBS"
mv "$LIBS/classes.jar" "$LIBS/sherpa-onnx.jar"
unzip -q -o "$CACHE/sherpa-onnx-$VERSION.aar" 'jni/arm64-v8a/*' -d "$LIBS"
echo "✓ $LIBS/sherpa-onnx.jar, $(ls "$LIBS"/jni/arm64-v8a/*.so | wc -l) нативных библиотек"

# The model: seven files the application reads from its assets.
rm -rf "$ASSETS"
mkdir -p "$ASSETS"
tar -xjf "$CACHE/$MODEL_NAME.tar.bz2" -C "$CACHE" "$MODEL_NAME"
for file in LICENSE duration_predictor.int8.onnx text_encoder.int8.onnx vector_estimator.int8.onnx \
            vocoder.int8.onnx tts.json unicode_indexer.bin voice.bin; do
    cp "$CACHE/$MODEL_NAME/$file" "$ASSETS/"
done
echo "✓ $ASSETS — $(du -sh "$ASSETS" | cut -f1), $(ls "$ASSETS" | wc -l) файлов"
