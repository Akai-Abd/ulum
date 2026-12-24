# Changelog

All notable changes to the **ULUM (Universal Linux Update Manager)** project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [0.7.0] - 2026-12-21

### ✨ Added

- **Reboot-Required Detection & Alerting (`src/ulum/core/system.py`, Doctor, CLI, GUI)**: Added `get_reboot_status()` reading `/var/run/reboot-required` and `/var/run/reboot-required.pkgs`. Surfaced in `SystemDoctor.check_boot_health().details`, `ulum check` (human & `--json`), post-update `ulum update` summaries, and a dismissible Home `Adw.Banner`.
- **GUI Pre-Flight Update Confirmation (`src/ulum/gui/dialogs.py`, `src/ulum/gui/window.py`)**: Added `show_update_confirm_dialog()` summarizing package count, estimated download size, metered warning (> 1 GB), and kernel/reboot notice before running `Update All`, `Security Only`, or `Update Selected`.
- **Structured `--json` Output & Reliable Systemd Timer (`src/ulum/cli/app.py`)**: Added `--json` to `check`, `list`, `leftovers`, `hold`, and `cleanup --orphans/--cache`. Replaced fragile `grep` table parsing in `ulum schedule --install` with JSON parsing via Python.
- **Package Holds & Exclusions (`ulum hold`, GUI)**: Added `normalize_qualified_id()`, `Orchestrator.add_exclusion()` / `remove_exclusion()` / `get_apt_holds()`, the `ulum hold [--add|--remove|--list|--json]` CLI command, an Updates **Hold** button, and a Settings **Held & Excluded Packages** group showing both ULUM exclusions and read-only native APT holds (`apt-mark showhold`).
- **Safe System & Runtime Cleanup (`src/ulum/removal/system_cleanup.py`, `src/ulum/utils/helper.py`)**: Added `SystemCleaner` for previewed `apt-get autoremove`, `apt-get autoclean`, unused Flatpak runtimes (`--system`/`--user`), and disabled Snap revisions. Added allow-listed `ulum-helper` actions (`apt-autoremove`, `apt-autoclean`, `flatpak-system-uninstall-unused`, `snap-remove-revision`), `ulum cleanup --orphans --cache [--json]`, and the GUI **Clean Orphans & Cache** button.
- **Selective Leftovers & Ignore List (`config.toml`, `LeftoverScanner`, CLI/GUI)**: Added `ignored_leftovers` persistence in `config.toml`, filtering inside `LeftoverScanner`, `ulum leftovers --ignore/--unignore`, and GUI **Delete Selected** / **Ignore Selected** buttons.

### 🔧 Fixed

- **Scope-Aware Update Clearing (`src/ulum/core/orchestrator.py`)**: Passed `source_scope` into `repo.delete_update()` (via `target_scopes` and unambiguous lookup) so updating a user-scope Flatpak never deletes a matching system-scope record.
- **Stale Cache Guard With Exclusions (`src/ulum/core/orchestrator.py`)**: Bulk updates with `excluded_packages` now query live adapter updates when `last_check_at` is older than 1 hour instead of trusting stale DB cache.
- **Dynamic Schema Version Label (`src/ulum/gui/window.py`)**: Replaced hardcoded `"v3"` in Settings with `CURRENT_SCHEMA_VERSION`, and filtered `excluded_packages` in `reload_updates_data()` and `on_update_security_only_clicked()`.
- **Review & Hardening Fixes (`src/ulum/core/orchestrator.py`, `src/ulum/gui/window.py`, `src/ulum/gui/health.py`, `src/ulum/removal/system_cleanup.py`)**: Filtered `excluded_packages` in `execute_updates(security_only=True)`, `reload_home_data()`, and `calculate_health_score()`; refreshed Home diagnostics after hold/unhold; re-scanned modified package sources after GUI orphan/cache cleanup; deduplicated dual-scope Flatpak security updates; routed `--user` unused Flatpak cleanup through `FlatpakAdapter._run_user_flatpak()`; removed synchronous download-size queries from GUI `_preflight_info()`; preserved `HOME`/`XDG_DATA_HOME`/`FLATPAK_USER_DIR` in `SystemCleaner.get_unused_flatpaks()`; normalized paths (`expanduser().resolve()`) in `ignore_leftover()`/`unignore_leftover()`; lazy-loaded `apt-mark showhold` asynchronously when opening Settings; escaped GTK Pango markup in Settings group/row titles; and cleaned duplicate/unused imports.
- **Uninstall, Kernel, Safety & Audit Hardening (`flatpak.py`, `apt.py`, `snap.py`, `helper.py`, `repository.py`, `orchestrator.py`, `kernels.py`, `cli/app.py`, `gui/window.py`)**:
  - Removed `--delete-data` from `FlatpakAdapter.build_removal_plan()` and `ulum-helper` (`flatpak-system-uninstall` and `map_command_to_helper_args()`) so system Flatpak complete uninstalls cannot trigger `error: Cannot autolaunch D-Bus without X11 $DISPLAY` under `pkexec` (`RemovalExecutor` already deletes `~/.var/app/<app_id>` as the desktop user after native removal succeeds).
  - Added `--noninteractive` to `FlatpakAdapter.build_removal_plan()` and `ulum-helper` (`flatpak-system-uninstall`), and stripped `--noninteractive` in `map_command_to_helper_args()`.
  - Disambiguated multi-branch Flatpak refs in `build_removal_plan()` via `_disambiguate_ref()` (fixing `error: No ref chosen to resolve matches` when both `stable` and another branch like `master` are installed).
  - Preserved `~/.var/app/<app_id>` during Flatpak complete uninstall when another branch or scope of the same application ID is still installed — or when `flatpak list` fails to verify installed branches — and normalized explicit `//stable` refs during comparison so single-install `app//stable` removals still clean their own data.
  - Guarded `update_history` and `operation_history` writes in `Orchestrator.execute_updates()` with `if not dry_run:` (targeted and bulk paths), and isolated `tests/integration/test_cli.py` with temp `ULUM_DB_PATH` and `XDG_CONFIG_HOME` fixtures so running `pytest` never touches real user data.
  - Fixed `KernelCleaner.plan_cleanup()` to report `is_safe=True` when no removable kernels exist and no safety violation occurred (and checked `safety_error` in `cli/app.py`), so `ulum cleanup --kernels` exits `0` with `"No obsolete kernels found."`.
  - Updated `AptAdapter` reverse-dependency parsing (`_parse_rdepends_output()`) with shared `_RDEPENDS_HARD_FLAGS` (`--installed --no-recommends --no-suggests --no-conflicts --no-breaks --no-replaces --no-enhances`), ignored 4-space-indented multi-arch/virtual alternative lines, and deduplicated entries; enforced `plan.is_safe` in GUI `on_remove_clicked()` to match CLI behavior.
  - Returned empty `removed_items` on failed native removals across `AptAdapter`, `FlatpakAdapter`, and `SnapAdapter`.
  - Added optional, normalized/validated `scope` (`system`/`user`) filtering to `Repository.get_application_by_id()`, `Repository.delete_application()`, `Orchestrator.plan_removal()`, and CLI `ulum remove --scope`; passed `item.source_scope` from `MainWindow.on_remove_clicked()` and refreshed the GUI Updates list/badge after successful removals.
