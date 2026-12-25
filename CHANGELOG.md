# Changelog

All notable changes to the **ULUM (Universal Linux Update Manager)** project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

### 🔒 Security

- **Release Signing Enforcement & Root-Side Helper Verification (`.github/workflows/release.yml`, `scripts/build_deb.sh`, `src/ulum/utils/helper.py`, `src/ulum/utils/self_update.py`)**: Required `RELEASE_SIGNING_KEY` and `ULUM_REQUIRE_RELEASE_PUBKEY=1` (plus `fail_on_unmatched_files: true`) on stable tag releases; warned when `assets/release.pub` is missing during local builds; verified detached Ed25519 `.sig` files inside `ulum-helper deb-install` (gating `--allow-downgrades` to the user rollback dir unless signed) whenever `/usr/share/ulum/release.pub` is bundled; capped GitHub release API JSON responses at 4 MB.
- **`repo-copy` APT Source Hardening (`src/ulum/utils/helper.py`)**: Removed `file:`, `copy:`, and `ftp:` URI schemes from `repo-copy` (retaining `mirror+file:` for Ubuntu mirrors) and rejected insecure `trusted`, `allow-insecure`, `allow-weak`, and `allow-downgrade-to-insecure` values (`yes`/`true`) in both DEB822 `.sources` and legacy `.list` entries.
- **`sudo -n` Helper Routing (`src/ulum/utils/process.py`)**: Routed mapped privileged commands through `/usr/bin/ulum-helper` under `sudo` as well as `pkexec`, preserving lock-liveness checks (`fuser`), atomic `repo-copy`, and `.deb` staging guards.
- **Webhook SSRF & Alert Deduplication (`src/ulum/core/automation.py`)**: Blocked link-local (`169.254.0.0/16`, `fe80::/10`) and unspecified IPs plus DNS resolution to blocked addresses on webhooks and redirects (unless `ULUM_ALLOW_LOOPBACK_WEBHOOK=1`); added SQLite `last_background_alert_fp` deduplication to prevent repeat hourly alert spam.
- **Batch Phase-Marker State Machine (`src/ulum/core/orchestrator.py`)**: Validated `[ULUM_PHASE_DONE:<src>:<rc>]` against the currently active phase so package output cannot spoof completion for another source.

### 🔧 Fixed

- **Unattended Background Refresh (`src/ulum/core/automation.py`, `src/ulum/core/orchestrator.py`, `src/ulum/adapters/apt.py`, `src/ulum/adapters/fwupd.py`)**: Added `allow_root_refresh` gating so `ulum background-run` skips `apt-get update` and `fwupdmgr refresh --force` when non-interactive root is unavailable (avoiding Polkit prompts and timer failures), and surfaced refresh failures via `last_notice`.
- **Cross-Process Locking & History Pruning (`src/ulum/core/automation.py`, `src/ulum/cli/app.py`, `src/ulum/core/orchestrator.py`, `src/ulum/db/repository.py`)**: Wired `OperationLock` into `run_background_cycle()` and `ulum update`, wired `Repository.prune_history(max_rows=1000)` into `run_background_cycle()` and `scan_all()`, and included `download_estimates` in `_HISTORY_TABLES`.
- **AppImage Unverified Checksum Visibility (`src/ulum/adapters/appimage_update.py`)**: Added `checksum_verified` to `ResolvedAppImageUpdate`, tagged missing-hash updates with `[unverified checksum]`, added `require_sha256` option to `atomic_replace_appimage()`, and emitted an explicit warning on unverified swaps.
- **Streaming Process Cleanup & Buffer Cap (`src/ulum/utils/process.py`)**: Spawned streaming subprocesses in a new POSIX session (`start_new_session=True`), terminated process groups on cancel/timeout, replaced blocking `readline()`/`readlines()` with non-blocking chunk reads handling `\r` progress lines, and capped retained stdout at 4 MB.
- **GUI Cadence Sync & Leftover Self-Protection (`src/ulum/gui/views/settings.py`, `src/ulum/gui/window.py`, `src/ulum/removal/leftovers.py`)**: Re-rendered and reloaded `ulum-check.timer` when changing cadence while active, updated the schedule toast to match the active cadence, and protected `ulum` directories in `GENERIC_SYSTEM_DIRS` and `_LOCAL_SHARE_PROTECTED_DIRS`.
- **Pre-Release Version Ordering (`src/ulum/utils/self_update.py`, `src/ulum/adapters/appimage_update.py`)**: Added `compare_versions()` handling `dev < alpha < beta < rc < final` while preserving `parse_version_tuple()`.
- **Multi-Distro Defaults, Manifest Coverage & Cache Invalidation (`src/ulum/core/config.py`, `src/ulum/core/system.py`, `src/ulum/core/manifest.py`, `src/ulum/core/orchestrator.py`, `src/ulum/cli/app.py`)**: Stopped enabling `apt` by default on Fedora/Arch; expanded `SUPPORTED_DISTROS`/`DISTRO_TIERS` (Debian 12/13, Ubuntu 24.10–26.04, Fedora 43/44, and Debian derivatives); added `dnf`, `pacman`, and `devtools` to manifest export/diff; added RPM/Pacman DB mtime, `last_check_adapters`, and `download_summary` consistency to the update cache; added 10 MB manifest load cap, auto-scan on empty inventory for `export`/`import`, cross-distro warning on `import`, and atomic unit writes in `schedule_cmd`.
- **Adapter & Repository Bugs (`src/ulum/adapters/apt.py`, `src/ulum/adapters/pacman.py`, `src/ulum/adapters/devtools.py`, `src/ulum/db/repository.py`, `src/ulum/core/orchestrator.py`)**: Tightened APT `-security` origin matching, batched `apt-cache policy` phasing lookups, surfaced Pacman partial-upgrade exclusion notices, skipped `pipx`/`uv` (`supports_outdated_check = False`) during blind bulk updates, updated `update_supported`/`remove_supported` on SQLite upsert conflict, prevented ambiguous dual-scope Flatpak `delete_update` wipes, and handled invalid source prefixes cleanly in `plan_removal()`.
- **Config Validation, Redaction, XDG & Tray Lifecycle (`src/ulum/core/config.py`, `src/ulum/core/manifest.py`, `src/ulum/removal/safety.py`, `src/ulum/gui/tray.py`, `.github/workflows/ci.yml`)**: Type-validated `config.toml` list fields and warned on world-readable `webhook_url` configs; avoided corrupting words on short usernames/hostnames and redacted inline URL credentials in `redact_manifest()`; honored `XDG_*_HOME` in `SafetyValidator`; added `org.ulum.Tray` single-instance guard, `NameOwnerChanged` watcher re-registration, and routed tray **Check Now** to `ulum background-run`; added Polkit XML validation and `compileall` checks in CI.

---

## [1.1.0] - 2026-12-25

### ✨ Added

