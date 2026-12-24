# ULUM v0.9.0 (Trust, Visibility & Safety) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver ULUM v0.9.0 with foundational bug/wiring fixes, APT phased/kept-back transparency, real network/power/running-app pre-flight guards, post-update systemd health diffing, and Snap/Flatpak revert recovery.

**Architecture:** All new logic lives in focused, pure-Python modules (`core/preflight.py`, `core/health_diff.py`) and narrow extensions to existing adapters, `utils/helper.py`, `db/migrations.py`, `core/orchestrator.py`, `cli/app.py`, and `gui/`. New privileged operations are strictly allow-listed inside `/usr/bin/ulum-helper` (`apt-mark-auto`, `snap-revert`, `flatpak-system-update-commit`) and all read-only host probes fail gracefully when binaries or `/sys`/`/proc` entries are absent.

**Tech Stack:** Python 3.12+, SQLite (Schema v5), Typer, Rich, GTK4 + Libadwaita 1.5, pytest, dpkg-deb.

**Spec:** `docs/superpowers/specs/2026-12-25-v090-trust-visibility-safety-design.md`

## Global Constraints

- Python `>=3.12`; zero new runtime dependencies (`typer>=0.12.0`, `rich>=13.0.0` only).
- Preserve Libadwaita 1.5 / GTK 4.14 compatibility (Ubuntu 24.04 / Linux Mint 22).
- Never break kernel meta-package dependency installs during targeted/security APT updates (preserve `apt-mark` auto state instead of adding `--only-upgrade`).
- All new privileged commands must be validated in `src/ulum/utils/helper.py` (`resolve_helper_command` and `map_command_to_helper_args`).
- `ulum check --json` stdout must remain pure JSON; preserve all existing v0.8.0 JSON keys (additive fields only).
- Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` in Task 11 before releasing.

## Review Focus

1. **`apt-get -s dist-upgrade` phasing lines without percentage or with localized/wrapped package names:** `parse_apt_deferred_updates()` must parse multi-line indented package lists across both `"deferred due to phasing"` and `"kept back"` blocks without leaking them into installable `updates` or crashing when `apt-cache policy` is missing/slow. (Pinned in Task 5.)
2. **Pre-flight probes on desktops/VMs/CI without `nmcli`, batteries, or readable `/proc/<pid>/cmdline`:** `check_metered_connection()`, `check_power_state()`, and `find_running_apps()` must handle `FileNotFoundError`, `PermissionError`, and `OSError` gracefully without failing an update check. (Pinned in Task 6.)
3. **`flatpak-system-update-commit` commit-hash injection or invalid length:** `ulum-helper` must reject anything not matching `^[0-9a-f]{40,64}$`, symlinks/flag-like refs starting with `-`, and non-existent history IDs. (Pinned in Task 9.)
4. **Targeted APT update partially failing after snapshotting `apt-mark showauto`:** Only restore `auto` marks for packages that were previously in `showauto`, and never abort/mask the real `apt-get` failure exit code if `apt-mark auto` fails. (Pinned in Task 2.)
5. **`config.require_confirmation = false` during unsafe updates:** Routine updates skip confirmation when disabled, *but* updates with `has_critical_warning=True` (battery `< 15%`, kernel/reboot, or running target app) must still prompt unless `--yes` is explicitly passed in CLI. (Pinned in Task 4 & Task 7.)

---

## File Structure

| Phase | Action | File | Responsibility |
| :--- | :--- | :--- | :--- |
| P1 | Modify | `scripts/build_deb.sh` | Add `Recommends: dpkg-repack` to `DEBIAN/control` |
| P1 | Modify | `src/ulum/utils/logging.py` | Read `config.log_level` safely (`ULUM_DEBUG=1` still wins) |
| P1 | Modify | `src/ulum/doctor/health.py` | Pass `update_channel` in check 8; accept `pkexec` in check 3 |
| P1 | Modify | `src/ulum/utils/helper.py` | Add `apt-mark-auto`, `snap-revert`, `flatpak-system-update-commit` |
| P1 | Modify | `src/ulum/adapters/apt.py` | Snapshot/restore `apt-mark showauto`; parse phased/kept-back blocks |
| P1 | Modify | `src/ulum/db/migrations.py` | Bump `CURRENT_SCHEMA_VERSION = 5`; add `metadata_json`, `update_status`, `deferral_note` |
| P1 | Modify | `src/ulum/db/repository.py` | Persist/read `metadata_json`, `update_status`, `deferral_note`; helper query `get_update_history_by_id` |
| P1 | Modify | `src/ulum/core/models.py` | Add `update_status` & `deferral_note` to `UpdateRecord` |
| P1 | Modify | `src/ulum/core/orchestrator.py` | Populate `prev`/`new` versions + rollback metadata; wire unused v2 writers; integrate deferred, pre-flight, health-diff, `revert_update` |
| P1 | Modify | `src/ulum/cli/app.py` | Wire `require_confirmation`, `--json` additive fields, `--skip-running`, `ulum revert`, deferred display, `record_self_update`/`record_repo_fix`/`record_kernel_clean`/`record_appimage_integration` |
| P2 | Modify | `src/ulum/cli/display.py` | Render deferred/phased section + version columns in `print_history_table` |
| P3 | Create | `src/ulum/core/preflight.py` | Metered network, power/battery, and running-process probes |
| P4 | Create | `src/ulum/core/health_diff.py` | `systemctl --failed` & kernel baseline capture + regression diff |
| P4 | Modify | `src/ulum/adapters/flatpak.py` | Capture active commit for rollback; support `revert_to_commit()` |
| P4 | Modify | `src/ulum/adapters/snap.py` | Capture active revision for rollback; support `revert_snap()` |
| P2–P4 | Modify | `src/ulum/gui/models.py` | Add `update_status`, `deferral_note` on `UpdateItem`; `version_transition`, `can_revert` on `HistoryItem` |
| P2–P4 | Modify | `src/ulum/gui/dialogs.py` | Render pre-flight warnings (metered/battery/running apps) in `show_update_confirm_dialog` |
| P2–P4 | Modify | `src/ulum/gui/window.py` | Deferred updates badge/filter, pre-flight wiring, History `Versions` + `Revert` button, post-update health-diff alert |
| P1–P4 | Create | `tests/unit/test_v090_foundations.py` | Tests for Tasks 1–4 |
| P2 | Create | `tests/unit/test_v090_phased.py` | Tests for Task 5 |
| P3 | Create | `tests/unit/test_v090_preflight.py` | Tests for Tasks 6–7 |
| P4 | Create | `tests/unit/test_v090_health_and_revert.py` | Tests for Tasks 8–10 |
| P5 | Modify | `pyproject.toml`, `src/ulum/__init__.py`, `README.md`, `Universal Linux Update Manager.md`, `CHANGELOG.md` | Release v0.9.0 version bump & docs |

---

## Phase 1 — Foundational Correctness & Dead Wiring

### Task 1: Packaging `Recommends`, `log_level` Wiring & `SystemDoctor` Fixes

**Files:**
- Modify: `scripts/build_deb.sh`
- Modify: `src/ulum/utils/logging.py`
- Modify: `src/ulum/doctor/health.py`
- Test: `tests/unit/test_v090_foundations.py`

**Interfaces:**
- Produces: `setup_logger(debug: bool = False, level_name: Optional[str] = None) -> logging.Logger` in `src/ulum/utils/logging.py` (backward-compatible default `level_name=None`).

- [ ] **Step 1: Write failing tests in `tests/unit/test_v090_foundations.py`**

```python
from pathlib import Path
from unittest.mock import patch
from ulum.doctor.health import SystemDoctor
from ulum.utils.logging import setup_logger