- **Audit Hardening Items 9–18 (`self_update.py`, `helper.py`, `window.py`, `apt.py`, `snap.py`, `flatpak.py`, `leftovers.py`, `cli/app.py`)**:
  - Handled unwritable/root-owned `~/.local/share/ulum/rollback` gracefully in `SelfUpdater.archive_current_package()` and `apply_update()` with a clear `chown` warning instead of crashing self-updates.
  - Added strictly allow-listed `rm-stale-lock` (exact 4 APT/dpkg lock files) and `repo-copy` (non-symlink `/etc/apt/sources.list` and `/etc/apt/sources.list.d/*.list|*.sources` or `.ulum-backup-*` targets) actions to `ulum-helper` and `map_command_to_helper_args()`.
  - Updated GUI `on_remove_clicked()` to plan removals asynchronously (`run_in_background()`) and execute confirmed removals via `run_operation_stream()` inside the Live Operation Drawer.
  - Added `DEBIAN_FRONTEND=noninteractive` to `AptAdapter.execute_native_removal()`.
  - Added `~/.local/state/<pkg>` cleanup support to `AptAdapter.build_removal_plan()` and `~/.local/state` scanning to `LeftoverScanner`, while expanding `GENERIC_SYSTEM_DIRS` (`gtk-2.0`, `glib-2.0`, `pipewire`, `wireplumber`, `session`, `fcitx5`, `xdg-desktop-portal`, `goa-1.0`, `tracker3`, `gvfs`, `enchant`, `vulkan`, `nvidia`, `opencl`).
  - Clarified CLI and GUI APT cache labels to state total `.deb` archive size (`autoclean` removes obsolete files only).
  - Normalized Home urgency pill matching with `.strip().capitalize()` to match `calculate_health_score()`.
  - Removed outdated `"in v0.4"` strings from `cli/app.py` and `utils/self_update.py`.
  - Fixed `SnapAdapter` `preserved_items` text when `complete=True` and added warnings for removing Snap base/core packages (`snapd`, `bare`, `core*`) and Flatpak runtimes/platforms/themes.
  - Skipped full cross-source `get_update_download_summary()` scans in `ulum update` for single-target or `--dry-run` invocations.
- **Responsive GUI Overflow & Close-Button Clipping Fix (`src/ulum/gui/window.py`, `src/ulum/gui/drawer.py`)**:
  - Replaced rigid horizontal `Gtk.Box` button bars in Leftovers (`997 px` min), Updates (`870 px` min), Installed (`703 px` min), Diagnostics (`605 px` min), and Home `repo_btns` with wrapping `Gtk.FlowBox` action bars (`_make_action_bar()`), and moved Updates source/urgency dropdowns to a compact filter row.
  - Replaced Home's rigid 2-column `Gtk.Grid` (`698 px` min) with a responsive 1–2 column `Gtk.FlowBox`.
  - Added `Pango.EllipsizeMode.END` to `OperationDrawer` title and progress labels (reducing revealed drawer min width from `681 px` to `216 px`) and Home's `/boot` progress bar.
  - Eliminated the `AdwNavigationSplitView` overflow (`1207 px` requested inside `1100 px` → `570 px` max across all 7 tabs) that clipped the right-side headerbar/close button and view edges.
- **Completion Popups, Polkit Session Caching & Auto-Notifications (`assets/org.ulum.pkexec.policy`, `src/ulum/cli/app.py`, `src/ulum/gui/window.py`)**:
  - Updated `org.ulum.pkexec.policy` `<allow_active>` from `auth_admin` to `auth_admin_keep` (keeping `allow_any` and `allow_inactive` strict `auth_admin`), eliminating repeated password prompts across APT, Flatpak, Snap, cleanup, and Doctor commands during a single desktop maintenance session.
  - Fixed `run_operation_stream()` to detect failed `ExecutionResult` / `(source, ExecutionResult)` lists (not only raised exceptions) and cancellations (`exit_code == 130`): auto-closes the drawer on success/cancel, and keeps it open with `Live Output Log` expanded on error.
  - Added clear `Adw.AlertDialog` completion popups for `Security Only`, `Update Selected`, `Update All`, `Uninstall`/`Complete Uninstall`, `Clean Orphans & Cache`, `Clean Old Kernels`, and Doctor repair actions; cancellations now show a calm toast instead of an error dialog, and Doctor repair errors are surfaced instead of falsely claiming repositories are healthy.
  - Added silent zero-password startup update checks (`_auto_check_updates_async()`) with desktop notifications (`Gio.Notification` / `notify-send`) when fresh updates are detected, plus a **Daily Background Update Check** `Adw.SwitchRow` in Settings wired to `ulum schedule`.
  - Hardened `ulum schedule --install` systemd unit command to guard missing `notify-send`, default empty counts (`COUNT=${COUNT:-0}`), and include security update counts.
- Expanded test suite to **152/152 passing tests** (added `tests/unit/test_ux_polkit_and_notifications.py`, `test_gui_all_views_and_drawer_fit_without_horizontal_overflow` in `tests/unit/test_gui.py`, `tests/unit/test_audit_fixes_9_to_18.py`, `tests/unit/test_uninstall_and_db_fixes.py`, `tests/unit/test_v070_features.py`, `tests/unit/test_system_cleanup.py`, and `tests/unit/test_review_regressions.py`).

---

## [0.6.2] - 2026-12-21

### 🐞 Fixed

- **Missing Sidebar & Window Text on Legacy NVIDIA Drivers (`src/ulum/gui/window.py`)**: Added `_configure_gsk_renderer()` before GTK4 imports to automatically set `GSK_RENDERER=gl` when unset on proprietary NVIDIA drivers `< 500` (e.g. `470.256.02` on GeForce GT 710). Fixes the GTK 4.14 `GskNglRenderer` bug where text glyphs across the sidebar, headers, cards, and buttons were invisible on initial paint until hovering the pointer. Respects explicit `GSK_RENDERER` overrides and leaves newer/non-NVIDIA drivers untouched (**5/5** GUI tests passing in `tests/unit/test_gui.py`).

---

## [0.6.1] - 2026-12-21

### ⚡ GTK4 Startup & List Performance Fix

- **Eliminated Eager Tooltip Binding (`src/ulum/gui/window.py`)**: Removed `lbl.set_tooltip_text(val)` from `_make_text_column`'s `on_bind` handler, which previously triggered synchronous `select.poll` overhead on every cell bind across `Gtk.ColumnView`. On real X11 display `:0` (`2,382` apps, `77` leftovers, `50` history rows):
  - `MainWindow.__init__`: **4,865.8 ms → 299.3 ms** (~16× faster)
  - `reload_installed_data`: **2,896.2 ms → 140.1 ms** (~21× faster)
  - `reload_leftovers_from_db`: **987.9 ms → 38.6 ms** (~26× faster)
  - `reload_history_data`: **572.4 ms → 23.9 ms** (~24× faster)
- **Batched `Gio.ListStore.splice()` Updates (`src/ulum/gui/window.py`)**: Replaced `remove_all()` + per-row `append()` loops (and redundant post-load `filter.changed()` calls) with single `splice()` calls in `reload_updates_data`, `reload_installed_data`, `reload_leftovers_from_db`, and `reload_history_data`.
- **Minimum Window Size (`src/ulum/gui/window.py`)**: Added `self.set_size_request(360, 294)` to `MainWindow.__init__`, eliminating repeated `Adwaita-WARNING` messages when switching views with `Adw.Breakpoint`.
- **Regression Tests (`tests/unit/test_gui.py`)**: Added `test_column_bind_avoids_eager_tooltip_text` and asserted `win.get_size_request() == (360, 294)` (**107/107 passing**).