- **AppImage ELF `.upd_info` Parser, GitHub Release Updates & Atomic Swap (`src/ulum/adapters/appimage_update.py`, `src/ulum/adapters/appimage.py`, `src/ulum/core/config.py`)**: Added bounded ELF64 `.upd_info` section parsing (`read_upd_info()`, `parse_upd_info()` with tag validation), optional `[appimage_sources]` config table in `config.toml`, GitHub release checking (reporting unsupported delta when `zsync2` is absent), HTTPS host allow-listing, `\x7fELF` magic and `250 MB` size-cap checks, SHA256 verification (skipping generic fallback hashes for multi-asset releases), and atomic swaps with `.bak` backup and `.desktop` `Exec=` updates (preserving the working binary and launcher on failure).
- **Background Automation Engine, Download Pre-Staging & HTTPS Webhooks (`src/ulum/core/automation.py`, `src/ulum/core/config.py`, `src/ulum/cli/app.py`, `src/ulum/utils/helper.py`)**: Added `AutomationConfig` (`cadence`, `quiet_hours`, `prestage_downloads`, `webhook_url`), `ulum background-run [--json]`, `render_systemd_units()`, `is_in_quiet_hours()` (midnight wrap-around; security updates, reboot alerts, and errors bypass quiet hours), download pre-staging (`apt-prestage` via `ulum-helper` + Flatpak download-only; skipped on metered connections and without non-interactive root for APT; never installs unattended), and HTTPS-only webhooks (`generic`/`ntfy`/`gotify` formats, redirect validation, loopback blocked unless `ULUM_ALLOW_LOOPBACK_WEBHOOK=1`, redacted URL logging). Refactored `ulum schedule --install` to invoke `ulum background-run` instead of an inline bash script.
- **Settings Automation & Manifest Export GUI (`src/ulum/gui/views/settings.py`)**: Added the **Automation** `Adw.PreferencesGroup` (**Check Cadence** `Hourly`/`Daily`/`Weekly`, **Pre-stage Downloads**, **Quiet Hours** `HH:MM-HH:MM`, and **Webhook URL** HTTPS-only with inline validation) and the **Export Manifest / Diagnostic Bundle** `Adw.PreferencesGroup` (**Redact Personal Info** defaulting on + **Export Manifest** `Gtk.FileDialog`).
- **Portable Manifest Export / Import, Recursive Redaction & Install Helpers (`src/ulum/core/manifest.py`, `src/ulum/utils/fs.py`, `src/ulum/utils/helper.py`, `src/ulum/cli/app.py`)**: Added `build_manifest()`, `redact_manifest()` (recursive string/list/dict sanitization preserving schema keys and enum values), `diff_manifest()`, `format_manifest()` (`json`/`toml`/`md`/`csv`), `atomic_write_text()`, `ulum export`, `ulum import` (**27** total CLI commands, rejecting unsafe/flag-like tokens before executing commands), and allow-listed `ulum-helper` actions `apt-install`, `flatpak-system-install`, and `snap-install` (all disallowed inside `batch-update`).
- **Signed Ed25519 Release Verification for Self-Updates (`src/ulum/utils/self_update.py`, `scripts/build_deb.sh`, `.github/workflows/release.yml`)**: Added detached `.sig` asset URL discovery, `openssl pkeyutl` Ed25519 signature verification (64 KB cap, regular non-symlink checks, re-verified post-rollback-archive, auto-enforced when `/usr/share/ulum/release.pub` is bundled), optional bundling of `assets/release.pub` in `scripts/build_deb.sh`, and `.sha256` / optional `RELEASE_SIGNING_KEY` `.sig` generation in `.github/workflows/release.yml`.

### 🔄 Changed

- **Version Bump (`pyproject.toml`, `src/ulum/__init__.py`, `tests/unit/test_v100_tray.py`)**: Bumped package version from `1.0.0` to `1.1.0`.
- **Native `Adw.ShortcutsDialog` Migration with Libadwaita `< 1.8` Fallback (`src/ulum/gui/shortcuts.py`, `src/ulum/gui/window.py`, `tests/unit/test_ui_ux_overhaul.py`)**: Migrated `build_shortcuts_window()` to build `Adw.ShortcutsDialog` (`Adw.ShortcutsSection` + `Adw.ShortcutsItem`) when `getattr(Adw, "ShortcutsDialog", None) is not None` (libadwaita ≥ 1.8), while retaining `Gtk.ShortcutsWindow` as a fallback for Tier 1 GTK 4.14 / libadwaita < 1.8 systems. Updated `MainWindow` to handle both `Adw.Dialog` (`present(self)` + `"closed"` signal) and `Gtk.Window` (`present()` + `"destroy"` signal) cleanly, eliminating `Gtk.ShortcutsWindow` / `Gtk.ShortcutsSection` / `Gtk.ShortcutsShortcut` deprecation warnings on GTK 4.22 / libadwaita 1.9.

### 🔧 Fixed

- **Self-Update `signature_url` Caller Wiring (`src/ulum/cli/app.py`, `src/ulum/gui/window.py`)**: Forwarded `signature_url` to `SelfUpdater.apply_update()` in `self_update_cmd()` and `on_upgrade_self_clicked()` so detached Ed25519 verification runs end-to-end when `release.pub` is bundled.
- **Plain `apt-get install` Helper Routing (`src/ulum/utils/helper.py`, `tests/unit/test_process_and_helper.py`)**: Routed plain `apt-get install` commands to `apt-install` instead of `apt-upgrade` and rejected trailing-newline package tokens.
- **Stale Schedule Tests & Devtools GUI Test Isolation (`tests/unit/test_ux_polkit_and_notifications.py`, `tests/unit/test_v070_features.py`, `tests/unit/test_v100_devtools.py`)**: Updated schedule unit assertions from legacy inline bash/`check --json` checks to `background-run` systemd unit assertions, and isolated `test_settings_view_renders_collapsed_developer_tools_expander` with temporary `XDG_CONFIG_HOME` and `ULUM_DB_PATH` so host config cannot leak into test results.
- **Legacy NVIDIA Missing/Blinking Text & Progress Bars on GTK ≥ 4.18 (`src/ulum/gui/window.py`, `tests/unit/test_gui.py`)**: Updated `_configure_gsk_renderer()` to run after importing `Gtk` (before display initialization) and pick `cairo` on GTK ≥ 4.18 (where the legacy OpenGL renderer was removed and `ngl` was renamed to `gl`, so `GSK_RENDERER=gl` still triggered the broken `GskGLRenderer` path) while retaining `gl` on GTK < 4.18. Also overrides `GSK_RENDERER=ngl` exported by Linux Mint's `/etc/X11/Xsession.d/01mint` (when `eglinfo -B -p surfaceless` reports `llvmpipe`) and stale `gl`/`opengl` values on GTK ≥ 4.18, while respecting explicit non-GL overrides (`cairo`, `vulkan`) and leaving NVIDIA `>= 500` and non-NVIDIA systems untouched.
- **Narrow Pytest Filters for Upstream PyGObject 3.56.2 Warnings (`pyproject.toml`)**: Added strictly module-scoped `filterwarnings` entries under `[tool.pytest.ini_options]` for two upstream PyGObject 3.56.2 deprecation warnings that ULUM cannot avoid without monkey-patching `gi`:
  - `^gi\.overrides$` (`gi/overrides/__init__.py:159`): `PyGIDeprecationWarning` for `GLib.unix_signal_add_full` emitted during `import gi.repository.Gtk` via `getattr(proxy, attr)` (ULUM does not call `GLib.unix_signal_add_full`).
  - `^gi\.events$` (`gi/events.py:803` and `gi/events.py:890`): Python 3.14 `DeprecationWarning`s for `asyncio.AbstractEventLoopPolicy` and `asyncio.get_event_loop_policy` emitted when `GLib.MainContext.iteration()` initializes `gi.events`.
- **Test Suite**: Expanded from **630** (`v1.0.0` + deprecation fix) to **765 passed, 0 warnings** across **43** test modules (added 135 new tests: 65 in `tests/unit/test_v0110_appimage_update.py`, 33 in `tests/unit/test_v0110_automation.py`, 23 in `tests/unit/test_v0110_manifest.py`, 11 in `tests/unit/test_v0110_signed_updates.py`, 2 in `tests/unit/test_gui.py`, and 1 in `tests/unit/test_process_and_helper.py`).