def test_deb_control_recommends_dpkg_repack():
    text = Path("scripts/build_deb.sh").read_text(encoding="utf-8")
    assert "Recommends: dpkg-repack" in text

def test_setup_logger_respects_config_log_level_and_debug_override(monkeypatch):
    monkeypatch.delenv("ULUM_DEBUG", raising=False)
    lg = setup_logger(level_name="WARNING")
    assert lg.level == 30  # logging.WARNING
    lg_dbg = setup_logger(debug=True, level_name="ERROR")
    assert lg_dbg.level == 10  # logging.DEBUG

def test_doctor_version_check_passes_configured_channel():
    mock_cfg = type("C", (), {"update_channel": "nightly"})()
    with patch("ulum.doctor.health.load_config", return_value=mock_cfg), \
         patch("ulum.doctor.health.SelfUpdater.check_latest_release", return_value={"latest_version": "0.9.0", "update_available": False, "release_url": ""}) as mock_rel:
        SystemDoctor.check_version_and_updates(check_online=True)
    assert mock_rel.call_args.kwargs.get("channel") == "nightly"

def test_doctor_check_repositories_runs_live_with_pkexec():
    with patch("ulum.doctor.health.is_root", return_value=False), \
         patch("ulum.doctor.health.command_exists", side_effect=lambda b: b == "pkexec"), \
         patch("ulum.doctor.health.AptRepoDoctor.check_broken_sources", return_value=([], "")) as mock_chk:
        res = SystemDoctor.check_repositories(live_network=True)
    mock_chk.assert_called_once()
    assert res.name == "repositories"
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/unit/test_v090_foundations.py -v`
Expected: FAIL (`Recommends: dpkg-repack` missing, unexpected `level_name` kwarg, `channel` missing, `check_broken_sources` not called).

- [ ] **Step 3: Implement minimal changes**
  - Add `Recommends: dpkg-repack` line right after `Depends:` in `scripts/build_deb.sh`.
  - Update `setup_logger(debug: bool = False, level_name: Optional[str] = None) -> logging.Logger` in `src/ulum/utils/logging.py`; when `debug` or `ULUM_DEBUG=1` set `DEBUG`, else resolve `level_name` or `load_config().log_level` (guarding against circular imports via deferred import inside `setup_logger` and falling back to `INFO` on unknown names).
  - In `src/ulum/doctor/health.py`: import `load_config`, pass `channel=load_config().update_channel` to `SelfUpdater.check_latest_release(...)` in `check_version_and_updates()`, and change line 154 check to `(is_root() or command_exists("sudo") or command_exists("pkexec"))`.

- [ ] **Step 4: Run tests and confirm pass**

Run: `pytest tests/unit/test_v090_foundations.py tests/unit/test_doctor.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add scripts/build_deb.sh src/ulum/utils/logging.py src/ulum/doctor/health.py tests/unit/test_v090_foundations.py
git commit -m "fix: recommend dpkg-repack, honor log_level, and fix doctor channel and pkexec checks"
```

---

### Task 2: Preserve `apt-mark` Auto State on Targeted APT Updates

**Files:**
- Modify: `src/ulum/utils/helper.py`
- Modify: `src/ulum/adapters/apt.py`
- Test: `tests/unit/test_v090_foundations.py`

**Interfaces:**
- Produces in `src/ulum/utils/helper.py`: `resolve_helper_command(["apt-mark-auto", *pkgs]) -> (["apt-mark", "auto", *pkgs], env, "")` and `map_command_to_helper_args(["apt-mark", "auto", *pkgs]) -> ["apt-mark-auto", *pkgs]`.
- Produces in `src/ulum/adapters/apt.py`: `AptAdapter.get_auto_installed_packages(targets: Sequence[str]) -> list[str]` (read-only intersection of `apt-mark showauto` and target base names / full names).

- [ ] **Step 1: Write failing tests**

```python
import subprocess
from unittest.mock import patch
from ulum.adapters.apt import AptAdapter
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command

def test_helper_allows_apt_mark_auto_and_rejects_bad_tokens():
    cmd, _env, err = resolve_helper_command(["apt-mark-auto", "libssl3", "libc6:i386"])
    assert err == "" and cmd == ["apt-mark", "auto", "libssl3", "libc6:i386"]
    assert map_command_to_helper_args(["apt-mark", "auto", "libssl3"]) == ["apt-mark-auto", "libssl3"]
    bad_cmd, _env, bad_err = resolve_helper_command(["apt-mark-auto", "--force"])
    assert bad_cmd is None and bad_err

def test_apt_execute_update_restores_auto_marks_only_for_previously_auto_packages():
    calls = []
    def fake_run(cmd, **_kw):
        calls.append(cmd)
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libssl3\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run):
        res = AptAdapter().execute_update(targets=["libssl3", "curl"])
    assert res.success is True
    assert ["apt-mark", "auto", "libssl3"] in calls
    assert not any(c[:2] == ["apt-mark", "auto"] and "curl" in c for c in calls)