---

## [0.6.0] - 2026-12-21

### 🎨 GTK4 + Libadwaita 1.5 Redesign & Clean Cutover (Phase 3)

- **Modular Native GTK4 + Libadwaita 1.5 Architecture (`src/ulum/gui/`)**:
  - Split the monolithic 1,658-line GTK3 `window.py` into focused modules: `health.py` (pure-Python `calculate_health_score` with zero GTK import), `models.py` (`GObject.Object` list models for `Gio.ListStore`), `dialogs.py` (async `Adw.AlertDialog` / `Adw.Dialog` helpers replacing blocking `dialog.run()`), `drawer.py` (collapsible `OperationDrawer`), and `window.py` (`UlumApplication` + `MainWindow`).
  - Rebuilt the desktop shell with `Adw.Application`, `Adw.ApplicationWindow`, `Adw.NavigationSplitView` (7 sidebar views with live update and verified leftover badges), responsive `Adw.Breakpoint` (`max-width: 720sp`), `Adw.ViewStack`, and `Adw.ToastOverlay` non-blocking feedback pills.
  - Migrated tables from `Gtk.TreeView`/`Gtk.ListStore` to `Gtk.ColumnView`/`Gio.ListStore`/`Gtk.CustomFilter`/`Gtk.SingleSelection` with `Gtk.DropDown` source and urgency filters.
  - Upgraded Home, Diagnostics, and Settings to native `Adw.PreferencesPage` / `Adw.PreferencesGroup` / `Adw.ActionRow` / `Adw.SwitchRow` widgets with `set_use_markup(False)` on dynamic text for Pango markup safety.
  - Persisted Settings package source toggles (`APT`, `Flatpak`, `Snap`, `AppImage`) directly to `config.toml` via atomic `save_config()`.
  - Kept the Phase 2 collapsible **Live Operation Drawer** (`Gtk.Revealer`, pulsing `Gtk.ProgressBar`, expandable monospace output log, **Cancel**/**Dismiss**) and unprivileged `pkexec /usr/bin/ulum-helper` workflow intact, avoiding 1.6-only Libadwaita APIs so Ubuntu 24.04 and Linux Mint 22 (`libadwaita 1.5`) are supported out of the box.
- **Clean Cutover & Packaging (`scripts/build_deb.sh`, `.github/workflows/release.yml`, `tests/unit/test_gui.py`)**:
  - Removed legacy `WebDashboardWindow`, `src/ulum/gui/server.py`, `src/ulum/gui/web/index.html`, and `tests/unit/test_server.py` (eliminating unused HTTP API surface and the heavy WebKit2 dependency).
  - Updated Debian package dependencies and release CI workflow from `gir1.2-gtk-3.0` / `gir1.2-webkit2-4.1` to `gir1.2-gtk-4.0` / `gir1.2-adw-1`, and removed the `|| pytest -v` fallback in CI so failures surface reliably.
  - Decoupled pure-Python `calculate_health_score` tests from GTK display availability and updated GUI initialization tests for GTK4 + Libadwaita (`split_view`, `view_stack`, `toast_overlay`, `upd_urgency_dropdown`, `upd_source_dropdown`, `op_revealer`).

---

## [0.5.0] - 2026-12-21

### 🚀 Streaming Progress, Unprivileged GUI Helper, Schema v3 & Rollback (Phase 2)

- **Real-Time Streaming & Cancellation (`src/ulum/utils/process.py`, adapters, `KernelCleaner`, `Orchestrator`)**:
  - Extracted shared `_prepare_cmd_and_env()` and added `run_cmd_stream()` with `selectors`-based non-blocking line streaming, timeout handling, and clean `threading.Event` cancellation (`SIGTERM` → `SIGKILL`).
  - Added optional `on_line` and `cancel_event` plumbing to `AptAdapter`, `FlatpakAdapter`, `SnapAdapter`, `KernelCleaner`, `SelfUpdater`, and `Orchestrator.execute_updates()`.
  - Added a non-blocking collapsible **Live Operation Drawer** in `MainWindow` (`Gtk.Revealer`, pulsing progress bar, expandable monospace output log, **Cancel** and **Dismiss** buttons) replacing full-window freezes during updates, kernel purges, self-updates, and rollbacks.
- **Unprivileged GUI + Narrow PolicyKit Helper (`src/ulum/utils/helper.py`, `scripts/build_deb.sh`, `run_gui.sh`, `assets/org.ulum.pkexec.policy`, `cli/app.py`)**:
  - Added strict allow-listed `/usr/bin/ulum-helper` validating actions, package tokens, kernel-only regexes, and non-symlinked `.deb` files (rejects unknown actions and flag injection with exit code `2`).
  - Removed forced root launch and `xhost +SI:localuser:root` from `ulum-gui`, `run_gui.sh`, and `ulum gui`; updated Polkit policy to authorize only `/usr/bin/ulum-helper`.
- **Schema v3 Scope-Aware Updates (`src/ulum/db/migrations.py`, `src/ulum/db/repository.py`, `src/ulum/doctor/health.py`)**:
  - Migrated `updates` table to `v3` with `source_scope` and `UNIQUE(source, source_scope, package_id)` plus scope-aware joins/deletes and `idx_updates_source_scope`.
  - Updated `Orchestrator` cache reconstruction, CLI `list --updates`, Doctor schema version check (`< 3`), and GTK Settings label.
- **Real Rollback `.deb` Archiving (`src/ulum/utils/self_update.py`, `cli/app.py`, `gui/window.py`)**:
  - Added `archive_current_package()` (via `dpkg-repack`, retaining the 3 newest archives), `list_rollback_packages()`, and validated `rollback_to_package()` (rejects symlinks and paths outside rollback directory).
  - Wired rollback execution into `ulum self-update --rollback` and the GTK **Restore Previous Rollback** button.
  - Expanded test suite to **106/106 passing tests** (added `tests/unit/test_process_and_helper.py`, `test_updates_dual_scope_and_v2_to_v3_migration`, and drawer assertions).

### ⚡ Performance Quick Wins & Helper Consolidation (Phase 1)

- **Shared Filesystem & Byte-Size Utilities (`src/ulum/utils/fs.py`)**:
  - Added `parse_byte_size()`, iterative symlink-safe `os.scandir()` `get_dir_size()` (re-exported by `removal/planner.py`), and `remove_cleanup_candidates()` reused across CLI `cleanup`, web API `/api/cleanup`, and GTK3 GUI `on_clean_leftovers_clicked`.
- **Single-Pass Update & Download Size Checks (`AptAdapter`, `FlatpakAdapter`, `SnapAdapter`, `Orchestrator`)**:
  - Captured `Need to get` download sizes directly during `AptAdapter.check_updates()` and skipped `dpkg-query` when zero updates are pending or cached DB records are supplied.
  - Added `download-size:f` to `FlatpakAdapter.check_updates()` `remote-ls --updates`, populating `UpdateRecord.download_size_bytes` and `_last_download_size` in a single pass.
  - Skipped `snap list` in `SnapAdapter.check_updates()` when zero updates are pending or cached DB records are provided.
  - Added `download_summary` and `get_update_download_summary(use_cached=True)` to `Orchestrator` so `ulum check` no longer runs duplicate `apt-get -s` / `flatpak remote-ls` queries, and passed DB-cached `installed_apps` into adapters when accepted.
  - Added `Orchestrator.scan_all(sources=...)` so CLI and GUI only re-scan package sources that succeeded during an update.
- **Batched Leftover Verification (`LeftoverScanner`)**:
  - Replaced N+1 `verify_state()` subprocess calls per unmatched `~/.var/app` / `~/snap` directory with one batched `list_installed()` call per active adapter, failing safe (skipping source) if live verification raises.
- **Non-Blocking GTK3 UI (`src/ulum/gui/window.py`)**:
  - Rendered cached DB data immediately on launch while running `SystemDoctor.run_all_checks()` asynchronously via `_refresh_home_async()` without locking the window (`set_sensitive(False)`).
  - Moved `KernelCleaner.plan_cleanup()` onto a background thread before showing the confirmation dialog, and guarded background `idle_add` callbacks with `_is_destroyed`.
  - Expanded test suite to **100/100 passing tests** (`tests/unit/test_fs.py` + adapter/orchestrator/leftover regression tests).

---

## [0.4.4] - 2026-12-21

### 🔒 Security & Reliability Audit Fixes

- **Local API Server & Web Dashboard (`src/ulum/gui/server.py`, `src/ulum/gui/web/index.html`)**:
  - Replaced `Origin.startswith(...)` prefix matching with strict `urlparse` hostname validation (`127.0.0.1`, `localhost`, `::1`), added `Host` header validation against DNS rebinding, switched token comparisons to `secrets.compare_digest`, added `Content-Length` validation (400/413 with 1 MB limit), and synchronized `CURRENT_OPERATION` access with a `threading.Lock`.
  - Fixed web UI self-update to forward `sha256: data.sha256` to `/api/install_self_update`, escaped diagnostics table HTML fields (`distro_name`, `distro_version`, `arch`, `kernel`), stopped double-escaping `tag_name` in `showModal`, and surfaced HTTP/API errors on uninstall and leftover cleanup actions.
- **Self-Updater (`src/ulum/utils/self_update.py`)**:
  - Restricted `apply_update` download URLs to trusted GitHub release hosts (`github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com`), switched downloads to chunked streaming with a 100 MB cap and incremental SHA256 hashing, preferred labeled `SHA256` checksums in release notes, and ensured non-empty `error_summary` on failed `apt-get` runs.
- **AppImage Integration Security (`src/ulum/adapters/appimage.py`)**:
  - Blocked path traversal in `unintegrate_appimage` by rejecting separators/`..` and verifying resolved targets stay within `desktop_dir`.
  - Escaped `%`, quotes, backslashes, `$`, `` ` ``, and stripped newlines in generated `.desktop` entries, and preserved read-bit-scoped execute permissions (`chmod`) instead of unconditionally adding world-execute.
- **APT, Flatpak & Snap Adapters (`src/ulum/adapters/apt.py`, `flatpak.py`, `snap.py`)**:
  - Prevented multi-arch bare-key `Security` urgency downgrades and arch-qualified self-rdep false positives in `AptAdapter`, added `LC_ALL=C.UTF-8` to `execute_update`/`execute_native_removal`, and filtered virtual `<...>` entries in `get_dependencies`.
  - Routed elevated `--user` Flatpak `remote-ls --updates`, download-size checks, `execute_native_removal`, `get_dependencies`, and `verify_state` through `_run_user_flatpak` to prevent root-owned cache files and missing user-scope lookups.
  - Added `LC_ALL=C.UTF-8` and stdout/exit-code fallbacks for `error_summary` across APT, Flatpak, and Snap execution paths.
- **System Doctor, Repo Doctor & Kernel Cleaner (`src/ulum/doctor/health.py`, `repos.py`, `src/ulum/removal/kernels.py`)**:
  - Fixed critical lock-detection bug where `PermissionError` (`EPERM` on alive root-owned `apt`/`dpkg` processes) was treated as a dead PID stale lock; both `check_locks` and `repair_stale_locks` now treat `EPERM` as active.
  - Ensured `check_database` always closes SQLite connections in a `finally` block.
  - Checked `run_cmd(["cp", ...])` exit codes in `AptRepoDoctor.create_backup`, `disable_broken_entry`, and `restore_all_backups`, and cleaned up temporary files in `finally`.
  - Fixed DKMS warning substring false positives in `KernelCleaner.plan_cleanup` (e.g. `6.8.0-15` matching `6.8.0-151-generic`) with boundary regex matching, sorted `kept_kernels` by version tuple, and corrected `list_kernel_packages` typing.
- **Orchestrator, CLI, GUI & Cleanup (`src/ulum/core/orchestrator.py`, `src/ulum/cli/app.py`, `src/ulum/gui/window.py`, `src/ulum/removal/*`)**:
  - Applied `excluded_packages` filtering to cached update results, returned explicit failed `ExecutionResult`s when targeting unknown/unavailable sources, and recorded removals in `operation_history`.
  - Handled dangling symlinks and pruned missing paths in `RemovalExecutor`, CLI `cleanup`, server `/api/cleanup`, and GUI `on_clean_leftovers_clicked`; fixed `get_dir_size` symlink handling (`follow_symlinks=False`).
  - Fixed `schedule_cmd` systemd quoting (`"$1"` + `%` escaping) and checked `systemctl --user` activation status; returned non-zero CLI exit codes on `cleanup --kernels` and `self-update` failures; logged post-update sync warnings.
  - Escaped Pango markup in GTK settings/version labels, reused `is_security_only()`, reused `DoctorReport` in `reload_home_data`, moved `on_inspect_deps_clicked` off the UI thread, guarded radio toggle double-reloads, surfaced leftover deletion failures, and replaced the placeholder rollback completion dialog with honest instructions.
  - Updated `assets/org.ulum.pkexec.policy` `<vendor_url>` to `https://github.com/Akai-Abd/ulum`.
  - Expanded test suite to **91/91 passing tests**.

---

## [0.4.3] - 2026-12-03

### 🔄 Update Completeness & Zero-Miss Pipeline Fixes

- **APT Multi-Arch & Dependency-Aware Upgrades (`AptAdapter`)**:
  - Indexed installed packages via `${binary:Package}` so multi-arch packages (e.g., `:i386` alongside `:amd64`) preserve identity and `-security` urgency tags.
  - Removed `--only-upgrade` from targeted `apt-get install -y` so kernel and library security updates can pull in required new dependency packages.
  - Added automatic `apt-get update` before bulk `dist-upgrade`, explicit error propagation on failed `apt-get -s dist-upgrade` checks, `LC_ALL=C.UTF-8` output normalization, and 30-minute execution timeouts.
- **Flatpak User-Scope & Multi-Branch Support (`FlatpakAdapter`)**:
  - Queried both `--system` and `--user` Flatpak remotes for pending updates, appstream refresh, and download sizes.
  - Forwarded `FLATPAK_USER_DIR` and executed `--user` updates as the desktop user via `runuser` when elevated (`pkexec`/`sudo`).
  - Disambiguated `//stable` targets when multiple branches (e.g., `stable` and `master`) are co-installed, added `--noninteractive`, and propagated `remote-ls` errors explicitly.
- **Snap, Orchestrator & Sync Accuracy (`SnapAdapter`, `Orchestrator`, `Repository`, CLI/GUI)**:
  - Propagated `snap refresh --list` errors instead of silently reporting zero updates, and increased Snap execution timeout to 1800s.
  - Prevented `--source`-filtered or partially failed checks from poisoning the 1-hour SQLite cache, auto-refreshed empty DBs on `--security-only`, and honored `excluded_packages` during bulk upgrades.
  - Added post-update inventory/update re-sync in CLI (`ulum update`) and GTK3 GUI, `GROUP BY u.id` deduplication in `Repository.get_updates`, and explicit Linux Mint `22.3` support in `SUPPORTED_DISTROS`.
  - Expanded test suite to **83/83 passing tests**.

---

## [0.4.2] - 2026-12-03

### 📦 Flatpak Runtime Support & Branch Disambiguation (Linux Mint Parity)

- **Comprehensive Flatpak Runtime Tracking (`FlatpakAdapter.list_installed`)**:
  - Removed `--app` filter from `flatpak list`, indexing both standalone applications and shared platform runtimes (GNOME Application Platform, Freedesktop SDK, Mesa, codecs).
  - Implemented branch-qualified identifiers (`package_id//branch`) for non-stable branches to support concurrent parallel installations (e.g. GNOME 50 and GNOME 51) without database unique constraint collisions.
  - Automatically falls back to branch and active OSTree commit hash when semantic version metadata is empty.
- **Runtime Update Discovery (`FlatpakAdapter.check_updates`)**:
  - Enhanced `flatpak remote-ls --updates` parsing with `branch:f` and `commit:f` columns, resolving upstream platform updates even when `version` is absent.
  - Enables full parity with the default Linux Mint Update Manager (`mintupdate`).
- **Orchestrator Source Filtering & Execution (`Orchestrator`)**:
  - Ensured explicit `--source <name>` queries and targeted `execute_updates` always execute on available host adapters even if excluded from general config.
  - Prevented `--security-only` with non-security explicit targets from falling through to a full bulk upgrade, and keyed cached update lookups by `(source, package_id)`.

### 🛡️ Security, Reliability & Audit Fixes

- **Mandatory Self-Update Integrity (`SelfUpdater`, CLI, GUI, Server)**:
  - Enforced `require_sha256=True` across CLI `ulum self-update`, GUI Settings upgrades, and `/api/install_self_update`.
  - Automated full changelog and `.deb` SHA256 generation in GitHub Actions release notes (`.github/workflows/release.yml`).
- **Kernel & Boot Safety (`KernelCleaner`, `SystemDoctor`)**:
  - Selected fallback kernels strictly from installed `linux-image-*` releases rather than header-only packages, tightened release prefix matching, added explicit `safety_error` messages for 2-kernel guard rejections, and fixed `check_boot_health` kernel image counting.
- **Repository Repair & Recovery (`AptRepoDoctor`, `SystemDoctor`)**:
  - Prevented multi-entry repo fixes in the same file from overwriting backups, fixed fallback backup restore target paths, added full stanza commenting for DEB822 `.sources` files, and checked subprocess exit codes in `repair_stale_locks`.
- **Adapters, Leftovers & `pkexec` Elevation**:
  - Fixed `AppImageAdapter.integrate_appimage` missing `logger` import on backup collision, spaces in `.desktop` `Exec=` paths, and prefix/suffix stripping in `unintegrate_appimage`.
  - Fixed `LeftoverScanner` Flatpak `//branch` normalization, `AptAdapter` reverse-dependency prefix matching, `run_cmd` environment forwarding under `sudo`/`pkexec`, TOML escaping in `save_config`, `shlex.quote` in `ulum schedule`, and `get_user_home()` resolution under `pkexec`/`sudo`.
- **Native GTK3 GUI Fixes (`src/ulum/gui/window.py`, `dialogs.py`)**:
  - Fixed `on_clean_kernels_clicked` plan keys, `on_integrate_appimages_clicked` adapter call, `estimated_size` and `target_id` DB column lookups, `on_update_security_only_clicked` / `on_check_self_clicked` error reporting, background leftover cleanup, Pango markup escaping, and thread completion ordering.
  - Expanded test suite to **78/78 passing tests**.

---

## [0.4.1] - 2026-11-23

### 🎨 GTK3 Dashboard Visual Overhaul & Interactive Navigation

- **Lightweight CSS Provider & Modern Card Styling (`_init_styles`)**:
  - Injected theme-respecting CSS provider with `.dashboard-card` container styles using GTK theme palette variables (`@theme_bg_color`, `@borders`), providing rounded corners (`border-radius: 8px`), subtle contrast backgrounds, and clean padding without third-party themes.
  - Seamlessly adapts to host dark and light themes across GNOME, Linux Mint (Cinnamon), XFCE, and KDE Plasma.
- **Hero Health Score Widget & Native `Gtk.LevelBar`**:
  - Replaced plain text health score label with prominent hero typography (`<span size='24000'>`) and quantitative status chip badges (`Optimal`, `Attention Needed`, `Critical`).
  - Added native `Gtk.LevelBar` displaying dynamic level offsets (Green > 85, Yellow 60–84, Red < 60) for instant health evaluation at a glance.
- **Interactive Urgency Metric Pills**:
  - Replaced static text summary with clickable pill badges (`🛡️ Security`, `⚠️ Critical`, `✨ Feature`, `📦 Other`) on the Home dashboard.
  - Clicking any urgency pill immediately jumps to the **Updates** tab (`_filter_updates_to`) and automatically activates that urgency filter in the list.
- **Visual `/boot` Storage Gauge (`Gtk.ProgressBar`)**:
  - Added visual progress bar showing exact megabytes used vs. total capacity (`MB / MB used (%) — MB free`).
  - Automatically highlights the "Clean Old Kernels" button with `.destructive-action` when `/boot` free space drops below the 100 MB critical threshold.
- **Dedicated Urgency Filtering in Updates View**:
  - Added an urgency dropdown filter (`Gtk.ComboBoxText`) connected to `Gtk.TreeModelFilter` in the Updates toolbar.
- **In-App Manual Upgrade Button**:
  - Added dedicated "Upgrade Application" / "Upgrade to vX.X.X" button in the Settings view (`self.btn_upgrade_self`).
  - Automatically enables and highlights with `suggested-action` styling when a newer release is discovered on GitHub.
  - Automatically prompts for immediate upgrade confirmation when checking releases, executing background package download, SHA256 checksum verification, and reinstall via `SelfUpdater.apply_update`.
- **FreeDesktop Symbolic System Icons**:
  - Added standard symbolic desktop icons across all 7 notebook view tabs (`go-home-symbolic`, `software-update-available-symbolic`, `system-software-install-symbolic`, `user-trash-symbolic`, `dialog-information-symbolic`, `document-open-recent-symbolic`, `emblem-system-symbolic`), card titles, and header buttons.

### 🐞 Fixes & Reliability

- **Dynamic Versioning & SelfUpdater Sync**:
  - Replaced hardcoded version strings in `SystemDoctor.check_version_and_updates` and GUI Settings with dynamic package version `__version__`.
  - Fixed candidate query to call `Repository.get_cleanup_candidates()` on the Home dashboard.
  - Fixed `test_cli_doctor` test assertion to match case-normalized diagnostic outputs.
  - Maintained 100% test suite pass rate (69/69 passed).

---

## [0.4.0] - 2026-11-23

### 🖥️ Native Desktop GUI Modernization (v0.4.0 Step 5)

- **Native GTK Desktop Application (`src/ulum/gui/window.py`)**:
  - Replaced the embedded WebKit2 browser and local HTTP server architecture with an instant, native GTK desktop interface, removing browser engine startup overhead and eliminating X11/DMABUF driver instability.
  - Implemented 7 structured views matching PRD §6.4: Home (Bento Dashboard), Updates, Installed Software, Leftovers & Cleanup, Diagnostics (Doctor), History, and Settings & About.
  - Added lightweight GTK CSS provider injecting `.dashboard-card` visuals using system theme colors (`@theme_bg_color`, `@theme_fg_color`, `@borders`) ensuring seamless dark and light mode blending across Linux Mint, GNOME, XFCE, and KDE.
  - Integrated FreeDesktop symbolic icons across card headers, action buttons, and notebook view tab labels without extra asset files.
- **Bento Home Dashboard & Transparent Health Score Engine (`calculate_health_score`)**:
  - Quantitative 0-100 Health Score starting at 100 with itemized, visible deductions per PRD §6.3:
    - Pending Security updates (-5 pts each, max -30)
    - Pending Critical updates (-4 pts each, max -20)
    - Repository health issues and 404 dead PPAs (-10 to -20 pts)
    - `/boot` partition storage pressure (-10 pts)
    - Stale package manager locks (-10 pts)
    - Unscanned inventory older than 24h (-10 pts)
    - Verified cleanup leftovers exceeding 1 GB (-5 pts)
  - Hero Health Score widget displaying large typography, prominent status badge (`Optimal`, `Attention Needed`, `Critical`), and a native `Gtk.LevelBar` with green (>85), yellow (60-84), and red (<60) offsets.
  - Interactive urgency metric pills (`🛡️ Security`, `⚠️ Critical`, `✨ Feature`, `📦 Other`) providing 1-click jump and automated filtering in the Updates view.
  - Dedicated urgency filter dropdown in the Updates view (`Gtk.TreeModelFilter`).
  - Visual `/boot` partition storage gauge (`Gtk.ProgressBar`) showing consumed vs. total capacity and highlighting kernel cleanup with `.destructive-action` when free space < 100 MB.
  - 1-click quick action buttons: "Update Security Only", "Clean Old Kernels", "Fix 404 Repos", and "Review Leftovers".
- **Integrated Diagnostics & Settings**:
  - Live 8-point checklist view in the Diagnostics tab with 1-click PPA repair, repo backup restoration, and stale lock clearing.
  - Self-updater control card in Settings with release notes inspection and rollback execution.

### 🩺 Unified Health Doctor CLI & Health Model v2 (v0.4.0 Step 4)

- **Comprehensive 8-Point Health Checklist (`src/ulum/doctor/health.py`)**:
  - Implemented `SystemDoctor` executing the complete PRD §12 diagnostic checklist in strict sequence:
    1. Distribution, kernel, and architecture detection with supported platform verification.
    2. Package manager availability (APT, Flatpak, Snap, AppImage).
    3. Repository health (active source counting, syntax validation, and disabled entry tracking).
    4. `/boot` storage health and kernel counting (critical alert if < 100 MB, warning if < 250 MB).
    5. Database integrity, schema version (v2 migration status), and storage access.
    6. Package manager lock inspection (`/var/lib/dpkg/lock-frontend`, `/var/lib/apt/lists/lock`, etc.) checking active holding processes vs. defunct/dead PIDs.
    7. Inventory scan freshness (warns if scan is older than 24 hours or uninitialized).
    8. ULUM version and online self-update check.
- **Machine-Readable JSON Diagnostics (`ulum doctor --json`)**:
  - Emits clean, parseable JSON containing all 8 check details, timestamps, overall status (`healthy`, `degraded`, `failed`), failing checks list, and exit code.
  - Returns standard exit codes: Exit 0 for healthy or degraded (warnings), Exit 1 for failed checks, Exit 2 for fatal/missing input.
- **Automated Stale Lock Repair (`ulum doctor --fix`)**:
  - Safely discovers and removes stale lock files where the holding PID is defunct/dead without disturbing actively running package manager processes.
  - Triggers `dpkg --configure -a` and `apt-get install -f -y` to repair interrupted package states.

### 🛡️ P0 Safety Hardening for Carried-Forward Modules (v0.4.0 Step 3)

- **AptRepoDoctor Automatic Backups & Restoration (`src/ulum/doctor/repos.py`)**:
  - Automatically creates a timestamped pre-modification backup file (`<path>.ulum-backup-<timestamp>`) before modifying any APT repo or sources file.
  - Enforces strict target path allow-listing: edits are restricted to verified sources list files under `/etc/apt/sources.list` or `/etc/apt/sources.list.d/`.
  - Added `restore_all_backups()` and corresponding CLI flag `ulum doctor --restore-repos` to restore all modified repo configurations from their latest backups in one operation.
- **KernelCleaner Safety & Boot Integrity Guards (`src/ulum/removal/kernels.py`)**:
  - Running Kernel Guard: Inspects `uname -r` and strictly refuses deletion of any package matching the running kernel.
  - 2-Kernel Minimum Rule: Aborts kernel purges if the cleanup plan leaves fewer than 2 installed kernels (active running kernel + newest fallback kernel).
  - Third-Party Driver Safety: Detects compiled DKMS modules in `/var/lib/dkms` and warns users of potential driver recompilation/breakage before purging headers.
  - Snapshot Protection: Detects Timeshift and Snapper (`detect_snapshot_tool()`) and prompts/logs pre-cleanup system snapshot recommendations.
  - Emergency Recovery Guidance: Emits explicit recovery instructions ("Do NOT reboot until fixed: run `sudo apt --fix-broken install`") upon any partial or failed kernel purge.
- **SelfUpdater Cryptographic Verification & Rollback (`src/ulum/utils/self_update.py`)**:
  - Mandatory SHA256 checksum verification (`apply_update(expected_sha256=...)`) before applying or installing release binaries/packages.
  - Rollback Preservation: Preserves previous running executable in `~/.local/share/ulum/rollback/` prior to binary replacement.
  - Post-Install Launch Verification: Performs a smoke test (`ulum --version`) following installation; rolls back automatically if verification fails.
- **AppImage Integration Collision Protection & Unintegration (`src/ulum/adapters/appimage.py`)**:
  - Collision Detection: Backs up existing `.desktop` files (`.desktop.backup`) before overwriting during desktop registration.
  - Strict Path Validation: Enforces that target files exist and possess the `.AppImage` extension.
  - Unintegration Support: Implemented `unintegrate_appimage()` and `ulum integrate --remove <id>` to cleanly deregister desktop entries and restore original backups.

### ⚡ Parallel Async Engine & Security Tagging (v0.4.0 Step 2)

- **Concurrent Async Scanner (`src/ulum/core/orchestrator.py`)**:
  - Refactored `scan_all()` and `check_updates()` to execute package manager checks concurrently across APT, Flatpak, Snap, and AppImage via `asyncio.to_thread` and `asyncio.gather`.
  - Added strict 30-second per-adapter timeouts preventing slow or stalled remotes (e.g. unreachable Flatpak hubs) from holding up system scans.
  - Failures and timeouts report with their exact error message and elapsed time; broken adapters are never silently reported as 0 updates.
  - Implemented 1-hour inventory cache TTL with age reporting in CLI and GUI.
- **APT Security Origin Tagging (`src/ulum/adapters/apt.py`)**:
  - Implemented `parse_apt_upgradable_line()` parsing the origin pocket in `apt list --upgradable`.
  - Upgrades arriving from pockets ending with `-security` (e.g. `noble-security`) are automatically tagged `urgency="Security"`; non-security updates remain `"Unknown"`.
- **Security-First CLI (`ulum update --security-only`)**:
  - Added `--security-only` flag to `ulum update`, `ulum check`, and `ulum list --updates`.
  - Filters update targets strictly to Security and Critical candidates, ensuring users can patch critical vulnerabilities without performing full distribution upgrades.
  - Displays "Urgency" badge column in the CLI Available Updates table.

### 🗄️ Database Schema & Data Model Modernization (v0.4.0 Step 1)

- **Versioned SQLite Schema Migrations (`src/ulum/db/migrations.py`)**:
  - Implemented versioned migration framework using SQLite `PRAGMA user_version` (Version 2 / v0.4.0).
  - Automatically migrates existing v0.3.0 databases without data loss or manual user intervention.
- **Security Urgency Tracking on Pending Updates**:
  - Added `urgency` column (`Security`, `Critical`, `Feature`, `Optional`, `Unknown`) to the `updates` table with default value `'Unknown'`.
  - Added `UrgencyLevel` enum and `is_security_only()` predicate in `src/ulum/core/models.py`.
- **Dedicated Audit & Operation Tracking Tables**:
  - `operation_history`: Unified log tracking all operations (`update`, `remove`, `repo_fix`, `kernel_clean`, `integrate`, `self_update`, `snapshot`) with status, exit code, plan summary, backup path, snapshot ID, and timings.
  - `repo_fixes`: Detailed logging for AptRepoDoctor repository repairs, lines commented, and backup paths.
  - `kernel_cleans`: Obsolete kernel purge history, packages removed, space freed, and snapshot status.
  - `appimage_integrations`: Standalone AppImage desktop launcher registrations, backups, and status.
  - `download_estimates`: Bandwidth estimation caching per source with expiration timestamps.
  - `self_updates`: ULUM self-update log with SHA256 verification status and rollback artifact paths.
- **Repository Methods**:
  - Extended `Repository` in `src/ulum/db/repository.py` to record and query operation history, repo fixes, kernel cleans, and self-updates.
  - Updated `save_updates` and `get_updates` to store and retrieve update urgency levels.

---

## [0.3.0] - 2026-11-21

### 🚀 Major Feature Release: System Health, /boot Protection, AppImage Integration & In-App Self-Updates

- **🏥 Broken PPA & 404 Repository Auto-Repair (`ulum doctor --fix-repos` / GUI)**:
  - Added automated detection of dead, expired, or 404 repositories in `/etc/apt/sources.list` and `/etc/apt/sources.list.d/*.list` / `*.sources`.
  - Implemented safe in-place commenting of failing source lines (`# DISABLED BY ULUM (404/broken): ...`), restoring standard `apt-get update` functionality without manual terminal editing.
  - Added "Fix 404 Repos" action button in the GUI Diagnostics view and `--fix-repos` flag to the `ulum doctor` CLI command.

- **🧹 Obsolete Linux Kernel & `/boot` Partition Saver (`ulum cleanup --kernels` / GUI)**:
  - Added intelligent kernel cleanup that safeguards the active booted kernel (`uname -r`) and the newest fallback kernel, while safely identifying older orphaned kernels and residual `config-files`.
  - Accurately computes disk space savings across image, module, and header packages.
  - Implemented strict safety guards refusing deletion of any package matching the running kernel.
  - Added "Clean Old Kernels" action in the GUI Leftovers/Cleanup view and `--kernels` (`-k`) flag to the `ulum cleanup` CLI command.

- **📦 Standalone AppImage Desktop Integrator (`ulum integrate` / GUI)**:
  - Added automatic XDG desktop launcher generation in `~/.local/share/applications/*.desktop` for standalone AppImages discovered in `~/Downloads`, `~/Applications`, and `~/.local/bin`.
  - Automatically ensures executable permissions (`chmod +x`), generates clean `.desktop` metadata, and calls `update-desktop-database` to immediately display AppImages in desktop start menus and application launchers.
  - Added "Integrate AppImages" action button in the GUI Installed Applications view and new `ulum integrate` CLI command.

- **📶 Download Size Estimator & Metered Connection Warning (`ulum check` / `ulum update` / GUI)**:
  - Added pre-upgrade download size calculation for APT (`apt-get -s dist-upgrade`) and Flatpak (`flatpak remote-ls --columns=download-size`).
  - Added automatic metered connection warning badge (`⚠️ Large Download (> 1 GB)`) in the desktop dashboard and confirmation dialogs before initiating bulk updates.
  - Displays download breakdown and warnings in CLI `ulum check` and `ulum update`.

- **🔄 In-App Self-Update Checker in Settings Dashboard (`ulum self-update` / GUI)**:
  - Added dedicated "ULUM Application Updates" card in the GUI Settings Dashboard with a "Check for Updates" button (`#btn-check-app-update`).
  - Queries GitHub Releases API with automated version comparison and changelog preview.
  - Provides a one-click "Upgrade Now" action that downloads the latest `.deb` package and upgrades ULUM directly in-app.
  - Added `ulum self-update` and `ulum self-update --check` CLI commands.

---

## [0.2.2] - 2026-11-20

### 🛡️ Production Hardening & Full Audit Remediation

- **🔒 Security & Remote Access Hardening**:
  - Eliminated remote cross-origin access and CSRF attack vectors on the local GUI server by removing the CORS wildcard (`*`), rejecting non-local Origin headers with HTTP 403, and requiring session authentication tokens (`X-ULUM-Token`) on all mutating endpoints.
  - Remediated stored Cross-Site Scripting (XSS) in the WebKit dashboard by replacing raw HTML string interpolations and inline `onclick` attributes with secure DOM element creation and event listeners.

- **🐞 Core Reliability & Safety**:
  - Fixed silent uninstallation failure on AppImages lacking cached locations by dynamically updating the application record with the resolved binary path and reading fallback targets from native commands.
  - Fixed case-sensitivity mismatch in `RemovalPlanner` to correctly identify critical system directory warnings and flag dangerous removal plans as unsafe.
  - Ensured thread-safe SQLite operations by protecting all repository queries and transactions with a re-entrant lock (`threading.RLock`), preventing cursor collisions across multi-threaded web server requests.
  - Hardened automated APT updates with non-interactive flags (`DEBIAN_FRONTEND=noninteractive`, `--force-confdef`, `--force-confold`) to prevent indefinite hangs on configuration-file conflict prompts.
  - Corrected APT reverse-dependency analysis to flag package removals as unsafe whenever installed packages depend on the target.
  - Added snapshot pre-check failure gating so update operations abort safely if requested Timeshift or Snapper restore points fail to create.

- **🧹 Residual Scanner Precision & Atomic Persistence**:
  - Refined leftover scanner prefix matching with strict word boundary delimiters (`-`, `_`), preventing installed utilities (e.g., `git`, `ed`, `code`) from falsely suppressing uninstalled application cleanup detection.
  - Implemented atomic crash-safe file writes with temporary files and `fsync` for `config.toml` persistence.
  - Synchronized pending updates state upon successful upgrades, immediately clearing installed packages from the pending queue.
  - Replaced row-by-row insertion loops in `save_updates` and `save_cleanup_candidates` with high-throughput batch `executemany` operations.
  - Deduplicated directory size calculations during removal planning.

- **🖥️ Desktop & CLI Usability**:
  - Added AppImage support to the native GTK fallback window's source filter.
  - Added platform guards to `ulum doctor --fix` to verify Debian/APT binary availability before attempting recovery.

---

## [0.2.1] - 2026-11-20

### 🛡️ Quality Audit & Performance Fixes

- **Database Performance & Safe Pruning**:
  - Replaced individual row insertion loops in `save_applications` with high-throughput batch `executemany` operations.
  - Eliminated parameter overflow risk (`too many SQL variables`) on large APT inventories by replacing unbounded `DELETE ... NOT IN (?, ?, ...)` queries with single-query timestamp pruning (`DELETE ... WHERE source = ? AND last_scanned_at < ?`).

- **Residual Scanner Accuracy & Desktop Safeguards**:
  - Broadened generic desktop system protection list to prevent false leftover detection in user environments (`cinnamon`, `gnome-session`, `thumbnails`, `pip`, `mesa_shader_cache`, `evolution`, `nemo`, `nautilus`, etc.).
  - Added prefix and substring matching against installed package IDs so active applications whose directory names differ slightly (e.g., `google-chrome` for `google-chrome-stable`, `libreoffice` for `libreoffice-core`) are not falsely flagged as leftovers.

- **GUI Settings Persistence**:
  - Added the AppImage toggle (`cfg-appimage`) to the desktop GUI settings panel, configuration state loader, and save handler, preventing AppImage support from being silently disabled when settings were saved from the WebKit dashboard.

- **CLI Schedule Usability**:
  - Changed default invocation of `ulum schedule` to safely query and display the active timer status instead of immediately writing systemd service and timer units without confirmation flags.

- **AppImage Discovery & Removal Robustness**:
  - Added permission and file error handling (`OSError`, `PermissionError`) when inspecting search directories.
  - Added fallback search path resolution in `build_removal_plan` when an application lacks a cached install location.
  - Included `~/.config/{package_id}` in complete removal plans for AppImages.

- **Safety Validator Hardening**:
  - Strengthened system directory blacklist validation to check child paths and parent containment against protected OS paths.

---

## [0.2.0] - 2026-11-20

### 🚀 Enhancements & New Capabilities

- **AppImage & Standalone Binary Tracking**:
  - Added dedicated `AppImageAdapter` scanning `~/Applications`, `~/.local/bin`, and custom `.desktop` files in `~/.local/share/applications/`.
  - Supports tracking version, binary paths, desktop integration, and clean uninstallation (unlinking binary and removing desktop launcher).
  - Integrated into core orchestrator and enabled by default in configuration.

- **Pre-Update System Snapshots (Timeshift & Snapper)**:
  - Added system restore snapshot hooks prior to applying system updates.
  - Automatically detects Timeshift (`timeshift --create`) or Snapper (`snapper create`) with non-interactive root escalation.
  - New `--snapshot` / `-S` flag for `ulum update` CLI command.
  - Desktop GUI update confirmation modal now includes a toggle to create a pre-update snapshot.

- **System Health Diagnostics & Automated Repair**:
  - Enhanced `ulum doctor` with an automated repair routine (`ulum doctor --fix` / `-f`).
  - Clears stale APT locks and fixes interrupted dpkg states (`dpkg --configure -a` and `apt-get install -f -y`).

- **Automated Update Checks & Desktop Notifications**:
  - New `ulum schedule` command managing systemd user services (`ulum-check.service` and `ulum-check.timer`).
  - Periodically checks for updates in the background and delivers native desktop notifications via `notify-send`.
  - Provides `--install`, `--uninstall`, and `--status` flags.

- **Non-blocking Desktop GUI Concurrency**:
  - Converted internal GUI HTTP server to `ThreadedTCPServer` with thread-safe tracking of current operations (`CURRENT_OPERATION`).
  - Introduced `/api/progress` endpoint so long-running operations (such as system updates or snapshots) never block the UI thread.
  - Added snapshot checkbox to desktop GUI update modal.

- **Residual Scanner Refinement**:
  - Expanded leftover directory discovery in `~/.config` and `~/.cache` to match dotless folder patterns.
  - Added generic desktop folder protection list (`dconf`, `gtk-3.0`, `pulse`, `systemd`, `mime`, etc.) to prevent accidental removal of shared environment configurations.
  - Guarded Flatpak and Snap removal item generation to prevent false data loss warnings during standard uninstalls.

- **Native Debian Packaging & CI/CD**:
  - Added `scripts/build_deb.sh` to package ULUM directly into standard Debian `.deb` packages with binary launchers and `.desktop` integration.
  - Added GitHub Actions release workflow (`.github/workflows/release.yml`) for automated testing and `.deb` asset generation on tagged releases.

---

## [0.1.0] - 2026-11-20

### 🌟 Initial Release Highlights

Welcome to the initial release of **ULUM (Universal Linux Update Manager)** — a package management coordinator and safe uninstaller for Linux that unifies APT, Flatpak, and Snap into one CLI and desktop GUI.

### ✨ Features & Capabilities

- **Unified Package Management**:
  - Multi-source scanning and indexing across system packages (**APT**), sandboxed runtimes (**Flatpak**), and containerized applications (**Snap**).
  - Bulk and selective update checking (`ulum check`) and execution (`ulum update`).
  - Native dependency and reverse-dependency inspection (`ulum dependencies`).

- **Safe Uninstallation & Residual Cleanup**:
  - Dual uninstallation modes: standard native removal and complete uninstallation (`--complete` / purge config & data).
  - Residual leftover scanner detecting orphaned user directories in `~/.var/app`, `~/snap`, `~/.config`, and `~/.cache`.
  - Dry-run simulation mode (`--dry-run`) across updates and removals to preview exact native commands and freed disk space.

- **Desktop Graphical Interface**:
  - Dark-mode glassmorphic dashboard built on GTK3 and embedded WebKit2 (with automatic fallback to native GTK controls).
  - Real-time updates tab with one-click individual or bulk upgrades.
  - Installed applications browser with instant search, source filtering, and dependency viewer.
  - Leftover manager with size breakdown and single-click or batch removal.
  - Settings panel to toggle package managers, exclude packages, and control confirmation dialogs.

- **Storage & Diagnostics**:
  - Embedded WAL-mode SQLite database tracking applications, updates, and operation history.
  - Built-in system health diagnostics (`ulum doctor`) for platform, manager availability, and permissions.

### 🛡️ Safety Safeguards

- Hardened path validation rejecting critical system directories (`/`, `/bin`, `/boot`, `/etc`, `/usr`, `/var`, etc.).
- Protected user paths shielding personal files (`~/Documents`, `~/Downloads`, `.bashrc`, etc.).
- Containment validation preventing symlink directory traversal attacks outside allowed cleanup bases.
- Verification of orphan directories against active native managers before marking as cleanup candidates.

### 🧪 Test Suite

- Comprehensive test suite with 28 unit and integration tests covering CLI commands, adapters, database repository, safety validators, execution planner, and the local GUI API server.