### 🔒 Security

- **Supply-Chain, Automation & Import Guardrails**: Enforced detached Ed25519 signature checks when `/usr/share/ulum/release.pub` is bundled, HTTPS-only + redirect-validated webhook delivery without secret logging, unattended `apt-prestage` guards, disallowed `apt-install`/`flatpak-system-install`/`snap-install`/`apt-prestage` inside `batch-update`, pre-execution validation of manifest import tokens, and recursive `--redact` sanitization.

---

## [1.0.0] - 2026-12-25

### ✨ Added

- **`DistroBackend` Protocol & Multi-Distro Support Tiers (`src/ulum/core/backend.py`, `src/ulum/core/system.py`, `src/ulum/core/orchestrator.py`, `src/ulum/doctor/health.py`)**: Added `@runtime_checkable` `DistroBackend` with `DebianAptBackend` (Tier 1: `linuxmint 22*`, `ubuntu 24.04*`), `FedoraDnfBackend` (Tier 2: `fedora 41*/42*`), and `ArchPacmanBackend` (Tier 2: `arch`, `endeavouros`, `manjaro`, `cachyos`), delegating reboot checks, native package holds, lock paths, and diagnostic capabilities through `detect_backend()`. Exposed `DISTRO_TIERS` and added `dnf`/`pacman` to `detect_package_managers()`.
- **Fedora DNF5 / DNF Adapter (`src/ulum/adapters/dnf.py`, `src/ulum/core/backend.py`, `src/ulum/utils/helper.py`)**: Added `DnfAdapter` preferring `dnf5` with `dnf` fallback, exit-code-`100` `check-update` parsing, advisory/RPM NEVRA handling, `needs-restarting -r` reboot detection, read-only `versionlock` holds, Fedora lock paths (`/var/lib/rpm/.rpm.lock`, `/var/cache/dnf/metadata_lock.pid`, `/run/dnf/dnf.pid`) in `_ALLOWED_LOCK_FILES`, and allow-listed `ulum-helper` actions `dnf-upgrade` and `dnf-remove` (`_DNF_PKG_RE`).
- **Arch Pacman Adapter with Safe `checkupdates` & Read-Only AUR (`src/ulum/adapters/pacman.py`, `src/ulum/core/backend.py`, `src/ulum/utils/helper.py`)**: Added `PacmanAdapter` using `checkupdates` (`pacman-contrib`) without ever running `pacman -Sy` as a side effect of checking, flagging foreign/AUR packages from `pacman -Qm` as read-only (`update_supported=False`), reading `IgnorePkg` holds from `/etc/pacman.conf`, detecting pending reboots when `/usr/lib/modules/<uname -r>` is missing, adding `/var/lib/pacman/db.lck` to `_ALLOWED_LOCK_FILES`, and adding allow-listed `ulum-helper` actions `pacman-upgrade` and `pacman-remove` (`_PACMAN_PKG_RE`).
- **Opt-In User-Space Developer Tool Adapters (`src/ulum/adapters/devtools.py`, `src/ulum/core/models.py`, `src/ulum/core/orchestrator.py`, `src/ulum/gui/views/settings.py`, `src/ulum/gui/widgets.py`)**: Added `SourceType.{PIPX,UV,NPM,CARGO}` with strictly unprivileged (`require_root=False`, zero `pkexec`) `PipxAdapter`, `UvToolAdapter`, `NpmGlobalAdapter`, and `CargoAdapter` (disabled by default; `CargoAdapter` stays read-only and is skipped in bulk updates when `cargo-install-update` is absent), plus a collapsed-by-default **Developer Tools** `Adw.ExpanderRow` in GUI Settings.
- **Single-Session `ulum-helper batch-update` & Phase Streaming (`src/ulum/utils/helper.py`, `src/ulum/core/orchestrator.py`, `src/ulum/gui/drawer.py`)**: Added `validate_batch_manifest()` and `_exec_batch_update()` enforcing a 64 KB UTF-8 cap, max 32 steps, rejection of nested `batch-update`, disallowed actions (`repo-copy`, `deb-install`, `rm-stale-lock`, `snap-clean-cache`, `clear-crash-reports`), and non-allow-listed sub-actions before execution, emitting `[ULUM_PHASE:<src>]` / `[ULUM_PHASE_DONE:<src>:<exit_code>]` markers. Added `Orchestrator.execute_updates_batch()` as the single-session backend/helper API (ready for callers; default GUI/CLI bulk updates continue to use `execute_updates()` in v1.0.0) and `OperationDrawer` phase progress tracking.
- **Pure `Gio.DBus` `StatusNotifierItem` Tray Indicator (`src/ulum/gui/tray.py`, `pyproject.toml`, `scripts/build_deb.sh`)**: Added `ulum-tray` (`ulum.gui.tray:run_tray`) with zero `libayatana-appindicator` runtime dependency, `com.canonical.dbusmenu` menu (**Check Now**, **Install Security Updates** opening `ulum-gui` so confirmation dialogs stay intact, **Open ULUM**, **Reboot Required**, **Quit**), 300 s async refresh + `AboutToShow` deduplication, child reaping, reboot attention icon tracking, and graceful exit `0` when D-Bus or `org.kde.StatusNotifierWatcher` is absent.
- **Canonical Multi-Arch Flatpak Identity & Optional `python3-apt` Fast Path (`src/ulum/adapters/flatpak.py`, `src/ulum/adapters/apt.py`, `src/ulum/removal/leftovers.py`, `src/ulum/core/duplicates.py`, `src/ulum/db/repository.py`)**: Added `arch` and `branch` fields to `ApplicationRecord`, qualifying multi-arch Flatpak installs as `app_id/arch/branch` (keeping single-arch stable unchanged), normalizing multi-arch refs in `leftovers.py` and `duplicates.py`, and adding `AptAdapter(use_python_apt=True)` with transparent CLI fallback when `python3-apt` is unavailable or fails.

### 🔄 Changed

- **Version Bump (`pyproject.toml`, `src/ulum/__init__.py`, `tests/unit/test_v100_tray.py`)**: Bumped package version from `0.10.0` to `1.0.0`.

### 🔧 Fixed

