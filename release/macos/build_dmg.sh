#!/bin/bash
# Build a self-contained, zero-dependency macOS .dmg installer containing a single
# drag-to-Applications `Moltskin.app` (bundled CPython 3.12 + dependencies + Moltskin
# Browser.app + native Cocoa Menu Bar supervisor + graceful shutdown).
#
# Usage:
#   ./release/macos/build_dmg.sh
#
# Optional signing & notarization environment variables:
#   APPLE_SIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)"
#   APPLE_NOTARY_PROFILE="moltskin-notary"
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
VERSION="${MOLTSKIN_VERSION:-$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/moltskin/__init__.py")}"
ARCH="$(uname -m)"
UV_BIN="${UV_BIN:-$(command -v uv || echo "$HOME/.local/bin/uv")}"

# Auto-detect Developer ID Application identity in Keychain when APPLE_SIGN_IDENTITY is unset
if [[ -z "${APPLE_SIGN_IDENTITY:-}" ]]; then
  DETECTED_DEV_ID="$(security find-identity -v -p codesigning 2>/dev/null | sed -n 's/.*"\(Developer ID Application: [^"]*\)".*/\1/p' | head -n 1)"
  SIGN_ID="${DETECTED_DEV_ID:--}"
else
  SIGN_ID="$APPLE_SIGN_IDENTITY"
fi
NOTARY_PROFILE="${APPLE_NOTARY_PROFILE:-}"
if [[ "${MOLTSKIN_SKIP_NOTARIZE:-0}" == "1" ]]; then
  NOTARY_PROFILE=""
elif [[ -z "$NOTARY_PROFILE" && "$SIGN_ID" == Developer\ ID\ Application:* ]]; then
  if xcrun notarytool history --keychain-profile "moltskin-notary" >/dev/null 2>&1; then
    NOTARY_PROFILE="moltskin-notary"
  fi
fi

APP_NAME="${MOLTSKIN_APP_NAME:-Moltskin}"
BUNDLE_ID="${MOLTSKIN_BUNDLE_ID:-org.moltskin.app}"
DATA_DIR_NAME="${MOLTSKIN_DATA_DIR_NAME:-$APP_NAME}"
DEFAULT_PORT="${MOLTSKIN_DEFAULT_PORT:-}"
DMG_PREFIX="${MOLTSKIN_DMG_PREFIX:-${APP_NAME// /-}}"

if [[ "$ARCH" != "arm64" && "$ARCH" != "x86_64" ]]; then
  echo "Unsupported macOS architecture: $ARCH" >&2
  exit 1
fi

# 1. Resolve patched Chromium .app bundle
CHROMIUM="${MOLTSKIN_CHROMIUM_BINARY:-}"
if [[ -z "$CHROMIUM" ]]; then
  for cand in \
    "$HOME/chromium-baseline/src/out/Moltskin/Chromium.app" \
    "$HOME/chromium-baseline/src/out/MoltskinHardwarePrivacy/Chromium.app" \
    "$HOME/chromium-baseline/src/out/Default/Chromium.app" \
    "$ROOT/dist/Moltskin-0.9.0-beta.1-macOS-${ARCH}/Moltskin Browser.app"; do
    if [[ -d "$cand/Contents/MacOS" ]]; then
      CHROMIUM="$cand"
      break
    fi
  done
fi
if [[ "$CHROMIUM" == *"/Contents/MacOS/"* ]]; then
  CHROMIUM="${CHROMIUM%%/Contents/MacOS/*}"
fi
if [[ -z "$CHROMIUM" || ! -d "$CHROMIUM/Contents/MacOS" ]]; then
  echo "Chromium .app bundle not found. Set MOLTSKIN_CHROMIUM_BINARY=/path/to/Chromium.app" >&2
  exit 1
fi
echo "==> Using Chromium bundle: $CHROMIUM"

# 2. Resolve standalone relocatable CPython 3.12
STANDALONE_PY="${MOLTSKIN_STANDALONE_PYTHON_DIR:-}"
if [[ -z "$STANDALONE_PY" ]]; then
  for cand in "$HOME"/.local/share/uv/python/cpython-3.12*-macos-*; do
    if [[ -x "$cand/bin/python3.12" ]]; then
      STANDALONE_PY="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$cand")"
      break
    fi
  done
fi
if [[ -z "$STANDALONE_PY" || ! -x "$STANDALONE_PY/bin/python3.12" ]]; then
  echo "==> Installing standalone CPython 3.12 via uv..."
  "$UV_BIN" python install 3.12
  for cand in "$HOME"/.local/share/uv/python/cpython-3.12*-macos-*; do
    if [[ -x "$cand/bin/python3.12" ]]; then
      STANDALONE_PY="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$cand")"
      break
    fi
  done
fi
echo "==> Using standalone CPython: $STANDALONE_PY"

