# Design Spec: Complete Desktop Maintenance (v0.10.0)

**Date:** 2026-12-25  
**Status:** Draft — awaiting review  
**Target Version:** 0.10.0  
**Depends On:** `v0.9.0` (`core/preflight.py` power/AC guard, Schema v5)

## Goals

1. **Modularize `src/ulum/gui/window.py` (3,258 lines) → `src/ulum/gui/views/*.py`:**
   - Extract each of the 7 sidebar views (`home`, `updates`, `installed`, `leftovers`, `doctor`, `history`, `settings`) plus shared widget helpers (`gui/widgets.py`) into focused modules so adding Firmware, Duplicates, and Repositories UI surfaces does not compound monolithic UI debt.
   - Preserve all existing public symbols (`MainWindow`, `UlumApplication`, `calculate_health_score`, `run_gui`) and widget behavior.
2. **`fwupd` Firmware Adapter (with strict AC/battery guard):**
   - Add `SourceType.FWUPD = "fwupd"` and `src/ulum/adapters/fwupd.py` wrapping `fwupdmgr --json get-updates`, `get-devices`, `refresh`, and `update`.
   - Enforce a **hard safety guard** reusing `check_power_state()` from `v0.9.0`: refuse to run firmware installation if on battery with unknown level or `< 30%`, and warn when unplugged even above 30%.
   - Always flag `reboot_required` on firmware updates; **never** run `fwupd` inside unattended background jobs.
   - Allow-list `fwupd-refresh` and `fwupd-update <device-id>` in `ulum-helper`.
3. **Expanded System Cleanup:**
   - Non-kernel lingering `dpkg` `rc` (`config-files`) packages (`apt-purge-rc <pkgs...>` in `ulum-helper`).
   - Snap download cache size check & opt-in prune (`/var/lib/snapd/cache` via allow-listed `snap-clean-cache` deleting only non-symlink regular files inside `/var/lib/snapd/cache`).
   - `systemd-journald` disk usage reporting (`journalctl --disk-usage`) and opt-in vacuum (`journal-vacuum <size>` validated against allow-listed targets like `100M`, `200M`, `500M`, `1G` in `ulum-helper`).
   - Read-only `/var/crash` report size/count listing with opt-in clear action (`clear-crash-reports` in `ulum-helper`, strictly deleting regular files inside `/var/crash` only).
   - Flatpak runtime owner attribution (`flatpak list --app --columns=application:f,runtime:f`) explaining which installed apps keep each runtime pinned.
   - Cautious `~/.local/share/<app>` residual detection in `leftovers.py` strictly using `.desktop` / package ownership checks (never pure folder-name prefix guesses; always tagged `ConfidenceLevel.PROBABLE`).
4. **Cross-Source Duplicate App Detection & Source Advisor:**
   - New `src/ulum/core/duplicates.py` detecting the same application installed across multiple sources (`apt` + `flatpak`, `apt` + `snap`, `flatpak` system + user) via normalized display/package names, `.desktop` `Name=` entries, plus a curated alias map (`firefox`, `vlc`, `gimp`, `libreoffice`, `obs-studio`, `chromium`, `thunderbird`, `code`).
   - Expose `ulum duplicates [--json]`, flag duplicate counts in **Diagnostics** and **Leftovers**, and add a **Duplicates** filter pill inside the GUI **Installed** view linking directly into ULUM's safe removal planner.
5. **Repository & GPG Keyring Health Manager:**
   - New `src/ulum/doctor/keyring.py` inspecting `/etc/apt/trusted.gpg` (deprecated `apt-key` warning), `/etc/apt/trusted.gpg.d/*.{gpg,asc}`, and DEB822 `Signed-By:` keyrings via `gpg --show-keys --with-colons` (read-only) to flag expired keys and keys expiring within 30 days.
   - Structured repository listing (`.list` and DEB822 `.sources` stanzas: file, line/stanza, URI, suites, enabled state, **duplicate repo entry detection**, **Ubuntu release codename mismatch check** vs `/etc/os-release`, and **last failure from `repo_fixes` DB table**) with per-entry toggle wired to `repo_fixes`.
   - Expose `ulum repos [--json]`, `ulum repos --disable <id>`, `ulum repos --enable <id>`, and a **Repositories** section inside Diagnostics.
6. **Richer Diagnostics & Update Insights (CVE/USN Links & Flatpak Permissions):**
   - Enrich `show_changelog_dialog()` (`src/ulum/gui/dialogs.py`) with regex-extracted clickable **`CVE-\d{4}-\d+` / `USN-\d+-\d+`** links for APT security updates and **"What changed"** summary badges (`Kernel`, `Mesa/GPU`, `Browser`, `ABI/Runtime`).
   - Add a read-only **Permissions** tab inside the **Installed** dependency dialog for Flatpak apps (`flatpak info --show-permissions`), highlighting broad grants (`home`, `host`, `socket=x11`, `network`, `devices=all`).

## Security & Privilege Model

- All new root actions strictly allow-listed in `src/ulum/utils/helper.py`:
  - `fwupd-refresh` (no args)
  - `fwupd-update <device-id>` (strict regex `^[0-9a-fA-F]{40}$` or `^[A-Za-z0-9._-]+$`, no flags)
  - `apt-purge-rc <pkg...>` (validates non-empty package tokens; refuses kernel packages)
  - `snap-clean-cache` (no args; deletes only non-symlink regular files directly inside `/var/lib/snapd/cache`)
  - `journal-vacuum <size>` (exact allow-list `{"100M", "200M", "500M", "1G"}`)
  - `clear-crash-reports` (no args; deletes only non-symlink `.crash`/`.upload`/`.uploaded` regular files inside `/var/crash`)
- GPG keyring inspection runs strictly read-only as the unprivileged user.
- Firmware updates enforce `on_ac is True or battery_percent >= 30` guard before invoking `ulum-helper`.

## Non-Goals

- AppImage update checking, background pre-staging, and `ulum export`/`import` (deferred to `v0.11.0`).
- `DNF`/`Pacman` multi-distro adapters, dev toolchains, batch-update helper, and tray icon (deferred to `v1.0.0`).
- Automatic deletion of `~/.local/share`, `/var/crash`, or journal logs without explicit opt-in.

## Constraints

- Python `>=3.12`; zero new runtime dependencies.
- Preserve GTK `4.0` (4.14+) and Libadwaita `1.5` compatibility.
- Keep `ulum doctor --json`, `ulum cleanup --json`, and `ulum duplicates --json` strictly valid JSON.
