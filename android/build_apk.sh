#!/usr/bin/env bash
# Cross-platform (macOS / Linux / Windows Git Bash) APK build for MiRearPet.
# Requires: JDK 11+, Android build-tools + platform android.jar.
#   ANDROID_SDK=/tmp/asdk ./build_apk.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SDK="${ANDROID_SDK:-${ANDROID_HOME:-$HOME/Library/Android/sdk}}"

pick_dir() {
  for cand in "$@"; do
    [ -d "$cand" ] && { echo "$cand"; return 0; }
  done
  return 1
}

BUILD_TOOLS="$(pick_dir "$SDK/android-15" "$SDK/build-tools/android-15" "$SDK/build-tools/35.0.0")" || {
  echo "ERROR: build-tools not found under $SDK"; exit 1; }
ANDROID_JAR="$(pick_dir "$SDK/android-35" "$SDK/platforms/android-35")/android.jar"
[ -f "$ANDROID_JAR" ] || { echo "ERROR: android.jar not found under $SDK"; exit 1; }

exe() { # add .exe / .bat on Windows when needed
  local base="$1"; shift
  for cand in "$BUILD_TOOLS/$base" "$BUILD_TOOLS/$base.exe" "$BUILD_TOOLS/$base.bat"; do
    [ -f "$cand" ] && { echo "$cand"; return 0; }
  done
  echo "ERROR: $base not found in $BUILD_TOOLS" >&2; return 1
}

# Native Windows tools need Windows-style paths (aidl.exe in particular).
winpath() {
  if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi
}

AIDL="$(exe aidl)"; AAPT2="$(exe aapt2)"; D8="$(exe d8)"; ZIPALIGN="$(exe zipalign)"; APKSIGNER="$(exe apksigner)"

BUILD_DIR="$SCRIPT_DIR/build"
GEN_DIR="$BUILD_DIR/gen"
OBJ_DIR="$BUILD_DIR/obj"
DEX_DIR="$BUILD_DIR/dex"
DIST_DIR="$SCRIPT_DIR/dist"
KEYSTORE="$SCRIPT_DIR/mirearpet.jks"

rm -rf "$BUILD_DIR"
mkdir -p "$GEN_DIR" "$OBJ_DIR" "$DEX_DIR" "$DIST_DIR"

echo "[1/6] Generating Shizuku AIDL stubs..."
AIDL_INC="$(winpath "$SCRIPT_DIR/aidl")"
FRAMEWORK_AIDL="$(winpath "$(dirname "$ANDROID_JAR")/framework.aidl")"
for aidl_file in "$SCRIPT_DIR"/aidl/moe/shizuku/server/*.aidl; do
  "$AIDL" -p"$FRAMEWORK_AIDL" -I"$AIDL_INC" -o"$(winpath "$GEN_DIR")" "$(winpath "$aidl_file")"
done

echo "[2/6] Compiling & linking resources (aapt2)..."
"$AAPT2" compile --dir "$SCRIPT_DIR/res" -o "$BUILD_DIR/res.zip"
"$AAPT2" link \
  -o "$BUILD_DIR/unsigned.apk" \
  -I "$ANDROID_JAR" \
  --manifest "$SCRIPT_DIR/AndroidManifest.xml" \
  --java "$GEN_DIR" \
  --min-sdk-version 29 \
  --target-sdk-version 35 \
  "$BUILD_DIR/res.zip"

echo "[3/6] Compiling Java sources..."
JAVA_FILES=()
while IFS= read -r f; do JAVA_FILES+=("$f"); done < <(find "$SCRIPT_DIR/src" "$GEN_DIR" -name "*.java" | sort)
javac --release 11 -encoding UTF-8 -classpath "$ANDROID_JAR" -d "$OBJ_DIR" "${JAVA_FILES[@]}"

echo "[4/6] Dexing (d8)..."
CLASS_FILES=()
while IFS= read -r f; do CLASS_FILES+=("$f"); done < <(find "$OBJ_DIR" -name "*.class" | sort)
"$D8" --min-api 29 --lib "$ANDROID_JAR" --output "$DEX_DIR" "${CLASS_FILES[@]}"

echo "[5/6] Packaging & aligning..."
(cd "$DEX_DIR" && zip -q -u "$BUILD_DIR/unsigned.apk" classes.dex)
"$ZIPALIGN" -f -p 4 "$BUILD_DIR/unsigned.apk" "$BUILD_DIR/aligned.apk"

echo "[6/6] Signing..."
if [ ! -f "$KEYSTORE" ]; then
  keytool -genkeypair -keystore "$KEYSTORE" \
    -storepass mirearpet2026 -keypass mirearpet2026 \
    -alias mirearpet -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=MiRearPet, OU=DIY, O=MiRearPet, L=Shanghai, S=Shanghai, C=CN" >/dev/null 2>&1
fi

"$APKSIGNER" sign \
  --v1-signing-enabled true --v2-signing-enabled true --v3-signing-enabled true \
  --ks "$KEYSTORE" --ks-pass pass:mirearpet2026 --key-pass pass:mirearpet2026 \
  --ks-key-alias mirearpet \
  --out "$DIST_DIR/MiRearPet.apk" \
  "$BUILD_DIR/aligned.apk"

"$APKSIGNER" verify --verbose "$DIST_DIR/MiRearPet.apk" | head -n 4
ls -lh "$DIST_DIR/MiRearPet.apk"
echo "DONE: $DIST_DIR/MiRearPet.apk"