- **Concurrent SQLite Init/Migration Race & Lingering GUI Test Threads (`src/ulum/db/database.py`, `src/ulum/db/migrations.py`, `src/ulum/gui/window.py`, `tests/unit/test_db.py`, `tests/unit/test_audit_fixes_9_to_18.py`, `tests/unit/test_review_regressions.py`, `tests/unit/test_v090_foundations.py`, `tests/unit/test_ux_polkit_and_notifications.py`, `tests/unit/test_uninstall_and_db_fixes.py`)**: Serialized `run_migrations()` with `_MIGRATION_LOCK` + `BEGIN IMMEDIATE` (re-checking `PRAGMA user_version` after locking), replaced `conn.executescript()` with transactional `conn.execute()` calls, backed up via a separate read-only connection when inside `BEGIN IMMEDIATE` to prevent self-deadlock, retried transient `PRAGMA journal_mode=WAL` lock races in `init_db()` (closing `conn` on failure), guarded `MainWindow._refresh_home_async()` with `self._is_destroyed`, and isolated 5 GUI tests that previously left background `MainWindow` threads running.
- **Review Hardening Across v1.0.0 Subsystems (`src/ulum/adapters/{pacman,dnf,devtools,apt,flatpak}.py`, `src/ulum/core/{orchestrator,config,duplicates}.py`, `src/ulum/doctor/health.py`, `src/ulum/removal/leftovers.py`, `src/ulum/utils/helper.py`, `src/ulum/gui/{dialogs,window,tray}.py`)**: Registered `DnfAdapter` and `PacmanAdapter` in `Orchestrator.adapters` and auto-enabled the detected backend's primary source in `UlumConfig` defaults (preserving Ubuntu/Mint defaults); validated `package_id` before `pacman` CLI calls and DNF `build_removal_plan(..., complete=True)` cleanup paths (plus `--` option terminators on read-only `rpm`/`dnf` queries); fixed `classify_change_badges()` multi-arch Flatpak `/arch/branch` stripping; fixed non-APT `check_boot_health()` wording and made `repair_stale_locks()` fail closed when `run_cmd` returns `None`; made GUI lock-repair dialogs backend-aware; added Fedora lock paths to `_ALLOWED_LOCK_FILES`; skipped read-only `cargo` during bulk updates; hardened batch-update manifest/scope enforcement (user-only Flatpak unprivileged batch items and fallback); normalized multi-arch Flatpak IDs in leftovers/duplicates; improved `python3-apt` parity; and resolved tray D-Bus race, icon, child reaping, async refresh, and safety prompt findings.
- **Test Suite**: Expanded from **463** (`v0.10.0`) / **464** (post-SQLite-fix) to **629 passed, 4 warnings** across **39** test modules (added 165 new tests: 11 in `test_v100_backend.py`, 17 in `test_v100_dnf.py`, 17 in `test_v100_pacman.py`, 13 in `test_v100_devtools.py`, 73 in `test_v100_batch_helper.py`, 19 in `test_v100_tray.py`, 12 in `test_v100_identity_and_pyapt.py`, plus 1 in `test_leftovers.py`, 1 in `test_v0100_duplicates.py`, and 1 in `test_v0100_insights.py`).

### 🔒 Security

- **Minimal Privilege Surface in `batch-update` & `ulum-tray`**: `batch-update` enforces strict JSON UTF-8 size/step bounds, per-step fresh environments, and zero nested or unallow-listed actions; developer tool adapters never invoke `pkexec`; and `ulum-tray` routes **Install Security Updates** to `ulum-gui` so confirmation dialogs and safety warnings cannot be bypassed.

---

## [0.10.0] - 2026-12-25

### ✨ Added

- **LVFS Firmware Adapter with Strict AC/Battery Guard (`src/ulum/adapters/fwupd.py`, `src/ulum/core/models.py`, `src/ulum/core/config.py`, `src/ulum/core/orchestrator.py`, `src/ulum/utils/helper.py`, `src/ulum/gui/widgets.py`, `src/ulum/gui/views/{updates,settings}.py`)**: Added `SourceType.FWUPD`, `FwupdAdapter` (`fwupdmgr get-devices --json`, `fwupdmgr get-updates --json`, `_is_valid_device_id()`), and allow-listed `ulum-helper` actions `fwupd-refresh` and `fwupd-update`. Enforced `FwupdAdapter.check_power_guard()` (`on_ac is True` or `battery_percent >= 30`, failing closed on low battery or unreadable `/sys/class/power_supply`), strictly refused unattended/scheduled firmware updates in `Orchestrator.execute_updates()`, wired `"fwupd"` into default `enabled_adapters` and Settings **Firmware (fwupd)** toggle, and surfaced `lbl_upd_fwupd_banner` in GUI Updates.
- **Expanded System Cleanup, Flatpak Runtime Owners & Cautious `~/.local/share` (`src/ulum/utils/helper.py`, `src/ulum/removal/system_cleanup.py`, `src/ulum/adapters/flatpak.py`, `src/ulum/removal/leftovers.py`, `src/ulum/cli/app.py`, `src/ulum/gui/views/leftovers.py`)**: Added allow-listed `ulum-helper` actions `apt-purge-rc`, `snap-clean-cache` (regular files directly inside `/var/lib/snapd/cache`), `journal-vacuum` (`100M`, `200M`, `500M`, `1G`), and `clear-crash-reports` (regular `.crash`/`.upload`/`.uploaded` files directly inside `/var/crash`, skipping symlinks and subdirectories). Added `SystemCleaner` scanners, `FlatpakAdapter.get_runtime_owners()`, CLI `ulum cleanup --rc --journal-max <size> --crash-reports`, GUI **Runtime Owners** inspector + **Extended System Cleanup** `Adw.PreferencesGroup`, and cautious `~/.local/share` scanning in `LeftoverScanner` requiring `status == "success"` and `exit_code in (0, None)` on removal history.
- **Cross-Source Duplicate App Detection (`src/ulum/core/duplicates.py`, `src/ulum/cli/app.py`, `src/ulum/gui/models.py`, `src/ulum/gui/views/{installed,leftovers,doctor}.py`, `src/ulum/gui/window.py`)**: Added `find_duplicate_apps()` normalizing package IDs and `.desktop` `Name=` entries across APT, Flatpak, Snap, and AppImage while excluding runtimes/bases and `lib*` APT packages and restricting dotted-token fallback. Exposed `ulum duplicates [--json]` (**24** total CLI commands), the Installed **Duplicates Only** pill, Leftovers **Duplicates: N** button, and Diagnostics **Cross-Source Duplicates** row.
- **GPG Keyring Expiry & Structured APT Repository Manager (`src/ulum/doctor/keyring.py`, `src/ulum/doctor/repos.py`, `src/ulum/doctor/health.py`, `src/ulum/cli/app.py`, `src/ulum/gui/views/doctor.py`, `src/ulum/gui/window.py`)**: Added `inspect_keyrings()`, `parse_deb822_stanzas()`, and `collect_signed_by_keyrings()` invoking `gpg --batch --no-tty --show-keys --with-colons --` to flag deprecated `/etc/apt/trusted.gpg`, expired keys, and keys expiring within 30 days without crashing on malformed stanzas or unreadable keyrings. Extended `AptRepoDoctor` with `list_repositories()` and `set_repository_enabled()` (`.list` and DEB822 `.sources` `Enabled: yes/no`, preserving ULUM-disabled comments), integrated warnings into `SystemDoctor.check_repositories()`, added `ulum repos [--json] [--disable <id>] [--enable <id>]`, and added the **APT Repositories and Keyrings** panel in GUI Diagnostics.
- **Security Advisory Links, Change Badges & Flatpak Permissions Tab (`src/ulum/gui/dialogs.py`, `src/ulum/adapters/flatpak.py`, `src/ulum/gui/window.py`)**: Added `extract_security_refs()` (`CVE-*` / `USN-*` clickable `Gtk.LinkButton` pills) and `classify_change_badges()` (**What changed** pills: `Kernel`, `Mesa/GPU`, `Browser`, `ABI/Runtime` with package-boundary matching) in `show_changelog_dialog()`, plus `FlatpakAdapter.get_permissions()` and a **Permissions** tab inside `show_dependencies_dialog()` (**Dependencies & Permissions**).
- **Offline Source Backoff & Emergency TTY `ulum repair` (`src/ulum/core/orchestrator.py`, `src/ulum/cli/app.py`)**: Persisted exponential offline/timeout backoff (`60s` base, `3600s` max) under `source_backoff_state` in SQLite `settings`, skipping backed-off sources in `check_updates_detailed()` and clearing state upon recovery. Added `ulum repair [--dry-run] [--yes] [--json] [--limit <n>]` summarizing recent `operation_history` entries, snapshot rollback guidance, and interactive allow-listed recovery (`dpkg --configure -a`, `apt-get install -f -y`, `snap revert`).

