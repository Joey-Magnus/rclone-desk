#!/usr/bin/env bash
# Build rclone from ./upstream (with ./patches applied on branch desk-patches)
# plus the Rclone Desk GUI, and package both as one .deb.
#
#   ./build-deb.sh              build rclone + package
#   SKIP_RCLONE_BUILD=1 ...     reuse build/rclone from a previous run
#   RCLONE_BIN=/path/rclone ... package an existing rclone binary instead
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$PWD
APP_VERSION=$(python3 -I -c 'import sys; sys.path.insert(0,"src"); from rclone_desk.paths import VERSION; print(VERSION)')
ARCH=$(dpkg --print-architecture)
BUILD=$ROOT/build
STAGE=$BUILD/stage
mkdir -p "$BUILD"

# rclone upstream commit the patches were made against
RCLONE_COMMIT=8c7410122f23cd2f6e4681e5b5a3891a264b9b0a

fetch_upstream() {
  echo ">> fetching rclone $RCLONE_COMMIT and applying patches/"
  rm -rf upstream
  git init -q upstream
  git -C upstream fetch -q --depth 1 https://github.com/rclone/rclone.git "$RCLONE_COMMIT"
  git -C upstream checkout -q -b desk-patches FETCH_HEAD
  git -C upstream -c user.name=rclone-desk -c user.email=build@localhost am -q "$ROOT"/patches/*.patch
}

# ---- 1. rclone ----------------------------------------------------------
if [[ -n "${RCLONE_BIN:-}" ]]; then
  cp "$RCLONE_BIN" "$BUILD/rclone"
elif [[ -z "${SKIP_RCLONE_BUILD:-}" || ! -x "$BUILD/rclone" ]]; then
  command -v go >/dev/null || { echo "Go is required (apt install golang-go)"; exit 1; }
  [[ -d upstream/.git ]] || fetch_upstream
  pushd upstream >/dev/null
  RCLONE_VER="$(cat VERSION)-desk+$(git rev-parse --short HEAD)"
  echo ">> building rclone $RCLONE_VER with $(go version)"
  CGO_ENABLED=0 go build -trimpath -tags noselfupdate \
    -ldflags "-s -w -X github.com/rclone/rclone/fs.Version=$RCLONE_VER" \
    -o "$BUILD/rclone" .
  popd >/dev/null
fi
"$BUILD/rclone" version | head -1

# ---- 2. stage files -----------------------------------------------------
rm -rf "$STAGE"
install -d "$STAGE/DEBIAN" "$STAGE/usr/bin" "$STAGE/usr/lib/rclone-desk/rclone_desk" \
  "$STAGE/usr/share/applications" "$STAGE/usr/share/icons/hicolor/scalable/apps" \
  "$STAGE/usr/share/doc/rclone-desk/patches" "$STAGE/usr/share/metainfo"
install -m755 "$BUILD/rclone" "$STAGE/usr/lib/rclone-desk/rclone"
install -m644 src/rclone_desk/*.py "$STAGE/usr/lib/rclone-desk/rclone_desk/"
install -m755 data/rclone-desk.sh "$STAGE/usr/bin/rclone-desk"
install -m644 data/rclone-desk.desktop "$STAGE/usr/share/applications/"
install -m644 data/rclone-desk.svg "$STAGE/usr/share/icons/hicolor/scalable/apps/"
install -m644 data/rclone-desk.metainfo.xml "$STAGE/usr/share/metainfo/"
install -m644 patches/*.patch "$STAGE/usr/share/doc/rclone-desk/patches/"
install -m644 README.md "$STAGE/usr/share/doc/rclone-desk/"
cat > "$STAGE/usr/share/doc/rclone-desk/copyright" <<EOF
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: rclone-desk

Files: usr/lib/rclone-desk/rclone_desk/* usr/share/icons/* usr/bin/rclone-desk
License: MIT

Files: usr/lib/rclone-desk/rclone
Copyright: Nick Craig-Wood and the rclone contributors
License: MIT
Comment: built from https://github.com/rclone/rclone with the patches in
 /usr/share/doc/rclone-desk/patches/. The binary statically includes Go
 modules under their own permissive licenses (see upstream go.mod).

License: MIT
 Permission is hereby granted, free of charge, to any person obtaining a copy
 of this software and associated documentation files (the "Software"), to deal
 in the Software without restriction, including without limitation the rights
 to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 copies of the Software, and to permit persons to whom the Software is
 furnished to do so, subject to the following conditions:
 .
 The above copyright notice and this permission notice shall be included in
 all copies or substantial portions of the Software.
 .
 THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
EOF
printf 'rclone-desk (%s) unstable; urgency=medium\n\n  * Release %s.\n\n -- Rclone Desk builders <noreply@localhost>  %s\n' \
  "$APP_VERSION" "$APP_VERSION" "$(date -R)" | gzip -9n > "$STAGE/usr/share/doc/rclone-desk/changelog.gz"
chmod 644 "$STAGE/usr/share/doc/rclone-desk/"{copyright,changelog.gz}
python3 -m compileall -q "$STAGE/usr/lib/rclone-desk/rclone_desk" && find "$STAGE" -name __pycache__ -prune -exec rm -rf {} +

SIZE=$(du -sk --exclude=DEBIAN "$STAGE" | cut -f1)
cat > "$STAGE/DEBIAN/control" <<EOF
Package: rclone-desk
Version: $APP_VERSION
Section: net
Priority: optional
Architecture: $ARCH
Installed-Size: $SIZE
Depends: python3 (>= 3.10), python3-pyqt6, qt6-svg-plugins, ca-certificates
Recommends: fuse3, xdg-utils, breeze-icon-theme, pkexec | policykit-1
Suggests: libsecret-tools
Maintainer: Rclone Desk builders <noreply@localhost>
Homepage: https://rclone.org/
Description: Google Drive sync for the Linux desktop, powered by rclone
 Rclone Desk is a Qt/KDE app for keeping folders in sync with Google Drive:
 two-way sync (rclone bisync), one-way mirrors and backups on a schedule,
 browsing and mounting your Drive as a folder in Dolphin, live transfer
 progress and a system tray icon.
 .
 It ships its own rclone binary in /usr/lib/rclone-desk, so it does not
 conflict with a system rclone, and shares ~/.config/rclone/rclone.conf.
EOF
cat > "$STAGE/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
# Per-user settings live in ~/.config/rclone-desk and are left alone.
exit 0
EOF
chmod 755 "$STAGE/DEBIAN/postrm"

OUT="$ROOT/dist/rclone-desk_${APP_VERSION}_${ARCH}.deb"
mkdir -p "$ROOT/dist"
dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$OUT"
echo ">> built $OUT ($(du -h "$OUT" | cut -f1))"
command -v lintian >/dev/null && lintian --no-tag-display-limit "$OUT" || true
