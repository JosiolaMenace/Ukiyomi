#!/bin/sh
# macOS: builds Ukiyomi.app, a complete app (Python, Qt and Ukiyomi inside, nothing else to install), and the
# .dmg to share it: dist/Ukiyomi-<version>-macOS-<apple-silicon|intel>.dmg, which holds the app and a link to
# the Applications folder. The app runs on Macs of the same kind as the one that built it.
#
#     sh packaging/make_mac_app.sh
#
# Needs the .venv with PyInstaller: .venv/bin/python -m pip install -e ".[build]"
# The app is signed "ad hoc" (on this Mac only), not by an Apple developer: on another Mac, macOS asks once to
# confirm the opening (System Settings > Privacy & Security > Open Anyway), and each new version is a new app for
# the permissions (Screen Recording…).
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || { echo "No $PY: create the .venv first (see CONTRIBUTING.md)." >&2; exit 1; }
"$PY" -c "import PyInstaller" 2>/dev/null || {
  echo "PyInstaller missing: $PY -m pip install -e \".[build]\"" >&2; exit 1; }
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
case $(uname -m) in
  arm64) KIND=apple-silicon ;;
  *) KIND=intel ;;
esac

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# icon: the lantern of assets/ukiyomi_512.png at every size macOS asks for
ICONSET="$WORK/Ukiyomi.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256; do
  sips -z $s $s assets/ukiyomi_512.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2))
  sips -z $d $d assets/ukiyomi_512.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
cp assets/ukiyomi_512.png "$ICONSET/icon_512x512.png"
iconutil -c icns "$ICONSET" -o "$WORK/Ukiyomi.icns"

# the app
UKIYOMI_ICNS="$WORK/Ukiyomi.icns" "$PY" -m PyInstaller packaging/ukiyomi_mac.spec --noconfirm --log-level WARN \
  --distpath dist/app --workpath build/mac
APP=dist/app/Ukiyomi.app
codesign --force --deep --sign - "$APP"          # one signature for the whole app, Apple silicon needs one
codesign --verify --deep --strict "$APP"

# the .dmg: the app and a link to Applications, to drag it there
STAGE="$WORK/dmg"
mkdir -p "$STAGE"
ditto "$APP" "$STAGE/Ukiyomi.app"
ln -s /Applications "$STAGE/Applications"
DMG="dist/Ukiyomi-$VERSION-macOS-$KIND.dmg"
rm -f "$DMG"
hdiutil create -quiet -volname "Ukiyomi $VERSION" -srcfolder "$STAGE" -format UDZO -ov "$DMG"
echo "Built: $APP and $DMG"