### 🔄 Changed

- **Shared Privileged Helper Runner (`src/ulum/utils/process.py`, `src/ulum/cli/app.py`, `src/ulum/gui/views/leftovers.py`)**: Extracted shared `run_helper_action()` runner and avoided clobbering completion toasts during extended cleanup actions.
- **Version Bump (`pyproject.toml`, `src/ulum/__init__.py`)**: Bumped package version from `0.9.0` to `0.10.0`.

### 🔧 Fixed

- **GUI Background Repo Refresh & Plain Copy (`src/ulum/gui/window.py`, `src/ulum/gui/views/leftovers.py`)**: Isolated `reload_repos_data()` onto its own daemon thread + `GLib.idle_add` callback so `reload_doctor_data()` busy-guard and offline-report tests remain unintercepted, and replaced internal helper references in Extended System Cleanup subtitles with plain user-facing copy.
- **Emergency Repair & Version-Independent Updater Mocks (`src/ulum/cli/app.py`, `tests/unit/test_new_features.py`)**: Handled `PermissionError`, `TimeoutExpired`, and `OSError` cleanly in `ulum repair`, and pinned explicit `current_version="0.9.0"` in `test_self_updater_mock` / `test_self_updater_prefers_labeled_sha256`.
- **Final Review Polish (`src/ulum/core/system.py`, `src/ulum/cli/app.py`, `src/ulum/doctor/keyring.py`, `src/ulum/core/orchestrator.py`)**: Added `fwupd` detection to `detect_package_managers()`, ensured bare `ulum cleanup --json` and `ulum cleanup --kernels --json` emit valid JSON without Rich banners, updated `--source` help strings to include `appimage` and `fwupd`, escaped Rich markup in `ulum duplicates` table cells, guarded `_parse_gpg_timestamp()` against invalid compact dates (`ValueError`), and guarded offline backoff parsing against corrupt non-numeric `failures` values.
- **Test Suite**: Expanded from **348** to **463 passed, 4 warnings** across **32** test modules (added 115 new v0.10.0 tests: 26 in `tests/unit/test_v0100_cleanup.py`, 18 in `tests/unit/test_v0100_duplicates.py`, 9 in `tests/unit/test_v0100_fwupd.py`, 35 in `tests/unit/test_v0100_insights.py`, 13 in `tests/unit/test_v0100_keyring.py`, 13 in `tests/unit/test_v0100_repair_and_offline.py`, and 1 in `tests/unit/test_gui.py`).

---

## [0.9.0] - 2026-12-25

### ✨ Added

- **APT Phased & Kept-Back Update Transparency (`src/ulum/adapters/apt.py`, `src/ulum/core/orchestrator.py`, `src/ulum/db/repository.py`, `src/ulum/cli/app.py`, `src/ulum/cli/display.py`, `src/ulum/gui/views/updates.py`, `src/ulum/gui/window.py`)**: Parsed multi-line `"deferred due to phasing"` and `"kept back"` blocks from `apt-get -s dist-upgrade` via `parse_apt_deferred_updates()`, queried optional `apt-cache policy` phasing percentages via `AptAdapter.lookup_phasing_note()`, persisted `update_status` and `deferral_note` in Schema v5 while keeping deferred updates excluded from default upgrades, added a `Deferred / Phased Updates` CLI table and additive `deferred_updates` key in `ulum check --json`, and added a **Show deferred** checkbox plus hidden-count banner and hover tooltips in the GUI Updates view.
- **Unprivileged Pre-Flight Safety Guards (`src/ulum/core/preflight.py`, `src/ulum/cli/app.py`, `src/ulum/gui/dialogs.py`, `src/ulum/gui/views/home.py`, `src/ulum/gui/window.py`)**: Added graceful, locale-pinned (`LC_ALL=C`) host probes for metered connections (`check_metered_connection()` via `nmcli` / `gdbus`), power and battery state (`check_power_state()` via sysfs ignoring peripheral device batteries, with `upower` fallback), and active running target processes (`find_running_apps()` via `/proc/<pid>/comm` and `cmdline`). Integrated `evaluate_preflight()` into `ulum check` (human & additive `preflight` JSON field), `ulum update` (including `--skip-running`, honoring `excluded_packages`, and deduplicating large-download warnings), `ulum remove`, Home dashboard pre-flight chips, and GUI update confirmation dialogs.
- **Post-Update Systemd Health Baseline & Regression Diff (`src/ulum/core/health_diff.py`, `src/ulum/core/orchestrator.py`, `src/ulum/cli/app.py`, `src/ulum/gui/window.py`)**: Added `capture_system_baseline()` and `compute_health_diff()` to compare `systemctl --failed` units and running kernel version before and after updates, surfacing newly failed units in CLI post-update output (with Rich markup escaping) and aggregated GUI post-update alert dialogs while clearing stale diff state on cancellation or re-runs.
- **Snap & Flatpak Revert Recovery (`src/ulum/adapters/snap.py`, `src/ulum/adapters/flatpak.py`, `src/ulum/utils/helper.py`, `src/ulum/core/orchestrator.py`, `src/ulum/cli/app.py`, `src/ulum/gui/views/history.py`, `src/ulum/gui/window.py`)**: Added allow-listed `ulum-helper` actions `snap-revert` and `flatpak-system-update-commit` (strict commit SHA `\A[0-9a-f]{40,64}\Z` and ref validation), `SnapAdapter.revert_package()`, `FlatpakAdapter.revert_to_commit()`, `Orchestrator.revert_update()`, the new `ulum revert <history_id> [--dry-run] [--yes]` CLI command (**21** total commands), and a **Revert Selected** button in the GUI History view.
- **Schema v5 Metadata, Version Transitions & Audit Writer Wiring (`src/ulum/db/migrations.py`, `src/ulum/db/repository.py`, `src/ulum/core/models.py`, `src/ulum/core/orchestrator.py`, `src/ulum/cli/app.py`, `src/ulum/cli/display.py`, `src/ulum/gui/models.py`, `src/ulum/gui/views/history.py`)**: Bumped `CURRENT_SCHEMA_VERSION = 5` adding `update_history.metadata_json` plus `updates.update_status` and `updates.deferral_note`, populated `previous_version` / `new_version` transitions (`format_version_transition()`) with a **Versions** column in CLI and GUI History tables, and wired `record_self_update()`, `record_repo_fix()`, `record_kernel_clean()`, and `record_appimage_integration()` into CLI workflows.

### 🔧 Fixed

