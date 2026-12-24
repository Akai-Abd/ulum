# ULUM v1.0.0 (Universal Platform) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver ULUM v1.0.0 by introducing a `DistroBackend` protocol with Fedora (DNF) and Arch (Pacman) adapters, opt-in user-space dev tool adapters, a single-session `ulum-helper batch-update` runner, and a pure-`Gio.DBus` `StatusNotifierItem` tray indicator.

**Architecture:** Introduce `src/ulum/core/backend.py` first with `DebianAptBackend` passing every existing test unchanged, then add `DnfAdapter`/`FedoraBackend`, `PacmanAdapter`/`ArchBackend`, and `adapters/devtools.py` cleanly on top. Keep PolicyKit surface minimal by reusing `resolve_helper_command()` inside `batch-update` and keeping `gui/tray.py` dependency-free via `Gio.DBus`.

**Tech Stack:** Python 3.12+, `dnf5`/`dnf`, `pacman`/`checkupdates`, `pipx`/`uv`/`npm`/`cargo`, `Gio.DBus` (`StatusNotifierItem`), GTK4 + Libadwaita 1.5, pytest.

**Spec:** `docs/superpowers/specs/2026-12-25-v100-universal-platform-design.md`

## Global Constraints

- Python `>=3.12`; zero new mandatory runtime dependencies (no `libayatana-appindicator`).
- All existing Ubuntu/Mint (`DebianAptBackend`) behavior and CLI/JSON contracts remain 100% backward-compatible.
- `batch-update` rejects nested `batch-update`, > 64 KB payloads, > 32 actions, and any unallow-listed sub-action.
- `pacman` adapter never executes partial upgrades (`pacman -Sy <pkg>`) and treats AUR packages (`pacman -Qm`) as read-only.
- Developer tool adapters default to disabled and never invoke `pkexec`.
- Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` in Task 7.

## Review Focus

1. **Nested or oversized `batch-update` payload passed to `ulum-helper`:** Must reject immediately with exit code 2 before running any sub-command. (Pinned in Task 5.)
2. **Arch Linux partial-upgrade footgun when checking updates without `checkupdates`:** `PacmanAdapter.check_updates()` must never run `pacman -Sy` as a side effect of checking; return an informative warning if `pacman-contrib`/`checkupdates` is missing. (Pinned in Task 3.)
3. **Desktop session without a `StatusNotifierWatcher` D-Bus service (e.g. vanilla GNOME without AppIndicator):** `ulum-tray` must degrade gracefully and log an informative message instead of crashing with an unhandled `GLib.Error`. (Pinned in Task 6.)
4. **Fedora 41+ (`dnf5`) vs Fedora ≤40 (`dnf`) CLI output differences:** `DnfAdapter` must detect `dnf5` first and support both exit-code-100 (`check-update` updates available) and clean output parsing. (Pinned in Task 2.)
5. **Dev tool adapters enabled on machines where `npm`/`pipx`/`cargo`/`uv` are absent or slow:** Must return `is_available() == False` immediately without blocking startup scans. (Pinned in Task 4.)

---

## File Structure

| Phase | Action | File | Responsibility |
| :--- | :--- | :--- | :--- |
| P1 | Create | `src/ulum/core/backend.py` | `DistroBackend` Protocol, `DebianAptBackend`, `detect_backend()` |
| P1 | Modify | `src/ulum/core/system.py`, `src/ulum/core/orchestrator.py`, `src/ulum/doctor/health.py` | Delegate distro-specific hooks to `DistroBackend` |
| P2 | Create | `src/ulum/adapters/dnf.py` | Fedora `dnf5`/`dnf` adapter |
| P2 | Modify | `src/ulum/utils/helper.py`, `src/ulum/core/backend.py` | `dnf-*` helper actions + `FedoraDnfBackend` |
| P3 | Create | `src/ulum/adapters/pacman.py` | Arch `pacman`/`checkupdates` adapter + read-only AUR listing |
| P3 | Modify | `src/ulum/utils/helper.py`, `src/ulum/core/backend.py` | `pacman-*` helper actions + `ArchPacmanBackend` |
| P4 | Create | `src/ulum/adapters/devtools.py` | Opt-in user-scoped `pipx`, `uv`, `npm`, `cargo` adapters |
| P4 | Modify | `src/ulum/core/models.py`, `src/ulum/core/orchestrator.py`, `src/ulum/gui/views/settings.py` | Register new `SourceType`s + opt-in Settings toggles |
| P5 | Modify | `src/ulum/utils/helper.py`, `src/ulum/core/orchestrator.py`, `src/ulum/gui/drawer.py` | `batch-update` JSON manifest validation & `[ULUM_PHASE:<src>]` streaming |
| P6 | Create | `src/ulum/gui/tray.py` | Pure `Gio.DBus` `StatusNotifierItem` tray app + `ulum-tray` entrypoint |
| P6 | Modify | `pyproject.toml`, `scripts/build_deb.sh` | Add `ulum-tray` script wrapper |
| P7 | Modify | `pyproject.toml`, `src/ulum/__init__.py`, `README.md`, `Universal Linux Update Manager.md`, `CHANGELOG.md` | Release v1.0.0 |
| Tests | Create | `tests/unit/test_v100_{backend,dnf,pacman,devtools,batch_helper,tray}.py` | Focused unit tests per task |

---

### Task 1: `DistroBackend` Protocol & `DebianAptBackend` Extraction

**Files:**
- Create: `src/ulum/core/backend.py`
- Modify: `src/ulum/core/system.py`, `src/ulum/core/orchestrator.py`, `src/ulum/doctor/health.py`
- Test: `tests/unit/test_v100_backend.py`

**Interfaces:**
- Produces:
  - `DistroBackend` Protocol: `name: str`, `primary_source: str`, `get_reboot_status() -> dict`, `get_native_holds() -> list[str]`, `get_lock_files() -> list[Path]`, `supports_kernel_cleanup() -> bool`, `supports_repo_doctor() -> bool`.
  - `DebianAptBackend`, `detect_backend(distro_id: Optional[str] = None) -> DistroBackend`.

- [ ] **Step 1: Write failing tests in `tests/unit/test_v100_backend.py`** verifying `detect_backend("ubuntu")` / `detect_backend("linuxmint")` returns `DebianAptBackend`, and unknown IDs fall back gracefully without crashing.
- [ ] **Step 2: Run tests to verify failure** (`pytest tests/unit/test_v100_backend.py -v`).
- [ ] **Step 3: Implement `core/backend.py` and delegate `orchestrator.get_apt_holds()`, `doctor/health.py` checks, and `system.py` distro detection through it.**
- [ ] **Step 4: Run full existing test suite** (`xvfb-run -a pytest -v` — zero regressions on Ubuntu/Mint behavior).
- [ ] **Step 5: Commit** (`git commit -m "refactor: extract DistroBackend protocol and DebianAptBackend"`).

---

### Task 2: Fedora (`DNF5` / `DNF`) Adapter & `FedoraDnfBackend`

**Files:**
- Create: `src/ulum/adapters/dnf.py`
- Modify: `src/ulum/core/models.py` (`SourceType.DNF`), `src/ulum/core/backend.py` (`FedoraDnfBackend`), `src/ulum/utils/helper.py` (`dnf-upgrade`, `dnf-remove`)
- Test: `tests/unit/test_v100_dnf.py`

- [ ] **Step 1: Write failing tests** covering `dnf5` preferred over `dnf`, `check-update` exit code `100` (updates available) vs `0` (clean), security advisory mapping (`UrgencyLevel.SECURITY`), `needs-restarting -r` reboot detection, and `helper.py` validation for `dnf-upgrade` / `dnf-remove`.
- [ ] **Step 2: Run tests to verify failure** (`pytest tests/unit/test_v100_dnf.py -v`).
- [ ] **Step 3: Implement `DnfAdapter`, `FedoraDnfBackend`, and `dnf-*` helper actions.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v100_dnf.py tests/unit/test_process_and_helper.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add Fedora DNF5/DNF adapter and backend"`).