def test_apt_execute_update_does_not_mask_upgrade_failure_with_auto_restore():
    def fake_run(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libssl3\n", stderr="")
        if cmd[:2] == ["apt-get", "install"]:
            return subprocess.CompletedProcess(cmd, 100, stdout="", stderr="broken deps")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run):
        res = AptAdapter().execute_update(targets=["libssl3"])
    assert res.success is False and res.exit_code == 100
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/unit/test_v090_foundations.py -k "auto" -v`
Expected: FAIL

- [ ] **Step 3: Implement `apt-mark-auto` in `helper.py` and auto-mark preservation in `apt.py`**
  - In `src/ulum/utils/helper.py`: handle `action == "apt-mark-auto"` in `resolve_helper_command()` and `prog == "apt-mark" and args[:1] == ["auto"]` in `map_command_to_helper_args()`, validating tokens with `_validate_pkg_tokens(..., require_non_empty=True)`.
  - In `src/ulum/adapters/apt.py`: add `get_auto_installed_packages(self, targets: Sequence[str]) -> List[str]`. In `execute_update()` when `targets` is non-empty, snapshot `auto_pkgs` before running `apt-get install -y` (still allowing kernel meta-package deps), and **only if `res.returncode == 0` and `auto_pkgs`** run `run_cmd(["apt-mark", "auto", *auto_pkgs], require_root=True, env={"LC_ALL": "C.UTF-8"})` (logging any warning without failing the successful upgrade).

- [ ] **Step 4: Run tests to confirm pass**

Run: `pytest tests/unit/test_v090_foundations.py tests/unit/test_adapters.py tests/unit/test_process_and_helper.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ulum/utils/helper.py src/ulum/adapters/apt.py tests/unit/test_v090_foundations.py
git commit -m "fix: preserve apt-mark auto status on targeted apt updates"
```

---

### Task 3: Schema v5 Migration, Version History Metadata & Dead Writer Wiring

**Files:**
- Modify: `src/ulum/db/migrations.py`
- Modify: `src/ulum/db/repository.py`
- Modify: `src/ulum/core/models.py`
- Modify: `src/ulum/core/orchestrator.py`
- Modify: `src/ulum/cli/app.py`
- Test: `tests/unit/test_v090_foundations.py`

**Interfaces:**
- Produces:
  - `CURRENT_SCHEMA_VERSION = 5` in `src/ulum/db/migrations.py`.
  - `UpdateRecord` fields: `update_status: str = "available"`, `deferral_note: Optional[str] = None`.
  - `Repository.record_update_history(..., metadata_json: Optional[str] = None) -> int` (returns inserted row ID).
  - `Repository.get_update_history_by_id(history_id: int) -> Optional[dict]`.
  - `Repository.record_download_estimate(source: str, estimated_bytes: int, scan_id: Optional[str] = None, status: str = "valid", ttl_seconds: int = 3600) -> int`.
  - `Repository.get_update_history(limit: int = 50) -> List[dict]` includes `metadata_json`.
  - `Repository.get_updates(..., include_deferred: bool = False) -> List[dict]` (default returns `'available'` only for backward compatibility).

- [ ] **Step 1: Write failing tests**

```python
import json
from unittest.mock import MagicMock
from ulum.core.config import UlumConfig
from ulum.core.models import ApplicationRecord, ExecutionResult, ScopeType, SourceType, UpdateRecord
from ulum.core.orchestrator import Orchestrator
from ulum.db.database import init_db
from ulum.db.migrations import CURRENT_SCHEMA_VERSION
from ulum.db.repository import Repository

def test_schema_v5_adds_metadata_and_deferral_columns(tmp_path):
    conn = init_db(tmp_path / "test.db")
    assert CURRENT_SCHEMA_VERSION == 5
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    assert ver == 5
    uh_cols = {r[1] for r in conn.execute("PRAGMA table_info(update_history)").fetchall()}
    up_cols = {r[1] for r in conn.execute("PRAGMA table_info(updates)").fetchall()}
    assert "metadata_json" in uh_cols
    assert {"update_status", "deferral_note"}.issubset(up_cols)

def test_orchestrator_records_previous_and_new_versions_in_update_history(tmp_path):
    conn = init_db(tmp_path / "test.db")
    repo = Repository(conn)
    app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.5.0")
    repo.save_applications([app])
    repo.save_updates([UpdateRecord(app, "8.6.0", urgency="Security")])
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt"]))
    orc.adapters["apt"].is_available = MagicMock(return_value=True)
    orc.adapters["apt"].execute_update = MagicMock(return_value=ExecutionResult(True, 0, "done"))
    orc.execute_updates(targets=["apt:curl"])
    hist = repo.get_update_history(limit=5)
    assert hist[0]["previous_version"] == "8.5.0"
    assert hist[0]["new_version"] == "8.6.0"
    fetched = repo.get_update_history_by_id(hist[0]["id"])
    assert fetched is not None and fetched["package_id"] == "curl"

def test_repo_get_updates_excludes_deferred_by_default(tmp_path):
    conn = init_db(tmp_path / "test.db")
    repo = Repository(conn)
    app1 = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.5.0")
    app2 = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "mesa", "mesa", "24.0")
    repo.save_updates([
        UpdateRecord(app1, "8.6.0", update_status="available"),
        UpdateRecord(app2, "24.1", update_status="phased", deferral_note="phased 20%"),
    ])
    assert [u["package_id"] for u in repo.get_updates()] == ["curl"]
    assert {u["package_id"] for u in repo.get_updates(include_deferred=True)} == {"curl", "mesa"}
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/unit/test_v090_foundations.py -k "schema_v5 or previous_and_new or excludes_deferred" -v`
Expected: FAIL

- [ ] **Step 3: Implement Schema v5 migration, repository updates, version capture, and v2 audit writer calls**
  - Bump `CURRENT_SCHEMA_VERSION = 5` in `src/ulum/db/migrations.py` with idempotent `ALTER TABLE` guards for `update_history.metadata_json`, `updates.update_status`, `updates.deferral_note`.
  - Update `UpdateRecord` in `src/ulum/core/models.py` with `update_status: str = "available"` and `deferral_note: Optional[str] = None`.
  - Update `Repository.save_updates`, `get_updates`, `record_update_history` (returning `cursor.lastrowid`), `get_update_history`, and add `get_update_history_by_id`.
  - In `Orchestrator.execute_updates()`, snapshot pending `updates` rows before calling `execute_update()` so both targeted and bulk runs record `previous_version`, `new_version`, and `metadata_json` (including `source_scope`).
  - Wire **all 5** existing unused Schema v2 writers inside `src/ulum/core/orchestrator.py` and `src/ulum/cli/app.py` (guarded with `try/except` so logging never breaks operations): `record_download_estimate` inside `Orchestrator._compute_download_summary()`, `record_repo_fix` after `AptRepoDoctor.fix_all_broken()`, `record_kernel_clean` after `KernelCleaner.execute_cleanup()`, `record_appimage_integration` after `integrate_appimage()` / `integrate_all_unintegrated()`, and `record_self_update` after `SelfUpdater.apply_update()` / `rollback_to_package()`.

- [ ] **Step 4: Run tests to confirm pass**

Run: `pytest tests/unit/test_v090_foundations.py tests/unit/test_db.py tests/unit/test_new_features.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ulum/db/migrations.py src/ulum/db/repository.py src/ulum/core/models.py src/ulum/core/orchestrator.py src/ulum/cli/app.py tests/unit/test_v090_foundations.py
git commit -m "feat: add schema v5 metadata/deferral columns, version history, and audit writer wiring"
```

---

### Task 4: Wire `config.require_confirmation` for Routine Updates

**Files:**
- Modify: `src/ulum/cli/app.py`
- Modify: `src/ulum/gui/window.py`
- Test: `tests/unit/test_v090_foundations.py`

**Interfaces:**
- Consumes: `UlumConfig.require_confirmation` from `src/ulum/core/config.py`.
- Produces: Helper `should_prompt_update_confirmation(require_confirmation: bool, has_critical_warning: bool, yes_flag: bool = False) -> bool` in `src/ulum/core/orchestrator.py` (shared by CLI and GUI).

- [ ] **Step 1: Write failing test**

```python
from ulum.core.orchestrator import should_prompt_update_confirmation