STAGE_PARENT="$ROOT/dist"
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/moltskin-dmg-build.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT

APP_OUT="$STAGE_PARENT/${APP_NAME}.app"
DMG_OUT="$STAGE_PARENT/${DMG_PREFIX}-${VERSION}-macOS-${ARCH}.dmg"
rm -rf "$APP_OUT" "$DMG_OUT" "$DMG_OUT.sha256"
mkdir -p "$STAGE_PARENT"

APP_STAGE="$WORK_DIR/${APP_NAME}.app"
CONTENTS="$APP_STAGE/Contents"
MACOS_DIR="$CONTENTS/MacOS"
RES_DIR="$CONTENTS/Resources"
APP_CODE_DIR="$RES_DIR/app"
PY_STAGE="$RES_DIR/python"
mkdir -p "$MACOS_DIR" "$RES_DIR" "$APP_CODE_DIR"

# 3. Compile native Cocoa Menu Bar launcher
echo "==> Compiling native macOS Menu Bar launcher..."
clang -O2 -fobjc-arc -mmacosx-version-min=14.0 -framework Cocoa \
  "$ROOT/release/macos/menubar_launcher.m" \
  -o "$MACOS_DIR/Moltskin"

# 4. Generate Menu Bar template icons & Retina DMG background
ASSET_TOOL="$WORK_DIR/render_dmg_assets"
clang -O2 -fobjc-arc -mmacosx-version-min=14.0 -framework Cocoa \
  "$ROOT/release/macos/render_dmg_assets.m" \
  -o "$ASSET_TOOL"

cat > "$WORK_DIR/chameleon.svg" <<'SVG'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="2 2 188 132" fill="#000000">
  <path d="M24 85c-12 2-17 15-12 26 6 15 24 21 40 14 17-7 25-20 29-42l4-14-16-9-6 28c-3 19-14 29-25 29-11 0-19-7-18-16 0-6 4-10 9-10 5 0 7 4 6 7-.6 2-2 3-4 4 7 2 13-2 13-9 0-9-9-12-20-8Z"/>
  <path fill-rule="evenodd" d="M61 96c4-14-1-32 10-48 12-18 33-27 54-25l10 1 13-13q3-3 6 0l28 30q4 4 0 8l-2 2q-7 3.8-17 4.2 6 2.9 12 2.1c-9 11.7-21.9 16.7-40 17.7-11 10-24 16-38 17-15 1-22-3-27-6Zm93-64a6 6 0 1 0 0 12 6 6 0 1 0 0-12Z"/>
  <path d="m130 71 5 18 13-1-4 6-15 2q-4 0-6-4l-7-12ZM92 82l12 5-12 13 12-1-5 7-16 1q-5 0-3-5Z"/>
</svg>
SVG
DMG_BG_PNG="$WORK_DIR/dmg-background.png"
"$ASSET_TOOL" "$WORK_DIR/chameleon.svg" "$RES_DIR" "$DMG_BG_PNG" "$VERSION"