---

### Task 3: Arch (`Pacman`) Adapter & `ArchPacmanBackend`

**Files:**
- Create: `src/ulum/adapters/pacman.py`
- Modify: `src/ulum/core/models.py` (`SourceType.PACMAN`), `src/ulum/core/backend.py` (`ArchPacmanBackend`), `src/ulum/utils/helper.py` (`pacman-upgrade`, `pacman-remove`)
- Test: `tests/unit/test_v100_pacman.py`

- [ ] **Step 1: Write failing tests** covering `pacman -Q` inventory, `checkupdates` parsing, graceful read-only notice when `checkupdates` is absent (never calling `pacman -Sy`!), `pacman -Qm` AUR read-only tagging, kernel reboot comparison (running vs installed kernel), and `helper.py` validation rejecting `-Sy` partial upgrades.
- [ ] **Step 2: Run tests to verify failure** (`pytest tests/unit/test_v100_pacman.py -v`).
- [ ] **Step 3: Implement `PacmanAdapter`, `ArchPacmanBackend`, and `pacman-*` helper actions.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v100_pacman.py tests/unit/test_process_and_helper.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add Arch Pacman adapter with safe checkupdates and AUR detection"`).

---

### Task 4: Opt-In Developer Toolchain Adapters (`pipx`, `uv`, `npm`, `cargo`)

**Files:**
- Create: `src/ulum/adapters/devtools.py`
- Modify: `src/ulum/core/models.py` (`SourceType.PIPX`, `UV`, `NPM`, `CARGO`)
- Modify: `src/ulum/core/orchestrator.py` (register adapters; **off by default** in `UlumConfig.enabled_adapters`)
- Modify: `src/ulum/gui/views/settings.py` (collapsible **Developer Tools** `Adw.ExpanderRow`)
- Test: `tests/unit/test_v100_devtools.py`