def test_should_prompt_update_confirmation_rules():
    assert should_prompt_update_confirmation(True, False, False) is True
    assert should_prompt_update_confirmation(False, False, False) is False
    assert should_prompt_update_confirmation(False, True, False) is True
    assert should_prompt_update_confirmation(True, True, True) is False
    assert should_prompt_update_confirmation(False, True, True) is False
```

- [ ] **Step 2: Run test to verify failure**

Run: `pytest tests/unit/test_v090_foundations.py::test_should_prompt_update_confirmation_rules -v`
Expected: FAIL (`ImportError`)

- [ ] **Step 3: Implement `should_prompt_update_confirmation` and wire in CLI/GUI**
  - Add `should_prompt_update_confirmation(require_confirmation: bool, has_critical_warning: bool, yes_flag: bool = False) -> bool` in `src/ulum/core/orchestrator.py`: returns `False` if `yes_flag`, else `bool(require_confirmation or has_critical_warning)`.
  - Use it in `update_cmd()` in `src/ulum/cli/app.py` (treating `is_large_download` as critical warning initially; Task 7 adds battery/running-app/kernel warnings).
  - Use it in `src/ulum/gui/window.py` before calling `show_update_confirm_dialog()` in all 3 update handlers (lines ~1746, ~1837, ~1906).

- [ ] **Step 4: Run tests to confirm pass**

Run: `pytest tests/unit/test_v090_foundations.py tests/integration/test_cli.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ulum/core/orchestrator.py src/ulum/cli/app.py src/ulum/gui/window.py tests/unit/test_v090_foundations.py
git commit -m "feat: honor config require_confirmation with safety-warning override"
```

---

## Phase 2 — APT Phased & Kept-Back Transparency

### Task 5: Parse & Surface APT Phased and Kept-Back Updates

**Files:**
- Modify: `src/ulum/adapters/apt.py`
- Modify: `src/ulum/core/orchestrator.py`
- Modify: `src/ulum/cli/display.py`
- Modify: `src/ulum/cli/app.py`
- Modify: `src/ulum/gui/models.py`
- Modify: `src/ulum/gui/window.py`
- Test: `tests/unit/test_v090_phased.py`

**Interfaces:**
- Consumes: `UpdateRecord.update_status` & `deferral_note` (Task 3).
- Produces: `parse_apt_deferred_updates(stdout: str) -> list[dict[str, str]]` in `src/ulum/adapters/apt.py` returning `[{"package_id": ..., "status": "phased" | "kept_back", "note": ...}]`.
- `check_updates_detailed()` dict adds additive key `"deferred_updates": list[UpdateRecord]`.
- `ulum check --json` adds additive key `"deferred_updates": list[dict]`.

- [ ] **Step 1: Write failing tests in `tests/unit/test_v090_phased.py`**

```python
from ulum.adapters.apt import AptAdapter, parse_apt_deferred_updates
from unittest.mock import patch
import subprocess

SAMPLE_PHASED_OUTPUT = """Reading package lists...
Building dependency tree...
The following upgrades have been deferred due to phasing:
  fwupd libfwupd2
The following packages have been kept back:
  linux-generic-hwe-24.04
0 upgraded, 0 newly installed, 0 to remove and 3 not upgraded.
"""

def test_parse_apt_deferred_updates_handles_phased_and_kept_back():
    items = parse_apt_deferred_updates(SAMPLE_PHASED_OUTPUT)
    by_pkg = {i["package_id"]: i for i in items}
    assert by_pkg["fwupd"]["status"] == "phased"
    assert by_pkg["libfwupd2"]["status"] == "phased"
    assert by_pkg["linux-generic-hwe-24.04"]["status"] == "kept_back"

def test_apt_check_updates_keeps_deferred_separate_from_actionable_updates():
    def fake_run(cmd, **_kw):
        if cmd[:3] == ["apt-get", "-s", "dist-upgrade"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=SAMPLE_PHASED_OUTPUT, stderr="")
        if cmd[:2] == ["apt", "list"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="Listing...\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    adapter = AptAdapter()
    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run):
        upds = adapter.check_updates(refresh=False, installed_apps={})
    actionable = [u for u in upds if u.update_status == "available"]
    deferred = [u for u in upds if u.update_status != "available"]
    assert actionable == []
    assert {u.application.package_id for u in deferred} == {"fwupd", "libfwupd2", "linux-generic-hwe-24.04"}

def test_parse_apt_deferred_updates_handles_empty_or_no_blocks():
    assert parse_apt_deferred_updates("0 upgraded, 0 newly installed.") == []

