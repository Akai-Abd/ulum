# Design Spec: Universal Platform (v1.0.0)

**Date:** 2026-12-25  
**Status:** Draft — awaiting review  
**Target Version:** 1.0.0  
**Depends On:** `v0.9.0`–`v0.11.0` stable interfaces + modular `gui/views/*`

## Goals

1. **`DistroBackend` Protocol & Multi-Distro Architecture:**
   - Extract Debian/APT-specific host logic currently scattered across `orchestrator.py`, `doctor/health.py`, `core/system.py`, and `utils/helper.py` into `src/ulum/core/backend.py` (`DistroBackend` Protocol with `DebianAptBackend` as the default implementation):
     - `native_source_name`, `get_reboot_status()`, `get_native_holds()`, `get_lock_files()`, `get_kernel_cleaner()`, `get_repo_doctor()`.
   - Add `SUPPORTED_DISTROS` entries for Fedora (`fedora`) and Arch (`arch`, `endeavouros`, `manjaro`, `cachyos`) with clear support tiers (`tier1` tested in CI, `tier2` experimental).
2. **Fedora (`DNF5`/`DNF`) & Arch (`Pacman`) Adapters:**
   - `src/ulum/adapters/dnf.py`: supports `dnf5` (preferred on Fedora 41+) with fallback to `dnf`; inventory, update check (including security advisories via `dnf check-update` / `updateinfo`), upgrade, removal, dependency inspection, changelog, and `dnf-upgrade`/`dnf-remove` in `ulum-helper`.
   - `src/ulum/adapters/pacman.py`: supports `pacman -Q`, `checkupdates` (if installed, avoiding destructive `-Sy` partial upgrades!) or read-only sync check, `pacman -Syu`, `pacman -Rns`, `pacman -Qi`, and explicit read-only **AUR package detection** (`pacman -Qm` — never auto-runs untrusted AUR helpers!).
3. **Optional User-Scoped Developer Tool Adapters (`pipx`, `uv`, `npm`, `cargo`):**
   - Disabled by default (`enabled_adapters` opt-in in Settings / `config.toml`) so desktop users never see developer clutter.
   - Strictly unprivileged user-space tools (zero `pkexec` required).
   - Lightweight adapters in `src/ulum/adapters/devtools.py`: `PipxAdapter`, `UvToolAdapter`, `NpmGlobalAdapter`, `CargoAdapter` (read-only update detection for `cargo` unless `cargo-install-update` is present).
4. **Single-Session `batch-update` Helper:**
   - Eliminate mid-run PolicyKit re-prompts when multi-source upgrades exceed `auth_admin_keep` (~5 minutes).
   - Add `batch-update <json-manifest>` action to `ulum-helper` that validates **every single sub-action** through the exact same `resolve_helper_command()` allow-list (never executes raw commands, rejects nested `batch-update`).
   - Emit `[ULUM_PHASE:<source>]` / `[ULUM_PHASE_DONE:<source>:<exit_code>]` markers so `OperationDrawer` updates per-row GUI progress seamlessly in one root authorization session.
5. **Optional `StatusNotifierItem` System Tray Indicator:**
   - Pure `PyGObject` `Gio.DBus` implementation (`src/ulum/gui/tray.py`) registering against `org.kde.StatusNotifierWatcher` — **zero** `libayatana-appindicator` dependency.
   - Exposes `ulum-tray` (or `--tray` flag / Settings toggle) with dynamic badge/icon state (idle, updates available, security urgent, reboot required) and quick actions (*Check Now*, *Install Security Updates*, *Open ULUM*, *Reboot Required* indicator, *Quit*).
   - Cleanly exits or disables itself if no StatusNotifier host is active on the desktop session.

## Security & Privilege Model

- `batch-update` strictly rejects:
  - Nested `batch-update` actions.
  - Any payload > 64 KB or > 32 sub-actions.
  - Any sub-action rejected by `resolve_helper_command()`.
  - Arbitrary environment variable overrides (each sub-action uses only its own hard-coded `extra_env`).
- `pacman` adapter **never** runs `pacman -Sy <pkg>` (prevents Arch partial upgrades) and **never** automatically invokes `yay`/`paru` on AUR packages.
- Dev tool adapters never invoke `pkexec` or modify system-wide `/usr` paths.
- RPM/PKGBUILD packaging specs may follow post-v1.0.0; `v1.0.0` ships source wheel + `.deb` + distro adapter CI matrix using container tests.

## Non-Goals

- Zypper (openSUSE) and Homebrew on Linux adapters (cleanly unblocked by `DistroBackend`, deferred to `v1.1.0`).
- Automated AUR PKGBUILD building/execution.
- Replacing native desktop software stores or running a root daemon.

## Constraints

- Python `>=3.12`; zero new mandatory runtime dependencies.
- Preserve full backward compatibility with Ubuntu 24.04 / Linux Mint 22 (`DebianAptBackend`).
- Keep GTK 4.14 / Libadwaita 1.5 compatibility.
