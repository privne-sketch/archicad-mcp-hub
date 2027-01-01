#!/usr/bin/env bash
# Build the Android app without Gradle: the SDK tools, kotlinc and a JDK are enough.
#
# The project also opens in Android Studio (mobile/android is a normal Gradle project), so this
# script is for a machine without Gradle - and for the repository's own build.
#
# Needs: JAVA (17+), ANDROID_HOME with "platforms;android-35" and "build-tools;35.0.0",
#        kotlinc (https://kotlinlang.org/docs/command-line.html) in PATH.
#
#     bash mobile/fetch-tts.sh        # once: the answering voice (sherpa-onnx + SuperTonic 3)
#     bash mobile/build.sh            # release/archicad-hub-1.0.11-debug.apk
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP="$ROOT/mobile/android"
BUILD="$APP/build"
OUT="$ROOT/release/archicad-hub-1.0.11-debug.apk"
VERSION_NAME="1.0.11"
VERSION_CODE="12"
MIN_SDK="24"
TARGET_SDK="35"

for tool in javac kotlinc; do
    command -v "$tool" >/dev/null || { echo "Нет $tool: поставьте JDK и kotlinc." >&2; exit 1; }
done
: "${ANDROID_HOME:?Нужен ANDROID_HOME — папка Android SDK}"
LIBS="$APP/libs"                       # sherpa-onnx: mobile/fetch-tts.sh puts it here
MODEL="$APP/app/src/main/assets/tts"     # SuperTonic 3, the same way
ANDROID_JAR="$ANDROID_HOME/platforms/android-$TARGET_SDK/android.jar"
BUILD_TOOLS="$ANDROID_HOME/build-tools/35.0.0"
for file in "$ANDROID_JAR" "$BUILD_TOOLS/aapt2" "$BUILD_TOOLS/d8" \
            "$BUILD_TOOLS/zipalign" "$BUILD_TOOLS/apksigner"; do
    [ -e "$file" ] || { echo "Нет $file: sdkmanager \"platforms;android-$TARGET_SDK\" \"build-tools;35.0.0\"" >&2; exit 1; }
done

for file in "$LIBS/sherpa-onnx.jar" "$LIBS/jni/arm64-v8a/libsherpa-onnx-jni.so" "$MODEL/tts.json"; do
    [ -e "$file" ] || { echo "Нет $file: сначала bash mobile/fetch-tts.sh" >&2; exit 1; }
done
rm -rf "$BUILD"
mkdir -p "$BUILD/rclasses" "$BUILD/classes" "$BUILD/dex"

echo "• ресурсы и R.java"
"$BUILD_TOOLS/aapt2" compile --dir "$APP/app/src/main/res" -o "$BUILD/res.zip"
"$BUILD_TOOLS/aapt2" link -o "$BUILD/base.apk" -I "$ANDROID_JAR" \
    --manifest "$APP/app/src/main/AndroidManifest.xml" --java "$BUILD/generated" \
    -R "$BUILD/res.zip" --auto-add-overlay --min-sdk-version "$MIN_SDK" \
    --target-sdk-version "$TARGET_SDK" --version-code "$VERSION_CODE" \
    --version-name "$VERSION_NAME" -A "$APP/app/src/main/assets" -0 onnx

echo "• страница /mobile → assets/demo.html"
echo "• голос: SuperTonic 3 ($(du -sh "$MODEL" | cut -f1)) и sherpa-onnx"
if python3 -c "import archicad_mcp_hub" 2>/dev/null; then
    python3 -c "import pathlib, archicad_mcp_hub.mobile as m; \
pathlib.Path('$APP/app/src/main/assets/demo.html').write_text(m.page(), encoding='utf-8')"
else
    echo "  (пакет не установлен — оставляю assets/demo.html из репозитория)"
fi

echo "• R.java → байткод"
javac -source 11 -target 11 -d "$BUILD/rclasses" \
    "$BUILD/generated/io/github/privne/archicadhub/R.java" 2>/dev/null

echo "• Kotlin → байткод"
kotlinc -jvm-target 11 -classpath "$ANDROID_JAR:$BUILD/rclasses:$LIBS/sherpa-onnx.jar" \
    -d "$BUILD/classes" "$APP"/app/src/main/java/io/github/privne/archicadhub/*.kt

echo "• байткод → dex"
python3 - "$BUILD" <<'PY'
import pathlib
import sys
import zipfile

build = pathlib.Path(sys.argv[1])
classes = sorted((build / "classes").rglob("*.class"))
with zipfile.ZipFile(build / "classes.jar", "w", zipfile.ZIP_DEFLATED) as archive:
    for path in classes:
        archive.write(path, path.relative_to(build / "classes").as_posix())
print(f"  {len(classes)} классов")
PY
"$BUILD_TOOLS/d8" --release --min-api "$MIN_SDK" --lib "$ANDROID_JAR" \
    --output "$BUILD/dex" "$BUILD/classes.jar" "$LIBS/sherpa-onnx.jar" \
    "$(dirname "$(command -v kotlinc)")/../lib/kotlin-stdlib.jar"

echo "• apk: ресурсы + dex + нативные библиотеки голоса"
python3 - "$BUILD" "$LIBS/jni" <<'PY'
import pathlib
import sys
import zipfile

build, jni = sys.argv[1], pathlib.Path(sys.argv[2])
with zipfile.ZipFile(f"{build}/base.apk") as source, \
     zipfile.ZipFile(f"{build}/unsigned.apk", "w", zipfile.ZIP_DEFLATED) as target:
    for item in source.infolist():
        target.writestr(item, source.read(item.filename))
    target.write(f"{build}/dex/classes.dex", "classes.dex")
    libraries = sorted(jni.glob("*/*.so"))
    for path in libraries:                       # lib/<abi>/<name>.so is where Android looks
        target.write(path, f"lib/{path.parent.name}/{path.name}")
    print(f"  {len(libraries)} .so")
PY

echo "• подпись (отладочный ключ)"
# One key for every build, kept outside the build directory: Android installs a new version
# over the previous one only when both are signed with the same key.
KEYSTORE="${ARCHICAD_HUB_KEYSTORE:-$HOME/.archicad-mcp-hub/debug.keystore}"
mkdir -p "$(dirname "$KEYSTORE")"
[ -f "$KEYSTORE" ] || keytool -genkeypair -keystore "$KEYSTORE" \
    -storepass android -keypass android -alias androiddebugkey -keyalg RSA -keysize 2048 \
    -validity 10000 -dname "CN=Android Debug,O=Android,C=US" >/dev/null 2>&1
"$BUILD_TOOLS/zipalign" -f -p 4 "$BUILD/unsigned.apk" "$BUILD/aligned.apk"
mkdir -p "$ROOT/release"
"$BUILD_TOOLS/apksigner" sign --ks "$KEYSTORE" --ks-pass pass:android \
    --key-pass pass:android --out "$OUT" "$BUILD/aligned.apk"
"$BUILD_TOOLS/apksigner" verify "$OUT"

echo "✓ $OUT ($("$BUILD_TOOLS/aapt2" dump badging "$OUT" | head -1))"
