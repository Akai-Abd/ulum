# ULUM v0.10.0 (Complete Desktop Maintenance) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver ULUM v0.10.0 by modularizing the GTK4 GUI window, adding a guarded `fwupd` firmware adapter, expanding safe system cleanup and Flatpak runtime attribution, adding cross-source duplicate detection, and shipping an APT repository/GPG keyring manager.

**Architecture:** Split `src/ulum/gui/window.py` into per-view modules under `src/ulum/gui/views/` first so all new UI work lands cleanly in small files. Backend capabilities stay isolated in focused modules (`adapters/fwupd.py`, `core/duplicates.py`, `doctor/keyring.py`, extensions to `removal/system_cleanup.py`) with every root action gated through `src/ulum/utils/helper.py`.

**Tech Stack:** Python 3.12+, SQLite (Schema v5), Typer, Rich, GTK4 + Libadwaita 1.5, pytest, `fwupdmgr`, `gpg`, `journalctl`.

**Spec:** `docs/superpowers/specs/2026-12-25-v0100-complete-desktop-maintenance-design.md`

## Global Constraints

- Python `>=3.12`; zero new runtime Python dependencies.
- Preserve GTK 4.14 / Libadwaita 1.5 compatibility and all existing exports (`MainWindow`, `UlumApplication`, `calculate_health_score`, `run_gui`).
- Firmware updates must enforce the `v0.9.0` power guard (`on_ac is True` or `battery_percent >= 30`) and must never run unattended.
- All new privileged operations must pass `src/ulum/utils/helper.py` allow-list checks.
- Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` in Task 9.

## Review Focus

1. **`fwupd` called on a laptop with battery at 20% or unreadable `/sys/class/power_supply`:** `FwupdAdapter.execute_update()` must fail closed with a clear power-safety error rather than risking a bricked UEFI/dock. (Pinned in Task 2.)
2. **`window.py` refactor breaking existing GUI tests or signal wiring:** Every existing test in `tests/unit/test_gui.py` and `tests/unit/test_ux_polkit_and_notifications.py` must pass unmodified after the split. (Pinned in Task 1.)
3. **`clear-crash-reports` encountering symlinks inside `/var/crash`:** Must skip symlinks and subdirectories, deleting only regular `.crash`/`.upload`/`.uploaded` files directly inside `/var/crash`. (Pinned in Task 3.)
4. **Duplicate detection producing false positives on unrelated libraries (e.g. `libfoo` vs `foo` or runtime extensions):** Exclude runtimes/bases (`is_flatpak_runtime`, `is_snap_base`) and `lib*` APT packages from duplicate groups. (Pinned in Task 5.)
5. **Malformed DEB822 `.sources` stanza or unreachable `Signed-By` keyring file:** `doctor/keyring.py` must skip unreadable keyrings gracefully without crashing `ulum doctor` or `ulum repos`. (Pinned in Task 6.)

---

## File Structure

| Phase | Action | File | Responsibility |
| :--- | :--- | :--- | :--- |
| P1 | Create | `src/ulum/gui/widgets.py` | Shared GTK4 helpers (`_make_text_column`, badge/pill builders, card factories) |
| P1 | Create | `src/ulum/gui/views/{__init__,home,updates,installed,leftovers,doctor,history,settings}.py` | Focused view builders extracted from `window.py` |
| P1 | Modify | `src/ulum/gui/window.py` | Thin shell wiring navigation, state, threads, and `views/*` |
| P2 | Modify | `src/ulum/core/models.py`, `src/ulum/core/config.py`, `src/ulum/utils/helper.py` | Add `SourceType.FWUPD`, `fwupd-*` helper actions |
| P2 | Create | `src/ulum/adapters/fwupd.py` | `fwupdmgr --json` adapter with hard power guard |
| P2 | Modify | `src/ulum/core/orchestrator.py` | Register `FwupdAdapter` |
| P3 | Modify | `src/ulum/utils/helper.py` | Add `apt-purge-rc`, `snap-clean-cache`, `journal-vacuum`, `clear-crash-reports` |
| P3 | Modify | `src/ulum/removal/system_cleanup.py`, `src/ulum/adapters/flatpak.py`, `src/ulum/removal/leftovers.py` | Expanded cleanup + Flatpak runtime owners + cautious `~/.local/share` |
| P4 | Create | `src/ulum/core/duplicates.py` | Cross-source duplicate app detection |
| P4 | Create | `src/ulum/doctor/keyring.py` | GPG key expiry, deprecated `apt-key`, DEB822 repo inspector |
| P4 | Modify | `src/ulum/doctor/repos.py`, `src/ulum/doctor/health.py`, `src/ulum/cli/app.py`, `src/ulum/gui/views/{installed,doctor,leftovers}.py` | Wire CLI (`duplicates`, `repos`, cleanup flags) + GUI views |
| P4 | Modify | `src/ulum/gui/dialogs.py`, `src/ulum/adapters/flatpak.py` | CVE/USN links + "What changed" badges; Flatpak permissions parser & tab |
| P5 | Modify | `pyproject.toml`, `src/ulum/__init__.py`, `README.md`, `Universal Linux Update Manager.md`, `CHANGELOG.md` | Release v0.10.0 |
| Tests | Create | `tests/unit/test_v0100_{fwupd,cleanup,duplicates,keyring,insights}.py` | Unit tests per subsystem |

---

### Task 1: Split `src/ulum/gui/window.py` into `gui/widgets.py` and `gui/views/*.py`

**Files:**
- Create: `src/ulum/gui/widgets.py`
- Create: `src/ulum/gui/views/__init__.py`, `home.py`, `updates.py`, `installed.py`, `leftovers.py`, `doctor.py`, `history.py`, `settings.py`
- Modify: `src/ulum/gui/window.py`
- Test: `tests/unit/test_gui.py` (existing — must stay green)

**Interfaces:**
- Produces: Each view module exposes `build_<name>_view(win: MainWindow) -> None` preserving the exact attribute names (`self.upd_store`, `self.hist_store`, `self.btn_hist_all`, etc.) on `MainWindow`.

- [ ] **Step 1: Verify baseline GUI tests pass before refactor**
  Run: `xvfb-run -a pytest tests/unit/test_gui.py tests/unit/test_ux_polkit_and_notifications.py -v`
  Expected: PASS
- [ ] **Step 2: Move pure widget builders (`_make_text_column`, status chips, bento card helpers) into `src/ulum/gui/widgets.py` and re-import in `window.py`.**
- [ ] **Step 3: Extract each `_build_<view>_view()` method into `src/ulum/gui/views/<view>.py` without changing behavior, keeping `MainWindow` under ~900 lines.**
- [ ] **Step 4: Run full GUI + unit tests**
  Run: `xvfb-run -a pytest tests/unit/test_gui.py tests/unit/test_ux_polkit_and_notifications.py -v`
  Expected: PASS (zero behavioral regressions).
- [ ] **Step 5: Commit**
  ```bash
  git add src/ulum/gui/
  git commit -m "refactor: split gui/window.py into modular gui/views package"
  ```

---

### Task 2: `fwupd` Firmware Adapter with Strict Power Guard

**Files:**
- Modify: `src/ulum/core/models.py` (add `SourceType.FWUPD = "fwupd"`)
- Modify: `src/ulum/utils/helper.py` (add `fwupd-refresh`, `fwupd-update <device-id>`)
- Create: `src/ulum/adapters/fwupd.py`
- Modify: `src/ulum/core/orchestrator.py` (register `fwupd` adapter)
- Test: `tests/unit/test_v0100_fwupd.py`

**Interfaces:**
- Consumes: `check_power_state()` from `src/ulum/core/preflight.py` (`v0.9.0`).
- Produces: `FwupdAdapter(BaseAdapter)` with `name == "fwupd"`, `check_power_guard(power_state: dict) -> tuple[bool, str]`.

- [ ] **Step 1: Write failing tests in `tests/unit/test_v0100_fwupd.py`**

```python
import json, subprocess
from unittest.mock import patch
from ulum.adapters.fwupd import FwupdAdapter
from ulum.utils.helper import resolve_helper_command

def test_helper_validates_fwupd_actions():
    cmd, _, err = resolve_helper_command(["fwupd-refresh"])
    assert err == "" and cmd == ["fwupdmgr", "refresh", "--force"]
    dev_id = "0123456789abcdef" * 2 + "01234567"
    ucmd, _, uerr = resolve_helper_command(["fwupd-update", dev_id])
    assert uerr == "" and ucmd == ["fwupdmgr", "update", "-y", dev_id]
    bad, _, _ = resolve_helper_command(["fwupd-update", "--allow-reinstall"])
    assert bad is None

def test_fwupd_check_updates_parses_json():
    payload = json.dumps({"Devices": [{"DeviceId": "abc123", "Name": "ThinkPad BIOS", "Version": "1.10", "Releases": [{"Version": "1.12", "Summary": "Security fix", "Urgency": "high"}]}]})
    with patch("ulum.adapters.fwupd.command_exists", return_value=True), \
         patch("ulum.adapters.fwupd.run_cmd", return_value=subprocess.CompletedProcess(["fwupdmgr"], 0, payload, "")):
        upds = FwupdAdapter().check_updates()
    assert len(upds) == 1 and upds[0].available_version == "1.12" and upds[0].urgency == "Critical"

def test_fwupd_execute_update_blocks_on_low_or_unknown_battery():
    with patch("ulum.adapters.fwupd.check_power_state", return_value={"on_ac": False, "battery_percent": 20, "source": "sysfs"}):
        res = FwupdAdapter().execute_update()
    assert res.success is False and "30%" in res.error_summary
    with patch("ulum.adapters.fwupd.check_power_state", return_value={"on_ac": None, "battery_percent": None, "source": "unknown"}):
        res2 = FwupdAdapter().execute_update()
    assert res2.success is False
```

- [ ] **Step 2: Run tests to verify failure**
  Run: `pytest tests/unit/test_v0100_fwupd.py -v`
  Expected: FAIL
- [ ] **Step 3: Implement `SourceType.FWUPD`, `ulum-helper` actions (`fwupd-refresh`, `fwupd-update`), `FwupdAdapter` (including `get_devices()`), and register in `Orchestrator`.** Map fwupd urgency `critical`/`high` to `UrgencyLevel.CRITICAL`, show Firmware badge + AC-power hint in `gui/views/updates.py`, and fail closed in `execute_update()` unless `on_ac is True or (battery_percent is not None and battery_percent >= 30)`.
- [ ] **Step 4: Run tests**
  Run: `pytest tests/unit/test_v0100_fwupd.py tests/unit/test_process_and_helper.py -v`
  Expected: PASS
- [ ] **Step 5: Commit**
  ```bash
  git add src/ulum/core/models.py src/ulum/utils/helper.py src/ulum/adapters/fwupd.py src/ulum/core/orchestrator.py tests/unit/test_v0100_fwupd.py
  git commit -m "feat: add fwupd firmware adapter with strict AC/battery guard"
  ```

---

### Task 3: Expanded System Cleanup (`rc` Configs, Snap Cache, `journald`, `/var/crash`) & Runtime Owners

**Files:**
- Modify: `src/ulum/utils/helper.py`
- Modify: `src/ulum/removal/system_cleanup.py`
- Modify: `src/ulum/adapters/flatpak.py`
- Modify: `src/ulum/removal/leftovers.py`
- Test: `tests/unit/test_v0100_cleanup.py`

**Interfaces:**
- Produces:
  - `helper.py`: `apt-purge-rc <pkg...>`, `snap-clean-cache`, `journal-vacuum <100M|200M|500M|1G>`, `clear-crash-reports`.
  - `SystemCleaner.get_dpkg_rc_packages() -> list[str]`, `get_snap_cache_size() -> int`, `get_journal_disk_usage() -> int`, `get_crash_reports() -> list[Path]`.
  - `FlatpakAdapter.get_runtime_owners() -> dict[str, list[str]]` (runtime ref → app IDs using it).

- [ ] **Step 1: Write failing tests in `tests/unit/test_v0100_cleanup.py`** covering:
  - `helper.py` accepts `apt-purge-rc`, `snap-clean-cache`, `journal-vacuum 500M`, `clear-crash-reports` and rejects `journal-vacuum 10M` and kernel packages in `apt-purge-rc`.
  - `get_dpkg_rc_packages()` returns non-kernel `config-files` packages only.
  - `get_crash_reports()` ignores symlinks and subdirectories.
  - `get_runtime_owners()` maps `org.gnome.Platform//46` → `["org.gnome.TextEditor"]`.
- [ ] **Step 2: Run tests to verify failure**
  Run: `pytest tests/unit/test_v0100_cleanup.py -v`
  Expected: FAIL
- [ ] **Step 3: Implement helper allow-lists, `SystemCleaner` methods, `FlatpakAdapter.get_runtime_owners()`, and cautious desktop-verified `~/.local/share` scanning in `leftovers.py` (`ConfidenceLevel.PROBABLE`).**
- [ ] **Step 4: Run tests**
  Run: `pytest tests/unit/test_v0100_cleanup.py tests/unit/test_system_cleanup.py tests/unit/test_leftovers.py -v`
  Expected: PASS
- [ ] **Step 5: Commit**
  ```bash
  git add src/ulum/utils/helper.py src/ulum/removal/system_cleanup.py src/ulum/adapters/flatpak.py src/ulum/removal/leftovers.py tests/unit/test_v0100_cleanup.py
  git commit -m "feat: expand system cleanup with rc configs, snap cache, journald, crash reports, and runtime owners"
  ```

---

### Task 4: Wire Expanded Cleanup Flags into CLI & Leftovers View

**Files:**
- Modify: `src/ulum/cli/app.py` (`cleanup --rc --journal-max <size> --crash-reports`)
- Modify: `src/ulum/gui/views/leftovers.py`
- Test: `tests/unit/test_v0100_cleanup.py`

- [ ] **Step 1: Write failing CLI test** verifying `ulum cleanup --rc --dry-run --json` returns structured plan with `dpkg_rc_packages`, `snap_cache_bytes`, `journal_bytes`, `crash_reports`.
- [ ] **Step 2: Run test to verify failure** (`pytest tests/unit/test_v0100_cleanup.py -k cli -v`).
- [ ] **Step 3: Add opt-in CLI flags and expandable cleanup rows + Flatpak runtime-owner tooltip/dialog in `gui/views/leftovers.py`.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_v0100_cleanup.py tests/integration/test_cli.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: expose expanded cleanup options and runtime owners in CLI and GUI"`).

---

### Task 5: Cross-Source Duplicate App Detection

**Files:**
- Create: `src/ulum/core/duplicates.py`
- Modify: `src/ulum/cli/app.py` (`ulum duplicates [--json]`)
- Modify: `src/ulum/gui/views/installed.py` (`Duplicates Only` filter option)
- Test: `tests/unit/test_v0100_duplicates.py`

**Interfaces:**
- Produces: `find_duplicate_apps(apps: Sequence[ApplicationRecord]) -> list[dict]` returning `[{"canonical_name": str, "records": list[ApplicationRecord]}]`.

- [ ] **Step 1: Write failing tests in `tests/unit/test_v0100_duplicates.py`** asserting:
  - `apt:firefox` + `flatpak:org.mozilla.firefox` grouped under `"firefox"`.
  - `flatpak` system + user for same ID grouped as duplicate.
  - `is_flatpak_runtime`, `is_snap_base`, and `lib*` APT packages excluded.
- [ ] **Step 2: Run tests to verify failure** (`pytest tests/unit/test_v0100_duplicates.py -v`).
- [ ] **Step 3: Implement `find_duplicate_apps()` (curated alias map + normalized `.desktop` `Name=` / last dotted token / display name), add `ulum duplicates [--json]`, surface duplicate count in Diagnostics & Leftovers summary, and add `Duplicates` filter in `gui/views/installed.py` linking directly to the safe removal dialog.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_v0100_duplicates.py tests/integration/test_cli.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add cross-source duplicate app detection"`).

---

### Task 6: Repository & GPG Keyring Health Manager

**Files:**
- Create: `src/ulum/doctor/keyring.py`
- Modify: `src/ulum/doctor/repos.py` (structured repo listing + per-entry toggle + `repo_fixes` DB persistence)
- Modify: `src/ulum/doctor/health.py` (include keyring expiry warnings in `check_repositories`)
- Test: `tests/unit/test_v0100_keyring.py`

**Interfaces:**
- Produces:
  - `inspect_keyrings(trusted_dir: Path = Path("/etc/apt/trusted.gpg.d"), legacy_keyring: Path = Path("/etc/apt/trusted.gpg"), extra_keyrings: Sequence[Path] = ()) -> dict` (`{"deprecated_trusted_gpg": bool, "expired_keys": list[dict], "expiring_soon_keys": list[dict]}`)
  - `AptRepoDoctor.list_repositories() -> list[dict]` (file, line/stanza, uri, suites, enabled, format, signed_by)

- [ ] **Step 1: Write failing tests in `tests/unit/test_v0100_keyring.py`** using synthetic `gpg --with-colons` output (`pub:e:` expired, future timestamp within 30 days, unreadable file ignored, legacy `trusted.gpg` flagged, DEB822 stanza parsing).
- [ ] **Step 2: Run tests to verify failure** (`pytest tests/unit/test_v0100_keyring.py -v`).
- [ ] **Step 3: Implement `doctor/keyring.py`, extend `AptRepoDoctor.list_repositories()` (including duplicate entry detection, Ubuntu release codename mismatch check vs `/etc/os-release`, and last failure lookup from `repo_fixes`) and single-entry enable/disable writing to `repo_fixes`, and surface key/repo warnings in `SystemDoctor.check_repositories()`.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v0100_keyring.py tests/unit/test_doctor.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add GPG keyring expiry check and structured APT repo manager"`).

---

### Task 7: CLI `ulum repos` & GUI Repositories Panel

**Files:**
- Modify: `src/ulum/cli/app.py` (`ulum repos [--json] [--disable <id>] [--enable <id>]`)
- Modify: `src/ulum/gui/views/doctor.py`
- Test: `tests/unit/test_v0100_keyring.py`

- [ ] **Step 1: Write failing CLI test** verifying `ulum repos --json` emits structured repos + keyring summary.
- [ ] **Step 2: Run test to verify failure.**
- [ ] **Step 3: Implement `ulum repos` command and add expandable Repositories & Keyrings `Adw.ExpanderRow` group inside `gui/views/doctor.py` with per-repo enable/disable switches.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_v0100_keyring.py tests/integration/test_cli.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add ulum repos CLI and Diagnostics repository panel"`).

---

### Task 8: Update Insights (CVE/USN Links, "What Changed" Badges & Flatpak Permissions Tab)

**Files:**
- Modify: `src/ulum/adapters/flatpak.py` (`get_permissions(package_id, scope="system")`)
- Modify: `src/ulum/gui/dialogs.py` (`extract_security_refs()`, `classify_change_badges()`, CVE/USN links + Permissions tab)
- Modify: `src/ulum/gui/views/installed.py` (pass Flatpak permissions to dependency dialog)
- Test: `tests/unit/test_v0100_insights.py`

**Interfaces:**
- Produces:
  - `extract_security_refs(changelog_text: str) -> list[dict]` (`[{"id": "CVE-2026-1234", "url": "https://..."}]`)
  - `classify_change_badges(package_id: str, changelog_text: str) -> list[str]` (subset of `["Kernel", "Mesa/GPU", "Browser", "ABI/Runtime"]`)
  - `FlatpakAdapter.get_permissions(package_id: str, scope: str = "system") -> dict` (`{"broad": list[str], "sections": dict[str, dict[str, str]]}`)

- [ ] **Step 1: Write failing tests in `tests/unit/test_v0100_insights.py`** verifying CVE/USN regex deduplication & URL generation, change-badge classification (`linux-image-*` → `"Kernel"`, `mesa*` → `"Mesa/GPU"`), and `flatpak info --show-permissions` INI parsing flagging `home`, `host`, `socket=x11`, and `network`.
- [ ] **Step 2: Run tests to verify failure** (`pytest tests/unit/test_v0100_insights.py -v`).
- [ ] **Step 3: Implement helpers in `flatpak.py` and `dialogs.py`; render clickable CVE/USN links + badges in `show_changelog_dialog()` and add a read-only **Permissions** tab in `show_dependencies_dialog()` for Flatpak apps.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_v0100_insights.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add CVE/USN links, change badges, and Flatpak permissions tab"`).

---

### Task 8b: Offline Circuit-Breaker Backoff & Emergency TTY `ulum repair`

**Files:**
- Modify: `src/ulum/core/orchestrator.py` (per-source offline/timeout backoff)
- Modify: `src/ulum/cli/app.py` (`ulum repair` interactive TTY recovery summarizing last `operation_history`, offering `dpkg --configure -a`, `apt-get install -f`, and Snap/Timeshift rollback)
- Test: `tests/unit/test_v0100_repair_and_offline.py`

- [ ] **Step 1: Write failing tests** for exponential backoff skipping unreachable remotes until cooldown expires, and `ulum repair --dry-run` displaying last session changes + recovery commands.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement per-source backoff state (stored in DB `settings` or memory) and `repair_cmd()`.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v0100_repair_and_offline.py tests/integration/test_cli.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add offline source backoff and ulum repair emergency CLI"`).

---

### Task 9: Release `v0.10.0` Bump, Docs & Verification

**Files:**
- Modify: `pyproject.toml`, `src/ulum/__init__.py`, `README.md`, `Universal Linux Update Manager.md`, `CHANGELOG.md`

- [ ] **Step 1: Bump version to `0.10.0`.**
- [ ] **Step 2: Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` per `AGENTS.md`.**
- [ ] **Step 3: Run full suite & build `.deb`:**
  Run: `source .venv/bin/activate && xvfb-run -a pytest -v && ./scripts/build_deb.sh`
  Expected: All tests pass; `dist/ulum_0.10.0_all.deb` built cleanly.
- [ ] **Step 4: Commit** (`git commit -m "chore: release v0.10.0"`).