def test_apt_lookup_phasing_percent_extracts_value_or_fallback():
    policy_out = "fwupd:\n  Installed: 1.9.16\n  Candidate: 1.9.20 (phased 20%)\n"
    with patch("ulum.adapters.apt.run_cmd", return_value=subprocess.CompletedProcess(["apt-cache"], 0, policy_out, "")):
        assert AptAdapter.lookup_phasing_note("fwupd") == "phased 20%"
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/unit/test_v090_phased.py -v`
Expected: FAIL (`cannot import name 'parse_apt_deferred_updates'`)

- [ ] **Step 3: Implement deferred parsing and surface in CLI + GUI**
  - Add `parse_apt_deferred_updates(stdout: str) -> List[Dict[str, str]]` in `src/ulum/adapters/apt.py`; parse multi-line indented package tokens under `"The following upgrades have been deferred due to phasing:"` (`status="phased"`) and `"The following packages have been kept back:"` (`status="kept_back"`). Stop block on blank line or next non-indented header/summary line.
  - Append deferred `UpdateRecord` items in `AptAdapter.check_updates()` with `update_status="phased"|"kept_back"` and `deferral_note` (best-effort `AptAdapter.lookup_phasing_note(pkg)` running `apt-cache policy` with 5s timeout to extract `"phased <N>%"`, fallback `"Deferred due to Ubuntu phasing"` / `"Held back by dependency changes"`).
  - In `Orchestrator.check_updates_detailed()`: save all records to DB (`save_updates`), split returned dict into `"updates"` (where `update_status == "available"`) and `"deferred_updates"` (where `update_status != "available"`), keeping `source_status[src]["count"]` equal to actionable count.
  - In `src/ulum/cli/display.py`: add `print_deferred_updates_table(deferred: List[UpdateRecord]) -> None` and call it in `check_cmd()` below the main table. Add `"deferred_updates"` to `ulum check --json`.
  - In `src/ulum/gui/models.py` & `window.py`: add `update_status: str = "available"` and `deferral_note: str = ""` to `UpdateItem`; display a muted banner/label (`"N deferred/phased updates hidden from Update All"`), tooltip text explaining `deferral_note`, and a toggle/filter option in the Updates view so users can inspect deferred items without accidentally selecting them for bulk update.

- [ ] **Step 4: Run tests to confirm pass**

Run: `pytest tests/unit/test_v090_phased.py tests/unit/test_adapters.py tests/unit/test_gui.py tests/integration/test_cli.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ulum/adapters/apt.py src/ulum/core/orchestrator.py src/ulum/cli/display.py src/ulum/cli/app.py src/ulum/gui/models.py src/ulum/gui/window.py tests/unit/test_v090_phased.py
git commit -m "feat: surface apt phased and kept-back updates transparently"
```

---

## Phase 3 — Real Environment-Aware Pre-Flight Guards

### Task 6: Create `src/ulum/core/preflight.py` (Network, Power & Running Apps)

**Files:**
- Create: `src/ulum/core/preflight.py`
- Test: `tests/unit/test_v090_preflight.py`

**Interfaces:**
- Produces:
  - `check_metered_connection() -> dict` (`{"metered": bool, "source": "nmcli" | "unknown", "detail": str}`)
  - `check_power_state(power_supply_dir: Path = Path("/sys/class/power_supply")) -> dict` (`{"on_ac": Optional[bool], "battery_percent": Optional[int], "source": str}`)
  - `find_running_apps(targets: Sequence[str], proc_dir: Path = Path("/proc")) -> list[dict]` (`[{"qualified_id": str, "pid": int, "comm": str}]`)
  - `evaluate_preflight(targets: Sequence[str], total_download_bytes: int, includes_kernel: bool = False) -> dict` returning `{"metered": dict, "power": dict, "running_apps": list[dict], "warnings": list[str], "has_critical_warning": bool}`.

- [ ] **Step 1: Write failing tests in `tests/unit/test_v090_preflight.py`**

```python
from pathlib import Path
import subprocess
from unittest.mock import patch
from ulum.core.preflight import (
    check_metered_connection,
    check_power_state,
    evaluate_preflight,
    find_running_apps,
)

def test_check_metered_connection_nmcli_yes_and_missing():
    with patch("ulum.core.preflight.command_exists", return_value=True), \
         patch("ulum.core.preflight.run_cmd", return_value=subprocess.CompletedProcess(["nmcli"], 0, "yes\n", "")):
        assert check_metered_connection()["metered"] is True
    with patch("ulum.core.preflight.command_exists", return_value=False):
        res = check_metered_connection()
        assert res["metered"] is False and res["source"] == "unknown"

def test_check_power_state_reads_sysfs_battery_and_ac(tmp_path):
    ac = tmp_path / "AC"; ac.mkdir(); (ac / "type").write_text("Mains\n"); (ac / "online").write_text("0\n")
    bat = tmp_path / "BAT0"; bat.mkdir(); (bat / "type").write_text("Battery\n"); (bat / "capacity").write_text("22\n")
    state = check_power_state(power_supply_dir=tmp_path)
    assert state["on_ac"] is False and state["battery_percent"] == 22

def test_check_power_state_handles_missing_dir(tmp_path):
    state = check_power_state(power_supply_dir=tmp_path / "missing")
    assert state["on_ac"] is None and state["battery_percent"] is None

def test_find_running_apps_matches_snap_and_desktop_comm_and_ignores_errors(tmp_path):
    p1 = tmp_path / "1234"; p1.mkdir(); (p1 / "comm").write_text("firefox\n"); (p1 / "cmdline").write_bytes(b"/snap/firefox/123/usr/lib/firefox/firefox\x00")
    p2 = tmp_path / "notapid"; p2.mkdir()
    found = find_running_apps(["snap:firefox", "apt:curl"], proc_dir=tmp_path)
    assert len(found) == 1 and found[0]["qualified_id"] == "snap:firefox" and found[0]["pid"] == 1234

def test_evaluate_preflight_sets_critical_warning_on_low_battery_or_running_snap():
    with patch("ulum.core.preflight.check_metered_connection", return_value={"metered": True, "source": "nmcli", "detail": "yes"}), \
         patch("ulum.core.preflight.check_power_state", return_value={"on_ac": False, "battery_percent": 12, "source": "sysfs"}), \
         patch("ulum.core.preflight.find_running_apps", return_value=[{"qualified_id": "snap:firefox", "pid": 99, "comm": "firefox"}]):
        report = evaluate_preflight(["snap:firefox"], total_download_bytes=600 * 1024 * 1024, includes_kernel=True)
    assert report["has_critical_warning"] is True
    assert len(report["warnings"]) >= 3
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/unit/test_v090_preflight.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'ulum.core.preflight'`)

- [ ] **Step 3: Implement `src/ulum/core/preflight.py`**
  - `check_metered_connection()`: run `nmcli -t -f GENERAL.METERED dev show` with 5s timeout (optional D-Bus `org.freedesktop.NetworkManager.Metered` fallback); treat any line containing `"yes"` (case-insensitive) as metered. Return `source="unknown"` on missing binary/error.
  - `check_power_state(power_supply_dir)`: read `type` / `online` for `Mains`, `type` / `capacity` for `Battery` (minimum capacity if multiple batteries); fallback to `upower` when sysfs has no entries. Return `None` values cleanly on `OSError`.
  - `find_running_apps(targets, proc_dir)`: iterate numeric subdirs of `proc_dir`, swallow `FileNotFoundError`/`PermissionError`/`OSError`, match package base name (ignoring generic library prefixes like `lib*` and `< 3` chars) against `comm` or `/snap/<name>/` in `cmdline`. Deduplicate by `qualified_id`.
  - `evaluate_preflight(...)`: emit warnings for:
    - Metered connection (warning if `total_download_bytes > 50 MB`; critical if `> 1 GB` or unknown metered).
    - Battery only & `< 15%` (critical for any update) or `< 30%` (critical when `includes_kernel=True`).
    - Running target apps (critical for `snap:*`, informational warning for `apt:*`/`flatpak:*`).

- [ ] **Step 4: Run tests to confirm pass**

Run: `pytest tests/unit/test_v090_preflight.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ulum/core/preflight.py tests/unit/test_v090_preflight.py
git commit -m "feat: add preflight checks for metered network, power state, and running apps"
```

---

### Task 7: Wire Pre-Flight Guards into CLI, JSON Output & GUI Confirmation Dialog

**Files:**
- Modify: `src/ulum/cli/app.py`
- Modify: `src/ulum/gui/dialogs.py`
- Modify: `src/ulum/gui/window.py`
- Test: `tests/unit/test_v090_preflight.py`

**Interfaces:**
- Consumes: `evaluate_preflight()` from Task 6, `should_prompt_update_confirmation()` from Task 4.
- Produces:
  - `ulum check --json` additive key `"preflight": dict`.
  - `ulum update` new flag `--skip-running` (excludes detected running targets before executing updates).
  - `show_update_confirm_dialog(..., preflight_warnings: Optional[List[str]] = None)` in `src/ulum/gui/dialogs.py`.

- [ ] **Step 1: Write failing tests**

```python
from typer.testing import CliRunner
from unittest.mock import patch
from ulum.cli.app import app

