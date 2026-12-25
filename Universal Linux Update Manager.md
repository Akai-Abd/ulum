# Product Requirements Document (PRD)
# Universal Linux Update Manager (ULUM)

**Document version:** 1.1.0  
**Status:** Release v1.1.0 + Unreleased Security & Reliability Hardening (Helper `repo-copy`/`deb-install` signature enforcement, `sudo -n` helper routing, unattended `allow_root_refresh` gating, `OperationLock`/`prune_history` wiring, webhook SSRF/deduplication, AppImage unverified-checksum badges, streaming process-group cleanup & buffer cap, GUI cadence timer sync, `ulum` leftover self-protection, pre-release `compare_versions()`, expanded multi-distro matrix & manifest coverage, and tray singleton/recovery — **781/781 tests passing, 0 warnings**)  
**Product type:** Open-source Linux CLI utility, Native GTK4 + Libadwaita Desktop GUI, and `StatusNotifierItem` Tray Indicator  
**Target platforms:** Tier 1: Linux Mint `22*` and Ubuntu `24.04*` LTS; Tier 2: Ubuntu `24.10–26.04`, Debian `12/13`, Pop!_OS/Kali/Zorin/Elementary/neon/Raspbian, Fedora `41–44`, Arch Linux, EndeavourOS, Manjaro, CachyOS  
**Primary implementation language:** Python 3.12+  
**Proposed command:** `ulum` (CLI) / `ulum-gui` (GUI) / `ulum-tray` (Tray)

---

## 1. Executive summary

Universal Linux Update Manager (ULUM) is a Linux-first command-line application that provides one consistent interface for discovering installed software, checking for updates, updating applications, uninstalling applications, and reviewing verified leftover files.

Linux software is distributed through several independent ecosystems, including APT/DEB, Flatpak, Snap, AppImage, and application-specific installers. Each ecosystem has its own inventory, update, removal, permission, and data-retention behavior. ULUM will coordinate these native mechanisms through a modular adapter architecture rather than replacing package managers or attempting to manage their databases directly.

The product has two core capabilities:

1. **Update management:** discover supported applications, check for updates, preview changes, and execute user-approved updates.
2. **Application removal and cleanup:** uninstall applications through their original installation mechanism, analyze dependencies and residual files, and remove only items that are verified and explicitly approved.

ULUM must be honest about its limits. There is no reliable universal method to update or completely remove every arbitrary Linux application. AppImages, manually installed binaries, vendor installers, and custom scripts require identifiable metadata, manifests, or application-specific integrations. Unknown files must never be deleted merely because their names resemble an application name.

## 2. Problem statement

Linux users may install software through multiple package managers and manual installation methods. This creates several practical problems:

- Users must run different commands to inspect and update different software sources.
- Installed applications and available updates are spread across independent package ecosystems.
- Some applications do not provide update metadata through a system package manager.
- AppImages and manually installed applications may have no standard update or uninstall mechanism.
- Removing a package does not necessarily remove user data, caches, or application-specific configuration.
- Dependency cleanup can be risky when packages or libraries are shared.
- Users lack one consistent place to review update and removal history.

**Proposed solution:** provide one CLI and optional TUI that discovers supported software sources, delegates operations to their native tools, previews potentially destructive actions, and records the results.

## 3. Product goals

1. Detect the operating system, version, architecture, and available package managers.
2. Build a useful inventory of installed applications from supported sources.
3. Check and report available updates using each source's native mechanism.
4. Update one application, one source, or all supported applications.
5. Uninstall applications using the mechanism that owns their installation.
6. Offer standard, complete, and custom cleanup workflows with explicit safeguards.
7. Identify dependencies, application data, configuration, caches, and potential leftovers.
8. Preview operations before execution and require confirmation for destructive actions.
9. Maintain update and removal history with useful diagnostic information.
10. Support additional distributions and adapters without redesigning the core.

## 4. Non-goals

The initial product will not:

- Replace APT, Flatpak, Snap, or other native package managers.
- Directly edit package-manager databases.
- Guarantee updates for arbitrary binaries or software without update metadata.
- Guarantee complete removal of every trace of every application.
- Delete personal documents or user data by default.
- Automatically remove shared libraries or dependencies based only on name matching.
- Run arbitrary vendor scripts without explicit user configuration and review.
- Promise universal rollback; rollback depends on the package manager, filesystem, and available backups.
- Perform unattended system upgrades by default.

## 5. Target users and platforms

### 5.1 Target users

- Linux desktop users who install software from multiple sources.
- Linux Mint and Ubuntu users who want a centralized maintenance CLI.
- Developers and technical users who want inventory, diagnostics, and operation logs.
- Users who want to review application data and leftovers before uninstalling software.

### 5.2 Distribution support plan

| Distribution | Tier / Priority | Support expectation |
|---|---|---|
| Linux Mint `22*` | Tier 1 (`tier1`) | Full support (`DebianAptBackend`: APT, kernel cleanup, repo doctor, `reboot-required`) |
| Ubuntu `24.04*` LTS | Tier 1 (`tier1`) | Full support (`DebianAptBackend`: APT, kernel cleanup, repo doctor, `reboot-required`) |
| Fedora `41*` / `42*` | Tier 2 (`tier2`) | Supported (`FedoraDnfBackend` / `DnfAdapter`: `dnf5` preferred, `dnf` fallback, `needs-restarting -r`, `versionlock` holds) |
| Arch, EndeavourOS, Manjaro, CachyOS | Tier 2 (`tier2`) | Supported (`ArchPacmanBackend` / `PacmanAdapter`: `checkupdates` safe checks, read-only AUR `pacman -Qm`, `IgnorePkg` holds, `/usr/lib/modules` reboot check) |
| Ubuntu 26.04 LTS | Later validation | Compatibility testing before claiming support |
| Debian 12/13 | Secondary | Mapped to `DebianAptBackend` (not listed in `SUPPORTED_DISTROS` yet) |
| openSUSE | Future | Zypper adapter |

ULUM must detect unsupported distributions and explain which features are unavailable. It must not assume that every Debian-derived distribution has identical package-manager behavior.

## 6. Supported installation sources and adapters

Each adapter must implement a documented interface for detection, inventory, update discovery, update execution, removal planning, removal execution, and verification where the source supports those operations.

### 6.1 APT / DEB — MVP

Capabilities:

- Detect APT availability and distribution details.
- Inventory installed packages and versions (including multi-arch packages via `${binary:Package}`).
- Refresh repository metadata when requested and prior to bulk upgrades.
- Check available package upgrades and preserve security-pocket tags across multi-arch packages.
- Preview package changes where supported.
- Upgrade selected packages (allowing required new dependency packages such as kernel images) or all eligible packages.
- Remove packages and purge package-managed configuration.
- Identify automatically installed packages eligible for native autoremove analysis.
- Verify package state after operations.

Safety requirements:

- Use APT's dependency resolver; do not manually delete package files.
- Do not run broad `autoremove` as an invisible side effect of removing one application.
- Show packages proposed for removal before approval.
- Preserve package-manager locks and use native privilege handling.
- Distinguish package-owned configuration from user-level application data.

### 6.2 Flatpak — MVP

Capabilities:

- List installed Flatpak applications and runtimes (including GNOME Application Platform, Freedesktop SDK, Mesa).
- Identify installation scope (user or system), remote, application ID, branch, commit hash, and version where available.
- Qualify non-stable branch runtimes via `package_id//branch` to support parallel co-installed runtime branches (e.g. GNOME 50 and GNOME 51).
- Fall back to branch and active/latest commit hash when semantic versions are absent.
- Check and execute updates for both applications and shared runtimes across both `--system` and `--user` installations (including elevated `pkexec`/`sudo` sessions via `FLATPAK_USER_DIR` and `runuser`), disambiguating multi-branch `//stable` targets.
- Uninstall selected applications.
- Offer unused-runtime cleanup as a separately previewed action.
- Offer application data deletion only with explicit approval.

Safety requirements:

- Preserve the distinction between user and system installations.
- Do not assume an application ID is globally unique across installation scopes.
- Explain the effect of Flatpak's data-deletion options before using them.
- Preview unused runtimes and never remove a runtime still required by installed applications.

### 6.3 Snap — MVP

Capabilities:

- List installed snaps, versions, channels, and tracking information where available.
- Check refresh status using supported Snap interfaces.
- Refresh selected snaps or all eligible snaps.
- Remove selected snaps using Snap's native commands.
- Offer Snap data purge as an explicit destructive choice.
- Verify removal status.

Safety requirements:

- Delegate data and revision retention behavior to Snap.
- Explain that Snap may retain disabled revisions according to its own policies.
- Do not manually delete Snap-managed directories.

### 6.4 AppImage — Phase 2

Capabilities:

- Discover AppImage files in configured locations and known application directories.
- Record file path, file identity, size, modification time, and associated desktop entry where available.
- Detect update capability only when reliable update metadata or a supported updater is available.
- Integrate supported mechanisms such as AppImageUpdate when applicable.
- Remove the selected AppImage file and only verified, explicitly selected associated files.

Limitations:

- AppImage does not provide one universal update or uninstall protocol.
- A file's name or directory name is not sufficient proof of ownership.
- Do not remove shared data or user documents based on guessed associations.

### 6.5 Manually installed and vendor applications — Phase 3

Capabilities:

- Discover candidates in configured locations such as `/opt`, `~/.local/bin`, and user-selected directories.
- Track registered installation manifests.
- Support vendor-provided uninstallers or custom removal definitions only after user configuration and review.
- Support custom updater commands only when explicitly registered.

Limitations:

- Do not infer safe uninstall commands from executable names.
- Do not recursively delete `/opt`, `/usr/local`, home directories, or other broad paths.
- Do not overwrite or remove unknown binaries automatically.

### 6.6 Additional v1.0.0 & future adapters

Fedora (`DnfAdapter` / `dnf5`/`dnf`), Arch (`PacmanAdapter` / `pacman`/`checkupdates`, with read-only AUR `pacman -Qm` listing), and opt-in user-space developer tool adapters (`pipx`, `uv`, `npm`, `cargo` — disabled by default, zero `pkexec`) shipped in **v1.0.0** (see §7.28). Remaining future candidates include Zypper (openSUSE) and Homebrew on Linux, each requiring independent compatibility and safety testing before being marked supported.

## 7. Core product features

### 7.1 System detection and application inventory

ULUM should detect:

- Distribution ID, name, version, and base family.
- Kernel version and system architecture.
- Available package-manager executables and service status where relevant.
- Installed applications and package identifiers.
- Installation source and scope.
- Installed version and update status where available.
- Application installation path or manifest location where known.

Inventory records must preserve the original package identifier and source. Display names are not reliable unique identifiers.

### 7.2 Unified update checker

The checker should query each enabled adapter and present a consolidated report.

Example:

```text
Universal Linux Update Manager
System: Linux Mint 22.x

Sources detected: APT, Flatpak, Snap
Installed records: 185

Available updates:
  APT       12
  Flatpak    5
  Snap       2

Total update candidates: 19

Run `ulum update --dry-run` to preview changes.
```

Counts are illustrative. ULUM must report unavailable or failed sources separately rather than silently treating them as having zero updates.

### 7.3 Update execution

Users should be able to:

- Update a selected application.
- Update applications from one source.
- Update all supported applications.
- Exclude selected package identifiers.
- Preview proposed changes.
- Review package-manager output and exit status.
- Cancel operations when the underlying tool supports safe cancellation.

A bulk update must not imply distribution-release upgrades. System upgrades that change distribution versions are outside the MVP.

### 7.4 Application uninstaller and cleaner

The uninstaller is a core product capability.

It must identify the installation source and use the owning package manager or registered uninstall integration. It must create a removal plan before executing destructive actions.

Supported removal modes:

**Standard uninstall**
- Remove the selected application using its native mechanism.
- Preserve user configuration and application data unless the native source's behavior requires otherwise and the user is informed.
- Preserve shared dependencies.
- Do not run broad cleanup automatically.

**Complete uninstall**
- Perform the standard uninstall.
- Offer eligible unused dependency cleanup through the native package manager.
- Identify application-specific configuration, cache, logs, and data.
- Remove only verified application-owned files that the user has approved.
- Clearly list anything that cannot be safely attributed and leave it untouched.

**Custom cleanup**
- Allow the user to select cleanup categories individually.
- Show exact paths, ownership evidence, estimated size, and risk level.
- Require separate approval for personal data and broad or irreversible deletion.

“Complete” means the fullest safe cleanup ULUM can verify for that installation source. It is not a guarantee that every trace is removed.

### 7.5 Leftover discovery

The `leftovers` feature should identify candidates, not automatically delete them.

Potential evidence includes:

