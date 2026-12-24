# Design Spec: Automation & Portability (v0.11.0)

**Date:** 2026-12-25  
**Status:** Draft — awaiting review  
**Target Version:** 0.11.0  
**Depends On:** `v0.9.0` (`preflight`, `health_diff`, JSON CLI), `v0.10.0` (modular `gui/views/*`, `keyring`)

## Goals

1. **AppImage `.upd_info` / GitHub Update Checking & Atomic Swap:**
   - Replace `AppImageAdapter.check_updates()` / `execute_update()` no-ops with real update detection:
     - Pure-Python ELF64 `.upd_info` section parser (`src/ulum/adapters/appimage_update.py`) supporting `gh-releases-zsync|<owner>|<repo>|latest|<glob>` and `zsync|<url>`.
     - Optional manual `[appimage_sources]` mapping in `config.toml` (`package_id = "github:owner/repo"` or glob pattern) for AppImages lacking embedded `.upd_info`.
   - Reuse GitHub HTTPS host pinning (`ALLOWED_DOWNLOAD_HOSTS`), streaming download cap (`MAX_DOWNLOAD_BYTES`), and SHA256 verification patterns from `SelfUpdater`.
   - On update: download to temp file in target directory, verify size/checksum (and ELF magic bytes `\x7fELF`), `chmod +x`, keep 1-generation backup (`<name>.bak` or in `~/.local/share/ulum/rollback/appimages/`), atomically replace with `os.replace()`, prune the superseded versioned filename once verified, and update any matching `.desktop` `Exec=` path if the versioned filename changed. For `zsync|<url>` specs without `zsync2`, report an explicit unsupported-delta message cleanly.
2. **`ulum background-run`, Download Pre-Staging & Smart Notifications:**
   - Replace the fragile bash+python inline one-liner in `ulum-check.service` (`cli/app.py:656`) with a tested `ulum background-run` subcommand driven by `[automation]` in `config.toml`:
     - `cadence`: `"hourly" | "daily" | "weekly"` (updates systemd `OnCalendar=` / `RandomizedDelaySec=15m`).
     - `quiet_hours`: optional `"HH:MM-HH:MM"` window suppressing non-security desktop notifications.
     - `prestage_downloads`: `bool = False` — when enabled and **not** on a metered connection (`preflight.check_metered_connection()`), pre-download APT packages (`apt-get -d dist-upgrade -y` via `ulum-helper apt-prestage`) and Flatpak updates (`flatpak update --no-deploy -y`). **Never** auto-installs or runs `fwupd` unattended.
     - Notify on total + security update counts, **pending reboot**, and **failed background checks**.
     - Optional `webhook_url` (strictly `https://`, no credentials in logs, supports generic JSON POST / `ntfy` / Gotify payload shape).
3. **Portable System Manifest (`ulum export` / `ulum import`) & Redacted Diagnostic Bundles:**
   - New `src/ulum/core/manifest.py`:
     - `ulum export --format json|toml|md|csv [--include-history] [--redact] [--output <path>]` capturing: ULUM schema/version, OS info, enabled adapters, `excluded_packages`, `ignored_leftovers`, manual APT packages (`apt-mark showmanual`), Flatpak apps (system/user + remote), Snap packages, tracked AppImages, optional Doctor summary, and optional update/removal compliance audit history (`--include-history`, tabular CSV/Markdown export).
     - `--redact` strips usernames, home directory paths (replacing with `~`), hostnames, and webhook URLs for safe sharing in bug reports.
     - `ulum import <file> [--dry-run] [--yes]` diffs manifest against current installed packages, prints missing packages/holds, and installs only missing items via explicit confirmation + allow-listed `ulum-helper` actions (`apt-install` / `flatpak-system-install` / `snap-install`).

## Security & Privilege Model

- AppImage downloads strictly pinned to `https://` and `ALLOWED_DOWNLOAD_HOSTS` (`github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com`), capped at `250 MB` (`MAX_APPIMAGE_BYTES`), ELF magic validated, path-traversal checked.
- `webhook_url` must use `https://` (reject `http://` / `file://` / loopback surprises unless explicitly allowed by env test override) with 10s timeout.
- New `ulum-helper` allow-list actions:
  - `apt-prestage` (no args → `["apt-get", "dist-upgrade", "-d", "-y"]`).
  - `apt-install <pkgs...>` (validates non-empty package tokens via `_validate_pkg_tokens`).
  - `flatpak-system-install <remote> <ref>` (validates both tokens, no leading `-`).
  - `snap-install <snap-name>` (validates single token).
- Never persist webhook secrets or tokens into exported manifests or diagnostic bundles.

## Non-Goals

- Binary delta patching via external `zsync2` (full asset download via stdlib `urllib` is deterministic and avoids extra deps; delta sync can be an optional future enhancement).
- Multi-distro backends (`DNF`, `Pacman`), dev toolchains, single-session `batch-update`, and tray icon (deferred to `v1.0.0`).
- Unattended package installation (only pre-staging downloads + notifications in `v0.11.0`).

## Constraints

- Python `>=3.12`; zero new runtime dependencies.
- Preserve GTK 4.14 / Libadwaita 1.5 compatibility.
- Keep `ulum export --format json` valid JSON and `--redact` free of host username/hostname/webhook values.