def test_check_json_includes_preflight_field():
    runner = CliRunner()
    fake_detailed = {"updates": [], "deferred_updates": [], "source_status": {}, "download_summary": {"total_bytes": 0, "formatted_size": "0.0 B", "is_large_download": False, "warning": None, "breakdown": {}}, "is_cached": False, "cache_age_seconds": 0.0}
    fake_pf = {"metered": {"metered": False, "source": "unknown", "detail": ""}, "power": {"on_ac": True, "battery_percent": 100, "source": "sysfs"}, "running_apps": [], "warnings": [], "has_critical_warning": False}
    with patch("ulum.cli.app.get_orchestrator") as mock_orc, \
         patch("ulum.core.preflight.evaluate_preflight", return_value=fake_pf):
        mock_orc.return_value.check_updates_detailed.return_value = fake_detailed
        res = runner.invoke(app, ["check", "--json"])
    assert res.exit_code == 0
    import json
    data = json.loads(res.stdout)
    assert "preflight" in data and "deferred_updates" in data

def test_update_skip_running_excludes_active_snap_targets():
    runner = CliRunner()
    fake_pf = {"metered": {"metered": False, "source": "unknown", "detail": ""}, "power": {"on_ac": True, "battery_percent": 100, "source": "sysfs"}, "running_apps": [{"qualified_id": "snap:firefox", "pid": 42, "comm": "firefox"}], "warnings": ["firefox running"], "has_critical_warning": True}
    with patch("ulum.cli.app.get_orchestrator") as mock_orc, \
         patch("ulum.core.preflight.evaluate_preflight", return_value=fake_pf):
        mock_orc.return_value.get_update_download_summary.return_value = {"total_bytes": 0, "formatted_size": "0.0 B", "is_large_download": False, "warning": None}
        mock_orc.return_value.repo.get_updates.return_value = [{"source": "snap", "package_id": "firefox", "urgency": "Unknown"}]
        mock_orc.return_value.execute_updates.return_value = []
        res = runner.invoke(app, ["update", "snap:firefox", "--skip-running", "--yes"])
    assert res.exit_code == 0
    mock_orc.return_value.execute_updates.assert_not_called()
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/unit/test_v090_preflight.py -k "check_json or skip_running" -v`
Expected: FAIL

- [ ] **Step 3: Wire pre-flight into `cli/app.py`, `gui/dialogs.py`, and `gui/window.py`**
  - In `check_cmd()`: run `evaluate_preflight()` and include `"preflight"` in JSON output; print warnings in Rich mode when non-empty.
  - In `update_cmd()`: add `skip_running: bool = typer.Option(False, "--skip-running", help="Skip packages whose application is currently running")`. Evaluate pre-flight against resolved targets, filter out running targets when `--skip-running` is set (exit 0 cleanly if none remain), and pass `has_critical_warning` into `should_prompt_update_confirmation()`.
  - Also run `find_running_apps([target])` during `remove_cmd()` and GUI removal planning to attach an advisory safety warning when uninstalling a currently running app.
  - In `show_update_confirm_dialog()` (`src/ulum/gui/dialogs.py`): accept `preflight_warnings: Optional[List[str]] = None` and render each warning bullet. Pass pre-flight warnings from the 3 update confirmation call sites in `src/ulum/gui/window.py` and show active pre-flight chips (e.g. `Metered`, `Battery <30%`) on the Home dashboard when triggered.

- [ ] **Step 4: Run tests to confirm pass**

Run: `pytest tests/unit/test_v090_preflight.py tests/integration/test_cli.py tests/unit/test_gui.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ulum/cli/app.py src/ulum/gui/dialogs.py src/ulum/gui/window.py tests/unit/test_v090_preflight.py
git commit -m "feat: integrate preflight warnings and --skip-running into CLI and GUI"
```

---

## Phase 4 — Post-Update Health Diff & Package Revert

### Task 8: Create `src/ulum/core/health_diff.py`

**Files:**
- Create: `src/ulum/core/health_diff.py`
- Test: `tests/unit/test_v090_health_and_revert.py`

**Interfaces:**
- Produces:
  - `capture_system_baseline() -> dict` (`{"failed_units": list[str], "running_kernel": str}`)
  - `compute_health_diff(before: dict, after: dict) -> dict` (`{"new_failed_units": list[str], "resolved_units": list[str], "kernel_changed": bool, "has_regression": bool}`)

- [ ] **Step 1: Write failing tests in `tests/unit/test_v090_health_and_revert.py`**

```python
import subprocess
from unittest.mock import patch
from ulum.core.health_diff import capture_system_baseline, compute_health_diff

def test_capture_system_baseline_parses_failed_units_and_handles_missing_systemctl():
    out = "nginx.service loaded failed failed A high performance web server\nbluetooth.service loaded failed failed Bluetooth\n"
    with patch("ulum.core.health_diff.command_exists", return_value=True), \
         patch("ulum.core.health_diff.run_cmd", return_value=subprocess.CompletedProcess(["systemctl"], 0, out, "")):
        base = capture_system_baseline()
    assert base["failed_units"] == ["bluetooth.service", "nginx.service"]

    with patch("ulum.core.health_diff.command_exists", return_value=False):
        assert capture_system_baseline()["failed_units"] == []