- [ ] **Step 1: Write failing tests** mocking `command_exists` + JSON outputs for `pipx list --json`, `uv tool list`, `npm outdated -g --json`, and `cargo install --list` (verify read-only behavior when `cargo-install-update` is absent, and zero `require_root=True` calls).
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement the 4 user-scoped adapters in `adapters/devtools.py`, register in `Orchestrator`, add Settings toggles defaulting to off.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_v100_devtools.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add opt-in user-space pipx, uv, npm, and cargo adapters"`).

---

### Task 5: Single-Session `ulum-helper batch-update`

**Files:**
- Modify: `src/ulum/utils/helper.py`
- Modify: `src/ulum/core/orchestrator.py`
- Modify: `src/ulum/gui/drawer.py` (parse `[ULUM_PHASE:<src>]` progress label updates)
- Test: `tests/unit/test_v100_batch_helper.py`

**Interfaces:**
- Produces: `validate_batch_manifest(raw_json: str) -> tuple[Optional[list[list[str]]], str]` and `batch-update <json>` action in `src/ulum/utils/helper.py`.

- [ ] **Step 1: Write failing tests** verifying:
  - Valid JSON batch of `apt-update`, `apt-upgrade`, `snap-refresh`, `flatpak-system-update` succeeds and emits `[ULUM_PHASE:<src>]` markers.
  - Rejects nested `batch-update`, payload `> 64 KB`, `> 32` steps, invalid JSON, and any unallow-listed sub-action.
- [ ] **Step 2: Run tests to verify failure** (`pytest tests/unit/test_v100_batch_helper.py -v`).
- [ ] **Step 3: Implement `validate_batch_manifest()`, `batch-update` execution loop reusing `resolve_helper_command()`, `Orchestrator.execute_updates_batch()`, and phase-marker handling in `OperationDrawer`.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_v100_batch_helper.py tests/unit/test_process_and_helper.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add single-session batch-update helper to avoid mid-run auth prompts"`).

---

### Task 6: Pure `Gio.DBus` `StatusNotifierItem` System Tray (`ulum-tray`)

**Files:**
- Create: `src/ulum/gui/tray.py`
- Modify: `pyproject.toml` (`ulum-tray = "ulum.gui.tray:run_tray"`)
- Modify: `scripts/build_deb.sh` (install `/usr/bin/ulum-tray`)
- Test: `tests/unit/test_v100_tray.py`

**Interfaces:**
- Produces: `compute_tray_state(update_count: int, security_count: int, reboot_required: bool) -> dict` (`{"status": str, "icon_name": str, "tooltip": str}`), `run_tray() -> int`.

- [ ] **Step 1: Write failing tests** for `compute_tray_state()` across idle/updates/security/reboot states and verifying `run_tray()` returns gracefully (non-crash) when `org.kde.StatusNotifierWatcher` is unavailable on D-Bus.
- [ ] **Step 2: Run tests to verify failure** (`pytest tests/unit/test_v100_tray.py -v`).
- [ ] **Step 3: Implement `src/ulum/gui/tray.py` using `Gio.DBus` (zero extra deps) with quick menu items (*Check Now*, *Install Security Updates*, *Open ULUM*, *Reboot Required* status row, *Quit*), register `ulum-tray` script and `.deb` wrapper.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v100_tray.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add optional StatusNotifierItem tray indicator via Gio.DBus"`).

---

### Task 6b: Canonical Package Identity & Optional `python3-apt` Structured Backend

**Files:**
- Modify: `src/ulum/core/models.py`, `src/ulum/adapters/flatpak.py` (resolve `flatpak.py:112` `# shortcut` by including canonical arch/branch/scope IDs in `qualified_id` / dedup keys)
- Modify: `src/ulum/adapters/apt.py` (opt-in `python3-apt` fast path when installed, falling back transparently to subprocess parser)
- Test: `tests/unit/test_v100_identity_and_pyapt.py`

- [ ] **Step 1: Write failing tests** for dual-branch/multi-arch Flatpak identity collision prevention and `python3-apt` adapter parity with the existing CLI parser (mocking `apt.Cache` for CI portability).
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement canonical identity keys and optional `python3-apt` read-only cache backend.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v100_identity_and_pyapt.py tests/unit/test_adapters.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add canonical multi-arch IDs and optional python3-apt backend"`).

---

### Task 7: Release `v1.0.0` Bump, Docs & Verification

**Files:**
- Modify: `pyproject.toml`, `src/ulum/__init__.py`, `README.md`, `Universal Linux Update Manager.md`, `CHANGELOG.md`

- [ ] **Step 1: Bump version to `1.0.0`.**
- [ ] **Step 2: Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` per `AGENTS.md` (document multi-distro support tiers, `ulum-tray`, dev tools, `batch-update`).**
- [ ] **Step 3: Run full suite & build `.deb`:**
  Run: `source .venv/bin/activate && xvfb-run -a pytest -v && ./scripts/build_deb.sh`
  Expected: All tests pass; `dist/ulum_1.0.0_all.deb` built cleanly.
- [ ] **Step 4: Commit** (`git commit -m "chore: release ULUM v1.0.0"`).
