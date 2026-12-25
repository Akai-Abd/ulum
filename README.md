# 🐧 ULUM — Universal Linux Update Manager

<div align="center">

[![Version](https://img.shields.io/badge/version-1.1.0-informational.svg?style=flat-square)](https://github.com/Akai-Abd/ulum/releases/tag/v1.1.0)
[![Tests](https://img.shields.io/badge/tests-781%20passed-brightgreen.svg?style=flat-square)](#-development--testing)
[![Python Version](https://img.shields.io/badge/python-3.12%2B-blue.svg?style=flat-square&logo=python)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/platform-Linux%20(Mint%20%7C%20Ubuntu%20%7C%20Fedora%20%7C%20Arch)-orange.svg?style=flat-square&logo=linux)](https://github.com/Akai-Abd/ulum)
[![Package Managers](https://img.shields.io/badge/sources-APT%20%7C%20DNF%20%7C%20Pacman%20%7C%20Flatpak%20%7C%20Snap%20%7C%20AppImage%20%7C%20fwupd-success.svg?style=flat-square)](https://github.com/Akai-Abd/ulum)
[![GUI](https://img.shields.io/badge/GUI-GTK4%20%2B%20Libadwaita%201.5-purple.svg?style=flat-square)](https://github.com/Akai-Abd/ulum)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](LICENSE)
[![Built by](https://img.shields.io/badge/Built%20by-Abdurrahman-7c3aed.svg?style=flat-square&logo=github)](https://github.com/Akai-Abd)

**An intelligent, multi-source package manager and safe uninstaller for Linux.**  
Seamlessly orchestrate software updates, firmware checks, and clean removals across **APT**, **DNF**, **Pacman**, **Flatpak**, **Snap**, **AppImage**, **fwupd**, and optional user-space developer tools (**pipx**, **uv**, **npm**, **cargo**) from a unified CLI, native **GTK4 + Libadwaita** desktop GUI, and lightweight **`StatusNotifierItem`** tray indicator.

[Features](#-key-features) • [Quickstart](#-quickstart) • [CLI Reference](#-cli-reference) • [GUI Dashboard](#-desktop-gui) • [Safety Architecture](#-safety--residual-protection) • [Testing](#-development--testing)

---

</div>

## 🌟 Key Features

- **AppImage ELF `.upd_info` / GitHub Updates & Atomic Swap**: Reads ELF64 `.upd_info` sections (`src/ulum/adapters/appimage_update.py`) and optional `[appimage_sources]` mappings in `config.toml` to check GitHub releases (`gh-releases-zsync` / manual specs; zsync delta reports unsupported when `zsync2` is absent). Enforces HTTPS host allow-listing, ELF magic (`\x7fELF`), SHA256 verification (skipping generic fallback hashes on multi-asset releases), and a 250 MB size cap before performing an atomic swap with `.bak` backup and `.desktop` launcher update (keeping the original binary intact if verification or `.desktop` update fails).
- **Background Automation Engine, Pre-Staging & HTTPS Webhooks (`ulum background-run`)**: Replaces the legacy inline systemd bash script with `src/ulum/core/automation.py` and `ulum background-run [--json]`, rendering `ulum-check.service` / `ulum-check.timer` units for `hourly`, `daily`, or `weekly` cadences. Supports quiet-hours suppression (`HH:MM-HH:MM`, midnight wrap-around; security updates, reboot alerts, and errors bypass quiet hours), optional background download pre-staging (`apt-prestage` via `ulum-helper` plus Flatpak download-only — skipped on metered connections, skipped for APT when non-interactive root is unavailable, and never installing unattended), and HTTPS-only webhooks (generic, `ntfy`, and `gotify` payloads, blocking loopback unless `ULUM_ALLOW_LOOPBACK_WEBHOOK=1`, validating redirects, and redacting tokens from logs).
- **Portable Manifest Export / Import & Recursive Redaction (`ulum export` / `ulum import`)**: Exports installed packages, `config.toml` settings, optional Doctor health summary, and optional audit history as `json`, `toml`, `md`, or `csv` (`src/ulum/core/manifest.py`). `--redact` recursively sanitizes username, home directory path, hostname, `webhook_url`, and secret keys across strings, lists, and nested dicts while preserving schema keys and enum values. `ulum import <file> [--dry-run] [--yes]` diffs missing packages and validates every package token (rejecting flag-like tokens before executing any command) prior to allow-listed installs (`apt-install`, `flatpak-system-install`, `snap-install`, all disallowed inside `batch-update`).
- **Signed Ed25519 Release Verification for Self-Updates**: `SelfUpdater` (`src/ulum/utils/self_update.py`) extracts detached `.sig` asset URLs from GitHub releases, forwards `signature_url` from both CLI (`ulum self-update`) and GUI Settings (**Upgrade Application**), verifies regular non-symlink `.deb`/`.sig`/public key files via `openssl pkeyutl` (64 KB signature cap, re-verified post-rollback-archive) when `/usr/share/ulum/release.pub` is bundled (`assets/release.pub`), and fails closed on missing or invalid signatures. Release CI writes `.sha256` and requires `RELEASE_SIGNING_KEY` and `ULUM_REQUIRE_RELEASE_PUBKEY=1` for stable tag releases.
- **Security & Reliability Hardening (Unreleased)**: Hardened `ulum-helper` (`repo-copy` blocks `file:`/`copy:`/`ftp:` and insecure `trusted`/`allow-insecure` options; `deb-install` verifies detached Ed25519 `.sig` files inside root when `release.pub` is bundled; `sudo -n` routes mapped commands through `ulum-helper`), gated unattended root refreshes in `ulum background-run` via `allow_root_refresh`, wired `OperationLock` and `Repository.prune_history()` (including `download_estimates`), added DNS/link-local SSRF guards and alert deduplication for webhooks, added pre-release-aware `compare_versions()`, added process-group cleanup and 4 MB buffer caps to `run_cmd_stream()`, synced `ulum-check.timer` when GUI cadence changes, protected `ulum` dirs in `LeftoverScanner`, added multi-distro defaults/manifest sections (`dnf`/`pacman`/`devtools`), and added single-instance + `NameOwnerChanged` recovery to `ulum-tray`.
- **Multi-Distro `DistroBackend` Protocol & Support Tiers**: Abstracts host-specific reboot detection, native package holds, lock paths, and diagnostic capabilities in `src/ulum/core/backend.py` (`SUPPORTED_DISTROS` / `DISTRO_TIERS` in `src/ulum/core/system.py`):
  - **Tier 1 (`tier1`)**: Ubuntu `24.04*`, Linux Mint `22*` (`DebianAptBackend` — full APT, kernel cleanup, and repo doctor support).
  - **Tier 2 (`tier2`)**: Fedora `41*`/`42*` (`FedoraDnfBackend` / `DnfAdapter` preferring `dnf5` with `dnf` fallback, `needs-restarting -r`, and `versionlock` holds) and Arch Linux, EndeavourOS, Manjaro, CachyOS (`ArchPacmanBackend` / `PacmanAdapter` using `checkupdates` to avoid unsafe `pacman -Sy` partial upgrades, reading `IgnorePkg` holds, flagging missing `/usr/lib/modules/$(uname -r)` reboots, and exposing foreign/AUR packages from `pacman -Qm` as read-only).
- **Opt-In User-Space Developer Tool Adapters**: Unprivileged adapters for `pipx`, `uv`, `npm`, and `cargo` (`src/ulum/adapters/devtools.py`), disabled by default and never invoking `pkexec`. Returns unavailable immediately when binaries are absent, treats `cargo` crates as read-only when `cargo-install-update` is not installed (skipping them in bulk updates), and surfaces under a collapsible **Developer Tools** `Adw.ExpanderRow` in GUI Settings.
- **Single-Session Privileged Batch Runner (`batch-update`)**: `Orchestrator.execute_updates_batch()` and `ulum-helper batch-update <json>` provide the single-session backend/helper API for privileged root updates (max 64 KB UTF-8, max 32 actions; rejects nested `batch-update`, disallowed actions such as `repo-copy`/`deb-install`/`rm-stale-lock`, and any non-allow-listed sub-action with exit code `2`), emitting `[ULUM_PHASE:<src>]` / `[ULUM_PHASE_DONE:<src>:<exit_code>]` markers so callers can authenticate once per multi-source run (ready for callers; default GUI/CLI bulk updates continue to use `execute_updates()` in v1.0.0).
- **Pure `Gio.DBus` System Tray Indicator (`ulum-tray`)**: Dependency-free `StatusNotifierItem` + `com.canonical.dbusmenu` indicator (`src/ulum/gui/tray.py`, zero `libayatana-appindicator` dependency) refreshing every 5 minutes with **Check Now**, **Install Security Updates** (opens `ulum-gui` so confirmation dialogs stay intact), **Open ULUM**, **Reboot Required**, and **Quit**. Degrades gracefully and exits `0` when no D-Bus session bus or `org.kde.StatusNotifierWatcher` is available.
- **Canonical Multi-Arch Flatpak Identity & Optional `python3-apt` Fast Path**: Qualifies multi-arch Flatpak installs as `app_id/arch/branch` (keeping single-arch stable installs unchanged) with normalized grouping/matching in `leftovers.py` and `duplicates.py`. Adds an optional `AptAdapter(use_python_apt=True)` fast path that transparently falls back to CLI subprocesses when `python3-apt` is unavailable or fails.
- **Unified Multi-Source Updates**: Check and upgrade packages across system repositories (APT including multi-arch `:i386` packages and kernel meta-package dependencies, Fedora DNF5/DNF, and Arch Pacman), sandboxed applications and runtimes (Flatpak system & user installations, including GNOME Platform, Freedesktop, Mesa), containerized snaps (Snap), standalone binaries (AppImage), LVFS firmware (`fwupd`), and opt-in developer tools in one command.
- **Firmware Updates with Strict AC/Battery Guard (`fwupd`)**: Discovers system and peripheral firmware via `fwupdmgr --json` (`FwupdAdapter`), enforces `check_power_guard()` (`on_ac is True` or `battery_percent >= 30`, failing closed on low battery or unreadable `/sys/class/power_supply`), strictly disables unattended/scheduled firmware updates, routes `fwupd-refresh` and `fwupd-update` through allow-listed `ulum-helper`, and displays an explicit AC/battery/reboot notice banner in GUI Updates.
- **Concurrent Async Engine & Offline Source Backoff**: Scans all enabled package sources in parallel with 30-second bounded timeouts, single-pass update + download-size inspection, batched leftover verification, iterative `os.scandir()` sizing, selective post-update re-scans, 1-hour inventory caching, and persistent exponential offline/timeout backoff (`60s` base, `3600s` max) in SQLite `settings` that skips unreachable sources until cooldown expires and clears automatically on recovery.
- **Security-First Tagging (`--security-only`)**: Identifies APT security updates directly from `-security` pocket origins and updates critical vulnerabilities first (`ulum update --security-only`).
- **Broken PPA & 404 Repo Auto-Fix**: Diagnoses dead or expired repositories in `/etc/apt/sources.list.d/` and comments them out safely (`ulum doctor --fix-repos` or 1-click in GUI Diagnostics).
- **Obsolete Kernel & `/boot` Partition Saver**: Intelligently identifies and purges obsolete Linux kernels and residual config files while strictly guarding active booted (`uname -r`) and fallback kernels (`ulum cleanup --kernels`).
- **Standalone AppImage Desktop Integrator**: Auto-discovers AppImages in `~/Downloads` and `~/Applications`, applies executable bits (`chmod +x`), and registers standard XDG desktop launchers in your Start Menu (`ulum integrate --all`).
- **Download Size & Pre-Flight Safety Guards**: Calculates pre-upgrade bandwidth consumption and runs graceful, locale-pinned (`LC_ALL=C`) unprivileged probes for metered connections (`nmcli` / `gdbus`), power/battery state (sysfs ignoring peripheral batteries, with `upower` fallback), and active running target apps (`/proc/<pid>/comm` and `cmdline`). Surfaces warnings in `ulum check`, `ulum update` (with `--skip-running` to skip running targets), `ulum remove`, Home dashboard pre-flight chips, and GUI confirmation dialogs (`Adw.AlertDialog`), and enforces confirmation on critical safety warnings (low battery, kernel/reboot, running Snap target, metered large/unknown download) even when `require_confirmation = false`.
- **APT Phased & Kept-Back Update Transparency**: Parses `"deferred due to phasing"` and `"kept back"` blocks from `apt-get -s dist-upgrade` (with optional `apt-cache policy` phasing percentages), persists `update_status`/`deferral_note` in SQLite Schema v5, keeps deferred packages excluded from default upgrades, displays them in a dedicated `Deferred / Phased Updates` CLI table and additive `deferred_updates` JSON field, and exposes a **Show deferred** toggle + hidden-count banner in the GUI Updates view.
- **Post-Update Systemd Health Diff & Snap/Flatpak Revert Recovery**: Captures `systemctl --failed` and running kernel baselines before/after updates to alert on newly failed units in CLI output and aggregated GUI dialogs. Records version transitions (`previous_version → new_version`) and rollback metadata in Schema v5, adds **Versions** columns and a **Revert Selected** button in GUI History, and provides `ulum revert <history_id> [--dry-run] [--yes]` backed by allow-listed `ulum-helper` actions (`snap-revert`, `flatpak-system-update-commit` with strict commit SHA validation).
- **Targeted APT `apt-mark` Auto-State Preservation**: Snapshots `apt-mark showauto` before targeted APT upgrades and restores auto status only for previously auto-installed packages (native architecture only) via allow-listed `apt-mark-auto` without masking `apt-get` failure exit codes.
- **Reboot-Required Detection & Alerting**: Detects `/var/run/reboot-required` and lists triggering packages in `ulum check`, post-update summaries, `ulum doctor`, and a dismissible Home `Adw.Banner`.
- **Package Holds & Exclusions (`ulum hold`)**: Manage cross-source `excluded_packages` in `config.toml` from CLI or GUI (Updates **Hold** button + Settings **Held & Excluded Packages** group), alongside read-only native APT holds (`apt-mark showhold`).
- **Safe System, Cache & Runtime Cleanup (`ulum cleanup --orphans --cache --rc --journal-max --crash-reports`)**: Preview and remove orphaned APT packages (`autoremove`), obsolete APT `.deb` caches (`autoclean`), unused Flatpak runtimes (with `FlatpakAdapter.get_runtime_owners()` dependency mapping), disabled Snap revisions, residual `dpkg` config-only (`rc`) packages (`apt-purge-rc`), `/var/lib/snapd/cache` regular files (`snap-clean-cache`), systemd journal logs (`journal-vacuum` constrained to `100M`, `200M`, `500M`, or `1G`), and `/var/crash` `.crash`/`.upload`/`.uploaded` files (`clear-crash-reports`, skipping symlinks and subdirectories) through allow-listed `ulum-helper` actions.
- **Cross-Source Duplicate App Detection (`ulum duplicates`)**: Matches applications installed across multiple package managers or scopes (`find_duplicate_apps()`, excluding runtimes/bases and `lib*` APT packages, with `.desktop` display-name normalization) via `ulum duplicates [--json]`, the Installed **Duplicates Only** filter pill, and duplicate indicators in Leftovers and Diagnostics.
- **GPG Keyring & Structured APT Repository Manager (`ulum repos`)**: Inspects `/etc/apt/trusted.gpg` (flagging deprecation), `/etc/apt/trusted.gpg.d/`, and DEB822 `Signed-By:` keyrings via `gpg --batch --no-tty --show-keys --with-colons --` for expired or `< 30d`-expiring keys; parses `.list` and DEB822 `.sources` stanzas to surface duplicates, codename mismatches, inline keys, and last recorded failures; and enables/disables repository entries safely via `ulum repos [--json] [--disable <id>] [--enable <id>]` or the GUI Diagnostics **APT Repositories and Keyrings** panel.
- **Update Insights (CVE/USN Links, Change Badges & Flatpak Permissions)**: Extracts deduplicated `CVE-*` and `USN-*` security advisory links (`extract_security_refs()`) as clickable `Gtk.LinkButton` pills and classifies **What changed** badges (`Kernel`, `Mesa/GPU`, `Browser`, `ABI/Runtime` via `classify_change_badges()`) inside the GUI **Inspect Changelog** dialog, and adds a **Permissions** tab inside the GUI **Dependencies & Permissions** dialog (`FlatpakAdapter.get_permissions()`) flagging broad host/network/device access.
- **Emergency TTY Recovery (`ulum repair`)**: Summarizes recent `operation_history` entries, snapshot rollback guidance, and allow-listed recovery commands (`dpkg --configure -a`, `apt-get install -f -y`, `snap revert`) for broken systems or TTY recovery sessions (`ulum repair [--dry-run] [--json] [--yes] [--limit <n>]`).
- **Selective Leftover Management**: Delete or permanently ignore (`ignored_leftovers` in `config.toml`) individual residual candidates in addition to bulk verified cleanup (`ulum leftovers --ignore/--unignore`).
- **Structured `--json` Output**: Machine-readable JSON output across `check` (including additive `deferred_updates` and `preflight` fields), `list`, `duplicates`, `leftovers`, `hold`, `cleanup` (including `--kernels` and `--orphans/--cache/--rc/--journal-max/--crash-reports`), `repos`, `repair`, and `doctor` (also used by the systemd background timer).
- **In-App Self-Updater, Update Channels & Real Rollback Archive**: Check GitHub releases on **Stable** (tagged releases) or opt-in **Nightly** (rolling `main` pre-releases), preview release notes, archive the installed `.deb` via `dpkg-repack`, upgrade ULUM directly from the GUI Settings dashboard or CLI (`ulum self-update [--channel stable|nightly]`), and roll back to previous archived versions (`ulum self-update --rollback` or GUI **Restore Previous Rollback**).
- **Unprivileged GUI + Narrow PolicyKit Helper (`ulum-helper`)**: Runs the desktop GUI directly as the normal user (native Wayland/theme compatibility, user-owned DB/config) and elevates **only** allow-listed package operations — including APT repo backups/updates (`repo-copy`), single-session multi-source `batch-update`, `dnf-*`/`pacman-*` actions, and the eight exact lock files (APT/dpkg, Fedora RPM/DNF, and Arch `/var/lib/pacman/db.lck`) via `rm-stale-lock` — through `pkexec /usr/bin/ulum-helper` with `auth_admin_keep` session caching.
- **Live Streaming Operation Drawer**: Real-time `run_cmd_stream()` output streaming with a pulsing progress bar (`.error` styling on failure), expandable monospace console, **Copy Log** button, smart scroll lock, preserved last log (**View Last Log**), and **Cancel** button without freezing tabs.
- **Automated Health Repair**: Interrupted APT lock and dpkg state auto-repair with `ulum doctor --fix`.
- **Scheduled Background Updates & Auto-Notifications**: Silent zero-password startup update checks in the GUI with desktop notifications (`Gio.Notification` / `notify-send`), plus a native user-level systemd timer toggle in **Settings** (`ulum schedule --install`) that reports both total and security update counts.
- **Update Changelogs & Release Notes Preview (`ulum changelog`)**: Inspect package changelogs and release logs before updating via `apt-get changelog`, `flatpak remote-info --log`, and `snap info` from CLI or the GUI **Inspect Changelog** action.
- **Pre-Update & Pre-Kernel Snapshots (`timeshift` / `snapper`)**: Opt into creating a system snapshot via allow-listed `ulum-helper snapshot-create` before bulk/selected updates or obsolete kernel purges (aborts safely if snapshot creation fails).
- **Safe Application Removal**: Complete and standard uninstallation workflows powered by native package managers with hard reverse-dependency protection, real `apt-get -s purge/remove` dry-run preview (exact packages removed, orphaned dependencies with optional **Also autoremove orphaned dependencies** checkbox, and exact freed disk size), interactive per-folder checkboxes inside the Complete Uninstall dialog, Flatpak desktop-user `permission-reset <app-id>` cleanup, App vs Runtime/Base filtering and dependent-app warnings, branch-disambiguated non-interactive Flatpak uninstalls (preserving shared `~/.var/app/<id>`), Snap base/core warnings, `~/.local/state/<pkg>` cleanup, scope-aware dual-install targeting, `pkexec`-only stale lock repair, and accurate failure logging (`removed_items` stays empty on failed removals).
- **Residual Leftover Detection**: Scans `~/.var/app`, `~/snap`, `~/.config`, `~/.cache`, `~/.local/state`, and cautiously `~/.local/share` (only with exact residual evidence and successful removal-history matching) for orphaned folders and configuration files left behind after uninstalls, with expanded desktop/system directory protection.
- **Native GTK4 + Libadwaita Desktop GUI**: Modular GTK 4.14 + Libadwaita 1.5 interface (`src/ulum/gui/widgets.py` + `src/ulum/gui/views/`, `Adw.NavigationSplitView` with 7 sidebar views, contextual HeaderBar primary action & primary menu, `Adw.Breakpoint` collapse, sortable two-line `Gtk.ColumnView` tables with `Gtk.SortListModel` & lazy tooltips, unified wrapping filter strips, contextual bottom `SelectionBar`, `Gtk.Stack` loading/empty/filtered states, source-failure `Adw.Banner`, Ignored Leftovers restore UI, rollback availability guard, balanced 2×2 Home grid (with wrapping card headings for narrow/wide-font safety), keyboard accelerators + `Adw.ShortcutsDialog` (with `Gtk.ShortcutsWindow` fallback on libadwaita < 1.8), `Adw.AlertDialog` confirmations, `Adw.ToastOverlay`, transparent Health Score breakdown 0–100, version-aware legacy NVIDIA `GSK_RENDERER` workaround (`cairo` on GTK ≥ 4.18, `gl` on GTK < 4.18), and zero WebKit2/HTTP server dependencies).
- **P0 Safety Hardening**: Pre-modification repo backups with 1-click restore (`ulum doctor --restore-repos`), strict 2-kernel minimum check with exact DKMS release boundary matching & snapshot warnings, GitHub-host-pinned SHA256 checksum verification with streaming size caps on self-updates, AppImage path-traversal protection and XDG desktop entry escaping (`ulum integrate --remove <id>`), `EPERM`-safe lock detection, and complete removal of the legacy local HTTP API server / WebKit2 attack surface (v0.6.0).
- **v0.8.1 Security, Data-Safety & Packaging Hardening**: Hardened `ulum-helper` (`python3 -I`, strict `repo-copy` content/owner/origin checks, `deb-install` ancestor/staging checks, `apt-upgrade` regex rejecting removals/pocket switches, and `rm-stale-lock` liveness re-check via `fuser`), fail-closed direct `pkexec` refusal when `ulum-helper` is installed, hop-by-hop HTTPS redirect host pinning (`api.github.com` / `ALLOWED_DOWNLOAD_HOSTS`) with strict labeled SHA256 parsing and `O_NONBLOCK` post-archive re-verification, fail-closed `SafetyValidator` + `safe_remove_path()` (top-level `O_NOFOLLOW` + `(st_dev, st_ino)` check before `shutil.rmtree()`), expanded case-insensitive leftover and `.desktop` `StartupWMClass`/`Exec` protections, corrupt `config.toml` preservation (`ConfigCorruptError`) with `NamedTemporaryFile` atomic saves, SQLite `busy_timeout = 5000`, pre-migration `.bak-v<old>` backups, rotating logs (`~/.local/state/ulum/ulum.log`, 1 MB × 3, skipping root writes to user homes), standalone primitives `OperationLock` (`fcntl.flock`) and `Repository.prune_history()` (wiring into CLI/GUI/orchestrator callers is follow-up work), family-based `SUPPORTED_DISTROS` (`22*`, `24.04*`), `dpkg/status` `mtime` cache invalidation, empty-scan inventory guard, `apt-get update` failure surfacing, and `lintian`-clean `.deb` packaging (`postinst`/`prerm`, `pkexec`/`psmisc` deps providing `fuser` for `rm-stale-lock`, Debian changelog, single-category `assets/ulum.desktop`) gated by SHA-pinned PR & release CI workflows with real `.deb` + `ulum-helper` smoke tests.
- **Comprehensive 8-Point Health Diagnostics (`ulum doctor [--json]`)**: Full-system health audit inspecting OS distribution, package managers, repository health, `/boot` partition, SQLite schema integrity, stale lock resolution, inventory scan freshness, and release updates.
- **Native Dependency Inspection**: Inspect package dependencies and installed reverse-dependencies before modifying the system.
- **Local SQLite Tracking**: Maintains a persistent local inventory and auditable history of updates, removals, and discovered cleanup candidates.
- **Dry-Run Simulation**: Preview exactly what packages will be updated or deleted before making any changes.

---

## 🏗️ Architecture

```
                              ┌────────────────────────────────────────┐
                              │  CLI (ulum) / GUI (ulum-gui) / Tray    │
                              │          (ulum-tray, Gio.DBus)         │
                              └───────────────────┬────────────────────┘
                                                  │
                              ┌───────────────────▼────────────────────┐
                              │          ULUM Unified Core             │
                              │  (Orchestrator, DistroBackend, DB)     │
                              └───────────────────┬────────────────────┘
                                                  │
    ┌──────────┬──────────┬───────────┬───────────┴───────┬──────────┬──────────┬──────────────────┐
    ▼          ▼          ▼           ▼                   ▼          ▼          ▼                  ▼
┌────────┐ ┌────────┐ ┌────────┐ ┌─────────┐         ┌────────┐ ┌──────────┐ ┌───────┐ ┌──────────────────┐
│  APT   │ │  DNF   │ │ Pacman │ │ Flatpak │         │  Snap  │ │ AppImage │ │ fwupd │ │  Dev Tools (opt) │
│(dpkg/  │ │(dnf5/  │ │(check- │ │(system/ │         │(snapd) │ │(~/Apps)  │ │(LVFS) │ │pipx/uv/npm/cargo │
│py-apt) │ │ dnf4)  │ │updates)│ │  user)  │         │        │ │          │ │       │ │  (no pkexec)     │
└────────┘ └────────┘ └────────┘ └─────────┘         └────────┘ └──────────┘ └───────┘ └──────────────────┘
```

---

## 🚀 Quickstart

### Prerequisites

- Linux — **Tier 1**: Ubuntu `24.04*`, Linux Mint `22*` | **Tier 2**: Fedora `41*`/`42*`, Arch Linux, EndeavourOS, Manjaro, CachyOS
- Python 3.12 or newer
- GTK4 & Libadwaita (`gir1.2-gtk-4.0`, `gir1.2-adw-1` for native desktop GUI; optional `ulum-tray` uses pure `Gio.DBus` with no `libayatana-appindicator` requirement)

### 1. Installation

#### Option A: Debian Package (.deb) — Recommended

Install the pre-built `.deb` package directly:

```bash
sudo dpkg -i ulum_1.1.0_all.deb
# Or from the repository root:
sudo dpkg -i dist/ulum_1.1.0_all.deb
```

#### Option B: From Source (Development)

```bash
# Clone the repository
git clone https://github.com/Akai-Abd/ulum.git
cd ulum

# Create virtual environment & install dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

### 2. Verify Environment

```bash
ulum doctor
```

```text
Running ULUM Health Diagnostics (8-Point Checklist)...

✓ 1. Distribution & Kernel: Ubuntu 24.04 (x86_64, Linux 6.8.0-49-generic) [Supported]
✓ 2. Package Managers: Available: APT, FLATPAK, SNAP, APPIMAGE, FWUPD
✓ 3. Repository Health: 24 active sources across 6 files
✓ 4. /boot Partition & Kernel Health: 480 MB free (48.0%), 3 kernels installed (Booted: 6.8.0-49-generic)
✓ 5. Database Storage: ~/.local/share/ulum/ulum.db (Schema v5, 64.0 KB, Integrity: OK)
✓ 6. Package Manager Locks: No active or stale package manager locks detected
✓ 7. Inventory & Scan Freshness: Inventory scan completed 0.4 hours ago
✓ 8. ULUM Version & Updates: v1.1.0 (Up to date)

✓ All diagnostic checks passed (System Healthy).
```

---

## 💻 CLI Reference

All **27** registered `ulum` commands (plus standalone `ulum-gui` and `ulum-tray` entrypoints):

| Command | Description |
| :--- | :--- |
| `ulum gui` | Launch the native GTK4 + Libadwaita desktop GUI (also available via `ulum-gui`; optional tray indicator via `ulum-tray`). |
| `ulum version` | Display the installed ULUM version (`1.1.0`). |
| `ulum sources` | List detected package managers (APT, DNF, Pacman, Flatpak, Snap, AppImage, fwupd) and availability; opt-in developer tools (`pipx`, `uv`, `npm`, `cargo`) are configured in Settings / `config.toml`. |
| `ulum doctor [--fix] [--fix-repos] [--restore-repos] [--json]` | Diagnose system health across the 8-point checklist (includes reboot-required status, GPG keyring expiry, and repo duplicates/codename mismatches). |
| `ulum repos [--json] [--disable <id>] [--enable <id>]` | Inspect configured APT repositories (`.list` / DEB822 `.sources`) and GPG keyrings, or enable/disable entries by ID. |
| `ulum repair [--dry-run] [--yes] [--json] [--limit <n>]` | Emergency TTY recovery summarizing recent operations, snapshot guidance, and interactive `dpkg`/`apt`/`snap` repair actions. |
| `ulum scan` | Index all installed packages across enabled sources (APT, DNF, Pacman, Flatpak, Snap, AppImage, and `fwupd`, plus opt-in dev tools) into local inventory. |
| `ulum check [--refresh] [--source <src>] [--security-only] [--json]` | Query available updates across active package managers with deferred/phased visibility, offline source backoff, estimated download sizes, pre-flight warnings, reboot status, and optional JSON output. |
| `ulum list [--updates] [--source <src>] [--security-only] [--json]` | Display installed applications or pending updates in rich tables or structured JSON. |
| `ulum duplicates [--json]` | Detect applications installed across multiple package sources or scopes (`--json` supported). |
| `ulum info <id>` | Inspect metadata for a package (e.g. `apt:curl` or `flatpak:org.mozilla.firefox`). |
| `ulum update [<id>] [--all] [--source <src>] [--security-only] [--dry-run] [--yes] [--skip-running]` | Update a specific application, one source, security-only candidates (APT-only), or all eligible packages with real pre-flight safety checks, `fwupd` AC/battery enforcement, post-update systemd health diffing, and reboot reminders. |
| `ulum hold [--add <id>] [--remove <id>] [--list] [--json]` | Manage ULUM package exclusions (`config.toml`) and inspect native APT holds (`apt-mark showhold`). |
| `ulum background-run [--json]` | Run one background update check cycle with quiet-hours gating, optional download pre-staging (never unattended installs), desktop notifications, and HTTPS webhooks. |
| `ulum schedule [--install] [--uninstall] [--status]` | Manage the systemd user timer (`ulum-check.timer`) executing `ulum background-run` at the configured cadence (`hourly`/`daily`/`weekly`). |
| `ulum export [--format <json\|toml\|md\|csv>] [--include-doctor] [--include-history] [--redact] [--output <path>]` | Export system configuration, installed packages, and optional diagnostics/history as a portable manifest (with recursive PII/secret redaction). |
| `ulum import <file> [--dry-run] [--yes]` | Compare a JSON/TOML manifest against installed software, validate package tokens, and optionally install missing packages via allow-listed helper actions. |
| `ulum integrate [path] [--all] [--remove <id>]` | Register standalone AppImages into desktop application menu or cleanly unintegrate/remove existing launchers. |
| `ulum remove <id> [--scope <system\|user>] [--complete] [--dry-run] [--yes]` | Perform standard native uninstallation or complete removal (purge configs and verified application data), warning on running targets and optionally targeting a specific Flatpak scope. |
| `ulum leftovers [--json] [--ignore <path>] [--unignore <path>]` | Discover orphaned residual directories or manage the persistent leftover ignore list. |
| `ulum cleanup [--kernels] [--orphans] [--cache] [--rc] [--journal-max <size>] [--crash-reports] [--dry-run] [--yes] [--json]` | Remove verified leftovers, obsolete kernels, orphaned APT/Flatpak/Snap packages, obsolete APT `.deb` caches, residual `dpkg` `rc` configs, systemd journal logs (`100M`/`200M`/`500M`/`1G`), or `/var/crash` reports. |
| `ulum self-update [--check] [--channel <stable\|nightly>] [--rollback] [--yes]` | Check for newer ULUM releases on GitHub (`stable` or rolling `nightly` channel), perform SHA256-verified in-place upgrades, or roll back to an archived `.deb`. |
| `ulum dependencies <id>` | Inspect native package dependencies and reverse dependencies. |
| `ulum changelog <id> [--scope <system\|user>]` | Display package changelog or release notes (`apt-get changelog`, `flatpak remote-info --log`, `snap info`). |
| `ulum history [--limit <n>]` | View historical record of software updates including version transitions (`prev → new`). |
| `ulum revert <history_id> [--dry-run] [--yes]` | Revert a previous Snap or Flatpak update by history ID via allow-listed `ulum-helper` actions. |
| `ulum removal-history [--limit <n>]` | View historical record of package uninstalls and deletions. |

---

## 🖥️ Desktop GUI

Launch the graphical dashboard:

```bash
ulum gui
# or execute directly:
./run_gui.sh
```

- **Modular Responsive Split-View Shell & HeaderBar**: Built on `Adw.Application` + `Adw.ApplicationWindow` with modular `src/ulum/gui/widgets.py` and `src/ulum/gui/views/` (`home.py`, `updates.py`, `installed.py`, `leftovers.py`, `doctor.py`, `history.py`, `settings.py`). Features `Adw.NavigationSplitView` (7 sidebar views with live update/leftover badges), contextual HeaderBar primary action button, Primary Menu (**View Last Log**, **Keyboard Shortcuts**, **About ULUM**), automatic `Adw.Breakpoint` collapse (`max-width: 720sp`), `Adw.ViewStack`, wrapping `Gtk.FlowBox` action bars, and markup-safe `Adw.ToastOverlay` feedback pills (`set_use_markup(False)`).
- **Keyboard Shortcuts, Phase-Aware Operation Drawer & System Tray (`ulum-tray`)**: Global accelerators registered in `src/ulum/gui/shortcuts.py` (`F5`/`Ctrl+R` refresh, `Ctrl+F` focus search, `Ctrl+1..7` view navigation, `Ctrl+?` shortcuts window, `Ctrl+Q` quit, `Escape` clear search/selection or close drawer) paired with a native `Adw.ShortcutsDialog` on libadwaita ≥ 1.8 (falling back to `Gtk.ShortcutsWindow` on libadwaita < 1.8). The collapsible bottom **Operation Drawer** (`Gtk.Revealer`) parses `[ULUM_PHASE:<src>]` / `[ULUM_PHASE_DONE:<src>:<exit_code>]` markers from single-session `batch-update` helper streams when invoked to show live per-source progress (`Updating APT...`, `APT complete`, `FLATPAK failed (exit N)`) — default GUI/CLI bulk updates continue to use `execute_updates()` in v1.0.0 — alongside **Copy Log**, `.error` progress bar styling on failure, `.destructive-action` **Cancel** button, smart scroll lock, preserved last log (**View Last Log**), auto-close on success/cancel, error auto-expand, and completion `Adw.AlertDialog` popups. The optional `ulum-tray` launcher provides a pure-`Gio.DBus` `StatusNotifierItem` indicator with **Check Now**, **Install Security Updates** (opens `ulum-gui` so confirmation dialogs stay intact), **Open ULUM**, **Reboot Required**, and **Quit**.
- **Home (Bento Dashboard)**: Dismissible **Reboot Required** `Adw.Banner`, Hero Health Score (`Gtk.LevelBar` 0–100 with status chip, live async pre-flight status chips for metered network/battery state, **Check Updates** / **Update All (N)** actions, `"Checked … · Scanned …"` freshness readout, snapshot readiness badge, and clickable deduction fix chips), theme-safe urgency metric pills (`Security`, `Critical`, `Feature`, `Other`), balanced 2×2 `Gtk.Grid` collapsing to 1 column under `720sp` (`/boot` gauge, Quick Actions with **Clean Orphans & Cache**, Repository Health, Residual Storage with **Scan Now**), and **Recent System Operations** with status icons and relative timestamps.
- **Updates View**: Two-line compact sortable `Gtk.ColumnView` (`Gtk.SortListModel`) backed by `Gio.ListStore` + `Gtk.CustomFilter` with lazy tooltips (including deferral notes), multi-select checkbox column with per-row accessibility labels + **Select all**, color-coded **Urgency** and live per-row **Status** columns (`Pending` / `Updating...` / `Done` / `Failed`), unified wrapping filter strip (Source including `fwupd` & Urgency `Gtk.DropDown` filters plus **Show deferred** toggle for APT phased/kept-back updates), hidden-deferred count banner, firmware AC/battery/reboot notice banner (`lbl_upd_fwupd_banner`), contextual bottom `SelectionBar`, four-state `Gtk.Stack` (`loading` / `empty` / `filtered_empty` / `list`, switching empty state to **Check Incomplete** when sources fail), dismissible source-failure `Adw.Banner`, **Inspect Changelog** (with **What changed** badges, clickable **CVE**/**USN** `Gtk.LinkButton` pills, and **Copy** button), **Hold**, pre-flight `Adw.AlertDialog` confirmation (package count, download size, real metered/battery/running-app warnings, optional Timeshift/Snapper snapshot checkbox, kernel/reboot notice), post-update aggregated systemd health-diff alerts, held count indicator, and non-blocking streaming updates (`Check Updates`, `Security Only`, `Update Selected`, `Update All`).
- **Installed Software View**: Two-line compact sortable `Gtk.ColumnView` (`Gtk.SortListModel`) with lazy tooltips and a **Type** column (`App` / `Runtime` / `Base`), unified wrapping filter strip (search, Source including `fwupd`, `All Types` / `Apps Only` / `Runtimes & Bases`, and **Duplicates Only** toggle pill), contextual bottom `SelectionBar`, four-state `Gtk.Stack` (`loading` / `empty` / `filtered_empty` / `list`), async `Adw.Dialog` **Dependencies & Permissions** inspection (including a **Permissions** tab for Flatpak apps highlighting broad host/network/device access), interactive Complete Uninstall confirmation dialog (`apt-get -s` package/orphan/freed-size preview with monospace subtitles, optional orphan autoremove `Adw.ActionRow` checkbox, per-folder residual cleanup checkboxes with live freed-size total), async removal planning + live-streaming **Operation Drawer** execution, and 1-click **Integrate AppImages**.
- **Leftovers & Cleanup View**: Two-line compact sortable `Gtk.ColumnView` (`Gtk.SortListModel`) with lazy tooltips, multi-select checkbox column + **Select all leftovers**, **Duplicates: N** jump button, **Runtime Owners** button (`FlatpakAdapter.get_runtime_owners()` inspector dialog), contextual bottom `SelectionBar`, `Gtk.Stack` states (`loading` / `empty` / `list`), confidence badges, **Extended System Cleanup** `Adw.PreferencesGroup` (**Residual Package Configs (rc)**, **Snap Download Cache**, **Systemd Journal Logs** with `100M`/`200M`/`500M`/`1G` selector, **Crash Reports (/var/crash)**), **Ignored Leftovers** `Adw.PreferencesGroup` with 1-click restore, and `Adw.AlertDialog`-confirmed **Clean Verified Leftovers**, **Delete Selected**, **Ignore Selected**, **Clean Orphans & Cache**, and **Clean Old Kernels** (with optional Timeshift/Snapper pre-purge snapshot checkbox).
- **Diagnostics View (System Doctor)**: Native `Adw.ActionRow` 8-point checklist with 1-click **Run Diagnostics**, **Fix 404 Repos**, **Restore Repo Backups**, and **Repair Stale Locks**, plus a **Cross-Source Duplicates** summary row (**View Duplicates**) and an **APT Repositories and Keyrings** `Adw.ExpanderRow` listing `.list`/`.sources` entries with live enable/disable `Adw.SwitchRow` toggles, duplicate/codename-mismatch/last-failure flags, deprecated `/etc/apt/trusted.gpg` alerts, and expired/expiring GPG key warnings.
- **Operation History View**: Searchable filter bar with linked toggle buttons (`All`, `Updates`, `Removals`), **Revert Selected** action for eligible Snap/Flatpak updates, and refresh control over a sortable `Gtk.ColumnView` audit table with monospace **Versions** transition column, color-coded status column, `Gtk.Stack` states (`empty` / `filtered_empty` / `list`), and an error-detail `Adw.Dialog` with **Copy** button.
- **Settings & About View**: `Adw.PreferencesPage` with live-persisted `Adw.SwitchRow` package source toggles (`APT`, `FLATPAK`, `SNAP`, `AppImage`, and `Firmware (fwupd)` in `config.toml`), a collapsible **Developer Tools** `Adw.ExpanderRow` for opt-in user-space toolchains (`pipx`, `uv`, `npm`, `cargo` — disabled by default, zero `pkexec`), **Update Notifications** toggle (`ulum-check.timer`), an **Automation** `Adw.PreferencesGroup` (**Check Cadence** `Hourly`/`Daily`/`Weekly`, **Pre-stage Downloads** toggle, **Quiet Hours** `HH:MM-HH:MM`, and **Webhook URL** HTTPS-only with inline validation), an **Export Manifest / Diagnostic Bundle** `Adw.PreferencesGroup` (**Redact Personal Info** switch defaulting on + **Export Manifest** save dialog), **Held & Excluded Packages** management (1-click remove + read-only native holds), **ULUM Application Updates** (**Update Channel** selector for **Stable Releases** / **Nightly Builds**, GitHub release check, SHA256 + Ed25519 signature-verified in-app upgrade when `release.pub` is bundled, and real `.deb` rollback restore guarded so **Restore Previous Rollback** is disabled when no archive exists), and environment/privilege summary displaying the dynamic schema version.
- **Clean Cutover**: Legacy GTK3 `WebDashboardWindow`, `gir1.2-webkit2-4.1`, and the unused local HTTP API server (`server.py` / `web/index.html`) have been removed.
- **Legacy NVIDIA Workaround**: Automatically selects a stable GTK4 renderer on proprietary NVIDIA drivers `< 500` (e.g. `470.xx` on GeForce GT 710) to prevent missing text/progress bars and blinking while scrolling: `cairo` on GTK ≥ 4.18 (where the legacy GL renderer was removed and `ngl` was renamed to `gl`) and `gl` on GTK < 4.18. Overrides unset values, `ngl` (exported by Linux Mint's `/etc/X11/Xsession.d/01mint`), and `gl`/`opengl` on GTK ≥ 4.18 while respecting explicit non-GL overrides (e.g. `cairo`, `vulkan`).

> [!NOTE]
> When launched from the application launcher, `ulum gui`, or `ulum-gui`, ULUM runs unprivileged as your desktop user (full Wayland and desktop-theme compatibility). Privileged actions (APT, DNF, Pacman, Snap, system Flatpak, fwupd, kernel purges, self-update install/rollback) invoke PolicyKit (`pkexec`) exclusively on the narrow allow-listed `/usr/bin/ulum-helper` binary.

---

## 🛡️ Safety & Residual Protection

ULUM treats user data and system stability with the highest priority:

1. **System Directory Blacklist**: Never modifies or deletes core system roots (`/`, `/bin`, `/boot`, `/etc`, `/usr`, `/var`, etc.).
2. **Protected User Directories**: Shields personal directories (`~/Documents`, `~/Downloads`, `~/Desktop`, `.bashrc`, etc.) from cleanup routines.
3. **Boundary & Symlink Containment**: Residual scanning targets `~/.var/app`, `~/snap`, `~/.config`, `~/.cache`, `~/.local/state`, and cautiously `~/.local/share` (only with exact residual evidence), and `SafetyValidator` permits cleanup only inside those bases. Symlinks targeting locations outside permitted bases are automatically rejected.
4. **Active Verification**: Before any leftover folder is recommended for deletion, ULUM validates with native package managers (`flatpak info`, `snap list`, `dpkg`) to ensure the owning application is not currently installed.
5. **Prompt Confirmation**: Interactive CLI prompts and GUI confirmation modals summarize commands, exact file paths, and estimated freed space before any destructive action.

---

## 🧪 Development & Testing

Run the comprehensive unit and integration test suite:

```bash
xvfb-run -a .venv/bin/python -m pytest -v
```

```text
781 passed, 0 warnings across 44 test modules (including 16 in test_critical_review_fixes.py,
65 in test_v0110_appimage_update.py, 33 in test_v0110_automation.py, 23 in
test_v0110_manifest.py, and 11 in test_v0110_signed_updates.py, plus v1.0.0, v0.10.0,
v0.9.0, UI/UX overhaul, security/safety, and core/CLI/integration suites)
```

---

## 👨‍💻 Author

Designed and built by **[Abdurrahman](https://github.com/Akai-Abd)**.

---

## 📄 License

Distributed under the [MIT License](LICENSE). Built with Python, Typer, Rich, GTK4, and Libadwaita.