def test_compute_health_diff_identifies_new_and_resolved_failures():
    diff = compute_health_diff(
        {"failed_units": ["old.service"], "running_kernel": "6.8.0-49-generic"},
        {"failed_units": ["new-crash.service"], "running_kernel": "6.8.0-49-generic"},
    )
    assert diff["new_failed_units"] == ["new-crash.service"]
    assert diff["resolved_units"] == ["old.service"]
    assert diff["has_regression"] is True
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/unit/test_v090_health_and_revert.py -v`
Expected: FAIL (`ModuleNotFoundError`)

- [ ] **Step 3: Implement `src/ulum/core/health_diff.py`**
  - `capture_system_baseline()` queries `systemctl --failed --plain --no-legend --no-pager` (5s timeout, fail open to `[]`) and `KernelCleaner.get_running_kernel()`.
  - `compute_health_diff(before, after)` computes sorted set differences for `new_failed_units` and `resolved_units`, `kernel_changed`, and `has_regression = bool(new_failed_units)`.

- [ ] **Step 4: Run tests to confirm pass**

Run: `pytest tests/unit/test_v090_health_and_revert.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ulum/core/health_diff.py tests/unit/test_v090_health_and_revert.py
git commit -m "feat: add post-update systemd health baseline and regression diff"
```

---

### Task 9: Allow-Listed Revert Actions, Adapter Rollback Hooks & `Orchestrator.revert_update()`

**Files:**
- Modify: `src/ulum/utils/helper.py`
- Modify: `src/ulum/adapters/snap.py`
- Modify: `src/ulum/adapters/flatpak.py`
- Modify: `src/ulum/core/orchestrator.py`
- Test: `tests/unit/test_v090_health_and_revert.py`

**Interfaces:**
- Produces in `src/ulum/utils/helper.py`:
  - `snap-revert <snap-name>` → `["snap", "revert", <snap-name>]`
  - `flatpak-system-update-commit <ref> <commit>` → `["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={commit}", ref]` (validating commit matches `^[0-9a-f]{40,64}$`).
- Produces in `SnapAdapter`: `get_active_revision(package_id: str) -> Optional[str]` and `revert_package(package_id: str) -> ExecutionResult`.
- Produces in `FlatpakAdapter`: `get_active_commit(package_id: str, scope: str = "system") -> Optional[str]` and `revert_to_commit(package_id: str, commit: str, scope: str = "system") -> ExecutionResult`.
- Produces in `Orchestrator`: `revert_update(history_id: int, dry_run: bool = False) -> ExecutionResult` and `self._last_health_diff: Optional[dict]`.

- [ ] **Step 1: Write failing tests**

```python
import json
import subprocess
from unittest.mock import MagicMock, patch
from ulum.core.config import UlumConfig
from ulum.core.models import ExecutionResult
from ulum.core.orchestrator import Orchestrator
from ulum.db.database import init_db
from ulum.db.repository import Repository
from ulum.utils.helper import resolve_helper_command

def test_helper_validates_snap_revert_and_flatpak_commit():
    cmd, _, err = resolve_helper_command(["snap-revert", "firefox"])
    assert err == "" and cmd == ["snap", "revert", "firefox"]
    bad_s, _, _ = resolve_helper_command(["snap-revert", "--bad"])
    assert bad_s is None

    sha = "a" * 64
    fcmd, _, ferr = resolve_helper_command(["flatpak-system-update-commit", "org.mozilla.firefox", sha])
    assert ferr == "" and fcmd == ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={sha}", "org.mozilla.firefox"]
    bad_f, _, _ = resolve_helper_command(["flatpak-system-update-commit", "org.mozilla.firefox", "not-a-sha"])
    assert bad_f is None

def test_orchestrator_revert_update_snap_flatpak_and_apt_guidance(tmp_path):
    conn = init_db(tmp_path / "test.db")
    repo = Repository(conn)
    orc = Orchestrator(repo, UlumConfig())

    snap_id = repo.record_update_history("snap", "firefox", "124", "125", "success", 0, "2026-12-25T00:00:00Z", "2026-12-25T00:01:00Z", metadata_json=json.dumps({"prev_revision": "4001"}))
    orc.adapters["snap"].revert_package = MagicMock(return_value=ExecutionResult(True, 0, "reverted"))
    res_snap = orc.revert_update(snap_id, dry_run=False)
    assert res_snap.success is True
    orc.adapters["snap"].revert_package.assert_called_once_with("firefox")

    sha = "b" * 64
    fp_id = repo.record_update_history("flatpak", "org.mozilla.firefox", "124", "125", "success", 0, "2026-12-25T00:00:00Z", "2026-12-25T00:01:00Z", metadata_json=json.dumps({"source_scope": "user", "prev_commit": sha}))
    orc.adapters["flatpak"].revert_to_commit = MagicMock(return_value=ExecutionResult(True, 0, "pinned"))
    res_fp = orc.revert_update(fp_id, dry_run=False)
    assert res_fp.success is True
    orc.adapters["flatpak"].revert_to_commit.assert_called_once_with("org.mozilla.firefox", sha, scope="user")

    apt_id = repo.record_update_history("apt", "curl", "8.5.0-1", "8.6.0-1", "success", 0, "2026-12-25T00:00:00Z", "2026-12-25T00:01:00Z")
    res_apt = orc.revert_update(apt_id, dry_run=False)
    assert res_apt.success is False and "8.5.0-1" in res_apt.stdout
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/unit/test_v090_health_and_revert.py -k "validates_snap_revert or orchestrator_revert" -v`
Expected: FAIL

- [ ] **Step 3: Implement helper actions, adapter hooks, and `Orchestrator.revert_update()`**
  - In `src/ulum/utils/helper.py`: add `_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40,64}$")`, implement `snap-revert` and `flatpak-system-update-commit` in both `resolve_helper_command()` and `map_command_to_helper_args()`.
  - In `SnapAdapter`: add `get_active_revision()` (parses `snap list <pkg>` revision column) and `revert_package()` (runs `["snap", "revert", package_id]` with `require_root=True`).
  - In `FlatpakAdapter`: add `get_active_commit()` (`flatpak info --show-commit --<scope> <ref>`) and `revert_to_commit()` (validates `_COMMIT_SHA_RE`; uses `require_root=True` for `system` or `_run_user_flatpak` for `user`).
  - In `Orchestrator.execute_updates()`: capture `baseline = capture_system_baseline()` before updates (when `not dry_run`), capture `prev_revision` / `prev_commit` per target into `metadata_json`, and compute `self._last_health_diff = compute_health_diff(baseline, capture_system_baseline())` afterward.
  - Implement `Orchestrator.revert_update(history_id: int, dry_run: bool = False) -> ExecutionResult`:
    - Missing record or non-`success` update → clear error `ExecutionResult(False, 1, ...)`.
    - `snap` → `dry_run` preview or `revert_package()`.
    - `flatpak` → requires `prev_commit` in `metadata_json`; `dry_run` preview or `revert_to_commit()`.
    - `apt` → never force-downgrades automatically; checks `/var/cache/apt/archives/<pkg>_<prev>*` and `KernelCleaner.detect_snapshot_tool()` (including Timeshift/Snapper restore guidance if present), returning `ExecutionResult(False, 0, stdout=advisory_text, error_summary="Manual APT downgrade required")`.
    - Record revert attempt in `operation_history` (`operation_type="revert"`).

- [ ] **Step 4: Run tests to confirm pass**

Run: `pytest tests/unit/test_v090_health_and_revert.py tests/unit/test_process_and_helper.py tests/unit/test_adapters.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ulum/utils/helper.py src/ulum/adapters/snap.py src/ulum/adapters/flatpak.py src/ulum/core/orchestrator.py tests/unit/test_v090_health_and_revert.py
git commit -m "feat: add snap/flatpak revert support, helper actions, and health diff tracking"
```

