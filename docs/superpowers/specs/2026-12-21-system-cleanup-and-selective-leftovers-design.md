# Design Spec: System/Runtime Cleanup & Selective Leftovers (Batch 3)

**Date:** 2026-12-21  
**Status:** Approved to proceed  
**Target Version:** 0.7.0 (combined with Batch 1–2) or 0.8.0

## Goals

1. **Safe Orphan & Cache Cleanup (`src/ulum/removal/system_cleanup.py`):**
   - **APT Autoremove (orphaned packages):** Dry-run preview via `apt-get -s autoremove`; execute via `apt-get autoremove -y`.
   - **APT Cache (`autoclean`):** Measure `/var/cache/apt/archives` `.deb` size; execute via `apt-get autoclean` (safe: only removes obsolete `.deb`s no longer downloadable).
   - **Flatpak Unused Runtimes:** Preview via `flatpak uninstall --unused` (simulation/listing with `--system` and `--user`); execute non-interactively.
   - **Snap Disabled Revisions:** Parse `snap list --all` for `disabled` rows and remove exact `<name> --revision=<rev>` via `snap remove`.
2. **Narrow PolicyKit Helper Allow-List (`src/ulum/utils/helper.py`):**
   - Add exact actions: `apt-autoremove`, `apt-autoclean`, `flatpak-system-uninstall-unused`, `snap-remove-revision <name> <rev>` (digits-only revision validation).
   - Update `map_command_to_helper_args()` to map those exact commands cleanly.
3. **CLI Integration (`ulum cleanup`):**
   - Add `--orphans` (or `--system` / `--cache`) flags: `--orphans` (APT autoremove + Flatpak unused + Snap disabled revisions), `--cache` (APT autoclean), with `--dry-run`, `--yes`, and `--json` support.
4. **Selective Leftovers & Ignore List:**
   - Persist `ignored_leftovers: List[str]` in `config.toml` (`UlumConfig`) so users can dismiss `PROBABLE` false positives permanently.
   - `LeftoverScanner.scan_leftovers()` filters out paths listed in `ignored_leftovers`.
   - In GTK4 **Leftovers** view:
     - Add **Delete Selected** (`on_clean_selected_leftover_clicked`) and **Ignore Selected** (`on_ignore_selected_leftover_clicked`) buttons so users aren't forced into nuke-all cleanup.
     - Add **Clean Orphans & Cache** button (`on_clean_system_clicked`) that runs a background preview and shows an `Adw.AlertDialog` summary before executing via the streaming drawer.

## Safety Guarantees

- Every privileged cleanup action passes through `ulum-helper` allow-list validation (no shell interpolation, strict regex for snap names and numeric revisions).
- `apt-get autoremove` is **always** previewed (`-s`) before confirmation; never runs silently after an individual uninstall.
- `ignored_leftovers` stores normalized path strings; `LeftoverScanner` never deletes ignored entries.
- Selective single-item leftover deletion still validates through `SafetyValidator.validate_cleanup_path()` inside `remove_cleanup_candidates()`.