# 5. Build Moltskin.app icon & Info.plist
ICONSET="$WORK_DIR/App.iconset"
mkdir -p "$ICONSET"
PANEL_LOGO="${MOLTSKIN_PANEL_LOGO:-}"
if [[ -z "$PANEL_LOGO" && -n "${MOLTSKIN_EXTENSION_BUNDLE_DIR:-}" ]]; then
  for cand in \
    "$MOLTSKIN_EXTENSION_BUNDLE_DIR/assets/logo-panel-pro.png" \
    "$MOLTSKIN_EXTENSION_BUNDLE_DIR"/*/assets/logo-panel-pro.png; do
    if [[ -f "$cand" ]]; then
      PANEL_LOGO="$cand"
      break
    fi
  done
fi
[[ -n "$PANEL_LOGO" && -f "$PANEL_LOGO" ]] || PANEL_LOGO="$ROOT/web/logo-panel.png"
[[ -f "$PANEL_LOGO" ]] || PANEL_LOGO="$ROOT/web/logo.png"
for sz in 16 32 128 256 512; do
  /usr/bin/sips -z "$sz" "$sz" "$PANEL_LOGO" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null 2>&1
  dbl=$((sz * 2))
  /usr/bin/sips -z "$dbl" "$dbl" "$PANEL_LOGO" --out "$ICONSET/icon_${sz}x${sz}@2x.png" >/dev/null 2>&1
done
/usr/bin/iconutil -c icns "$ICONSET" -o "$RES_DIR/app.icns"

cat > "$CONTENTS/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>zh_CN</string>
  <key>CFBundleDisplayName</key>
  <string>${APP_NAME}</string>
  <key>CFBundleExecutable</key>
  <string>Moltskin</string>
  <key>CFBundleIconFile</key>
  <string>app.icns</string>
  <key>CFBundleIdentifier</key>
  <string>${BUNDLE_ID}</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>${APP_NAME}</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>${VERSION}</string>
  <key>CFBundleVersion</key>
  <string>${VERSION}</string>
  <key>MoltskinDataDirName</key>
  <string>${DATA_DIR_NAME}</string>
  <key>MoltskinDefaultPort</key>
  <string>${DEFAULT_PORT}</string>
  <key>LSMinimumSystemVersion</key>
  <string>14.0</string>
  <key>LSUIElement</key>
  <true/>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
PLIST

# 6. Bundle relocatable Python 3.12 + runtime site-packages (zero host dependency)
echo "==> Bundling self-contained Python 3.12 runtime & dependencies..."
ditto "$STANDALONE_PY" "$PY_STAGE"
chmod -R u+w "$PY_STAGE"
rm -f "$PY_STAGE/lib/python3.12/EXTERNALLY-MANAGED"
"$UV_BIN" pip install --python "$PY_STAGE/bin/python3.12" --system --break-system-packages --no-compile -r "$ROOT/requirements.txt"
ln -sf python3.12 "$PY_STAGE/bin/python3"
ln -sf python3.12 "$PY_STAGE/bin/python"

# Trim non-runtime stdlib/static archive bloat (~60 MB saved)
rm -rf \
  "$PY_STAGE/include" \
  "$PY_STAGE/share" \
  "$PY_STAGE/lib/pkgconfig" \
  "$PY_STAGE/lib/tcl"* \
  "$PY_STAGE/lib/tk"* \
  "$PY_STAGE/lib/itcl"* \
  "$PY_STAGE/lib/thread"* \
  "$PY_STAGE/lib/libtcl"* \
  "$PY_STAGE/lib/libtk"* \
  "$PY_STAGE/lib/python3.12/test" \
  "$PY_STAGE/lib/python3.12/idlelib" \
  "$PY_STAGE/lib/python3.12/tkinter" \
  "$PY_STAGE/lib/python3.12/turtledemo" \
  "$PY_STAGE/lib/python3.12/ensurepip" \
  "$PY_STAGE/lib/python3.12/config-"* \
  "$PY_STAGE/lib/python3.12/site-packages/pip"* \
  "$PY_STAGE/lib/python3.12/site-packages/setuptools"*
find "$PY_STAGE" -name '*.a' -delete
find "$PY_STAGE" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$PY_STAGE" -name '*.pyc' -delete

# 7. Copy application code & patched Moltskin Browser.app
echo "==> Copying application modules & Moltskin Browser.app..."
rsync -a --exclude '__pycache__' --exclude '*.pyc' "$ROOT/moltskin" "$APP_CODE_DIR/"
rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude 'patches' "$ROOT/chromium" "$APP_CODE_DIR/"
clang -O2 -fobjc-arc -mmacosx-version-min=14.0 -dynamiclib -framework Cocoa \
  "$ROOT/chromium/panel_dock_shim.m" \
  -o "$APP_CODE_DIR/chromium/libmoltskin_panel_dock.dylib"
rsync -a --exclude '__pycache__' --exclude '*.pyc' "$ROOT/platforms" "$APP_CODE_DIR/"
rsync -a --exclude '__pycache__' --exclude '*.pyc' "$ROOT/web" "$APP_CODE_DIR/"
python3 "$ROOT/scripts/verify_panel_assets.py" "$APP_CODE_DIR/web"
if [[ -n "${MOLTSKIN_EXTENSION_BUNDLE_DIR:-}" && -d "$MOLTSKIN_EXTENSION_BUNDLE_DIR" ]]; then
  echo "==> Bundling optional extensions from $MOLTSKIN_EXTENSION_BUNDLE_DIR..."
  mkdir -p "$APP_CODE_DIR/extensions"
  rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '.git' \
    "$MOLTSKIN_EXTENSION_BUNDLE_DIR/" "$APP_CODE_DIR/extensions/"
fi
cp "$ROOT/run.py" "$ROOT/LICENSE" "$ROOT/NOTICE" "$APP_CODE_DIR/"

ditto "$CHROMIUM" "$RES_DIR/Moltskin Browser.app"
"$ROOT/release/macos/make_icon.sh" "$RES_DIR/Moltskin Browser.app" "$ROOT/web/logo-browser.png" "Moltskin Browser" "org.moltskin.browser"

# 8. Clean extended attributes & sign inside-out (Apple Notarization compliant)
echo "==> Signing nested binaries & application bundle (identity: $SIGN_ID)..."
xattr -cr "$APP_STAGE"
ENTITLEMENTS="$ROOT/release/macos/entitlements.plist"

LIB_SIGN_FLAGS=(--force --sign "$SIGN_ID")
EXE_SIGN_FLAGS=(--force --sign "$SIGN_ID")
if [[ "$SIGN_ID" != "-" ]]; then
  LIB_SIGN_FLAGS+=(--timestamp)
  EXE_SIGN_FLAGS+=(--timestamp --options runtime --entitlements "$ENTITLEMENTS")
fi

# 8a. Sign Python & app shared libraries (.dylib / .so) and Python Mach-O binary
while IFS= read -r -d '' bin_file; do
  /usr/bin/codesign "${LIB_SIGN_FLAGS[@]}" "$bin_file" >/dev/null 2>&1 || true
done < <(find "$PY_STAGE" "$APP_CODE_DIR" -type f \( -name '*.dylib' -o -name '*.so' \) -print0)
/usr/bin/codesign "${EXE_SIGN_FLAGS[@]}" "$PY_STAGE/bin/python3.12"

# 8b. Sign Moltskin Browser.app strictly inside-out (Libraries -> Standalone Helpers -> Helper .apps -> Framework -> Outer .app)
BROWSER_APP="$RES_DIR/Moltskin Browser.app"
FW_VER_DIR="$(find "$BROWSER_APP/Contents/Frameworks/Chromium Framework.framework/Versions" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
if [[ -n "$FW_VER_DIR" && -d "$FW_VER_DIR" ]]; then
  if [[ -d "$FW_VER_DIR/Libraries" ]]; then
    while IFS= read -r -d '' dylib_f; do
      /usr/bin/codesign "${LIB_SIGN_FLAGS[@]}" "$dylib_f"
    done < <(find "$FW_VER_DIR/Libraries" -type f -name '*.dylib' -print0)
  fi
  if [[ -d "$FW_VER_DIR/Helpers" ]]; then
    for helper_bin in app_mode_loader chrome_crashpad_handler web_app_shortcut_copier; do
      if [[ -f "$FW_VER_DIR/Helpers/$helper_bin" ]]; then
        /usr/bin/codesign "${EXE_SIGN_FLAGS[@]}" "$FW_VER_DIR/Helpers/$helper_bin"
      fi
    done
    while IFS= read -r -d '' helper_app; do
      /usr/bin/codesign "${EXE_SIGN_FLAGS[@]}" "$helper_app"
    done < <(find "$FW_VER_DIR/Helpers" -mindepth 1 -maxdepth 1 -type d -name '*.app' -print0)
  fi
  /usr/bin/codesign "${LIB_SIGN_FLAGS[@]}" "$BROWSER_APP/Contents/Frameworks/Chromium Framework.framework"
fi
/usr/bin/codesign "${EXE_SIGN_FLAGS[@]}" "$BROWSER_APP"

# 8c. Sign outer Moltskin.app
/usr/bin/codesign "${EXE_SIGN_FLAGS[@]}" "$MACOS_DIR/Moltskin"
/usr/bin/codesign "${EXE_SIGN_FLAGS[@]}" "$APP_STAGE"
/usr/bin/codesign --verify --strict "$APP_STAGE"

ditto "$APP_STAGE" "$APP_OUT"

# 9. Assemble drag-to-Applications DMG (silent, zero Finder window popup)
echo "==> Creating compressed disk image: $(basename "$DMG_OUT")..."
DMG_ROOT="$WORK_DIR/dmg-root"
mkdir -p "$DMG_ROOT/.background"
ditto "$APP_STAGE" "$DMG_ROOT/${APP_NAME}.app"
ln -s /Applications "$DMG_ROOT/Applications"
cp "$DMG_BG_PNG" "$DMG_ROOT/.background/background.png"
if [[ -f "$ROOT/release/macos/dmg-DS_Store" && "$APP_NAME" == "Moltskin" ]]; then
  cp "$ROOT/release/macos/dmg-DS_Store" "$DMG_ROOT/.DS_Store"
fi

VOL_NAME="$APP_NAME"
hdiutil detach "/Volumes/$VOL_NAME" -force -quiet 2>/dev/null || true
hdiutil create -volname "$VOL_NAME" -srcfolder "$DMG_ROOT" -fs HFS+ -ov -format UDZO -imagekey zlib-level=9 "$DMG_OUT" >/dev/null

if [[ -n "$NOTARY_PROFILE" && "$SIGN_ID" != "-" ]]; then
  echo "==> Signing DMG & submitting for Apple notarization (profile: $NOTARY_PROFILE)..."
  /usr/bin/codesign --force --sign "$SIGN_ID" --timestamp "$DMG_OUT"
  xcrun notarytool submit "$DMG_OUT" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$DMG_OUT"
fi

(cd "$STAGE_PARENT" && shasum -a 256 "$(basename "$DMG_OUT")" | tee "$(basename "$DMG_OUT").sha256")
echo
echo "==> Done!"
ls -lh "$DMG_OUT" "$DMG_OUT.sha256"