- **Targeted APT `apt-mark` Auto-State Preservation (`src/ulum/adapters/apt.py`, `src/ulum/utils/helper.py`)**: Snapshotted `apt-mark showauto` before targeted APT upgrades and restored auto status only for previously auto-installed packages (restricting arch aliasing to native architecture) via allow-listed `apt-mark-auto` without masking `apt-get` failure exit codes.
- **Foundations, Confirmation Guard & Diagnostics (`src/ulum/utils/logging.py`, `src/ulum/doctor/health.py`, `src/ulum/core/orchestrator.py`, `src/ulum/cli/app.py`, `src/ulum/gui/window.py`)**: Honored `config.log_level` safely in `setup_logger()` (`ULUM_DEBUG=1` still wins), passed `update_channel` to Doctor check 8 and accepted `pkexec` in Doctor check 3, honored `config.require_confirmation` via `should_prompt_update_confirmation()` while still prompting on critical safety warnings (low battery, kernel/reboot, running Snap target, metered large/unknown download) unless `--yes` is passed, required successful self-updates before setting the `verified` audit flag, isolated live bulk update snapshots with `<bulk>` fallback when unfiltered cache is stale, and kept `Recommends: dpkg-repack` in Debian packaging.
- **Phase 3 & Phase 4 Hardening (`src/ulum/core/preflight.py`, `src/ulum/core/orchestrator.py`, `src/ulum/adapters/snap.py`, `src/ulum/adapters/flatpak.py`, `src/ulum/utils/helper.py`, `src/ulum/cli/app.py`, `src/ulum/cli/display.py`, `src/ulum/gui/window.py`)**: Used token-boundary skip filtering for `--skip-running`, switched GUI pre-flight probes to async, tightened SHA/package regex anchoring and multi-arch APT cache `.deb` matching, guarded revert races and cancel health alerts, escaped Rich markup in history and health-diff output, and isolated GUI test fixtures.
- **Test Suite**: Expanded to **348 passed, 4 warnings** across **26** test modules (added 96 tests: 23 in `tests/unit/test_v090_foundations.py`, 12 in `tests/unit/test_v090_phased.py`, 36 in `tests/unit/test_v090_preflight.py`, and 25 in `tests/unit/test_v090_health_and_revert.py`).

---

## [0.8.1] - 2026-12-25

### ✨ Added

- **Contextual HeaderBar Action & Primary App Menu (`src/ulum/gui/window.py`)**: Added a view-contextual primary action button in the HeaderBar and a primary menu with **View Last Log**, **Keyboard Shortcuts**, and **About ULUM**.
- **Two-Line Compact Sortable Tables (`src/ulum/gui/widgets.py`, `src/ulum/gui/views/{updates,installed,leftovers,history}.py`)**: Adopted compact two-line `Gtk.ColumnView` layouts backed by `Gtk.SortListModel` with lazy hover tooltips and recycle/sorter edge handling.
- **Unified Filter Bars & Contextual Bottom `SelectionBar` (`src/ulum/gui/widgets.py`, `src/ulum/gui/views/{updates,installed,leftovers}.py`, `src/ulum/gui/window.py`)**: Unified wrapping filter strips and added a revealable bottom `SelectionBar` for multi-select bulk actions.
- **Loading/Filtered View States, Failure Banner, Ignored Leftovers UI & Rollback Guard (`src/ulum/gui/views/{updates,installed,leftovers,doctor,settings}.py`, `src/ulum/gui/window.py`)**: Added `Gtk.Stack` states (`loading`/`empty`/`filtered_empty`/`list` on Updates and Installed; `loading`/`empty`/`list` on Leftovers; `empty`/`filtered_empty`/`list` on History), a source-failure `Adw.Banner` on Updates, an **Ignored Leftovers** `Adw.PreferencesGroup` with 1-click restore, and a guard disabling **Restore Previous Rollback** when no rollback `.deb` archive is available.
- **Keyboard Accelerators & Native Shortcuts Window (`src/ulum/gui/shortcuts.py`, `src/ulum/gui/window.py`)**: Added global accelerators (`F5`/`Ctrl+R`, `Ctrl+F`, `Ctrl+1..7`, `Ctrl+?`, `Ctrl+Q`, plus `Escape` handling) and a native `Gtk.ShortcutsWindow`.
- **Operation Drawer Copy/Scroll Ergonomics, Changelog Copy & History Search/Details (`src/ulum/gui/drawer.py`, `src/ulum/gui/dialogs.py`, `src/ulum/gui/models.py`, `src/ulum/gui/views/history.py`, `src/ulum/gui/window.py`)**: Added **Copy Log**, `.error` progress bar styling, `.destructive-action` Cancel styling, smart scroll lock, and preserved last log (**View Last Log**) in `OperationDrawer`; added a **Copy** button to `show_changelog_dialog()`; and added History search, refresh, color-coded status column, and `show_history_error_dialog()` with **Copy**.

### 🔄 Changed

- **Modular GUI Refactor (`src/ulum/gui/widgets.py`, `src/ulum/gui/views/`, `src/ulum/gui/window.py`)**: Split `window.py` into reusable widget builders (`widgets.py`) and 7 dedicated view modules (`views/{home,updates,installed,leftovers,doctor,history,settings}.py`).
- **Balanced Home Bento Grid & Responsive Narrow-Screen Hardening (`src/ulum/gui/views/home.py`, `src/ulum/gui/views/{installed,leftovers,settings,updates}.py`, `src/ulum/gui/widgets.py`, `src/ulum/gui/window.py`)**: Replaced Home's card layout with a balanced 2×2 `Gtk.Grid` collapsing to 1 column under the `max-width: 720sp` `Adw.Breakpoint` and hardened narrow-screen layouts across views.

### 🔧 Fixed

- **Contrast, Dialog Layout & Stale Schema Copy (`src/ulum/gui/dialogs.py`, `src/ulum/gui/window.py`)**: Improved status pill contrast, restricted `.monospace` styling to `Adw.ActionRow` subtitles via `_apply_monospace_subtitle()`, placed the orphan autoremove checkbox as an `Adw.ActionRow` prefix widget, and updated stale schema copy.
- **Selection Sensitivity, Checkbox Accessibility, Home Deductions & History Empty State (`src/ulum/gui/window.py`)**: Fixed bulk selection button sensitivity, added per-row accessible labels on checkbox cells (cleared on unbind), improved Home deduction handling, and fixed the History empty state and status color mapping.
- **Home Check Busy Guard, Incomplete State & Toast Markup Safety (`src/ulum/gui/window.py`)**: Synced busy sensitivity on `btn_home_check`, switched the Updates empty state to **Check Incomplete** when source failure banner is revealed, and set `set_use_markup(False)` on `Adw.Toast`.
- **SQLite Concurrency, Backups, Lock & History Pruning (`src/ulum/db/database.py`, `src/ulum/db/migrations.py`, `src/ulum/db/repository.py`, `src/ulum/utils/oplock.py`)**: Added `PRAGMA busy_timeout = 5000`, atomic pre-migration SQLite backups (`<db>.bak-v<old>`, preserving existing non-empty backups), `Repository.prune_history(max_rows=1000)`, and cross-process `OperationLock` (`fcntl.flock`) (both ship as standalone primitives; wiring into CLI/GUI/orchestrator callers is follow-up work).
- **Rotating Logs (`src/ulum/utils/logging.py`)**: Added `RotatingFileHandler` (`~/.local/state/ulum/ulum.log`, 1 MB × 3), skipping user-home log writes when running elevated via `PKEXEC_UID`/`SUDO_USER`.
- **Cache Invalidation, Distro Families, Empty-Scan Guard & APT Refresh Errors (`src/ulum/core/system.py`, `src/ulum/core/orchestrator.py`, `src/ulum/adapters/apt.py`)**: Switched `SUPPORTED_DISTROS` to family matching (`"22*"`, `"24.04*"`), invalidated update caches when `/var/lib/dpkg/status` `mtime` is newer than `last_check_at`, preserved existing inventory rows on unexpected empty adapter scans, and returned failed `ExecutionResult` on non-zero bulk `apt-get update` refreshes.
- **Debian Packaging & CI Hardening (`scripts/build_deb.sh`, `assets/ulum.desktop`, `.github/workflows/{ci,release}.yml`)**: Added `pkexec` and `psmisc` (provides `fuser` for `rm-stale-lock`) package dependencies, executable `postinst`/`prerm` scripts, generated Debian `changelog.gz` and `copyright`, normalized permissions for `lintian` compliance, fixed `assets/ulum.desktop` to `Categories=System;PackageManager;`, pinned GitHub Actions to commit SHAs, added PR CI (`.github/workflows/ci.yml`), and gated CI/release workflows on `pytest`, `desktop-file-validate`, `lintian --fail-on error`, and a real `.deb` + `/usr/bin/ulum-helper` rejection smoke test.
- **Home Bento Card Heading Wrapping (`src/ulum/gui/views/home.py`)**: Enabled line wrapping on all 4 Home bento card headings so wider distro/CI fonts keep the Home view well inside the `560px` minimum-width budget (`492px` → `428px` locally; fixed the `594px` Ubuntu runner CI failure in `test_gui_all_views_and_drawer_fit_without_horizontal_overflow`).
- Expanded test suite to **252 passed** (`xvfb-run -a pytest -v`, including 46 GTK4 UI/UX overhaul tests in `tests/unit/test_ui_ux_overhaul.py`, 41 security/data-safety/packaging regression tests in `tests/unit/test_v081_security_and_safety.py`, 10 tests in `tests/unit/test_v080_features.py`, and 8 tests in `tests/unit/test_gui.py`).

