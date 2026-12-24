# Design Spec: Trust, Visibility & Safety (v0.9.0)

**Date:** 2026-12-25  
**Status:** Draft — awaiting review  
**Target Version:** 0.9.0

## Goals

Release **v0.9.0 ("Trust, Visibility & Safety")** closes correctness gaps in ULUM v0.8.0 and adds real host-aware safety checks, APT phasing transparency, and post-update recovery without adding external Python dependencies or breaking GTK 4.14 / Libadwaita 1.5 compatibility on Ubuntu 24.04 / Linux Mint 22.

1. **Foundational Correctness & Dead Wiring:**
   - Add `Recommends: dpkg-repack` to `scripts/build_deb.sh` so fresh `.deb` installs archive rollback packages automatically.
   - Honor `config.log_level` in `src/ulum/utils/logging.py` (with `ULUM_DEBUG=1` still overriding to `DEBUG`).
   - Honor `config.update_channel` in `SystemDoctor.check_version_and_updates()` and allow `SystemDoctor.check_repositories(live_network=True)` to run when `pkexec` is available (not only `root`/`sudo`).
   - Preserve `auto`-installed status on APT packages during targeted, `--security-only`, or exclusion-filtered updates (using `apt-mark showauto` pre-check + allow-listed `apt-mark auto` restore in `ulum-helper`, keeping kernel meta-package dependency installation intact).
   - Record real `previous_version`, `new_version`, and rollback `metadata_json` in `update_history` (Schema v5).
   - Wire up **all 5** existing unused Schema v2 repository writers (`record_repo_fix`, `record_kernel_clean`, `record_appimage_integration`, `record_download_estimate`, `record_self_update`) from their actual execution call sites.
   - Honor `config.require_confirmation` for routine CLI/GUI updates (while still prompting on critical safety warnings: low battery without AC, metered link on large downloads, running target apps, or kernel/reboot updates).
2. **APT Phased & Kept-Back Transparency:**
   - Parse APT `deferred due to phasing` and `kept back` outputs from `apt-get -s dist-upgrade` (plus optional `apt-cache policy` phasing percentage).
   - Keep deferred packages **out** of the actionable `Update All` list and count so ULUM matches real `apt upgrade` behavior, while surfacing them in `ulum check`, `ulum check --json` (`deferred_updates`), and a muted informational section/badge in the GUI **Updates** view.
3. **Real Environment-Aware Pre-Flight Guards:**
   - Replace the static `total_bytes > 1 GB` metered heuristic with `src/ulum/core/preflight.py`:
     - **Metered connection:** Query `nmcli -t -f GENERAL.METERED dev show` (optional D-Bus `org.freedesktop.NetworkManager.Metered`, fallback to `total_bytes > 1 GB` heuristic when NetworkManager is unavailable).
     - **Power / AC state:** Inspect `/sys/class/power_supply/*` (fallback `upower`) to detect battery-only operation and low battery (< 30% for kernel/large updates, < 15% critical warning for any update).
     - **Running target apps:** Scan `/proc/*/comm` and `/proc/*/cmdline` (read-only, no root needed) to detect active processes matching targeted Snap/Flatpak/APT desktop packages before updates **and removals** (prevents cryptic `snap refresh` failures on running apps like Firefox).
   - Add `--skip-running` flag to `ulum update`, offer *"Skip running apps"* vs *"Continue anyway"* in CLI/GUI, and surface structured warnings in `ulum check --json` (`preflight`), Home health chips, and GUI `show_update_confirm_dialog()`.
4. **Post-Update Health Diff & Package Revert:**
   - Capture lightweight pre-update baseline (`systemctl --failed --plain --no-legend`, booted kernel, active Snap revision / Flatpak commit) in `src/ulum/core/health_diff.py`.
   - Compare after updates; alert in CLI and GUI if **new** failed systemd units appeared.
   - Add allow-listed `snap-revert`, `flatpak-system-update-commit`, and `apt-mark-auto` actions to `ulum-helper`.
   - Add `Orchestrator.revert_update(history_id)` + `ulum revert <history-id> [--dry-run] [--yes]`:
     - **Snap:** Executes `snap revert <pkg>`.
     - **Flatpak:** Executes `flatpak update -y --noninteractive --<scope> --commit=<prev_commit> <ref>`.
     - **APT:** Read-only recovery guidance (prints recorded `previous_version`, checks if matching `.deb` exists in `/var/cache/apt/archives/`, reports detected Timeshift/Snapper snapshot tool + restore command, and prints exact `sudo apt install` guidance; never force-downgrades APT automatically).
   - Show `prev → new` version transitions and a **Revert** button (enabled for revertable Snap/Flatpak rows with rollback metadata) in the GUI **History** view, plus version columns in `ulum history`.

## Data Model Changes (Schema v5)

In `src/ulum/db/migrations.py`, bump `CURRENT_SCHEMA_VERSION = 5`:
- Add `metadata_json TEXT DEFAULT NULL` column to `update_history` (stores JSON with `source_scope`, `prev_commit`, `prev_revision`, `deferred_reason`, `health_diff_new_failed`).
- Add `update_status TEXT NOT NULL DEFAULT 'available'` column to `updates` (`'available' | 'phased' | 'kept_back'`).
- Add `deferral_note TEXT DEFAULT NULL` column to `updates` (e.g. `"phased 20%"` or `"dependency held back"`).

## Security & Privilege Model

- All new root operations MUST go through `src/ulum/utils/helper.py` strict allow-list validation:
  - `apt-mark-auto <pkg...>`: validates package tokens via `_validate_pkg_tokens(..., require_non_empty=True)`.
  - `snap-revert <snap-name>`: validates single package token via `_validate_pkg_tokens(..., require_non_empty=True)`.
  - `flatpak-system-update-commit <ref> <commit>`: validates `<ref>` via `_validate_pkg_tokens` and `<commit>` via `^[0-9a-f]{40,64}$`.
- Pre-flight network, power, and process checks run strictly unprivileged and fail open (warn or skip check) on permission/missing-binary errors so they never break headless CI or containers.
- Never auto-force APT downgrades; APT revert returns an actionable advisory plan.

## Non-Goals (Deferred to v0.10.0+)

- `fwupd` firmware updates (deferred to v0.10.0; reuses v0.9.0 battery/AC guard).
- Splitting `src/ulum/gui/window.py` into per-view modules (deferred to v0.10.0 before adding new views).
- AppImage `.upd_info` / GitHub updates, `ulum export`/`import`, duplicate app detection, and `DNF`/`Pacman` backends (v0.10.0–v1.0.0).
- New Python dependencies (keep `pyproject.toml` runtime deps strictly `typer>=0.12.0` and `rich>=13.0.0`).

## Constraints

- Python `>=3.12`.
- GTK `4.0` (4.14+) + Libadwaita `1.5` compatible.
- `ulum check --json` stdout MUST stay strictly valid JSON (no Rich markup or warnings mixed into stdout).
- Preserve all existing v0.8.0 CLI flags and JSON keys (only additive fields allowed).
- Maintain `AGENTS.md` documentation sync (`README.md`, `Universal Linux Update Manager.md`, `CHANGELOG.md`) on milestone completion.