- Package-manager ownership records.
- Flatpak application ID and installation scope.
- Snap package identity and native data paths.
- AppImage registration or explicit user manifest.
- A custom installation manifest created or imported by the user.
- Known desktop entries and application-specific directories, when ownership is sufficiently established.

Each candidate must be classified:

- **Verified:** strong ownership evidence; eligible for a reviewed cleanup plan.
- **Probable:** naming or metadata suggests association but ownership is not conclusive; never auto-delete.
- **Unknown:** insufficient evidence; preserve.

### 7.6 History and diagnostics

Maintain separate update and removal histories, including:

- Application and package identifier.
- Installation source and scope.
- Previous and resulting versions, where available.
- Operation type and selected options.
- Start and finish timestamps.
- Success, failure, cancelled, or partial status.
- Exit code and sanitized diagnostic output.
- Files or dependencies removed, when reliably known.
- Data intentionally preserved.

Logs must avoid storing secrets, authentication tokens, or unnecessary personal file contents.

### 7.7 Notifications

Optional notifications:

- Updates available.
- Update completed or failed.
- Removal completed or partially completed.
- Cleanup candidates discovered.

Notifications must be opt-in or configurable and must not execute updates or removals by themselves.

### 7.8 Broken repository auto-repair (`AptRepoDoctor`)

- Automated detection of dead, expired, or 404 repositories in `/etc/apt/sources.list` and `/etc/apt/sources.list.d/*.list` / `*.sources`.
- In-place commenting of failing lines (`# DISABLED BY ULUM (404/broken): ...`), restoring `apt-get update` health without requiring manual terminal text editing.
- Exposed via CLI `ulum doctor --fix-repos` and 1-click "Fix 404 Repos" in the GUI Diagnostics view.

### 7.9 Obsolete Linux kernel & `/boot` partition cleanup (`KernelCleaner`)

- Detection and grouping of installed kernel packages (`linux-image-*`, `linux-headers-*`, `linux-modules-*`) by release.
- Strict safety model: preserves the active booted kernel (`uname -r`) and the latest fallback kernel.
- Safe purging of older orphaned kernels and residual `config-files` to recover hundreds of megabytes in `/boot`.
- Exposed via CLI `ulum cleanup --kernels` (supports `--dry-run`, `-y`) and 1-click "Clean Old Kernels" in the GUI Leftovers view.

### 7.10 Standalone AppImage desktop integration (`AppImageAdapter`)

- Auto-discovery of standalone `.AppImage` binaries across `~/Downloads`, `~/Applications`, and `~/.local/bin`.
- Auto-generation of clean XDG `.desktop` files in `~/.local/share/applications/` with executable bits (`chmod +x`).
- Automatic `update-desktop-database` trigger so AppImages appear immediately in the desktop application launcher.
- Exposed via CLI `ulum integrate [path] [--all]` and 1-click "Integrate AppImages" in the GUI Installed Applications view.

### 7.11 Pre-upgrade download size estimation & metered connection warnings

- Parses dry-run download archives across APT (`apt-get -s dist-upgrade`) and Flatpak (`flatpak remote-ls --columns=download-size`).
- Warns users when total download volume exceeds 1 GB (`⚠️ Large Download (> 1 GB)` badge in GUI and warnings in CLI before confirming).

### 7.12 In-app self-updater & GitHub release tracking (`SelfUpdater`)

- Queries GitHub Releases API with automated semantic version comparison against the running build.
- Shows release notes and provides 1-click automated downloading and installation of the updated `.deb` package directly within the app.
- Exposed via GUI Settings Dashboard ("ULUM Application Updates" card) and CLI `ulum self-update [--check]`.

### 7.13 Parallel, incremental, bounded engine (v0.4.0)

- Concurrently queries all enabled package managers (APT, Flatpak, Snap, AppImage) using Python `asyncio` and thread delegation.
- Enforces strict 30-second per-adapter timeouts so hanging remote repositories or network glitches do not freeze the tool.
- Reports failed or timed-out sources explicitly with elapsed runtime and error details (never silently reporting 0 updates).
- Caches inventory and update metadata in SQLite with a 1-hour TTL without poisoning the cache on `--source`-filtered checks or partial source failures, and honors `excluded_packages` during bulk upgrades.

### 7.14 Security-first origin tagging (`--security-only`) (v0.4.0)

- Inspects the origin pocket of pending APT updates (via `apt list --upgradable`).
- Tags packages originating from `-security` pockets (e.g. `noble-security`) with `urgency = "Security"`.
- Allows upgrading only security-critical packages via `ulum update --security-only` without requiring a full distribution or bulk package upgrade.

### 7.15 P0 safety hardening for system modifications (v0.4.0)

- **AptRepoDoctor**: Automatic creation of pre-modification backups (`<file>.ulum-backup-<timestamp>`) once per modified file, DEB822 `.sources` stanza-level commenting, path allow-list enforcement restricted to `/etc/apt/sources.list*`, and 1-click restore (`ulum doctor --restore-repos`).
- **KernelCleaner**: Active booted kernel (`uname -r`) guard, strict minimum 2-kernel safety rule (running kernel + newest fallback image) preventing unbootable systems, compiled DKMS driver inspection and warning, Timeshift/Snapper snapshot detection, and recovery instructions on partial purge failures.
- **SelfUpdater**: Mandatory cryptographic SHA256 checksum verification before installing release binaries/packages, local rollback preservation in `~/.local/share/ulum/rollback/`, and post-install launch smoke test.
- **AppImage Integration**: Collision detection and `.desktop.backup` preservation, path validation, and launcher unintegration (`ulum integrate --remove <id>`).

### 7.16 Comprehensive 8-point health diagnostics model v2 (`SystemDoctor`) (v0.4.0)

- Structured diagnostic inspection executing 8 ordered health checks:
  1. Distribution, kernel, architecture, and platform compatibility.
  2. Package manager availability (APT, Flatpak, Snap, AppImage).
  3. Repository health (active source counting, syntax checks, disabled entries).
  4. `/boot` partition storage and kernel inventory (critical alert if < 100 MB).
  5. SQLite database health, schema version (v3), and integrity check.
  6. Package manager lock health (active holding PIDs vs dead/stale lock files).
  7. Inventory scan freshness (checks if scan is older than 24h or missing).
  8. ULUM version and GitHub release check.
- Standardized exit codes (0 = healthy/degraded, 1 = failure, 2 = missing dependency) and pure JSON output (`ulum doctor --json`).
- Automated stale lock clearing (`ulum doctor --fix`) removing locks only if holding PID is dead, alongside `dpkg --configure -a` and `apt-get install -f -y`.

### 7.17 Native desktop GUI & transparent health score (v0.4.0; migrated to GTK4 + Libadwaita 1.5 in v0.6.0)

- Replaced embedded WebKit2 browser with an instant, native GTK desktop application with 7 dedicated views: Home (Bento Dashboard), Updates, Installed, Leftovers, Diagnostics, History, and Settings. (Originally built on GTK3 in v0.4.0; migrated to modular GTK4 + Libadwaita 1.5 in v0.6.0 — see §7.21.)
- Transparent 0-100 Health Score (`src/ulum/gui/health.py`, pure Python with zero GTK import) starting at 100 with itemized, visible deductions:
  - Pending Security updates (-5 pts each, max -30)
  - Pending Critical updates (-4 pts each, max -20)
  - Broken/404 repositories (-10 to -20 pts)
  - `/boot` storage pressure (-10 pts)
  - Stale locks (-10 pts)
  - No scan in last 24h (-10 pts)
  - Verified leftovers > 1 GB (-5 pts)
- Status labels: `Healthy` (`>= 85`), `Degraded` (`60–84`), `Action Required` (`< 60`).
- Prominent disclosure on Home and Updates views: *"Security urgency tagging is APT-only in v0.4"*.

### 7.18 Security & reliability hardening (v0.4.4)

- **Legacy Local API & Web Dashboard (subsequently removed in v0.6.0)**: Strict `urlparse` hostname checks on `Origin` and `Host` (`127.0.0.1`, `localhost`, `::1`), constant-time token checks (`secrets.compare_digest`), 1 MB `Content-Length` enforcement (400/413), thread-safe `CURRENT_OPERATION` snapshots, HTML escaping in diagnostics rows, and `sha256` forwarding on web self-update. The entire local HTTP server (`server.py`) and WebKit2 dashboard (`web/index.html`) were retired in v0.6.0.
- **Self-Updater**: Restricts HTTPS downloads to trusted GitHub release hosts (`github.com`, `objects.githubusercontent.com`, `release-assets.githubusercontent.com`), streams downloads with a 100 MB cap and incremental SHA256 verification, and prefers labeled `SHA256` checksums in release notes.
- **AppImage Security**: Blocks path traversal in `unintegrate_appimage`, escapes XDG `.desktop` field codes/quotes/newlines in `integrate_appimage`, and scopes execute bits to existing read permissions.
- **Privileged Safety & Diagnostics**: Treats `PermissionError` (`EPERM`) during lock PID checks as active holders (never stale locks), verifies `cp` exit codes in `AptRepoDoctor`, enforces exact release boundaries in DKMS warnings, routes elevated `--user` Flatpak operations through `runuser`, preserves multi-arch `Security` urgency tags, filters cached updates by `excluded_packages`, records removals in `operation_history`, handles dangling symlinks during cleanup, escapes Pango markup in GTK labels, and returns accurate non-zero CLI exit codes on failures.

### 7.19 Phase 1 performance optimizations & shared filesystem helpers (v0.5.0)

- **Shared Helpers (`src/ulum/utils/fs.py`)**: Centralizes `parse_byte_size()`, symlink-safe iterative `os.scandir()` `get_dir_size()`, and `remove_cleanup_candidates()` across adapters, planner, CLI, web API server, and GTK3 GUI.
- **Single-Pass Update & Download Size Checks**: `AptAdapter.check_updates()` parses `Need to get` from the existing `apt-get -s dist-upgrade` run and skips `dpkg-query` when zero updates are pending or cached DB records are supplied. `FlatpakAdapter.check_updates()` includes `download-size:f` in `remote-ls --updates`, and `SnapAdapter.check_updates()` skips `snap list` when clean or cached. `Orchestrator.check_updates_detailed()` caches `download_summary` so `ulum check` avoids duplicate adapter queries.
- **Selective Post-Update Re-Sync & Batched Leftovers**: `Orchestrator.scan_all(sources=...)` re-scans only sources that succeeded during updates. `LeftoverScanner` replaces N+1 `verify_state()` calls with one fail-safe `list_installed()` call per active adapter.
- **Non-Blocking GTK3 Main Thread**: `MainWindow` renders cached DB inventory immediately while running `SystemDoctor` checks asynchronously without locking the window, executes `KernelCleaner.plan_cleanup()` in a background thread, and guards background UI callbacks against window destruction.
- **Planned UI Direction (Phase 3)**: Modern GTK4 + Libadwaita (`gir1.2-gtk-4.0`, `gir1.2-adw-1`) migration.

### 7.20 Phase 2 streaming progress, unprivileged GUI helper, schema v3 & rollback (v0.5.0)