### 🔒 Security

- **Polkit Helper & Privilege Boundary Hardening (`src/ulum/utils/helper.py`, `src/ulum/utils/process.py`, `scripts/build_deb.sh`)**: Executed `/usr/bin/ulum-helper` with `python3 -I`; hardened `repo-copy` (owner UID, approved source locations blocking non-`/tmp` `TMPDIR` root bypasses and allowing only `/tmp` when running as root, size cap, APT `.list`/DEB822 field & URI scheme validation); hardened `deb-install` (ancestor symlink/world-writable checks, staging, size cap); hardened `apt-upgrade` with `_APT_UPGRADE_PKG_RE` to block removal suffixes (`curl-`) and pocket switches (`curl/experimental`); re-checked lock liveness via `fuser` in `rm-stale-lock`; and made `_build_pkexec_cmd()` fail closed when `ulum-helper` is installed unless `ULUM_ALLOW_DIRECT_PKEXEC=1` is set for local development.
- **Self-Update Redirect Pinning & SHA256 Hardening (`src/ulum/utils/self_update.py`)**: Added hop-by-hop HTTPS redirect host pinning (`api.github.com` for API requests, `ALLOWED_DOWNLOAD_HOSTS` for `.deb` downloads), required an explicit `SHA256`/`SHA-256` label when parsing release notes, and re-verified downloaded `.deb` digests via `_sha256_file()` (`O_NOFOLLOW | O_NONBLOCK`, regular-file check) after rollback archiving before privileged install.
- **Fail-Closed Path Safety, Leftover Protection & Corrupt Config Preservation (`safety.py`, `fs.py`, `executor.py`, `leftovers.py`, `config.py`)**: Made `SafetyValidator.validate_cleanup_path()` fail closed on exceptions; switched `RemovalExecutor` to `safe_remove_path()` (top-level `O_NOFOLLOW` + `(st_dev, st_ino)` check before `shutil.rmtree()`); expanded case-insensitive `GENERIC_SYSTEM_DIRS` (e.g. `git`, `Code`, `ssh`, `gnupg`, `BraveSoftware`, `JetBrains`, `docker`, `npm`, `cargo`, `rustup`) and added `.desktop` `StartupWMClass`/`Exec` checks; and added `ConfigCorruptError` + `NamedTemporaryFile` atomic writes to prevent silently overwriting corrupt `config.toml` files.

---

## [0.8.0] - 2026-12-25

### ✨ Added

- **Flatpak Permission-Store Cleanup & App/Runtime Separation (`flatpak.py`, `snap.py`, `gui/models.py`, `gui/window.py`)**: Added `is_flatpak_runtime()` and `is_snap_base()`, enhanced Flatpak runtime removal warnings with dependent app IDs, added a **Type** column and `All Types` / `Apps Only` / `Runtimes & Bases` filter in Installed Software, and executed `flatpak permission-reset <app-id>` as the desktop user during Complete Uninstall when no other branch/scope remains installed.
- **APT Removal Dry-Run Simulation & Orphan Autoremove (`apt.py`, `core/models.py`, `removal/planner.py`, `gui/dialogs.py`)**: Added `AptAdapter.parse_apt_removal_simulation()` (`apt-get -s purge/remove`) to preview exact packages removed, orphaned dependencies, and freed package disk space, plus an optional **Also autoremove orphaned dependencies** checkbox in the removal dialog.
- **Interactive Selective Cleanup in Complete Uninstall (`gui/dialogs.py`, `gui/window.py`)**: Added per-folder `Gtk.CheckButton` rows (with live freed-size totals) in `show_removal_confirm_dialog()` so users can keep individual residual directories while removing others.
- **Update Changelogs & Release Notes Preview (`apt.py`, `flatpak.py`, `snap.py`, `orchestrator.py`, `cli/app.py`, `gui/dialogs.py`, `gui/window.py`)**: Added `get_changelog()` across APT, Flatpak, and Snap, `ulum changelog <id>`, and GUI **Inspect Changelog** (`show_changelog_dialog()`).
- **Pre-Update & Pre-Kernel Snapshots (`removal/kernels.py`, `utils/helper.py`, `gui/dialogs.py`, `gui/window.py`)**: Added `KernelCleaner.create_snapshot()` for Timeshift and Snapper, allow-listed `snapshot-create` in `ulum-helper` with strict comment validation, and wired optional snapshot checkboxes into update and kernel cleanup dialogs (aborting safely on snapshot failure).
- **Multi-Select Bulk Operations & Per-Row Progress (`gui/models.py`, `gui/window.py`)**: Added checkbox columns + **Select all** toggles on Updates and Leftovers `ColumnView`s for bulk `Update Selected`, `Hold`, `Delete Selected`, and `Ignore Selected`, plus a live-bound, color-coded **Status** column (`Pending` / `Updating...` / `Done` / `Failed`) on Updates rows.
- **Stable / Nightly Self-Update Channel & Rolling CI (`core/config.py`, `utils/self_update.py`, `cli/app.py`, `gui/window.py`, `.github/workflows/release.yml`)**: Added persisted `update_channel` (`"stable"` | `"nightly"`), `--channel` on `ulum self-update`, an **Update Channel** `Adw.ComboRow` in Settings, and extended GitHub Actions CI to publish a rolling `nightly` pre-release on pushes to `main` (after `pytest` passes) with `make_latest: "false"` alongside normal `v*` tag releases.
- **Home Dashboard Polish & Empty States (`gui/window.py`)**: Added theme-safe Libadwaita CSS semantic tokens (light & dark theme contrast), Home Hero **Check Updates** / **Update All (N)** actions, `"Checked … · Scanned …"` freshness readout, snapshot readiness badge, clickable deduction shortcut chips, balanced non-homogeneous bento cards (replacing duplicate Leftovers quick action with **Clean Orphans & Cache**), `Adw.StatusPage` empty states across Updates/Installed/Leftovers, status icons + relative timestamps in Recent Operations, and color-coded **Urgency** cells.

### 🔧 Fixed

