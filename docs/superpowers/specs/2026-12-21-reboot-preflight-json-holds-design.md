# Design Spec: Reboot Detection, Pre-Flight Confirmation, JSON Output, Holds & Scope Fix (v0.7.0)

**Date:** 2026-12-21  
**Status:** Approved to proceed  
**Target Version:** 0.7.0

## Goals

1. **Reboot-Required Detection & Alerting:** Detect `/var/run/reboot-required` (and optional `/var/run/reboot-required.pkgs`) across Linux Mint / Ubuntu systems. Surface in CLI (`ulum check`, `ulum update` post-run, `ulum doctor`), Home GUI banner (`Adw.Banner`), and Updates view.
2. **GUI Pre-Flight Update Confirmation:** Before executing `Update All`, `Security Only`, or `Update Selected` in GTK4 GUI, display an `Adw.AlertDialog` summarizing package count, estimated download size, metered connection warning (> 1 GB), and kernel/reboot notice.
3. **Structured `--json` Output & Reliable Systemd Timer:** Add `--json` flag to `ulum check`, `ulum list`, and `ulum leftovers`. Update `ulum schedule --install` unit file to parse JSON output via Python instead of fragile `grep` against Rich tables.
4. **Package Holds / Exclusions (`ulum hold` + GUI):**
   - Expose existing `config.excluded_packages` via `ulum hold [--add <id>] [--remove <id>] [--list] [--json]`.
   - Surface native APT holds (`apt-mark showhold`) as read-only information alongside ULUM exclusions.
   - Add a **Hold / Unhold** action on the Updates view and a **Held & Excluded Packages** group in Settings.
5. **Scope-Aware `delete_update()` & Stale Cache Fix:**
   - Pass `source_scope` into `repo.delete_update()` so updating a user-scope Flatpak never deletes a matching system-scope record (and vice versa).
   - When `excluded_packages` is set during bulk updates without cached records or when cache is stale/missing, query live updates instead of trusting stale cache.
   - Replace hardcoded schema `"v3"` label in Settings with `CURRENT_SCHEMA_VERSION`.

## Constraints & Non-Goals

- Preserve Libadwaita 1.5 compatibility (Ubuntu 24.04 / Linux Mint 22).
- Never modify `apt-mark hold` automatically unless the user explicitly runs a native hold command; keep ULUM's `excluded_packages` cross-source (`apt:`, `flatpak:`, `snap:`) and unprivileged.
- Keep JSON output strictly machine-readable (no Rich spinner/status text polluting stdout when `--json` is passed).
