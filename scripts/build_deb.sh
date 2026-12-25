#!/usr/bin/env bash
set -e
umask 022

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
mkdir -p "$PKG_DIR/usr/share/doc/ulum"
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
Maintainer: Abdurrahman <Akai-Abd@users.noreply.github.com>
Depends: python3 (>= 3.12), python3-rich, python3-typer, python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1, polkitd | policykit-1, pkexec, psmisc, openssl
Recommends: dpkg-repack
Description: Universal Linux Update Manager
 Unified update manager and safe removal orchestrator for APT, DNF, Pacman,
 Flatpak, Snap, AppImage, and fwupd packages across Linux distributions.
 .
 Provides both a command-line interface and a GTK4/Libadwaita desktop GUI
 with Polkit-isolated privileged actions, dry-run removal previews, and
 leftover cleanup scanning.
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
chmod 0755 "$PKG_DIR/usr/bin/ulum"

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

cat << 'EOF' > "$PKG_DIR/usr/bin/ulum-tray"
#!/usr/bin/env bash
exec /usr/bin/python3 -c "import sys; from ulum.gui.tray import run_tray; sys.exit(run_tray())" "$@"
EOF
chmod 0755 "$PKG_DIR/usr/bin/ulum-tray"

# Desktop launcher, polkit policy, icon, and documentation
cp "$DIR/assets/ulum.desktop" "$PKG_DIR/usr/share/applications/ulum.desktop"
cp "$DIR/assets/org.ulum.pkexec.policy" "$PKG_DIR/usr/share/polkit-1/actions/org.ulum.pkexec.policy"
cp "$DIR/assets/ulum.svg" "$PKG_DIR/usr/share/icons/hicolor/scalable/apps/ulum.svg"
cp "$DIR/assets/ulum.svg" "$PKG_DIR/usr/share/pixmaps/ulum.svg"
cp "$DIR/LICENSE" "$PKG_DIR/usr/share/doc/ulum/copyright"
if [ -f "$DIR/assets/release.pub" ] && [ ! -L "$DIR/assets/release.pub" ]; then
    mkdir -p "$PKG_DIR/usr/share/ulum"
    cp "$DIR/assets/release.pub" "$PKG_DIR/usr/share/ulum/release.pub"
    chmod 0644 "$PKG_DIR/usr/share/ulum/release.pub"
elif [ "${ULUM_REQUIRE_RELEASE_PUBKEY:-0}" = "1" ]; then
    echo "Error: assets/release.pub is required when ULUM_REQUIRE_RELEASE_PUBKEY=1." >&2
    exit 1
else
    echo "Warning: assets/release.pub not found; built package will not bundle Ed25519 release verification key." >&2
fi

# Generate Debian-format changelog from CHANGELOG.md
VERSION="$VERSION" CHANGELOG_SRC="$DIR/CHANGELOG.md" CHANGELOG_OUT="$PKG_DIR/usr/share/doc/ulum/changelog" python3 - << 'PYEOF'
import datetime
import email.utils
import os
import pathlib
import re
import textwrap

version = os.environ["VERSION"]
src_text = pathlib.Path(os.environ["CHANGELOG_SRC"]).read_text(encoding="utf-8")
out_path = pathlib.Path(os.environ["CHANGELOG_OUT"])

sections = re.split(r"(?m)^## \[([^\]]+)\](?:\s*-\s*(\d{4}-\d{2}-\d{2}))?.*$", src_text)
entries: list[tuple[str, str, list[str]]] = []
for idx in range(1, len(sections), 3):
    sec_ver = sections[idx].strip()
    sec_date = (sections[idx + 1] or "").strip()
    sec_body = sections[idx + 2]
    if sec_ver.lower() == "unreleased" or not sec_date:
        continue
    bullets = [
        re.sub(r"\*\*([^*]+)\*\*", r"\1", m.group(1)).strip()
        for m in re.finditer(r"(?m)^- (.+)$", sec_body)
    ]
    if not bullets:
        bullets = [f"Release {sec_ver}."]
    entries.append((sec_ver, sec_date, bullets))

if not entries or entries[0][0] != version:
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    entries.insert(0, (version, today, [f"Package build for version {version}."]))

timestamps: list[datetime.datetime] = []
prev_dt: datetime.datetime | None = None
for _ver, date_str, _bullets in reversed(entries):
    dt = datetime.datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc)
    if prev_dt is not None and dt <= prev_dt:
        dt = prev_dt + datetime.timedelta(minutes=1)
    prev_dt = dt
    timestamps.append(dt)
timestamps.reverse()

blocks: list[str] = []
for (ver, _date_str, bullets), dt in zip(entries, timestamps):
    rfc_date = email.utils.format_datetime(dt)
    lines = [f"ulum ({ver}) unstable; urgency=medium", ""]
    for bullet in bullets:
        wrapped = textwrap.wrap(
            bullet,
            width=76,
            initial_indent="  * ",
            subsequent_indent="    ",
        )
        lines.extend(wrapped)
    lines.extend(["", f" -- Abdurrahman <Akai-Abd@users.noreply.github.com>  {rfc_date}", ""])
    blocks.append("\n".join(lines))

out_path.write_text("\n".join(blocks), encoding="utf-8")
PYEOF
gzip -9 -n -f "$PKG_DIR/usr/share/doc/ulum/changelog"

# Normalize permissions for lintian compliance
find "$PKG_DIR" -type d -exec chmod 0755 {} +
find "$PKG_DIR/DEBIAN" -type f -exec chmod 0644 {} +
chmod 0755 "$PKG_DIR/DEBIAN/postinst" "$PKG_DIR/DEBIAN/prerm"
find "$PKG_DIR/usr" -type f -exec chmod 0644 {} +
chmod 0644 "$PKG_DIR/usr/share/doc/ulum/copyright" "$PKG_DIR/usr/share/doc/ulum/changelog.gz"
chmod 0755 "$PKG_DIR/usr/bin/ulum" "$PKG_DIR/usr/bin/ulum-helper" "$PKG_DIR/usr/bin/ulum-gui" "$PKG_DIR/usr/bin/ulum-tray"

# Build package
dpkg-deb --build --root-owner-group "$PKG_DIR" "$DIR/dist/ulum_${VERSION}_${ARCH}.deb"
echo "✓ Successfully built: $DIR/dist/ulum_${VERSION}_${ARCH}.deb"