- **`pkexec`-Only Stale Lock Repair & Helper Fallback Logging (`doctor/health.py`, `utils/process.py`)**: Enabled stale lock removal in `SystemDoctor.repair_stale_locks()` when only `pkexec` is available (without `sudo`), and logged warnings whenever `_prepare_cmd_and_env()` falls back to direct `pkexec` instead of `/usr/bin/ulum-helper`.
- Expanded test suite to **165/165 passing tests** (added `tests/unit/test_v080_features.py` including `update_channel`/nightly self-update and relative-time tests, plus GTK4 selective cleanup & multi-select interaction tests in `tests/unit/test_gui.py`).

---

## [0.7.1] - 2026-12-25

### ✨ Added

- **Schema v4 Persistent Download Sizes (`src/ulum/db/migrations.py`, `src/ulum/db/repository.py`, `src/ulum/core/orchestrator.py`, `src/ulum/doctor/health.py`)**: Migrated `updates` table to `v4` with `download_size_bytes INTEGER DEFAULT NULL`, persisted and returned per-update download sizes in `save_updates()` / `get_updates()` / cached `check_updates_detailed()`, updated `SystemDoctor.check_database()` to compare dynamically against `CURRENT_SCHEMA_VERSION`, and populated the GUI Updates **Size** column from cached DB rows.
- **CLI Scope Targeting (`ulum remove --scope <system|user>`)**: Added `--scope` to `ulum remove`, with normalized/validated scope filtering across `Repository.get_application_by_id()`, `Repository.delete_application()`, and `Orchestrator.plan_removal()`.
- **Allow-Listed `ulum-helper` Actions (`src/ulum/utils/helper.py`)**: Added strictly validated `rm-stale-lock` (exact 4 APT/dpkg lock files) and `repo-copy` (non-symlink `/etc/apt/sources.list`, `/etc/apt/sources.list.d/*.list|*.sources`, and `.ulum-backup-*` targets) actions and `map_command_to_helper_args()` mappings.
- **Silent Startup Update Checks & GUI Timer Toggle (`src/ulum/gui/window.py`)**: Added zero-password startup update checks (`_auto_check_updates_async()`) with desktop notifications (`Gio.Notification` / `notify-send`) when fresh updates are detected, plus a **Daily Background Update Check** `Adw.SwitchRow` in Settings wired to `ulum schedule`.
- **`~/.local/state` Cleanup & Runtime Warnings (`apt.py`, `leftovers.py`, `snap.py`, `flatpak.py`)**: Added `~/.local/state/<pkg>` cleanup support in `AptAdapter`, `~/.local/state` scanning in `LeftoverScanner`, expanded `GENERIC_SYSTEM_DIRS`, and added warnings for removing Snap base/core packages (`snapd`, `bare`, `core*`) and Flatpak runtimes/platforms/themes.

### 🔧 Fixed

- **Flatpak Complete Uninstall Under `pkexec` & Multi-Branch Safety (`src/ulum/adapters/flatpak.py`, `src/ulum/utils/helper.py`)**: Removed `--delete-data` from `FlatpakAdapter.build_removal_plan()` and `ulum-helper` (`flatpak-system-uninstall` and `map_command_to_helper_args()`) to eliminate `error: Cannot autolaunch D-Bus without X11 $DISPLAY` under `pkexec`; added `--noninteractive`; disambiguated multi-branch refs via `_disambiguate_ref()`; normalized explicit `//stable` refs during shared-data comparison; and preserved `~/.var/app/<app_id>` whenever another branch/scope remains installed or `flatpak list` fails to verify installed branches.
- **APT Reverse-Dependency Check & Execution Hardening (`src/ulum/adapters/apt.py`, `src/ulum/gui/window.py`)**: Extracted shared `_RDEPENDS_HARD_FLAGS` (`--installed --no-recommends --no-suggests --no-conflicts --no-breaks --no-replaces --no-enhances`), ignored 4-space-indented multi-arch/virtual alternative lines, deduplicated entries, added `DEBIAN_FRONTEND=noninteractive` to `execute_native_removal()`, enforced `plan.is_safe` in GUI `on_remove_clicked()`, and refreshed the Updates list/badge after successful removals.
- **Accurate Audit Logging & Test Isolation (`apt.py`, `flatpak.py`, `snap.py`, `orchestrator.py`, `tests/integration/test_cli.py`)**: Returned empty `removed_items` on failed native removals across all three adapters; guarded `update_history` and `operation_history` writes with `if not dry_run:` in `Orchestrator.execute_updates()`; and isolated `tests/integration/test_cli.py` with temporary `ULUM_DB_PATH` and `XDG_CONFIG_HOME` fixtures.
- **Clean-System Kernel Check (`src/ulum/removal/kernels.py`, `src/ulum/cli/app.py`)**: Treated clean systems with zero obsolete kernels and no safety error as `is_safe=True` so `ulum cleanup --kernels` exits `0` with `"No obsolete kernels found."`.
- **Responsive GUI Overflow & Close-Button Clipping (`src/ulum/gui/window.py`, `src/ulum/gui/drawer.py`)**: Replaced rigid horizontal `Gtk.Box` toolbars in Leftovers (`997 px`), Updates (`870 px`), Installed (`703 px`), Diagnostics (`605 px`), and Home `repo_btns` with wrapping `Gtk.FlowBox` action bars (`_make_action_bar()`), moved Updates dropdowns to a compact filter row, replaced Home's rigid 2-column `Gtk.Grid` (`698 px`) with a 1–2 column `Gtk.FlowBox`, and added `Pango.EllipsizeMode.END` to `OperationDrawer` title/progress labels (`681 px` → `216 px`) and Home's `/boot` progress bar — reducing `Adw.NavigationSplitView` max min-width from `1207 px` to `570 px`.
- **Completion Popups, Drawer State & Async Removals (`src/ulum/gui/window.py`)**: Updated `run_operation_stream()` to inspect `ExecutionResult` / list results and `exit_code == 130` (auto-closing the drawer on success/cancel and expanding `Live Output Log` on error), added `Adw.AlertDialog` completion popups across updates, removals, cleanups, kernel purges, and Doctor repairs (surfacing Doctor repair errors instead of false-healthy toasts), switched GUI `on_remove_clicked()` to async planning + streaming execution, and made Home urgency pill matching case-insensitive.
- **Polkit Session Caching (`assets/org.ulum.pkexec.policy`)**: Changed `<allow_active>` from `auth_admin` to `auth_admin_keep` (keeping `<allow_any>`/`<allow_inactive>` strict `auth_admin`), eliminating repeated password prompts during a single active maintenance session.
- **Self-Updater, Schedule & CLI Polish (`self_update.py`, `cli/app.py`, `snap.py`)**: Handled unwritable/root-owned rollback directories gracefully with a `chown` hint; hardened `ulum schedule --install` to guard missing `notify-send`, default empty counts, and report security update counts; fixed Snap `preserved_items` text when `complete=True`; clarified APT cache labels (`total .deb files; autoclean removes obsolete files only`); removed outdated `"in v0.4"` strings; and skipped full cross-source download-size scans during single-target/dry-run `ulum update`.
- Expanded test suite to **153/153 passing tests** (added `test_updates_persist_download_size_bytes_and_cached_orchestrator`, `tests/unit/test_ux_polkit_and_notifications.py`, `test_gui_all_views_and_drawer_fit_without_horizontal_overflow`, `tests/unit/test_audit_fixes_9_to_18.py`, and `tests/unit/test_uninstall_and_db_fixes.py`).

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
- Expanded test suite to **125/125 passing tests** (added `tests/unit/test_v070_features.py`, `tests/unit/test_system_cleanup.py`, and `tests/unit/test_review_regressions.py`, plus new widget assertions in `tests/unit/test_gui.py`).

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
