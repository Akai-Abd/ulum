#!/usr/bin/env bash
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." >/dev/null 2>&1 && pwd)"
VERSION=$(python3 -c "import tomllib; print(tomllib.load(open('$DIR/pyproject.toml', 'rb'))['project']['version'])" 2>/dev/null || grep '^version = ' "$DIR/pyproject.toml" | cut -d'"' -f2 || echo "0.2.0")
ARCH="all"
PKG_DIR="$DIR/dist/deb/ulum_${VERSION}_${ARCH}"

echo "Building Debian package: ulum_${VERSION}_${ARCH}.deb..."

rm -rf "$DIR/dist/deb"
mkdir -p "$PKG_DIR/DEBIAN"
mkdir -p "$PKG_DIR/usr/lib/python3/dist-packages/ulum"
mkdir -p "$PKG_DIR/usr/bin"
mkdir -p "$PKG_DIR/usr/share/applications"
mkdir -p "$PKG_DIR/usr/share/icons/hicolor/scalable/apps"
mkdir -p "$PKG_DIR/usr/share/pixmaps"
mkdir -p "$PKG_DIR/usr/share/polkit-1/actions"

# Control file
cat << EOF > "$PKG_DIR/DEBIAN/control"
Package: ulum
Version: ${VERSION}
Section: admin
Priority: optional
Architecture: ${ARCH}
Maintainer: Abdurrahman <levisdavid555@gmail.com>
Depends: python3 (>= 3.12), python3-rich, python3-typer, python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1, policykit-1 | polkitd
Description: Universal Linux Update Manager
 Unified update manager and safe removal orchestrator for APT, Flatpak, Snap, and AppImage.
EOF

# Maintainer scripts
cat << 'EOF' > "$PKG_DIR/DEBIAN/postinst"
#!/bin/sh
set -e

case "$1" in
    configure)
        if command -v update-desktop-database >/dev/null 2>&1; then
            update-desktop-database -q /usr/share/applications >/dev/null 2>&1 || true
        fi
        if command -v gtk-update-icon-cache >/dev/null 2>&1 && [ -d /usr/share/icons/hicolor ]; then
            gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || true
        fi
        if command -v py3compile >/dev/null 2>&1; then
            py3compile -p ulum /usr/lib/python3/dist-packages/ulum >/dev/null 2>&1 || true
        fi
        ;;
    abort-upgrade|abort-remove|abort-deconfigure)
        ;;
    *)
        echo "postinst called with unknown argument '$1'" >&2
        exit 1
        ;;
esac

exit 0
EOF
chmod 0755 "$PKG_DIR/DEBIAN/postinst"

cat << 'EOF' > "$PKG_DIR/DEBIAN/prerm"
#!/bin/sh
set -e

case "$1" in
    remove|deconfigure)
        if command -v py3clean >/dev/null 2>&1; then
            py3clean -p ulum >/dev/null 2>&1 || true
        else
            find /usr/lib/python3/dist-packages/ulum -type d -name "__pycache__" -exec rm -rf {} + >/dev/null 2>&1 || true
        fi
        ;;
    upgrade|failed-upgrade)
        ;;
    *)
        echo "prerm called with unknown argument '$1'" >&2
        exit 1
        ;;
esac

exit 0
EOF
chmod 0755 "$PKG_DIR/DEBIAN/prerm"

# Copy source code
cp -r "$DIR/src/ulum/"* "$PKG_DIR/usr/lib/python3/dist-packages/ulum/"
find "$PKG_DIR" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

# Binary wrappers
cat << 'EOF' > "$PKG_DIR/usr/bin/ulum"
#!/usr/bin/env bash
exec /usr/bin/python3 -m ulum.main "$@"
EOF
chmod +x "$PKG_DIR/usr/bin/ulum"

cat << 'EOF' > "$PKG_DIR/usr/bin/ulum-helper"
#!/usr/bin/env bash
exec /usr/bin/python3 -I -m ulum.utils.helper "$@"
EOF
chmod 0755 "$PKG_DIR/usr/bin/ulum-helper"

cat << 'EOF' > "$PKG_DIR/usr/bin/ulum-gui"
#!/usr/bin/env bash
# Launch GUI as the desktop user; privileged actions invoke pkexec /usr/bin/ulum-helper
exec /usr/bin/python3 -c "from ulum.gui.window import run_gui; run_gui()" "$@"
EOF
chmod 0755 "$PKG_DIR/usr/bin/ulum-gui"

# Desktop launcher, polkit policy and icon
cp "$DIR/assets/ulum.desktop" "$PKG_DIR/usr/share/applications/ulum.desktop"
cp "$DIR/assets/org.ulum.pkexec.policy" "$PKG_DIR/usr/share/polkit-1/actions/org.ulum.pkexec.policy"
cp "$DIR/assets/ulum.svg" "$PKG_DIR/usr/share/icons/hicolor/scalable/apps/ulum.svg"
cp "$DIR/assets/ulum.svg" "$PKG_DIR/usr/share/pixmaps/ulum.svg"

# Build package
dpkg-deb --build --root-owner-group "$PKG_DIR" "$DIR/dist/ulum_${VERSION}_${ARCH}.deb"
echo "✓ Successfully built: $DIR/dist/ulum_${VERSION}_${ARCH}.deb"