---

### Task 10: CLI `ulum revert`, Versioned History Table & GUI History Revert / Health-Diff Alert

**Files:**
- Modify: `src/ulum/cli/app.py`
- Modify: `src/ulum/cli/display.py`
- Modify: `src/ulum/gui/models.py`
- Modify: `src/ulum/gui/window.py`
- Test: `tests/unit/test_v090_health_and_revert.py`

**Interfaces:**
- Consumes: `Orchestrator.revert_update()`, `Orchestrator._last_health_diff` (Task 9).
- Produces:
  - CLI command `ulum revert <history-id> [--dry-run] [--yes]`.
  - `print_history_table()` keeps `ID` and adds `Versions` (`prev → new` when `kind == "update"` and versions are present).
  - `HistoryItem` adds `version_transition: str = "-"` and `can_revert: bool = False`.

- [ ] **Step 1: Write failing tests**

```python
from typer.testing import CliRunner
from unittest.mock import patch
from ulum.cli.app import app
from ulum.core.models import ExecutionResult

def test_cli_revert_command_invokes_orchestrator():
    runner = CliRunner()
    with patch("ulum.cli.app.get_orchestrator") as mock_orc:
        mock_orc.return_value.revert_update.return_value = ExecutionResult(True, 0, "Reverted snap firefox")
        res = runner.invoke(app, ["revert", "7", "--yes"])
    assert res.exit_code == 0
    mock_orc.return_value.revert_update.assert_called_once_with(7, dry_run=False)
    assert "Reverted" in res.stdout

def test_print_history_table_shows_id_and_version_transition(capsys):
    from ulum.cli.display import print_history_table
    print_history_table([{"id": 3, "source": "apt", "package_id": "curl", "previous_version": "8.5", "new_version": "8.6", "status": "success", "started_at": "2026-12-25T01:00:00"}])
    out = capsys.readouterr().out
    assert "8.5" in out and "8.6" in out
```

- [ ] **Step 2: Run tests to verify failure**

Run: `pytest tests/unit/test_v090_health_and_revert.py -k "cli_revert or print_history_table" -v`
Expected: FAIL

- [ ] **Step 3: Implement CLI & GUI surfacing**
  - Add `@app.command("revert")` to `src/ulum/cli/app.py` with `history_id: int`, `--dry-run`, `--yes` options; prompt unless `--yes` or `--dry-run`.
  - Print health-diff warning after `update_cmd()` when `orc._last_health_diff` has `has_regression == True`.
  - Update `print_history_table()` in `src/ulum/cli/display.py` to include `ID` and `Version` (`prev → new` when present).
  - Add `version_transition: str = "-"` and `can_revert: bool = False` to `HistoryItem` in `src/ulum/gui/models.py`.
  - In `src/ulum/gui/window.py`: add `Versions` column and **Revert Selected** button to History view (enabled only when selected **Updates Only** row has `can_revert=True`, confirmed with `show_confirm_dialog`), and show an alert dialog/toast if post-update `_last_health_diff` detects new failed systemd units.

- [ ] **Step 4: Run tests to confirm pass**

Run: `pytest tests/unit/test_v090_health_and_revert.py tests/unit/test_gui.py tests/integration/test_cli.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ulum/cli/app.py src/ulum/cli/display.py src/ulum/gui/models.py src/ulum/gui/window.py tests/unit/test_v090_health_and_revert.py
git commit -m "feat: add ulum revert command, versioned history view, and health-diff alerts"
```

---

### Task 10b: Blast-Radius Badges, `unattended-upgrades`/`mintupdate` Coexistence & Fixture Contract Tests

**Files:**
- Modify: `src/ulum/core/preflight.py` (`classify_blast_radius(package_id)`, `detect_auto_updaters()`)
- Modify: `src/ulum/doctor/health.py` (report coexistence status in Diagnostics)
- Modify: `src/ulum/cli/display.py`, `src/ulum/gui/window.py` (show risk badge on high-blast-radius packages)
- Create: `tests/fixtures/` (anonymized Ubuntu 24.04 / Mint 22 `apt`, `flatpak`, `snap` CLI outputs)
- Create: `tests/unit/test_v090_contract_fixtures.py`

- [ ] **Step 1: Write failing tests** for `classify_blast_radius()` (`linux-image-*`, `libc6`, `systemd`, `mesa*`, `nvidia-*`, `pipewire`, `network-manager`, `xorg`/`wayland` → risk badge), `detect_auto_updaters()` detecting active `unattended-upgrades` / `apt-daily-upgrade.timer` / `mintupdate`, and parser assertions against anonymized CLI fixture files.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement helpers, show coexistence advisory in Diagnostics/Home, surface risk badge in CLI/GUI Updates, and commit fixture snapshots.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_v090_preflight.py tests/unit/test_v090_contract_fixtures.py tests/unit/test_doctor.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add blast-radius badges, auto-updater coexistence detection, and fixture contract tests"`).

---

## Phase 5 — Documentation, Release Verification & Packaging

### Task 11: Bump Version to `0.9.0`, Sync Mandatory Docs & Verify Full Suite

**Files:**
- Modify: `pyproject.toml`
- Modify: `src/ulum/__init__.py`
- Modify: `README.md`
- Modify: `Universal Linux Update Manager.md`
- Modify: `CHANGELOG.md`

- [ ] **Step 1: Bump version strings to `0.9.0`** in `pyproject.toml` and `src/ulum/__init__.py`.
- [ ] **Step 2: Update mandatory docs per `AGENTS.md`:**
  - `README.md`: badges/quickstart `.deb` filename (`ulum_0.9.0_all.deb`), new Key Features bullets (phased/kept-back transparency, real pre-flight guards, health diff & Snap/Flatpak revert, `apt-mark` preservation), CLI Reference count (**21** commands, add `ulum revert`, `--skip-running` on `ulum update`), Desktop GUI updates, and exact pytest pass count from Step 3.
  - `Universal Linux Update Manager.md`: update Document version/Status, Section 7 (new §7.24 for v0.9.0), Section 8 CLI table, and Section 13 Schema v5 notes.
  - `CHANGELOG.md`: add `## [0.9.0] - <date>` entry summarizing Phases 1–4.
- [ ] **Step 3: Run full test suite & build `.deb`**

Run: `source .venv/bin/activate && pytest -v && ./scripts/build_deb.sh`
Expected: All tests pass (0 failures; use `xvfb-run -a pytest -v` if running headless), and `dist/ulum_0.9.0_all.deb` builds cleanly.
- [ ] **Step 4: Inspect `git status` and `git diff --stat` and commit**

```bash
git add pyproject.toml src/ulum/__init__.py README.md "Universal Linux Update Manager.md" CHANGELOG.md
git commit -m "chore: release v0.9.0 with trust, visibility, and safety enhancements"
```