- **Live Streaming & Cancellation (`src/ulum/utils/process.py`, `src/ulum/gui/window.py`)**: Added `run_cmd_stream()` using `Popen` + `selectors` with timeout enforcement and `threading.Event` cancellation (`terminate` → `kill`). Wired into APT/Flatpak/Snap updates, kernel purges, self-updates, and rollbacks via a non-blocking collapsible GTK3 **Live Operation Drawer** (`Gtk.Revealer`, pulsing `Gtk.ProgressBar`, expandable monospace log, **Cancel**/**Dismiss** controls).
- **Unprivileged GUI + Narrow `pkexec` Helper (`src/ulum/utils/helper.py`, `scripts/build_deb.sh`, `assets/org.ulum.pkexec.policy`, `run_gui.sh`)**: Runs `ulum-gui` / `ulum gui` directly as the desktop user without `xhost +SI:localuser:root`. Only strictly allow-listed actions (`apt-update`, `apt-upgrade`, `apt-remove`, `apt-purge`, `apt-fix-broken`, `dpkg-configure`, `snap-refresh`, `snap-remove`, `flatpak-system-update`, `flatpak-system-uninstall`, `kernel-purge`, `deb-install`) execute through `/usr/bin/ulum-helper` via `pkexec`.
- **Schema v3 Scope-Aware Updates (`src/ulum/db/migrations.py`, `src/ulum/db/repository.py`)**: Migrates `updates` to include `source_scope` with `UNIQUE(source, source_scope, package_id)` and scope-aware joins/deletes so co-installed `system` and `user` Flatpaks never collide.
- **Real Rollback `.deb` Archiving (`src/ulum/utils/self_update.py`, CLI/GUI)**: Archives the installed `ulum` package via `dpkg-repack` before self-updates (retaining the 3 newest archives), validates rollback targets against path traversal/symlinks, and executes real downgrades via `ulum self-update --rollback` or the GUI **Restore Previous Rollback** button.

### 7.21 Phase 3 GTK4 + Libadwaita 1.5 redesign & performance polish (v0.6.0–v0.6.2)

- **Modular GUI Architecture (`src/ulum/gui/`)**: Replaced the 1,658-line GTK3 `window.py` with focused modules: pure-Python `health.py` (`calculate_health_score`, testable without GTK), `models.py` (`GObject.Object` list models), `dialogs.py` (async `Adw.AlertDialog` / `Adw.Dialog` helpers without blocking `dialog.run()`), `drawer.py` (collapsible `OperationDrawer` using `Gtk.Revealer`), and `window.py` (`UlumApplication` + `MainWindow`).
- **GTK 4.14 + Libadwaita 1.5 Shell**: Adopts `Adw.NavigationSplitView` (7 sidebar views with live update and leftover count badges), responsive `Adw.Breakpoint` (`max-width: 720sp`), `Adw.ViewStack`, `Adw.ToastOverlay`, `Adw.PreferencesPage`/`PreferencesGroup`/`ActionRow`/`SwitchRow` (persisting enabled adapters to `config.toml`), `Gtk.ColumnView` + `Gio.ListStore` + `Gtk.CustomFilter` + `Gtk.DropDown`, and markup-safe `set_use_markup(False)` on dynamic rows. Uses GTK4/Adw 1.5-safe widgets (`Gtk.Spinner`, `Gtk.Revealer`) for compatibility with Ubuntu 24.04 and Linux Mint 22.
- **Clean Cutover (Option A)**: Removed legacy `WebDashboardWindow`, `src/ulum/gui/server.py`, `src/ulum/gui/web/index.html`, and `tests/unit/test_server.py`. Updated Debian packaging (`scripts/build_deb.sh`) and CI (`.github/workflows/release.yml`) from `gir1.2-gtk-3.0` / `gir1.2-webkit2-4.1` to `gir1.2-gtk-4.0` / `gir1.2-adw-1`, removing the strict `|| pytest -v` fallback in CI so GUI test failures fail loudly.
- **Startup & List Performance (`v0.6.1`)**: Removed eager `set_tooltip_text()` calls inside `Gtk.ColumnView`'s `on_bind` handler (cutting real-display startup from ~4.9 s to ~0.30 s across 2,382 installed apps, 77 leftovers, and 50 history rows), switched `reload_updates_data`, `reload_installed_data`, `reload_leftovers_from_db`, and `reload_history_data` from `remove_all()` + `append()` loops to batched `Gio.ListStore.splice()`, and added `set_size_request(360, 294)` to eliminate Libadwaita minimum-size breakpoint warnings.
- **Legacy NVIDIA Renderer Compatibility (`v0.6.2`, updated in `v1.1.0`)**: `_configure_gsk_renderer()` detects proprietary NVIDIA kernel module versions `< 500` (via `/proc/driver/nvidia/version`) after importing `Gtk` (before display initialization) and selects `cairo` on GTK ≥ 4.18 (where the legacy OpenGL renderer was removed and `ngl` was renamed to `gl`) or `gl` on GTK < 4.18. Overrides unset values, `ngl` (exported unconditionally by Linux Mint's `/etc/X11/Xsession.d/01mint` when `eglinfo -B -p surfaceless` reports `llvmpipe`), and `gl`/`opengl` on GTK ≥ 4.18 while respecting explicit non-GL user overrides (`cairo`, `vulkan`) and leaving newer/non-NVIDIA drivers untouched.

### 7.22 Reboot detection, pre-flight confirmation, JSON CLI, holds, system cleanup & selective leftovers (v0.7.0)

- **Reboot-Required Detection (`src/ulum/core/system.py`, Doctor, CLI, GUI)**: `get_reboot_status()` checks `/var/run/reboot-required` and deduplicates `/var/run/reboot-required.pkgs`. Surfaced in `SystemDoctor.check_boot_health().details`, `ulum check` (human and `--json`), post-update `ulum update` summaries, and a dismissible Home `Adw.Banner` in GTK4.
- **GUI Pre-Flight Update Confirmation (`src/ulum/gui/dialogs.py`, `src/ulum/gui/window.py`)**: Added `show_update_confirm_dialog()` summarizing target count, estimated download size, metered connection warning (> 1 GB), and kernel/reboot notice before invoking `pkexec` on `Update All`, `Security Only`, or `Update Selected`.
- **Structured `--json` Output & Reliable Systemd Timer (`src/ulum/cli/app.py`)**: Added `--json` output to `ulum check`, `ulum list`, `ulum leftovers`, `ulum hold`, and `ulum cleanup --orphans/--cache`. Updated `ulum schedule --install` unit files to parse `ulum check --json` via Python instead of `grep`ping Rich tables.
- **Package Holds & Exclusions (`src/ulum/core/config.py`, `src/ulum/core/orchestrator.py`, CLI/GUI)**: Exposed `config.excluded_packages` via `ulum hold [--add|--remove|--list|--json]`, the Updates **Hold** button, and Settings **Held & Excluded Packages** group alongside read-only `apt-mark showhold`. Filtered exclusions in GUI `reload_updates_data()` and `on_update_security_only_clicked()`.
- **Scope-Aware Deletes & Stale Cache Guard (`src/ulum/core/orchestrator.py`)**: Passed `source_scope` into `repo.delete_update()` (via `target_scopes` and unambiguous lookup) and forced live `check_updates(refresh=False)` during bulk updates with exclusions when `last_check_at` is older than 1 hour. Replaced hardcoded `"v3"` schema label in Settings with `CURRENT_SCHEMA_VERSION`.
- **Safe System & Runtime Cleanup (`src/ulum/removal/system_cleanup.py`, `src/ulum/utils/helper.py`)**: Added `SystemCleaner` for previewed `apt-get autoremove`, `apt-get autoclean`, unused Flatpak runtimes (`--system`/`--user`), and disabled Snap revisions (`snap list --all`), strictly allow-listed in `ulum-helper` (`apt-autoremove`, `apt-autoclean`, `flatpak-system-uninstall-unused`, `snap-remove-revision`). Exposed via `ulum cleanup --orphans --cache [--json]` and GUI **Clean Orphans & Cache**.
- **Selective Leftovers & Ignore List (`config.toml`, `LeftoverScanner`, CLI/GUI)**: Persisted `ignored_leftovers` in `config.toml`, filtered ignored entries in `LeftoverScanner`, added `ulum leftovers --ignore/--unignore`, and added **Delete Selected** and **Ignore Selected** buttons in the GUI Leftovers view.

- **Safe Application Removal Hardening (`flatpak.py`, `apt.py`, `snap.py`, `helper.py`, `repository.py`, `orchestrator.py`, `kernels.py`, `window.py`)**:
  - **Flatpak (`pkexec` & multi-branch safe)**: Removed `--delete-data` from `FlatpakAdapter` and `ulum-helper` (`flatpak-system-uninstall`) to avoid `Cannot autolaunch D-Bus without X11 $DISPLAY` under `pkexec` (`RemovalExecutor` cleans `~/.var/app/<app_id>` as the desktop user), added `--noninteractive`, disambiguated multi-branch refs (e.g. `//stable` when `master` is also installed), normalized `//stable` during shared-data comparison, and preserved `~/.var/app/<app_id>` whenever another branch/scope remains installed or `flatpak list` cannot verify installed branches.
  - **Scope-Aware Removal**: Added validated, normalized optional `scope` filtering (`system`/`user`) to `Repository.get_application_by_id()`, `Repository.delete_application()`, `Orchestrator.plan_removal()`, and CLI `ulum remove --scope`, wired `source_scope` from `MainWindow.on_remove_clicked()`, and refreshed the Updates list/badge after GUI removals.
  - **APT Hard Reverse-Dependency Check**: Extracted shared `_RDEPENDS_HARD_FLAGS` for `apt-cache rdepends --installed` (`--no-recommends`, `--no-suggests`, `--no-conflicts`, `--no-breaks`, `--no-replaces`, `--no-enhances`), ignored 4-space-indented alternative continuation lines, deduplicated results, and blocked unsafe plans consistently in both CLI and GUI.
  - **Accurate Audit & Clean-Kernel Behavior**: Returned empty `removed_items` on failed removals across APT/Flatpak/Snap, skipped `update_history`/`operation_history` writes when `dry_run=True` in `execute_updates()`, isolated `tests/integration/test_cli.py` from the live user DB/config, and treated clean systems with zero obsolete kernels as `is_safe=True` so `ulum cleanup --kernels` exits `0`.
  - **Helper, GUI & Hygiene Hardening (`helper.py`, `self_update.py`, `window.py`, `apt.py`, `snap.py`, `flatpak.py`, `leftovers.py`, `cli/app.py`)**: Added strictly allow-listed `rm-stale-lock` (exact 4 APT/dpkg lock files) and `repo-copy` (non-symlink APT sources and `.ulum-backup-*` targets) actions to `ulum-helper`; made `SelfUpdater` handle unwritable/root-owned rollback directories gracefully without crashing upgrades; ran GUI `on_remove_clicked()` planning asynchronously and execution via `run_operation_stream()`; added `DEBIAN_FRONTEND=noninteractive` to `AptAdapter.execute_native_removal()`; extended `AptAdapter` and `LeftoverScanner` to cover `~/.local/state` and expanded `GENERIC_SYSTEM_DIRS` (e.g. `pipewire`, `wireplumber`, `xdg-desktop-portal`, `gvfs`); clarified that APT cache size reflects total `.deb` files (`autoclean` removes obsolete files only); normalized Home urgency pill case matching; removed stale `"in v0.4"` strings; added Snap base/core and Flatpak runtime removal warnings (and fixed Snap `preserved_items` text when `--purge` is active); and skipped full-system download-size scans during single-target or dry-run `ulum update`.

  - **Responsive GUI Layout Hardening (`window.py`, `drawer.py`)**: Replaced rigid horizontal `Gtk.Box` action toolbars in Home (`repo_btns`), Updates, Installed, Leftovers, and Diagnostics with wrapping `Gtk.FlowBox` bars (`_make_action_bar()`), moved Updates source/urgency dropdowns into a compact filter row, replaced Home's rigid 2-column `Gtk.Grid` with a responsive 1–2 column `Gtk.FlowBox`, and added `Pango.EllipsizeMode.END` to `OperationDrawer` title/progress labels (and `/boot` progress bar), reducing `Adw.NavigationSplitView` minimum width from `1207 px` (clipping the right-side close button in `1100×720`) to `<= 570 px` across all 7 tabs.
  - **Completion Popups, Polkit Session Caching & Auto-Notifications (`assets/org.ulum.pkexec.policy`, `cli/app.py`, `gui/window.py`)**: Changed Polkit `allow_active` to `auth_admin_keep` (keeping `allow_any`/`allow_inactive` strict `auth_admin`) so active desktop sessions enter their password once per maintenance window instead of once per command; updated `run_operation_stream()` to detect `ExecutionResult.success == False` and `exit_code == 130` (auto-closing drawer on success/cancel, expanding log on error); added completion `Adw.AlertDialog` popups for updates, removals, cleanups, kernel purges, and Doctor repairs (plus surfacing Doctor repair errors); added silent zero-password startup update checks with `Gio.Notification`/`notify-send` alerts; hardened `ulum schedule --install` to guard `notify-send`/empty counts and include security counts; and added a **Daily Background Update Check** switch in GUI Settings.

### 7.23 Uninstall safety, selective cleanup, changelogs, snapshots, multi-select, dashboard polish & update channels (v0.8.0)

- **Flatpak Permission-Store Cleanup & App/Runtime Separation (`flatpak.py`, `snap.py`, `gui/models.py`, `gui/window.py`)**: Exported `is_flatpak_runtime()` and `is_snap_base()`, listed dependent installed apps inside Flatpak runtime removal warnings, added a **Type** column and `Apps Only` / `Runtimes & Bases` dropdown filter in Installed Software, and ran `flatpak permission-reset <app-id>` as the desktop user during Complete Uninstall when no other branch/scope shares the app ID.
- **Real APT Removal Simulation & Orphan Autoremove (`apt.py`, `core/models.py`, `removal/planner.py`, `gui/dialogs.py`)**: Added `AptAdapter.parse_apt_removal_simulation()` running `apt-get -s purge/remove` to populate exact `packages_to_remove`, `dependencies_to_remove`, and `freed_package_bytes` (summed with residual directories in `RemovalPlanner`). Added an optional **Also autoremove orphaned dependencies** checkbox in `show_removal_confirm_dialog()` triggering `apt-get autoremove -y` after a successful purge.
- **Interactive Selective Cleanup Dialog (`gui/dialogs.py`, `gui/window.py`)**: Added per-folder `Gtk.CheckButton` controls (checked by default) inside Complete Uninstall confirmation dialogs with live freed-size total updates, passing only checked residual candidates to `RemovalExecutor` via `on_confirm_plan`.
- **Update Changelogs & Release Notes Preview (`apt.py`, `flatpak.py`, `snap.py`, `orchestrator.py`, `cli/app.py`, `gui/dialogs.py`, `gui/window.py`)**: Added `get_changelog()` across APT (`apt-get changelog`), Flatpak (`flatpak remote-info --log`), and Snap (`snap info`), exposed via `Orchestrator.get_changelog()`, `ulum changelog <id>`, and the GUI **Inspect Changelog** button + scrollable monospace `Adw.Dialog`.
- **Pre-Update & Pre-Kernel Snapshots (`removal/kernels.py`, `utils/helper.py`, `gui/dialogs.py`, `gui/window.py`)**: Added `KernelCleaner.create_snapshot()` supporting `timeshift` and `snapper` (returning an explicit message for raw `btrfs`), allow-listed `snapshot-create` in `ulum-helper` with strict tool/comment validation, and wired optional snapshot checkboxes into update and kernel cleanup confirmation dialogs (aborting safely if snapshot creation fails).
- **Multi-Select Bulk Operations & Per-Row Status (`gui/models.py`, `gui/window.py`)**: Added GObject `selected` properties and checkbox columns + **Select all** toggles to Updates and Leftovers `ColumnView`s (preserving `Gtk.SingleSelection` compatibility) so `Update Selected`, `Hold`, `Delete Selected`, and `Ignore Selected` operate on all checked rows, plus a live-bound `status_label` column (`Pending` / `Updating...` / `Done` / `Failed`) on Updates rows.
- **`pkexec`-Only Stale Lock Repair & Fallback Diagnostics (`doctor/health.py`, `utils/process.py`)**: Allowed `SystemDoctor.repair_stale_locks()` to proceed on `pkexec`-only systems (no `sudo` required) and added warning logs whenever `_prepare_cmd_and_env()` falls back to direct `pkexec` instead of `/usr/bin/ulum-helper`.
- **Dashboard UI Polish (`gui/window.py`)**: Switched pill, badge, and table cell colors to Libadwaita theme-safe semantic tokens (`@error_color`, `@warning_color`, `@accent_color`, `@success_color`); added Home Hero **Check Updates** / **Update All (N)** actions, `"Checked … · Scanned …"` freshness readout, snapshot readiness badge, and clickable deduction fix chips; removed `set_homogeneous(True)` on the Home bento grid for balanced card heights and replaced the duplicate Leftovers quick action with **Clean Orphans & Cache**; added `Adw.StatusPage` empty states across Updates, Installed, and Leftovers; added status icons and relative timestamps to Recent Operations; and color-coded Updates `Urgency` and `Status` cells.
- **Stable / Nightly Self-Update Channel (`core/config.py`, `utils/self_update.py`, `cli/app.py`, `gui/window.py`, `.github/workflows/release.yml`)**: Added persisted `update_channel` (`"stable"` | `"nightly"`), `--channel` on `ulum self-update`, an **Update Channel** `Adw.ComboRow` in Settings, and extended GitHub Actions CI to publish rolling `nightly` pre-releases on pushes to `main` (after `pytest` passes) with `make_latest: "false"` alongside normal `v*` tag releases.

### 7.24 GTK4 + Libadwaita UI/UX overhaul (v0.8.1)

- **Modular GUI Views & Shared Widgets (`src/ulum/gui/widgets.py`, `src/ulum/gui/views/`)**: Split view construction and reusable builders out of `window.py` into `widgets.py` and `views/{home,updates,installed,leftovers,doctor,history,settings}.py`.
- **Contextual HeaderBar Action & Primary Menu (`src/ulum/gui/window.py`)**: Added a view-contextual HeaderBar primary action button and a primary menu containing **View Last Log**, **Keyboard Shortcuts**, and **About ULUM**.
- **Two-Line Compact Sortable Tables (`widgets.py`, `views/{updates,installed,leftovers,history}.py`)**: Migrated tabular views to compact two-line `Gtk.ColumnView` layouts backed by `Gtk.SortListModel` with lazy hover tooltips and recycle/sorter edge handling.
- **Unified Filter Strips & Contextual Bottom `SelectionBar` (`widgets.py`, `views/{updates,installed,leftovers}.py`, `window.py`)**: Consolidated filtering controls into wrapping filter bars and moved multi-row bulk actions into a revealable bottom `SelectionBar` driven by current checkbox selections (with per-row checkbox accessible labels).
- **View States, Failure Banner, Ignored Leftovers & Rollback Guard (`views/{updates,installed,leftovers,doctor,settings}.py`, `window.py`)**: Added `Gtk.Stack` state handling (`loading` / `empty` / `filtered_empty` / `list` on Updates and Installed; `loading` / `empty` / `list` on Leftovers; `empty` / `filtered_empty` / `list` on History), a source-failure `Adw.Banner` on Updates (switching the empty state to **Check Incomplete** on partial failure), an **Ignored Leftovers** `Adw.PreferencesGroup` with 1-click restore, and a rollback availability guard disabling **Restore Previous Rollback** when no rollback `.deb` archive exists.
- **Balanced Responsive Home Dashboard (`views/home.py`, `window.py`)**: Replaced the Home layout with a balanced 2×2 `Gtk.Grid` collapsing cleanly to 1 column at the `max-width: 720sp` `Adw.Breakpoint`, plus busy-guard sync on the Home Check button and narrow-screen hardening across views.
- **Keyboard Accelerators & Native Shortcuts Dialog/Window (`src/ulum/gui/shortcuts.py`, `window.py`)**: Added `APP_ACCELERATORS` (`F5`/`<Control>r`, `<Control>f`, `<Control>1..7`, `<Control>question`, `<Control>q`, plus `Escape` handling) and a modal shortcuts view accessible from the primary menu and `Ctrl+?` — building `Adw.ShortcutsDialog` (`Adw.ShortcutsSection` + `Adw.ShortcutsItem`) on libadwaita ≥ 1.8 and falling back to `Gtk.ShortcutsWindow` on libadwaita < 1.8, with `MainWindow` handling both `Adw.Dialog` (`present(self)` + `"closed"`) and `Gtk.Window` (`present()` + `"destroy"`).
- **Operation Drawer, Changelog Copy & History Ergonomics (`drawer.py`, `dialogs.py`, `models.py`, `views/history.py`, `window.py`)**: Added **Copy Log**, `.error` progress bar styling, `.destructive-action` Cancel styling, smart scroll lock, and preserved last log (**View Last Log**) in `OperationDrawer`; added a **Copy** button in `show_changelog_dialog()`; and added History search, refresh, color-coded status column, and `show_history_error_dialog()` with **Copy**.
- **Contrast, Dialog Layout & Markup Safety (`dialogs.py`, `window.py`)**: Refined semantic status contrast, restricted `.monospace` styling to `Adw.ActionRow` subtitles via `_apply_monospace_subtitle()`, converted the orphan autoremove checkbox to an `Adw.ActionRow` prefix widget, enabled `set_use_markup(False)` on `Adw.Toast`, and updated stale schema copy.

### 7.25 Security, data-safety, reliability & packaging/CI hardening (v0.8.1)

- **Privilege-Boundary & Helper Hardening (`src/ulum/utils/helper.py`, `src/ulum/utils/process.py`, `scripts/build_deb.sh`)**:
  - Run `/usr/bin/ulum-helper` under isolated mode (`python3 -I -m ulum.utils.helper`).
  - Hardened `repo-copy` with owner UID checks, approved source locations (blocking non-`/tmp` `TMPDIR` root bypasses; allowing only `/tmp` when running as root), size caps (`_MAX_APT_SOURCE_BYTES`), and strict APT `.list` / DEB822 field & URI scheme validation.
  - Hardened `deb-install` with ancestor symlink/world-writable checks, staging, and size limits (`_MAX_DEB_BYTES`).
  - Hardened `apt-upgrade` with `_APT_UPGRADE_PKG_RE` to block removal suffixes (e.g. `curl-`) and pocket switches (e.g. `curl/experimental`).
  - Re-checked lock liveness via `fuser` inside `rm-stale-lock` (handling empty stdout and PID parsing safely).
  - Updated `_build_pkexec_cmd()` in `process.py` to fail closed (refuse direct `pkexec` fallback when `/usr/bin/ulum-helper` is installed unless `ULUM_ALLOW_DIRECT_PKEXEC=1` is explicitly set for local dev).
- **Self-Update Integrity (`src/ulum/utils/self_update.py`)**: Added `_is_allowed_https_url()`, `_PinnedRedirectHandler`, and `_open_pinned_url()` to enforce HTTPS and pin redirects hop-by-hop (`api.github.com` for API checks, `ALLOWED_DOWNLOAD_HOSTS` for `.deb` downloads); tightened release-note SHA256 parsing to require an explicit `SHA256`/`SHA-256` label; and re-verified the downloaded `.deb` using `_sha256_file()` (`O_NOFOLLOW | O_NONBLOCK`, regular-file check) after rollback archiving before privileged installation.
- **Fail-Closed Path Safety, Leftovers & Config Preservation (`safety.py`, `fs.py`, `executor.py`, `leftovers.py`, `config.py`)**:
  - `SafetyValidator.validate_cleanup_path()` now fails closed on any exception across path resolution, system blacklist, protected user paths, cleanup base lookup, and symlink checks.
  - Replaced direct `shutil.rmtree()` in `RemovalExecutor` with `safe_remove_path()`, which performs a top-level `_open_dir_nofollow()` (`O_NOFOLLOW`) + `(st_dev, st_ino)` check before `shutil.rmtree()`.
  - Expanded `GENERIC_SYSTEM_DIRS` (case-insensitive) to protect developer/browser/security/container folders (`git`, `Code`, `ssh`, `gnupg`, `keyrings`, `mozilla`, `google-chrome`, `BraveSoftware`, `JetBrains`, `docker`, `obs-studio`, `discord`, `VirtualBox`, `go-build`, `npm`, `cargo`, `rustup`) and checked `.desktop` `StartupWMClass`/`Exec` tokens before classifying leftovers.
  - Protected corrupt `config.toml` files via `ConfigCorruptError` (refusing silent overwrites until fixed or removed) and wrote updates atomically using `NamedTemporaryFile`.
- **Concurrency, Persistence, Logging & Cache Correctness (`database.py`, `migrations.py`, `repository.py`, `oplock.py`, `logging.py`, `system.py`, `orchestrator.py`, `apt.py`)**:
  - Added `PRAGMA busy_timeout = 5000`, atomic pre-migration SQLite backups (`<db>.bak-v<old>`, preserving existing non-empty backups), `Repository.prune_history(max_rows=1000)`, and cross-process `OperationLock` (`fcntl.flock`) (both ship as standalone primitives; wiring into CLI/GUI/orchestrator callers is follow-up work).
  - Added `RotatingFileHandler` (`~/.local/state/ulum/ulum.log`, 1 MB × 3) while skipping user-home log writes when running elevated for a desktop user (`PKEXEC_UID` / `SUDO_USER`).
  - Switched `SUPPORTED_DISTROS` to family matching (`"22*"`, `"24.04*"`), invalidated update caches when `/var/lib/dpkg/status` `mtime` is newer than `last_check_at`, preserved existing inventory rows on unexpected empty adapter scans, and surfaced non-zero bulk `apt-get update` refresh errors as failed `ExecutionResult`s.
- **Packaging & CI Verification (`scripts/build_deb.sh`, `assets/ulum.desktop`, `.github/workflows/ci.yml`, `.github/workflows/release.yml`, `src/ulum/gui/views/home.py`)**: Added `pkexec` and `psmisc` (provides `fuser` for `rm-stale-lock`) dependencies, executable `postinst`/`prerm` maintainer scripts, generated Debian changelog + copyright docs, normalized file permissions, fixed `assets/ulum.desktop` to `Categories=System;PackageManager;`, pinned GitHub Actions to commit SHAs, added PR CI (`.github/workflows/ci.yml`), gated both CI and release workflows on `pytest`, `desktop-file-validate`, `lintian --fail-on error`, and a real `dpkg`/APT install + `/usr/bin/ulum-helper` rejection smoke test, and enabled wrapping on Home bento card headings so Ubuntu runner fonts stay within the `560px` minimum-width budget.

### 7.26 Trust, visibility & safety enhancements (v0.9.0)

- **Foundations, `apt-mark` Preservation & Audit Wiring (`utils/logging.py`, `doctor/health.py`, `adapters/apt.py`, `utils/helper.py`, `core/orchestrator.py`, `cli/app.py`, `gui/window.py`)**:
  - Honored `config.log_level` safely in `setup_logger()` (with `ULUM_DEBUG=1` taking precedence).
  - Passed `load_config().update_channel` to System Doctor check 8 and accepted `pkexec` in Doctor check 3; kept `Recommends: dpkg-repack` in `scripts/build_deb.sh`.
  - Snapshotted `apt-mark showauto` before targeted APT updates and restored auto status only for previously auto-installed packages (native architecture aliasing only) via allow-listed `apt-mark-auto` without masking `apt-get` failure exit codes.
  - Enforced `config.require_confirmation` via `should_prompt_update_confirmation()` while still prompting on critical safety warnings (battery `< 15%`, battery `< 30%` on kernel updates, kernel/reboot updates, running Snap target, metered large/unknown download) unless `--yes` is explicitly passed in CLI.
  - Populated `previous_version`/`new_version` history records and wired `record_self_update()`, `record_repo_fix()`, `record_kernel_clean()`, and `record_appimage_integration()` into CLI workflows; required successful self-updates before setting `verified=1`; isolated live bulk update snapshots with `<bulk>` fallback when unfiltered cache is stale.
- **APT Phased & Kept-Back Update Transparency (`adapters/apt.py`, `core/orchestrator.py`, `db/repository.py`, `cli/app.py`, `cli/display.py`, `gui/models.py`, `gui/views/updates.py`, `gui/window.py`)**:
  - Parsed multi-line `"deferred due to phasing"` and `"kept back"` blocks from `apt-get -s dist-upgrade` via `parse_apt_deferred_updates()`, with optional `apt-cache policy` phasing percentage lookup (`AptAdapter.lookup_phasing_note()`).
  - Persisted `update_status` and `deferral_note` in Schema v5, keeping deferred packages excluded from default `Update All` / CLI upgrades while surfacing them via `print_deferred_updates_table()`, additive `deferred_updates` in `ulum check --json`, and the GUI Updates **Show deferred** toggle, hidden-count banner, and hover tooltips.
- **Unprivileged Pre-Flight Safety Guards (`src/ulum/core/preflight.py`, `cli/app.py`, `gui/dialogs.py`, `gui/views/home.py`, `gui/window.py`)**:
  - Added graceful, locale-pinned (`LC_ALL=C`) probes handling missing binaries or unreadable `/sys`/`/proc` entries: `check_metered_connection()` (`nmcli` / `gdbus`), `check_power_state()` (sysfs ignoring peripheral device batteries, with `upower` fallback), and `find_running_apps()` (`/proc/<pid>/comm` and `cmdline`).
  - Integrated `evaluate_preflight()` into `ulum check` (human warnings + additive `preflight` JSON key), `ulum update` (including `--skip-running` with token-boundary filtering, honoring `excluded_packages`, and deduplicating large-download warnings), `ulum remove`, async Home dashboard pre-flight chips, and `show_update_confirm_dialog()`.
- **Post-Update Systemd Health Diffing (`src/ulum/core/health_diff.py`, `core/orchestrator.py`, `cli/app.py`, `gui/window.py`)**:
  - Captured `systemctl --failed` units and running kernel version before and after updates via `capture_system_baseline()` / `compute_health_diff()`, alerting on newly failed units in CLI summaries (Rich-markup-escaped) and aggregated GUI post-update dialogs while clearing stale diff state on cancel/re-runs.
- **Snap & Flatpak Revert Recovery (`adapters/snap.py`, `adapters/flatpak.py`, `utils/helper.py`, `core/orchestrator.py`, `cli/app.py`, `cli/display.py`, `gui/models.py`, `gui/views/history.py`, `gui/window.py`)**:
  - Added allow-listed `ulum-helper` actions `snap-revert` and `flatpak-system-update-commit` with strict commit SHA (`\A[0-9a-f]{40,64}\Z`) and package/ref validation.
  - Captured active commits/revisions for rollback, implemented `SnapAdapter.revert_package()`, `FlatpakAdapter.revert_to_commit()`, and `Orchestrator.revert_update()`, added `ulum revert <history_id> [--dry-run] [--yes]`, added monospace **Versions** columns (`format_version_transition()`) in CLI/GUI History, and added the **Revert Selected** button in GUI History.

### 7.27 Complete desktop maintenance enhancements (v0.10.0)

- **Firmware Updates Adapter with Strict AC/Battery Guard (`src/ulum/adapters/fwupd.py`, `core/models.py`, `core/config.py`, `core/orchestrator.py`, `utils/helper.py`, `gui/widgets.py`, `gui/views/{updates,settings}.py`)**:
  - Added `SourceType.FWUPD` and `FwupdAdapter` querying `fwupdmgr get-devices --json` and `fwupdmgr get-updates --json` (validating device IDs via `_is_valid_device_id()`).
  - Enforced `FwupdAdapter.check_power_guard()` before executing updates: requires `on_ac is True` or `battery_percent >= 30`, failing closed on unreadable `/sys/class/power_supply` or low battery.
  - Refused unattended/scheduled firmware updates (`Orchestrator.execute_updates()` excludes `fwupd` when `unattended=True`), added allow-listed `ulum-helper` actions `fwupd-refresh` and `fwupd-update`, wired `"fwupd"` into default `enabled_adapters` and Settings **Firmware (fwupd)** switch, and surfaced `lbl_upd_fwupd_banner` in GUI Updates.
- **Expanded System Cleanup, Flatpak Runtime Owners & Cautious `~/.local/share` (`utils/helper.py`, `removal/system_cleanup.py`, `adapters/flatpak.py`, `removal/leftovers.py`, `cli/app.py`, `gui/views/leftovers.py`)**:
  - Added allow-listed `ulum-helper` actions `apt-purge-rc`, `snap-clean-cache` (regular files directly in `/var/lib/snapd/cache`, skipping symlinks/subdirectories), `journal-vacuum` (strictly restricted to `100M`, `200M`, `500M`, `1G`), and `clear-crash-reports` (regular `.crash`/`.upload`/`.uploaded` files directly in `/var/crash`, skipping symlinks/subdirectories).
  - Extended `SystemCleaner` (`get_dpkg_rc_packages()`, `get_snap_cache_size()`, `get_journal_disk_usage()`, `get_crash_reports()`) and `FlatpakAdapter.get_runtime_owners()`, exposed `--rc`, `--journal-max`, and `--crash-reports` in `ulum cleanup`, and added **Runtime Owners** plus the **Extended System Cleanup** `Adw.PreferencesGroup` in GUI Leftovers.
  - Extended `LeftoverScanner` to scan `~/.local/share` cautiously (only with exact residual evidence and removal-history verification requiring `status == "success"` and `exit_code in (0, None)`).
- **Cross-Source Duplicate App Detection (`src/ulum/core/duplicates.py`, `cli/app.py`, `gui/models.py`, `gui/views/{installed,leftovers,doctor}.py`, `gui/window.py`)**:
  - Implemented `find_duplicate_apps()` normalizing package IDs and `.desktop` `Name=` entries across APT, Flatpak, Snap, and AppImage while excluding runtimes/bases (`is_flatpak_runtime()`, `is_snap_base()`) and `lib*` APT packages and restricting dotted-token fallback.
  - Added `ulum duplicates [--json]`, the Installed **Duplicates Only** pill (`Duplicates Only (N)`), Leftovers **Duplicates: N** jump button, and Diagnostics **Cross-Source Duplicates** summary row.
- **GPG Keyring Expiry Check & Structured APT Repository Manager (`src/ulum/doctor/keyring.py`, `doctor/repos.py`, `doctor/health.py`, `cli/app.py`, `gui/views/doctor.py`, `gui/window.py`)**:
  - Added `inspect_keyrings()`, `parse_deb822_stanzas()`, and `collect_signed_by_keyrings()` executing `gpg --batch --no-tty --show-keys --with-colons --` (never crashing on malformed stanzas or unreadable keyrings) to flag deprecated `/etc/apt/trusted.gpg`, expired keys, and keys expiring within 30 days.
  - Added `AptRepoDoctor.list_repositories()`, `set_repository_enabled()`, `disable_repository()`, and `enable_repository()` detecting duplicate entries, Ubuntu/Mint codename mismatches, inline `Signed-By`, and last `repo_fixes` failures across `.list` and DEB822 `.sources` (`Enabled: yes/no` while preserving ULUM-disabled comments).
  - Integrated keyring/repo warnings into `SystemDoctor.check_repositories()`, added `ulum repos [--json] [--disable <id>] [--enable <id>]`, and added the **APT Repositories and Keyrings** `Adw.ExpanderRow` panel in GUI Diagnostics.
- **Security Advisory Links, Change Badges & Flatpak Permissions Insights (`gui/dialogs.py`, `adapters/flatpak.py`, `gui/window.py`)**:
  - Added `extract_security_refs()` (rendering clickable `CVE-*` / `USN-*` `Gtk.LinkButton` links to `ubuntu.com/security`) and `classify_change_badges()` (**What changed** pills: `Kernel`, `Mesa/GPU`, `Browser`, `ABI/Runtime` with package-boundary matching) in `show_changelog_dialog()`.
  - Added `FlatpakAdapter.get_permissions()` parsing `flatpak info --show-permissions` (system & user scopes) and added a **Permissions** tab in `show_dependencies_dialog()` (**Dependencies & Permissions**) highlighting broad host/network/device permissions.
- **Offline Source Backoff & Emergency TTY Recovery (`core/orchestrator.py`, `cli/app.py`)**:
  - Added persistent exponential backoff (`60s` base, `3600s` max) stored under `source_backoff_state` in SQLite `settings` for transient offline/timeout adapter errors (`_is_offline_or_timeout_error()`), skipping backed-off sources in `check_updates_detailed()` and clearing state on success.
  - Added `ulum repair [--dry-run] [--yes] [--json] [--limit <n>]` for emergency TTY recovery, summarizing recent `operation_history` entries, snapshot guidance, and interactive allow-listed repair steps (`dpkg --configure -a`, `apt-get install -f -y`, `snap revert`) with exception handling and audit logging.

### 7.28 Universal platform architecture, batch updates, tray & canonical identity (v1.0.0)

- **`DistroBackend` Protocol & Multi-Distro Support Tiers (`src/ulum/core/backend.py`, `src/ulum/core/system.py`, `src/ulum/core/orchestrator.py`, `src/ulum/doctor/health.py`)**:
  - Added `@runtime_checkable` `DistroBackend` Protocol (`name`, `primary_source`, `get_reboot_status()`, `get_native_holds()`, `get_lock_files()`, `supports_kernel_cleanup()`, `supports_repo_doctor()`) with `detect_backend()` fallback to `DebianAptBackend`.
  - Formalized `SUPPORTED_DISTROS` and `DISTRO_TIERS`: **Tier 1** (`linuxmint 22*`, `ubuntu 24.04*`) and **Tier 2** (`fedora 41*/42*`, `arch *`, `endeavouros *`, `manjaro *`, `cachyos *`).
  - Extended `detect_package_managers()` with `dnf` (`dnf5`/`dnf`) and `pacman` detection.
- **Fedora DNF5 / DNF Backend & Adapter (`src/ulum/adapters/dnf.py`, `src/ulum/core/backend.py`, `src/ulum/utils/helper.py`)**:
  - Prefers `dnf5` on Fedora 41+ with `dnf` fallback, handles `check-update` exit code `100` (updates available) cleanly, parses update advisories and RPM NEVRA names/arches, and exposes `needs-restarting -r` reboot status plus read-only `versionlock` holds in `FedoraDnfBackend`.
  - Added allow-listed `ulum-helper` actions `dnf-upgrade` and `dnf-remove` (validated via `_DNF_PKG_RE`) and added Fedora lock paths (`/var/lib/rpm/.rpm.lock`, `/var/cache/dnf/metadata_lock.pid`, `/run/dnf/dnf.pid`) to `_ALLOWED_LOCK_FILES`.
- **Arch Pacman Backend & Adapter (`src/ulum/adapters/pacman.py`, `src/ulum/core/backend.py`, `src/ulum/utils/helper.py`)**:
  - Checks updates strictly via `checkupdates` (`pacman-contrib`); never runs `pacman -Sy` as a side effect of checking (emits an informative notice when `checkupdates` is missing to prevent partial upgrades).
  - Lists installed packages via `pacman -Q`, detects foreign/AUR packages via `pacman -Qm` as read-only (`update_supported=False`), validates `package_id` before CLI calls, reads `IgnorePkg` holds from `/etc/pacman.conf`, detects pending reboots when `/usr/lib/modules/<uname -r>` is absent, and adds `/var/lib/pacman/db.lck` to `_ALLOWED_LOCK_FILES`.
  - Added allow-listed `ulum-helper` actions `pacman-upgrade` and `pacman-remove` (validated via `_PACMAN_PKG_RE`).
- **Opt-In User-Space Developer Tool Adapters (`src/ulum/adapters/devtools.py`, `src/ulum/core/models.py`, `src/ulum/core/orchestrator.py`, `src/ulum/gui/views/settings.py`, `src/ulum/gui/widgets.py`)**:
  - Added `SourceType.PIPX`, `SourceType.UV`, `SourceType.NPM`, and `SourceType.CARGO` (`PipxAdapter`, `UvToolAdapter`, `NpmGlobalAdapter`, `CargoAdapter`), strictly unprivileged (`require_root=False`, zero `pkexec`) and disabled by default in `UlumConfig.enabled_adapters`.
  - `CargoAdapter` lists installed crates read-only and skips upgrades when `cargo-install-update` (`cargo-update`) is absent. `UvToolAdapter` exposes inventory/upgrade/uninstall while returning `[]` on `check_updates()` because `uv` lacks a non-mutating outdated check.
  - Added a collapsible **Developer Tools** `Adw.ExpanderRow` (collapsed by default) inside GUI Settings.
- **Single-Session `ulum-helper batch-update` & Phase Streaming (`src/ulum/utils/helper.py`, `src/ulum/core/orchestrator.py`, `src/ulum/gui/drawer.py`)**:
  - Added `validate_batch_manifest()` and `_exec_batch_update()` enforcing a 64 KB UTF-8 cap (`_MAX_BATCH_MANIFEST_BYTES = 65536`), max 32 steps (`_MAX_BATCH_STEPS = 32`), rejection of nested `batch-update` and disallowed actions (`repo-copy`, `deb-install`, `rm-stale-lock`, `snap-clean-cache`, `clear-crash-reports`), and per-step `resolve_helper_command()` validation (failing with exit code `2` before running any sub-command).
  - Emits `[ULUM_PHASE:<src>]` and `[ULUM_PHASE_DONE:<src>:<exit_code>]` markers with a fresh environment copy per step; `Orchestrator.execute_updates_batch()` provides the single-session backend/helper API routing privileged updates (`apt`, `dnf`, `pacman`, `snap`, `flatpak`, `fwupd`) through one Polkit session while keeping user-scope Flatpak/dev tools unprivileged (ready for callers; default GUI/CLI bulk updates continue to use `execute_updates()` in v1.0.0), and `OperationDrawer.append_line()` updates live phase status text (`Updating <SRC>...` / `<SRC> complete` / `<SRC> failed (exit N)`).
- **Pure `Gio.DBus` `StatusNotifierItem` Tray Indicator (`src/ulum/gui/tray.py`, `pyproject.toml`, `scripts/build_deb.sh`)**:
  - Implemented `ulum-tray` (`ulum.gui.tray:run_tray`) directly over `Gio.DBus` (`org.kde.StatusNotifierItem` + `com.canonical.dbusmenu`) with zero `libayatana-appindicator` runtime dependency.
  - Exposes **Check Now**, **Install Security Updates** (launches `ulum-gui` so confirmation dialogs stay intact), **Open ULUM**, **Reboot Required**, and **Quit**, refreshes asynchronously every 300 s and on `AboutToShow`, reaps child processes via `child_watch`, tracks reboot attention icons, and exits `0` cleanly when D-Bus or `org.kde.StatusNotifierWatcher` is absent.
- **Canonical Multi-Arch Flatpak Identity & Optional `python3-apt` Fast Path (`src/ulum/adapters/flatpak.py`, `src/ulum/adapters/apt.py`, `src/ulum/removal/leftovers.py`, `src/ulum/core/duplicates.py`, `src/ulum/db/repository.py`)**:
  - Added optional `arch` and `branch` fields to `ApplicationRecord`, qualifying multi-arch Flatpak installs as `app_id/arch/branch` (keeping single-arch stable installs unchanged and non-stable single-arch as `app_id//branch`) and normalizing refs across `leftovers.py` and `duplicates.py`.
  - Added optional `AptAdapter(use_python_apt=True)` fast path inspecting security origins (`_is_security_version`) and phasing percentages (`_extract_phasing_note`) with transparent fallback to CLI subprocesses when `python3-apt` is unavailable or fails.

### 7.29 Automation, AppImage updates, portable manifests & signed self-updates (v1.1.0)

- **AppImage ELF `.upd_info` Parser, GitHub Release Check & Atomic Swap (`src/ulum/adapters/appimage_update.py`, `src/ulum/adapters/appimage.py`, `src/ulum/core/config.py`)**:
  - Added bounded ELF64 `.upd_info` section reader (`read_upd_info()`, little/big-endian safe, rejecting non-ELF/ELF32/truncated/`NOBITS` files cleanly without raising `struct.error`) and strict `parse_upd_info()` supporting `gh-releases-zsync` and `zsync` HTTPS metadata with tag validation.
  - Added `appimage_sources: dict[str, str]` in `UlumConfig` (`config.toml`) for manual GitHub repo specs, delegating `AppImageAdapter.check_updates()` and `execute_update()` to `check_appimage_update()` / `atomic_replace_appimage()`.
  - Enforced HTTPS host allow-listing, ELF magic `\x7fELF`, SHA256 digest matching (skipping generic fallback digests on multi-asset releases), and a `250 MB` size cap. Performs atomic swaps with `.bak` backup, updates matching `.desktop` `Exec=` paths, and preserves the original binary and launcher on checksum mismatch, symlink/unsafe filename, or `.desktop` update failure.
- **Background Automation Engine, Pre-Staging & HTTPS Webhooks (`src/ulum/core/automation.py`, `src/ulum/core/config.py`, `src/ulum/cli/app.py`, `src/ulum/utils/helper.py`, `src/ulum/gui/views/settings.py`)**:
  - Added `AutomationConfig` (`cadence` in `hourly`/`daily`/`weekly`, `quiet_hours`, `prestage_downloads`, `webhook_url`) persisted under `[automation]` in `config.toml`.
  - Replaced the inline bash notification script in `ulum schedule --install` with `render_systemd_units()` invoking `ulum background-run` (`Type=oneshot`, `OnCalendar=<cadence>`, `RandomizedDelaySec=15m`, `Persistent=true`).
  - `run_background_cycle()` implements quiet-hours window checking (`is_in_quiet_hours()`, half-open `HH:MM-HH:MM` with midnight wrap-around; security updates, reboot alerts, and errors bypass quiet hours), optional download pre-staging (`apt-prestage` via `ulum-helper` plus Flatpak download-only — skipped on metered connections, skipped for APT when non-interactive root is unavailable, and never installing unattended), desktop notifications, and HTTPS-only webhooks (`send_webhook()`, `generic`/`ntfy`/`gotify` formats, loopback blocked unless `ULUM_ALLOW_LOOPBACK_WEBHOOK=1`, redirect target re-validation, secret URL redaction in logs).
  - Added the **Automation** `Adw.PreferencesGroup` in GUI Settings with live-persisted **Check Cadence**, **Pre-stage Downloads**, **Quiet Hours**, and **Webhook URL** controls plus inline validation warnings and config save error revert handling.
- **Portable Manifest Export / Import, Recursive Redaction & Install Helpers (`src/ulum/core/manifest.py`, `src/ulum/cli/app.py`, `src/ulum/utils/fs.py`, `src/ulum/utils/helper.py`, `src/ulum/gui/views/settings.py`)**:
  - Added `build_manifest()` capturing host metadata, `config.toml`, installed packages (including APT manual marks, Flatpak remotes, and AppImage sources), optional System Doctor summary (`--include-doctor`), and optional update/removal history (`--include-history`).
  - Added `redact_manifest()` recursively stripping username, home directory path, hostname, `webhook_url`, and secret keys across strings, lists, and nested dicts while preserving schema keys and enum values even for common usernames.
  - Added `format_manifest()` (`json`, `toml` round-trippable via `tomllib`, `md`, `csv`), `diff_manifest()`, `atomic_write_text()`, `ulum export`, `ulum import` (validating package tokens before running any command), and the **Export Manifest / Diagnostic Bundle** `Adw.PreferencesGroup` in GUI Settings (**Redact Personal Info** defaulting on).
  - Added allow-listed `ulum-helper` actions `apt-install`, `flatpak-system-install`, and `snap-install` (all explicitly excluded from `batch-update`), and fixed `map_command_to_helper_args()` to route plain `apt-get install` to `apt-install` while rejecting trailing-newline package tokens.
- **Signed Ed25519 Release Verification for Self-Updates (`src/ulum/utils/self_update.py`, `src/ulum/cli/app.py`, `src/ulum/gui/window.py`, `scripts/build_deb.sh`, `.github/workflows/release.yml`)**:
  - Added detached Ed25519 signature discovery (`signature_url`) and `openssl pkeyutl` verification (`MAX_SIGNATURE_BYTES = 64 KB`, regular non-symlink file checks, re-verified post-rollback-archive) when `/usr/share/ulum/release.pub` exists (`require_signature` auto-enabled when bundled, failing closed on missing/untrusted/invalid signatures or missing `openssl`).
  - Forwarded `signature_url` in both `self_update_cmd()` (`src/ulum/cli/app.py`) and `on_upgrade_self_clicked()` (`src/ulum/gui/window.py`).
  - Updated `scripts/build_deb.sh` to bundle `assets/release.pub` to `/usr/share/ulum/release.pub` when present, and updated `.github/workflows/release.yml` to publish `.deb.sha256` and (when `RELEASE_SIGNING_KEY` is configured) `.deb.sig`.

## 8. CLI command specification

Executable: `ulum` (**27** implemented commands in `src/ulum/cli/app.py`, plus `ulum-gui` and `ulum-tray` launchers):

| Command | Purpose |
|---|---|
| `ulum gui` | Launch the native GTK4 + Libadwaita desktop GUI (optional tray via `ulum-tray`) |
| `ulum version` | Show ULUM version (`1.1.0`) |
| `ulum sources` | Show detected package managers (`apt`, `dnf`, `pacman`, `flatpak`, `snap`, `appimage`, `fwupd`) and availability; opt-in developer tools (`pipx`, `uv`, `npm`, `cargo`) are configured in Settings / `config.toml` |
| `ulum scan` | Scan installed software and detected sources concurrently |
| `ulum check [--refresh] [--source <src>] [--security-only] [--json]` | Check for available updates concurrently with deferred/phased visibility, offline source backoff, per-source timings, download estimates, pre-flight warnings, reboot status, and JSON output |
| `ulum list [--updates] [--source <src>] [--security-only] [--json]` | List installed application records or pending updates (table or JSON) |
| `ulum duplicates [--json]` | Detect applications installed across multiple package sources or scopes (rich table or JSON) |
| `ulum info <identifier>` | Show details for a source-qualified application |
| `ulum update [<identifier>] [--all] [--source <src>] [--security-only] [--dry-run] [--yes] [--skip-running]` | Preview or execute updates for a target, source, security-only set (APT-only), or all eligible packages with pre-flight safety guards, `fwupd` AC/battery guard, post-update health diffing, and reboot reminders |
| `ulum hold [--add <id>] [--remove <id>] [--list] [--json]` | Manage ULUM package exclusions (`config.toml`) and display read-only native APT holds |
| `ulum remove <identifier> [--scope <system\|user>] [--complete] [--dry-run] [--yes]` | Standard or complete uninstallation with running-app warnings, scope targeting, and preview support |
| `ulum leftovers [--json] [--ignore <path>] [--unignore <path>]` | Find and classify possible residual leftovers (including cautious `~/.local/share` matches) or manage the persistent ignore list |
| `ulum cleanup [--kernels] [--orphans] [--cache] [--rc] [--journal-max <100M\|200M\|500M\|1G>] [--crash-reports] [--dry-run] [--yes] [--json]` | Review and remove verified leftovers, obsolete kernels, orphaned APT/Flatpak/Snap packages, obsolete APT caches, residual `dpkg` `rc` configs, systemd journal logs, or `/var/crash` reports |
| `ulum dependencies <identifier>` | Show native dependency and reverse-dependency information |
| `ulum changelog <identifier> [--scope <system\|user>]` | Display package changelog or release notes |
| `ulum history [--limit <n>]` | Show update history including version transitions (`prev → new`) |
| `ulum revert <history_id> [--dry-run] [--yes]` | Revert a previous Snap or Flatpak update by history ID via allow-listed `ulum-helper` actions |
| `ulum removal-history [--limit <n>]` | Show removal history |
| `ulum repair [--dry-run] [--yes] [--json] [--limit <n>]` | Emergency TTY recovery summarizing recent operations, snapshot guidance, and interactive allow-listed `dpkg`/`apt`/`snap` repair steps |
| `ulum doctor [--fix] [--fix-repos] [--restore-repos] [--json]` | Diagnose health (including GPG keyrings and repo duplicates/codename mismatches), repair stale locks, disable 404 PPAs, restore repo backups, and emit structured JSON |
| `ulum repos [--json] [--disable <id>] [--enable <id>]` | Inspect configured APT `.list` / DEB822 `.sources` repositories and GPG keyrings, or enable/disable entries by ID |
| `ulum background-run [--json]` | Run one background update check cycle with quiet-hours gating, optional download pre-staging, desktop notifications, and HTTPS webhooks |
| `ulum schedule [--install] [--uninstall] [--status]` | Manage systemd user timer (`ulum-check.timer`) executing `ulum background-run` at the configured cadence (`hourly`/`daily`/`weekly`) |
| `ulum export [--format <json\|toml\|md\|csv>] [--include-doctor] [--include-history] [--redact] [--output <path>]` | Export system configuration, installed packages, and optional diagnostics/history as a portable manifest (with recursive PII/secret redaction) |
| `ulum import <file> [--dry-run] [--yes]` | Compare a JSON/TOML manifest against installed software, validate package tokens, and optionally install missing packages via allow-listed helper actions |
| `ulum integrate [path] [--all] [--remove <id>]` | Register standalone AppImages into desktop application menu or remove launchers |
| `ulum self-update [--check] [--channel <stable\|nightly>] [--rollback] [--yes]` | Check for new ULUM releases on GitHub (`stable` or rolling `nightly` channel), apply SHA256-verified updates, or roll back to an archived `.deb` |

> Package exclusions (`excluded_packages`), leftover ignores (`ignored_leftovers`), and adapter toggles are persisted atomically via `config.toml` and manageable from both CLI and GUI.

Because names can collide across sources, commands should support an unambiguous form such as `apt:firefox`, `flatpak:org.mozilla.firefox`, or a stable inventory ID. The exact identifier grammar should be finalized during CLI design.

### 8.1 Command behavior rules

- `ulum check` must not install updates.
- `ulum update` without an explicit target or `--all` should show help or ask for a target; it must not silently update everything.
- `--dry-run` must not modify package state or delete files.
- Destructive cleanup must require an interactive confirmation unless a carefully designed non-interactive approval mechanism is supplied.
- Non-interactive execution must fail safely when required approval is missing.
- Exit codes must distinguish success, partial failure, invalid input, missing dependency, and user cancellation.

## 9. Removal workflow and safety model

### 9.1 Removal workflow

```text
User selects application
          |
          v
Resolve unique application identity
          |
          v
Detect source and installation scope
          |
          v
Query native ownership and metadata
          |
          v
Analyze dependencies and associated data
          |
          v
Build immutable removal plan
          |
          v
Display exact operations and risk
          |
          v
User reviews and approves
          |
          v
Execute native uninstall
          |
          v
Re-check package and file ownership
          |
          v
Execute approved safe cleanup
          |
          v
Verify result and record history
```

### 9.2 Removal plan contents

Before execution, show:

- Application display name and unique identifier.
- Installation source and scope.
- Native uninstall command or operation description.
- Packages and dependencies proposed for removal.
- Exact file and directory paths proposed for cleanup.
- Ownership evidence for each path.
- Estimated disk space to be freed, when measurable.
- Whether user data will be deleted.
- Whether the operation is reversible or has a backup.
- Items that will be preserved or skipped.
- Any uncertainty or unsupported cleanup.

The executor must act only on the approved plan. If the system state changes between planning and execution, invalidate or revalidate the plan.

### 9.3 File ownership and cleanup rules

Potential locations include:

| Location | Typical category | Safety rule |
|---|---|---|
| `/usr/bin` | System executables | Never manually delete; use package manager ownership |
| `/usr/lib` | Shared and application libraries | Never manually delete; use package manager |
| `/usr/share` | Application resources | Verify package ownership |
| `/etc` | System configuration | Use package-manager purge behavior; review residuals |
| `/opt` | Vendor applications | Require manifest or verified vendor uninstaller |
| `~/.config` | User configuration | Require explicit user approval |
| `~/.local/share` | User data | Preserve by default; explicit approval required |
| `~/.cache` | Cache | Verify application association; explicit cleanup approval |
| `~/.local/bin` | User executables | Require manifest or exact user selection |
| `~/.local/share/applications` | Desktop entries | Verify exact application association |

Additional rules:

- Never delete an entire parent directory just because its name resembles the application.
- Never follow symlinks outside the approved cleanup scope.
- Check mount points and path traversal risks.
- Re-check ownership immediately before deletion.
- Do not remove files owned by another package or application.
- Do not delete personal documents automatically.
- If ownership is ambiguous, preserve the file and explain why.

### 9.4 Dependency cleanup

ULUM must:

1. Query the native package manager for dependency relationships.
2. Distinguish required, recommended, optional, and automatically installed packages where the source exposes that information.
3. Identify dependencies still required by other installed software.
4. Present proposed removals before execution.
5. Delegate actual dependency resolution and removal to the native package manager.
6. Record what the package manager reports as removed.

Never manually delete shared libraries or assume a dependency is unused based on its name.

### 9.5 Source-specific removal considerations

- **APT:** use native remove/purge behavior and preview eligible autoremove packages. Do not silently run broad autoremove.
- **Flatpak:** distinguish user/system installations; offer unused runtime cleanup separately; explain the consequences of deleting application data.
- **Snap:** use Snap's own removal and purge behavior; do not manually remove Snap-managed files or revisions.
- **AppImage:** remove only the selected file and verified, approved associated files; there is no universal AppImage uninstaller.
- **Manual/vendor installs:** require an installation manifest or reviewed vendor uninstall procedure. Unknown installations are inventory-only until a safe method is configured.

## 10. Security and privilege model

Security is a release-blocking requirement.

1. Run discovery and read-only operations without root whenever possible.
2. Run the desktop GUI unprivileged as the normal user (native Wayland and theme compatibility) and request elevated privileges through PolicyKit (`pkexec`) exclusively on the narrow allow-listed `/usr/bin/ulum-helper` binary (`org.ulum.pkexec.policy`, strictly validated allow-listed actions including `batch-update`, `apt-*`, `dnf-*`, `pacman-*`, `dpkg-configure`, `snap-*`, `flatpak-system-*`, `fwupd-*`, `journal-vacuum`, `clear-crash-reports`, `rm-stale-lock`, `repo-copy`, `kernel-purge`, `snapshot-create`, `deb-install`) — no root GUI or `xhost +SI:localuser:root`.
3. Automatically resolve invoking user context (`PKEXEC_UID` / `SUDO_USER`) when CLI commands are elevated so processes preserve and update the user's local inventory database (`~/.local/share/ulum/ulum.db`) and configuration rather than isolating state to `/root`.
4. Never collect or store the user's sudo password.
5. Use subprocess argument arrays; do not construct shell commands from untrusted input.
6. Validate identifiers and paths.
7. Preserve native package-manager locks.
8. Do not execute arbitrary scripts unless explicitly configured and approved.
9. Require clear confirmation for destructive operations.
10. Protect essential system packages and critical paths.
11. Never silently remove packages, dependencies, configuration, or user data.
12. Use safe path handling, symlink checks, and ownership verification before file deletion.
13. Record operation results without logging secrets.
14. Fail closed when ownership or deletion safety cannot be established.

A dry-run preview is a planning aid, not a security boundary. The executor must independently validate every operation.

## 11. Architecture

Use a modular, adapter-based design.

```text
CLI / Optional TUI
        |
        v
Application Service Layer
        |
        +-------------------------------+
        |                               |
        v                               v
Update Orchestrator              Removal Orchestrator
        |                               |
        v                               v
Update Planner                   Removal Planner
        |                               |
        +---------------+---------------+
                        |
                        v
                 Adapter Interface
                        |
       +----------------+----------------+
       |                |                |
      APT             Flatpak           Snap
       |                |                |
    AppImage       Custom/Vendor    Future adapters
                        |
                        v
              Native System Tools
                        |
                        v
           Privilege / Logging / SQLite
```

### 11.1 Architectural principles

- Keep CLI/TUI separate from business logic.
- Use one adapter interface per package ecosystem.
- Use stable source-qualified application identities.
- Keep planning separate from execution.
- Use native package managers for package operations.
- Do not modify package-manager databases directly.
- Make adapters independently testable.
- Report unsupported capabilities explicitly.
- Keep the design extensible without making the MVP plugin system unnecessarily complex.

### 11.2 Suggested adapter contract

Each adapter should expose capabilities such as:

- `detect()`
- `list_installed()`
- `check_updates()`
- `plan_update(targets)`
- `execute_update(plan)`
- `plan_remove(target)`
- `execute_remove(plan)`
- `verify_state(target)`
- `get_dependencies(target)`

An adapter must declare unsupported operations rather than pretending to support them.

## 12. Technology stack

| Component | Technology |
|---|---|
| Language | Python 3.12+ |
| CLI framework | Typer (`>=0.12.0`) |
| Terminal rendering | Rich (`>=13.0.0`) |
| Desktop GUI | Native GTK 4.14 + Libadwaita 1.5 (`gir1.2-gtk-4.0`, `gir1.2-adw-1`, PyGObject) |
| Database | SQLite (WAL mode, foreign keys enabled, Schema v5, 12 tables) |
| Configuration | TOML (`~/.config/ulum/config.toml`) |
| Privilege elevation | PolicyKit (`pkexec /usr/bin/ulum-helper`) |
| Logging | Python standard logging with `RotatingFileHandler` (`~/.local/state/ulum/ulum.log`, 1 MB × 3) |
| Testing | Pytest (630 tests across 39 modules) |
| Build & packaging | `flit_core` + Debian `.deb` (`scripts/build_deb.sh`) |
| Distribution / CI | GitHub Releases + GitHub Actions (`.github/workflows/ci.yml`, `.github/workflows/release.yml`) |

Python is recommended for the first implementation because it integrates well with Linux command-line tools and supports rapid adapter development. A later Rust implementation is optional, not a requirement.

## 13. Data model

Use SQLite for inventory, settings, and operation history. Store only information needed for product functionality.

### 13.1 `applications`

- `id`
- `source`
- `source_scope`
- `package_id`
- `display_name`
- `installed_version`
- `install_location`
- `manifest_path`
- `update_supported`
- `remove_supported`
- `last_scanned_at`

Use a uniqueness constraint appropriate to source, scope, and package ID.

### 13.2 `updates` (Schema v5 — scope-aware, download sizes & deferral state)

- `id`
- `source`
- `source_scope` (`NOT NULL DEFAULT 'system'`)
- `package_id`
- `current_version`
- `available_version`
- `detected_at`
- `details`
- `urgency` (`Security`, `Critical`, `Feature`, `Optional`, `Unknown`)
- `download_size_bytes` (`INTEGER DEFAULT NULL`, added in v4)
- `update_status` (`TEXT NOT NULL DEFAULT 'available'`, added in v5; e.g. `available`, `phased`, `kept_back`)
- `deferral_note` (`TEXT DEFAULT NULL`, added in v5)
- Constraint: `UNIQUE(source, source_scope, package_id)` with indexes `idx_updates_urgency` and `idx_updates_source_scope`.

### 13.3 `update_history`

- `id`
- `application_id`
- `source`
- `previous_version`
- `new_version`
- `status`
- `exit_code`
- `started_at`
- `finished_at`
- `error_summary`
- `metadata_json` (`TEXT DEFAULT NULL`, added in v5 — stores rollback metadata such as previous Snap revision or Flatpak commit SHA)

### 13.4 `removal_history`

- `id`
- `application_id`
- `application_name_snapshot`
- `package_id_snapshot`
- `source`
- `source_scope`
- `removal_mode`
- `approved_plan_summary`
- `removed_items`
- `preserved_items`
- `status`
- `exit_code`
- `started_at`
- `finished_at`
- `error_summary`

### 13.5 `cleanup_candidates`

- `id`
- `application_id`
- `path`
- `candidate_type`
- `ownership_evidence`
- `confidence`
- `estimated_size`
- `review_status`
- `detected_at`

### 13.6 `settings`

- `key`
- `value`
- `updated_at`

### 13.7 `repo_fixes` (v0.4.0)

- `id`
- `file_path`
- `line_number`
- `line_text`
- `error`
- `first_failed_at`
- `second_failed_at`
- `backup_path`
- `status` (`disabled`, `restored`, `transient`)
- `created_at`
- `restored_at`

### 13.8 `kernel_cleans` (v0.4.0)

- `id`
- `kernel_release`
- `package_ids`
- `is_booted`
- `is_fallback`
- `estimated_freed_bytes`
- `actual_freed_bytes`
- `snapshot_tool`
- `snapshot_id`
- `snapshot_taken`
- `status`
- `started_at`
- `finished_at`
- `error_summary`

### 13.9 `appimage_integrations` (v0.4.0)

- `id`
- `binary_path`
- `desktop_path`
- `display_name`
- `backup_desktop_path`
- `status` (`integrated`, `replaced`, `stale`, `removed`)
- `created_at`
- `last_verified_at`

### 13.10 `download_estimates` (v0.4.0)

- `id`
- `scan_id`
- `source`
- `estimated_bytes`
- `estimated_at`
- `expires_at`
- `status`

### 13.11 `self_updates` (v0.4.0)

- `id`
- `from_version`
- `to_version`
- `release_url`
- `download_sha256`
- `verified`
- `rollback_artefact_path`
- `status`
- `started_at`
- `finished_at`
- `error_summary`

### 13.12 `operation_history` (v0.4.0)

Unified history table extending individual history tables:
- `id`
- `operation_type` (`update`, `remove`, `repo_fix`, `kernel_clean`, `integrate`, `self_update`, `snapshot`)
- `target_id`
- `source`
- `status`
- `exit_code`
- `approved_plan_summary`
- `backup_path`
- `snapshot_id`
- `started_at`
- `finished_at`
- `error_summary`

### 13.13 Database Migrations (Schema v5)

Versioned migrations executed sequentially in `src/ulum/db/migrations.py` using `PRAGMA user_version` (currently `CURRENT_SCHEMA_VERSION = 5`, 12 tables total, WAL mode with `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout = 5000`, and atomic pre-migration `<db>.bak-v<old>` backups). Schema v5 adds `update_history.metadata_json`, `updates.update_status`, and `updates.deferral_note`.

Avoid storing full file contents, secrets, or unnecessary personal data in the database.

## 14. Configuration

Configuration should support:

- Enabled/disabled adapters.
- Scan locations for AppImages and manual installations.
- Excluded application identifiers.
- Notification preferences.
- Log level and retention.
- Default confirmation behavior.
- Custom updater/uninstaller definitions.
- Database and cache locations.

Custom commands must be clearly marked as user-defined executable actions. They must not be imported or executed from untrusted metadata without explicit approval.

## 15. User experience

### 15.1 CLI principles

- Clear, concise output.
- Human-readable tables and progress.
- Machine-readable output such as JSON for scripting.
- Consistent exit codes.
- Helpful errors and recovery guidance.
- No hidden system modifications.

### 15.2 Optional TUI menu

```text
╔════════════════════════════════════════════╗
║       UNIVERSAL LINUX UPDATE MANAGER       ║
║                    ULUM                    ║
╚════════════════════════════════════════════╝

  1. Check for Updates
  2. Update Applications
  3. Installed Applications
  4. Uninstall Application
  5. Find Leftover Files
  6. Review and Clean Leftovers
  7. Update History
  8. Removal History
  9. System Diagnostics
 10. Settings
  0. Exit

Select an option:
```

The TUI is optional. Every core operation must remain available from the CLI.

## 16. Project structure

```text
.
├── .github/workflows/
│   └── release.yml
├── assets/
│   ├── org.ulum.pkexec.policy
│   ├── ulum.desktop
│   └── ulum.svg
├── dist/                          # Built .deb release artifacts
├── docs/superpowers/
├── scripts/
│   └── build_deb.sh
├── src/ulum/
│   ├── __init__.py                # Package version (__version__ = "1.1.0")
│   ├── main.py
│   ├── adapters/                  # base.py, apt.py, dnf.py, pacman.py, flatpak.py, snap.py, appimage.py, fwupd.py, devtools.py
│   ├── cli/                       # app.py (24 commands), display.py
│   ├── core/                      # backend.py, config.py, duplicates.py, health_diff.py, models.py, orchestrator.py, preflight.py, system.py
│   ├── db/                        # database.py, migrations.py (v5), repository.py
│   ├── doctor/                    # __init__.py, health.py, keyring.py, repos.py
│   ├── gui/                       # __init__.py, dialogs.py, drawer.py, health.py, models.py, shortcuts.py, tray.py, widgets.py, window.py, views/
│   ├── removal/                   # executor.py, kernels.py, leftovers.py, planner.py, safety.py, system_cleanup.py
│   └── utils/                     # fs.py, helper.py, logging.py, oplock.py, process.py, self_update.py
├── tests/                         # Automated test suite (630 tests)
│   ├── conftest.py
│   ├── integration/
│   │   └── test_cli.py            # 6 tests
│   └── unit/                      # 38 unit modules, 624 tests
├── AGENTS.md
├── CHANGELOG.md
├── LICENSE
├── pyproject.toml
├── README.md
├── run_gui.sh
└── Universal Linux Update Manager.md
```

## 17. Development roadmap

### Phase 1 — Foundation and read-only inventory

- CLI skeleton and configuration.
- Distribution and architecture detection.
- Adapter interface.
- APT, Flatpak, and Snap detection.
- Installed application inventory.
- Structured logging and SQLite migrations.
- Unit tests and mocked subprocess tests.

### Phase 2 — Update management

- Repository/metadata refresh workflow.
- Update discovery for APT, Flatpak, and Snap.
- Consolidated update report.
- Update previews.
- Individual and bulk update execution.
- Update history and failure handling.

### Phase 3 — Safe package removal

- Standard uninstall for APT, Flatpak, and Snap.
- Source-qualified application identity.
- Removal planner and immutable plan representation.
- Dependency analysis through native tools.
- Preview and confirmation.
- Removal verification and history.

### Phase 4 — Complete cleanup and leftovers

- Detect verified application-specific configuration and cache candidates.
- Classify verified, probable, and unknown leftovers.
- Selective cleanup with explicit approval.
- User-data protection.
- Path, symlink, and ownership safety tests.
- Recovery guidance for partial operations.

### Phase 5 — AppImage and custom integrations

- AppImage discovery.
- Supported updater integration.
- Registered manifests for manual applications.
- Custom updater and uninstaller definitions.
- No automatic deletion of unknown files.

### Phase 6 — User experience and distribution

- Optional TUI.
- Desktop notifications.
- JSON output.
- Debian packaging and installation documentation.
- GitHub releases.
- Compatibility testing and security review.

## 18. Testing requirements

### 18.1 Platforms

Test on:

- Linux Mint 22.x.
- Ubuntu 24.04 LTS.
- Clean virtual machines.
- Systems with all supported package managers.
- Systems with one or more package managers missing.
- Systems with user-scope and system-scope Flatpak installations.

### 18.2 Update tests

- No updates available.
- Updates available from one or multiple sources.
- Repository unavailable.
- Package manager missing.
- Insufficient privileges.
- Package-manager lock held.
- Interrupted or failed operation.
- Excluded application.
- Dry-run makes no changes.

### 18.3 Removal and cleanup tests

- Standard removal preserves user data as specified.
- Complete removal presents exact cleanup candidates.
- Shared dependency is retained.
- Unused dependency proposal is delegated to native package manager.
- Ambiguous file is preserved.
- Symlink cannot escape approved cleanup scope.
- Parent directories and unrelated files remain intact.
- User data is preserved unless explicitly approved.
- Package-manager failure produces a partial/failed status and recovery guidance.
- A stale removal plan is revalidated before execution.
- Dry-run performs no uninstall or deletion.

All destructive logic must be tested with temporary directories and mocked package-manager commands before testing against real systems. Integration tests should run in disposable virtual machines or containers where suitable.

## 19. Acceptance criteria

### 19.1 MVP acceptance

- [x] Detects Linux Mint and Ubuntu.
- [x] Detects APT, Flatpak, and Snap availability.
- [x] Inventories installed applications with source-qualified identifiers.
- [x] Checks updates across supported sources.
- [x] Reports source errors separately from zero updates.
- [x] Previews updates where supported.
- [x] Updates selected applications and all eligible applications.
- [x] Records update history.
- [x] Supports standard uninstall for APT, Flatpak, and Snap.
- [x] Previews removal operations.
- [x] Requires approval for destructive operations.
- [x] Protects shared dependencies and user data.
- [x] Handles missing package managers and operation failures.
- [x] Provides diagnostics and installation/uninstallation documentation.

### 19.2 Complete-removal acceptance

- [x] Offers a complete-removal plan.
- [x] Identifies configuration, cache, logs, and data candidates.
- [x] Distinguishes verified, probable, and unknown ownership.
- [x] Uses native dependency analysis.
- [x] Shows exact paths and proposed package removals.
- [x] Requires explicit approval for user-data deletion.
- [x] Never manually deletes package-managed shared libraries.
- [x] Revalidates paths and ownership before deletion.
- [x] Records removed and preserved items.
- [x] Verifies the resulting state.
- [x] Reports partial cleanup honestly.

## 20. Product decisions

| Decision | Initial policy |
|---|---|
| Replace native package managers? | No |
| Require root for scanning? | No, unless a specific source requires it |
| Install updates automatically? | Optional systemd scheduled updates (`ulum schedule`) |
| Update arbitrary binaries? | Supported for AppImage binaries in ~/Applications |
| Remove arbitrary binaries? | No; require a verified manifest or explicit safe procedure |
| Delete user data by default? | Never |
| Remove shared dependencies manually? | Never |
| Run broad autoremove silently? | Never |
| Perform cleanup without preview? | Never |
| Support multiple distributions? | Mint & Ubuntu full MVP, expandable |
| Provide GUI in MVP? | Implemented (Native GTK4 + Libadwaita 1.5; legacy GTK3/WebKit2 removed in v0.6.0) |

## 21. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Package-manager behavior differs by distribution | Adapter-specific implementations and distro integration tests |
| Same application appears in multiple sources | Source-qualified identity and duplicate-aware inventory |
| Update metadata is stale | Report metadata refresh time and refresh errors |
| Removal deletes unrelated files | Ownership evidence, exact-path preview, revalidation, and fail-closed behavior |
| Shared dependencies are removed | Native dependency resolver and explicit preview |
| Custom scripts are malicious or unsafe | Disabled by default; explicit registration and review |
| Interrupted operations leave partial state | Record partial status and provide native recovery guidance |
| “Complete removal” is misunderstood as absolute | Define it as the fullest verified safe cleanup, not a guarantee |

## 22. Future enhancements

- [x] GUI desktop application (Native GTK4 + Libadwaita 1.5; legacy GTK3/WebKit2 removed in v0.6.0).
- [x] Scheduled update checks and background automation (user systemd timer).
- [x] Health repair and auto-fix diagnostics (`ulum doctor --fix`).
- [x] Security update prioritization (`--security-only`, APT-only in v0.4+).
- [x] Self-update rollback assistance (`dpkg-repack` `.deb` archives via `ulum self-update --rollback`).
- [ ] Optional filesystem snapshot integration (decoupled from default update workflow).
- [x] Fedora and Arch adapters (`DnfAdapter` / `dnf5`/`dnf`, `PacmanAdapter` / `pacman`/`checkupdates`).
- [ ] openSUSE adapter (Zypper).
- [x] Opt-in user-space developer tool adapters (`pipx`, `uv`, `npm`, `cargo`).
- [ ] Additional application-specific updater integrations.
- [x] System tray indicator (`ulum-tray` via pure `Gio.DBus` `StatusNotifierItem`).
- [ ] Exportable inventory, update, and removal reports.
- [ ] Repository/source management with separate safety and trust requirements.

## 23. Recommended MVP scope

Keep the first release focused:

1. APT, Flatpak, and Snap detection and inventory.
2. Unified update checking.
3. Individual and bulk updates with previews.
4. Standard uninstall for supported package sources.
5. A safe removal planner.
6. Dependency review through native package managers.
7. Update and removal history.
8. Diagnostics, logging, and security tests.

Defer AppImage updates, arbitrary manual installations, and advanced custom cleanup until the package-based update and removal workflows are reliable.

## 24. Final product principle

ULUM is an orchestration and safety layer over existing Linux software-management systems—not a replacement for them.

Its most important promise is not that it can update or delete absolutely everything. Its promise is that it can clearly identify what it supports, explain what it plans to change, use the correct native mechanism, protect unrelated files and data, and report honestly when an operation is unsupported or incomplete.
