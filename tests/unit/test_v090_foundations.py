"""Tests for ULUM v0.9.0 Phase 1 foundations (Tasks 1–4)."""
import logging
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from ulum.adapters.apt import AptAdapter
from ulum.doctor.health import SystemDoctor
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command
from ulum.utils.logging import setup_logger


@pytest.fixture(autouse=True)
def _restore_ulum_logger_state():
    """Preserve global 'ulum' logger level and handlers across tests."""
    lg = logging.getLogger("ulum")
    saved_level = lg.level
    saved_handlers = list(lg.handlers)
    yield
    lg.setLevel(saved_level)
    for h in list(lg.handlers):
        if h not in saved_handlers:
            lg.removeHandler(h)
            try:
                h.close()
            except OSError:
                pass
    for h in saved_handlers:
        if h not in lg.handlers:
            lg.addHandler(h)


def test_deb_control_recommends_dpkg_repack():
    text = Path("scripts/build_deb.sh").read_text(encoding="utf-8")
    assert "Recommends: dpkg-repack" in text


def test_setup_logger_respects_config_log_level_and_debug_override(monkeypatch, tmp_path):
    monkeypatch.delenv("ULUM_DEBUG", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    lg = setup_logger(level_name="WARNING")
    assert lg.level == 30  # logging.WARNING
    lg_dbg = setup_logger(debug=True, level_name="ERROR")
    assert lg_dbg.level == 10  # logging.DEBUG
    # Resets cleanly when called again without debug
    lg_info = setup_logger(debug=False, level_name="INFO")
    assert lg_info.level == 20  # logging.INFO


def test_setup_logger_reads_load_config_and_falls_back_on_unknown(monkeypatch, tmp_path):
    monkeypatch.delenv("ULUM_DEBUG", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mock_cfg = type("C", (), {"log_level": "ERROR"})()
    with patch("ulum.core.config.load_config", return_value=mock_cfg):
        lg = setup_logger()
    assert lg.level == logging.ERROR

    # Unknown level name falls back to INFO
    lg_bad = setup_logger(level_name="VERBOSE_BOGUS")
    assert lg_bad.level == logging.INFO

    # ULUM_DEBUG=1 overrides config and level_name
    monkeypatch.setenv("ULUM_DEBUG", "1")
    lg_env = setup_logger(level_name="ERROR")
    assert lg_env.level == logging.DEBUG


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


def test_helper_allows_apt_mark_auto_and_rejects_bad_tokens():
    cmd, _env, err = resolve_helper_command(["apt-mark-auto", "libssl3", "libc6:i386"])
    assert err == "" and cmd == ["apt-mark", "auto", "libssl3", "libc6:i386"]
    assert map_command_to_helper_args(["apt-mark", "auto", "libssl3"]) == ["apt-mark-auto", "libssl3"]
    bad_cmd, _env, bad_err = resolve_helper_command(["apt-mark-auto", "--force"])
    assert bad_cmd is None and bad_err
    empty_cmd, _env, empty_err = resolve_helper_command(["apt-mark-auto"])
    assert empty_cmd is None and empty_err
    assert map_command_to_helper_args(["apt-mark", "auto"]) is None
    assert map_command_to_helper_args(["apt-mark", "auto", "--force"]) is None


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
    calls = []

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libssl3\n", stderr="")
        if cmd[:2] == ["apt-get", "install"]:
            return subprocess.CompletedProcess(cmd, 100, stdout="", stderr="broken deps")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run):
        res = AptAdapter().execute_update(targets=["libssl3"])
    assert res.success is False and res.exit_code == 100
    assert not any(c[:2] == ["apt-mark", "auto"] for c in calls)


def test_apt_get_auto_installed_packages_handles_arch_and_failures():
    def fake_run_amd64(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="libssl3\nlibc6:i386\nlibfoo:amd64\nlibbar:i386\n", stderr=""
            )
        if cmd == ["dpkg", "--print-architecture"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="amd64\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run_amd64):
        matched = AptAdapter().get_auto_installed_packages(
            ["libssl3:amd64", "libssl3:i386", "libc6:i386", "libc6:amd64", "libfoo", "libbar", "curl"]
        )
    assert matched == ["libssl3:amd64", "libc6:i386", "libfoo"]

    # Unqualified native target aliases only native arch, never foreign arch (libfoo:i386)
    def fake_run_foreign_only(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libfoo:i386\nlibssl3\n", stderr="")
        if cmd == ["dpkg", "--print-architecture"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="amd64\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run_foreign_only):
        assert AptAdapter().get_auto_installed_packages(["libfoo", "libssl3:i386"]) == []

    # Qualified native target matches unqualified showauto, and vice versa
    def fake_run_native_alias(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libfoo\nlibbaz:amd64\n", stderr="")
        if cmd == ["dpkg", "--print-architecture"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="amd64\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run_native_alias):
        assert AptAdapter().get_auto_installed_packages(["libfoo:amd64", "libbaz"]) == ["libfoo:amd64", "libbaz"]

    # When dpkg --print-architecture is unavailable/fails, fall back to exact match only
    def fake_run_no_arch(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libfoo\nlibbar:amd64\nlibbaz:i386\n", stderr="")
        if cmd == ["dpkg", "--print-architecture"]:
            raise FileNotFoundError("dpkg")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run_no_arch):
        assert AptAdapter().get_auto_installed_packages(["libfoo", "libfoo:amd64", "libbar", "libbaz"]) == ["libfoo"]

    with patch("ulum.adapters.apt.run_cmd", side_effect=FileNotFoundError("apt-mark")):
        assert AptAdapter().get_auto_installed_packages(["libssl3"]) == []


def test_apt_execute_update_does_not_fail_if_auto_restore_fails():
    def fake_run(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libssl3\n", stderr="")
        if cmd[:2] == ["apt-mark", "auto"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="apt-mark error")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run):
        res = AptAdapter().execute_update(targets=["libssl3"])
    assert res.success is True and res.exit_code == 0


# --- Task 3: Schema v5 Migration, Version History Metadata & Dead Writer Wiring ---


def test_schema_v5_adds_metadata_and_deferral_columns(tmp_path):
    from ulum.db.database import init_db
    from ulum.db.migrations import CURRENT_SCHEMA_VERSION

    conn = init_db(tmp_path / "test.db")
    assert CURRENT_SCHEMA_VERSION == 5
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    assert ver == 5
    uh_cols = {r[1] for r in conn.execute("PRAGMA table_info(update_history)").fetchall()}
    up_cols = {r[1] for r in conn.execute("PRAGMA table_info(updates)").fetchall()}
    assert "metadata_json" in uh_cols
    assert {"update_status", "deferral_note"}.issubset(up_cols)
    conn.close()


def test_schema_v5_migration_upgrades_v4_idempotently(tmp_path):
    import sqlite3
    from ulum.db.migrations import CURRENT_SCHEMA_VERSION, run_migrations

    db_path = tmp_path / "v4.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE update_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            package_id TEXT NOT NULL,
            previous_version TEXT,
            new_version TEXT,
            status TEXT NOT NULL,
            exit_code INTEGER,
            started_at TEXT NOT NULL,
            finished_at TEXT NOT NULL,
            error_summary TEXT
        );
        CREATE TABLE updates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            source_scope TEXT NOT NULL DEFAULT 'system',
            package_id TEXT NOT NULL,
            current_version TEXT NOT NULL,
            available_version TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            details TEXT,
            urgency TEXT NOT NULL DEFAULT 'Unknown',
            download_size_bytes INTEGER DEFAULT NULL,
            UNIQUE(source, source_scope, package_id)
        );
        PRAGMA user_version = 4;
    """)
    run_migrations(conn)
    assert CURRENT_SCHEMA_VERSION == 5
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    uh_cols = {r[1] for r in conn.execute("PRAGMA table_info(update_history)").fetchall()}
    up_cols = {r[1] for r in conn.execute("PRAGMA table_info(updates)").fetchall()}
    assert "metadata_json" in uh_cols
    assert {"update_status", "deferral_note"}.issubset(up_cols)
    # Second run is a clean no-op
    run_migrations(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    conn.close()


def test_orchestrator_records_previous_and_new_versions_in_update_history(tmp_path):
    import json
    from unittest.mock import MagicMock
    from ulum.core.config import UlumConfig
    from ulum.core.models import ApplicationRecord, ExecutionResult, ScopeType, SourceType, UpdateRecord
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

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
    meta = json.loads(hist[0]["metadata_json"])
    assert meta["source_scope"] == "system"
    fetched = repo.get_update_history_by_id(hist[0]["id"])
    assert fetched is not None and fetched["package_id"] == "curl"
    assert json.loads(fetched["metadata_json"])["source_scope"] == "system"
    assert repo.get_update_history_by_id(999999) is None
    conn.close()


def test_orchestrator_bulk_update_records_versions_and_metadata(tmp_path):
    import json
    from unittest.mock import MagicMock
    from ulum.core.config import UlumConfig
    from ulum.core.models import ApplicationRecord, ExecutionResult, ScopeType, SourceType, UpdateRecord
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "bulk.db")
    repo = Repository(conn)
    app1 = ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.example.App", "App", "1.0.0")
    app2 = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.Excluded", "Excl", "2.0.0")
    repo.save_applications([app1, app2])
    repo.save_updates([
        UpdateRecord(app1, "1.1.0", urgency="Feature"),
        UpdateRecord(app2, "2.1.0", urgency="Feature"),
    ])
    orc = Orchestrator(
        repo,
        UlumConfig(enabled_adapters=["flatpak"], excluded_packages=["flatpak:org.example.Excluded"]),
    )
    orc.adapters["flatpak"].is_available = MagicMock(return_value=True)
    orc.adapters["flatpak"].execute_update = MagicMock(return_value=ExecutionResult(True, 0, "done"))
    orc.execute_updates(source="flatpak")
    hist = repo.get_update_history(limit=10)
    assert len(hist) == 1
    assert hist[0]["package_id"] == "org.example.App"
    assert hist[0]["previous_version"] == "1.0.0"
    assert hist[0]["new_version"] == "1.1.0"
    assert json.loads(hist[0]["metadata_json"])["source_scope"] == "user"
    conn.close()


def test_repo_get_updates_excludes_deferred_by_default(tmp_path):
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "test.db")
    repo = Repository(conn)
    app1 = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.5.0")
    app2 = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "mesa", "mesa", "24.0")
    repo.save_updates([
        UpdateRecord(app1, "8.6.0", update_status="available"),
        UpdateRecord(app2, "24.1", update_status="phased", deferral_note="phased 20%"),
    ])
    avail = repo.get_updates()
    assert [u["package_id"] for u in avail] == ["curl"]
    assert avail[0]["update_status"] == "available"
    all_upds = repo.get_updates(include_deferred=True)
    assert {u["package_id"] for u in all_upds} == {"curl", "mesa"}
    mesa = next(u for u in all_upds if u["package_id"] == "mesa")
    assert mesa["update_status"] == "phased"
    assert mesa["deferral_note"] == "phased 20%"
    conn.close()


def test_repo_record_download_estimate_and_orchestrator_wiring(tmp_path):
    from unittest.mock import MagicMock
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "dl.db")
    repo = Repository(conn)
    est_id = repo.record_download_estimate(source="apt", estimated_bytes=2048, scan_id="scan-1", ttl_seconds=600)
    assert isinstance(est_id, int) and est_id > 0
    row = conn.execute("SELECT * FROM download_estimates WHERE id = ?", (est_id,)).fetchone()
    assert row["source"] == "apt"
    assert row["estimated_bytes"] == 2048
    assert row["scan_id"] == "scan-1"
    assert row["status"] == "valid"
    assert row["expires_at"] > row["estimated_at"]

    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt"]))
    orc.adapters["apt"].is_available = MagicMock(return_value=True)
    orc.adapters["apt"].get_download_size = MagicMock(return_value=4096)
    summary = orc._compute_download_summary({"apt": orc.adapters["apt"]}, use_cached=True)
    assert summary["total_bytes"] == 4096
    rows = conn.execute("SELECT source, estimated_bytes FROM download_estimates ORDER BY id DESC").fetchall()
    assert rows[0]["source"] == "apt" and rows[0]["estimated_bytes"] == 4096

    # Logging failure must never break _compute_download_summary
    with patch.object(repo, "record_download_estimate", side_effect=RuntimeError("db locked")):
        summary2 = orc._compute_download_summary({"apt": orc.adapters["apt"]}, use_cached=True)
    assert summary2["total_bytes"] == 4096
    conn.close()


def test_cli_wires_v2_audit_writers(tmp_path):
    from typer.testing import CliRunner
    from ulum.cli.app import app
    from ulum.core.models import ExecutionResult
    from ulum.db.database import init_db
    from ulum.db.repository import Repository
    from ulum.doctor.health import DoctorReport, HealthCheckResult

    conn = init_db(tmp_path / "cli_audit.db")
    repo = Repository(conn)
    orc_stub = type("O", (), {"repo": repo})()
    runner = CliRunner()

    # 1. record_repo_fix after AptRepoDoctor.fix_all_broken
    report = DoctorReport(
        timestamp="2026-12-25T00:00:00+00:00",
        overall_status="healthy",
        exit_code=0,
        failing_checks=[],
        checks=[HealthCheckResult(name="distro", title="Distro", status="ok", message="ok")],
    )
    with patch("ulum.doctor.health.SystemDoctor.run_all_checks", return_value=report), \
         patch("ulum.cli.app.get_orchestrator", return_value=orc_stub), \
         patch("ulum.cli.app.AptRepoDoctor.fix_all_broken", return_value={
             "found_count": 1,
             "disabled_count": 1,
             "disabled_entries": [{
                 "file": "/etc/apt/sources.list.d/bad.list",
                 "line_number": 2,
                 "line_content": "deb http://bad noble main",
                 "reason": "404 Not Found",
                 "backup_path": "/etc/apt/sources.list.d/bad.list.ulum-backup-1",
             }],
             "errors": [],
             "success": True,
         }):
        res = runner.invoke(app, ["doctor", "--fix-repos"])
    assert res.exit_code == 0, res.output
    fixes = repo.get_repo_fixes()
    assert len(fixes) == 1 and fixes[0]["file_path"] == "/etc/apt/sources.list.d/bad.list"

    # 2. record_kernel_clean after KernelCleaner.execute_cleanup
    kernel_plan = {
        "running_kernel": "6.8.0-50-generic",
        "kept_kernels": ["6.8.0-50-generic", "6.8.0-49-generic"],
        "removable_kernels": ["6.8.0-40-generic"],
        "packages_to_remove": ["linux-image-6.8.0-40-generic"],
        "estimated_freed_bytes": 123456,
        "formatted_freed": "120.6 KB",
        "snapshot_tool": "timeshift",
        "snapshot_recommended": True,
        "dkms_warnings": [],
        "is_safe": True,
    }
    with patch("ulum.cli.app.get_orchestrator", return_value=orc_stub), \
         patch("ulum.cli.app.KernelCleaner.plan_cleanup", return_value=kernel_plan), \
         patch("ulum.cli.app.KernelCleaner.execute_cleanup", return_value=ExecutionResult(True, 0, "ok")):
        res = runner.invoke(app, ["cleanup", "--kernels", "--yes"])
    assert res.exit_code == 0, res.output
    kc_rows = conn.execute("SELECT * FROM kernel_cleans").fetchall()
    assert len(kc_rows) == 1 and kc_rows[0]["kernel_release"] == "6.8.0-40-generic"
    assert kc_rows[0]["actual_freed_bytes"] == 123456

    # 3. record_appimage_integration after integrate_appimage and integrate_all_unintegrated
    ai_bin = tmp_path / "MyApp.AppImage"
    ai_bin.write_text("", encoding="utf-8")
    desktop_file = tmp_path / "MyApp.desktop"
    with patch("ulum.cli.app.get_orchestrator", return_value=orc_stub), \
         patch("ulum.cli.app.AppImageAdapter.integrate_appimage", return_value=(True, "Integrated", desktop_file)):
        res = runner.invoke(app, ["integrate", str(ai_bin)])
    assert res.exit_code == 0, res.output
    with patch("ulum.cli.app.get_orchestrator", return_value=orc_stub), \
         patch("ulum.cli.app.AppImageAdapter.integrate_all_unintegrated", return_value=[{
             "path": str(ai_bin),
             "name": "MyApp.AppImage",
             "success": True,
             "message": "Integrated",
             "desktop_file": str(desktop_file),
         }]):
        res = runner.invoke(app, ["integrate", "--all"])
    assert res.exit_code == 0, res.output
    ai_rows = conn.execute("SELECT * FROM appimage_integrations").fetchall()
    assert len(ai_rows) == 2

    # 4. record_self_update after apply_update and rollback_to_package
    deb = tmp_path / "ulum_0.8.0_all.deb"
    deb.write_text("", encoding="utf-8")
    with patch("ulum.cli.app.get_orchestrator", return_value=orc_stub), \
         patch("ulum.cli.app.SelfUpdater.list_rollback_packages", return_value=[deb]), \
         patch("ulum.cli.app.SelfUpdater.rollback_to_package", return_value=ExecutionResult(True, 0, "ok")):
        res = runner.invoke(app, ["self-update", "--rollback", "--yes"])
    assert res.exit_code == 0, res.output
    with patch("ulum.cli.app.get_orchestrator", return_value=orc_stub), \
         patch("ulum.cli.app.load_config", return_value=type("C", (), {"update_channel": "stable"})()), \
         patch("ulum.cli.app.SelfUpdater.check_latest_release", return_value={
             "success": True,
             "current_version": "0.8.1",
             "latest_version": "0.9.0",
             "tag_name": "v0.9.0",
             "update_available": True,
             "download_url": "https://github.com/example/ulum.deb",
             "deb_filename": "ulum_0.9.0_all.deb",
             "sha256": "a" * 64,
             "release_url": "https://github.com/example/releases/v0.9.0",
         }), \
         patch("ulum.cli.app.SelfUpdater.apply_update", return_value=ExecutionResult(True, 0, "ok")):
        res = runner.invoke(app, ["self-update", "--yes"])
    assert res.exit_code == 0, res.output
    su_rows = conn.execute("SELECT * FROM self_updates ORDER BY id ASC").fetchall()
    assert len(su_rows) == 2
    assert su_rows[0]["status"] == "rollback_success"
    assert su_rows[1]["to_version"] == "0.9.0" and su_rows[1]["verified"] == 1

    # Guard: DB writer failure must not break CLI success exit code
    with patch("ulum.cli.app.get_orchestrator", side_effect=RuntimeError("db down")), \
         patch("ulum.cli.app.AppImageAdapter.integrate_appimage", return_value=(True, "Integrated", desktop_file)):
        res = runner.invoke(app, ["integrate", str(ai_bin)])
    assert res.exit_code == 0, res.output
    conn.close()


def test_self_update_records_unverified_on_non_checksum_failures(tmp_path):
    from typer.testing import CliRunner
    from ulum.cli.app import app
    from ulum.core.models import ExecutionResult
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "su_fail.db")
    repo = Repository(conn)
    orc_stub = type("O", (), {"repo": repo})()
    runner = CliRunner()
    release_info = {
        "success": True,
        "current_version": "0.8.1",
        "latest_version": "0.9.0",
        "tag_name": "v0.9.0",
        "update_available": True,
        "download_url": "https://github.com/example/ulum.deb",
        "deb_filename": "ulum_0.9.0_all.deb",
        "sha256": "a" * 64,
        "release_url": "https://github.com/example/releases/v0.9.0",
    }
    for err_summary in ("Untrusted download URL", "Package integrity re-check failed"):
        with patch("ulum.cli.app.get_orchestrator", return_value=orc_stub), \
             patch("ulum.cli.app.load_config", return_value=type("C", (), {"update_channel": "stable"})()), \
             patch("ulum.cli.app.SelfUpdater.check_latest_release", return_value=release_info), \
             patch(
                 "ulum.cli.app.SelfUpdater.apply_update",
                 return_value=ExecutionResult(False, 1, stderr=err_summary, error_summary=err_summary),
             ):
            res = runner.invoke(app, ["self-update", "--yes"])
        assert res.exit_code == 1
    rows = conn.execute("SELECT status, verified, error_summary FROM self_updates ORDER BY id ASC").fetchall()
    assert len(rows) == 2
    assert all(r["status"] == "failed" and r["verified"] == 0 for r in rows)
    conn.close()


def test_orchestrator_bulk_live_fallback_does_not_leak_stale_cross_scope_rows(tmp_path):
    import datetime
    import json
    from unittest.mock import MagicMock
    from ulum.core.config import UlumConfig
    from ulum.core.models import ApplicationRecord, ExecutionResult, ScopeType, SourceType, UpdateRecord
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "stale_scope.db")
    repo = Repository(conn)
    stale_sys_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.App", "App", "1.0.0")
    repo.save_applications([stale_sys_app])
    repo.save_updates([UpdateRecord(stale_sys_app, "1.1.0", urgency="Feature")])
    # Force stale cache (> 1 hour ago)
    stale_ts = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)).isoformat()
    repo.set_setting("last_check_at", stale_ts)

    live_user_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.example.App", "App", "2.0.0")
    orc = Orchestrator(
        repo,
        UlumConfig(enabled_adapters=["flatpak"], excluded_packages=["flatpak:org.example.Other"]),
    )
    orc.adapters["flatpak"].is_available = MagicMock(return_value=True)
    orc.adapters["flatpak"].check_updates = MagicMock(
        return_value=[UpdateRecord(live_user_app, "2.1.0", urgency="Security")]
    )
    orc.adapters["flatpak"].execute_update = MagicMock(return_value=ExecutionResult(True, 0, "done"))

    orc.execute_updates(source="flatpak")
    hist = repo.get_update_history(limit=10)
    assert len(hist) == 1
    assert hist[0]["package_id"] == "org.example.App"
    assert hist[0]["previous_version"] == "2.0.0"
    assert hist[0]["new_version"] == "2.1.0"
    meta = json.loads(hist[0]["metadata_json"])
    assert meta["source_scope"] == "user"
    assert meta["urgency"] == "Security"
    conn.close()


def test_orchestrator_stale_unfiltered_bulk_records_bulk_history(tmp_path):
    import datetime
    from unittest.mock import MagicMock
    from ulum.core.config import UlumConfig
    from ulum.core.models import ApplicationRecord, ExecutionResult, ScopeType, SourceType, UpdateRecord
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "stale_unfiltered_bulk.db")
    repo = Repository(conn)
    stale_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.5.0")
    repo.save_applications([stale_app])
    repo.save_updates([UpdateRecord(stale_app, "8.6.0", urgency="Security")])
    stale_ts = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)).isoformat()
    repo.set_setting("last_check_at", stale_ts)

    orc = Orchestrator(
        repo,
        UlumConfig(enabled_adapters=["apt"], excluded_packages=[]),
    )
    orc.adapters["apt"].is_available = MagicMock(return_value=True)
    orc.adapters["apt"].execute_update = MagicMock(return_value=ExecutionResult(True, 0, "done"))

    orc.execute_updates(source="apt")
    hist = repo.get_update_history(limit=10)
    assert len(hist) == 1
    assert hist[0]["package_id"] == "<bulk>"
    assert hist[0]["previous_version"] is None
    assert hist[0]["new_version"] is None
    assert hist[0]["status"] == "success"
    conn.close()


# --- Task 4: Wire config.require_confirmation for Routine Updates ---


def test_should_prompt_update_confirmation_rules():
    from ulum.core.orchestrator import should_prompt_update_confirmation

    assert should_prompt_update_confirmation(True, False, False) is True
    assert should_prompt_update_confirmation(False, False, False) is False
    assert should_prompt_update_confirmation(False, True, False) is True
    assert should_prompt_update_confirmation(True, True, True) is False
    assert should_prompt_update_confirmation(False, True, True) is False


def test_cli_update_honors_require_confirmation_and_critical_warning(tmp_path):
    from unittest.mock import MagicMock
    from typer.testing import CliRunner
    from ulum.cli.app import app
    from ulum.core.config import UlumConfig
    from ulum.core.models import ExecutionResult
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "cli_confirm.db")
    repo = Repository(conn)
    runner = CliRunner()

    def _make_orc(require_confirmation: bool, is_large: bool):
        orc = MagicMock()
        orc.repo = repo
        orc.config = UlumConfig(require_confirmation=require_confirmation)
        orc.get_update_download_summary.return_value = {
            "total_bytes": 2 * 1024**3 if is_large else 1024,
            "is_large_download": is_large,
            "formatted_size": "2.0 GB" if is_large else "1.0 KB",
        }
        orc.execute_updates.return_value = [("apt", ExecutionResult(True, 0, "ok"))]
        return orc

    # 1. require_confirmation=False, routine update -> skips Confirm.ask
    orc = _make_orc(require_confirmation=False, is_large=False)
    with patch("ulum.cli.app.get_orchestrator", return_value=orc), \
         patch("ulum.cli.app.Confirm.ask") as mock_ask:
        res = runner.invoke(app, ["update", "--all"])
    assert res.exit_code == 0, res.output
    mock_ask.assert_not_called()
    orc.execute_updates.assert_called_once()

    # 2. require_confirmation=False, single package -> skips Confirm.ask
    orc_pkg = _make_orc(require_confirmation=False, is_large=False)
    with patch("ulum.cli.app.get_orchestrator", return_value=orc_pkg), \
         patch("ulum.cli.app.Confirm.ask") as mock_ask:
        res = runner.invoke(app, ["update", "apt:curl"])
    assert res.exit_code == 0, res.output
    mock_ask.assert_not_called()
    orc_pkg.execute_updates.assert_called_once()

    # 3. require_confirmation=False, large download -> still prompts
    orc_large = _make_orc(require_confirmation=False, is_large=True)
    with patch("ulum.cli.app.get_orchestrator", return_value=orc_large), \
         patch("ulum.cli.app.Confirm.ask", return_value=False) as mock_ask:
        res = runner.invoke(app, ["update", "--all"])
    assert res.exit_code == 0, res.output
    mock_ask.assert_called_once()
    orc_large.execute_updates.assert_not_called()

    # 4. require_confirmation=False, large download, --yes -> skips Confirm.ask
    orc_yes = _make_orc(require_confirmation=False, is_large=True)
    with patch("ulum.cli.app.get_orchestrator", return_value=orc_yes), \
         patch("ulum.cli.app.Confirm.ask") as mock_ask:
        res = runner.invoke(app, ["update", "--all", "--yes"])
    assert res.exit_code == 0, res.output
    mock_ask.assert_not_called()
    orc_yes.execute_updates.assert_called_once()

    # 5. require_confirmation=True, routine update -> prompts
    orc_req = _make_orc(require_confirmation=True, is_large=False)
    with patch("ulum.cli.app.get_orchestrator", return_value=orc_req), \
         patch("ulum.cli.app.Confirm.ask", return_value=False) as mock_ask:
        res = runner.invoke(app, ["update", "--all"])
    assert res.exit_code == 0, res.output
    mock_ask.assert_called_once()
    orc_req.execute_updates.assert_not_called()
    conn.close()


def test_gui_update_handlers_honor_require_confirmation_and_safety_override(tmp_path, monkeypatch):
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    from ulum.core.models import ApplicationRecord, ExecutionResult, ScopeType, SourceType, UpdateRecord
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "gui_confirm.db"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    try:
        with patch.object(MainWindow, "_refresh_home_async"), patch.object(
            MainWindow, "_auto_check_updates_async"
        ):
            win = MainWindow()
    except Exception as e:
        pytest.skip(f"GTK4 display not available: {e}")

    try:
        conn = init_db(tmp_path / "gui_confirm.db")
        repo = Repository(conn)
        win.repo = repo
        win.orchestrator.repo = repo

        dialog_calls = []
        stream_calls = []
        monkeypatch.setattr(win, "run_in_background", lambda task, done: done(task(), None))
        monkeypatch.setattr(
            "ulum.gui.window.show_update_confirm_dialog",
            lambda _p, **kw: dialog_calls.append(kw["heading"]),
        )
        monkeypatch.setattr(
            win,
            "run_operation_stream",
            lambda label, task, _done: (
                stream_calls.append(label),
                task(lambda _l: None, type("E", (), {"is_set": lambda _s: False})()),
            ),
        )
        monkeypatch.setattr(win, "_sync_after_update", lambda r: r)
        monkeypatch.setattr(win, "_snapshot_preflight_tool", lambda: None)
        monkeypatch.setattr(
            win.orchestrator,
            "execute_updates",
            lambda **_kw: [("apt", ExecutionResult(True, 0, "ok"))],
        )

        # Routine security update: skips dialog when require_confirmation=False
        repo.save_updates([
            UpdateRecord(
                ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.5.0"),
                "8.6.0",
                urgency="Security",
                download_size_bytes=1024,
            )
        ])
        win.reload_updates_data(run_home_diagnostics=False)
        win.upd_store.get_item(0).selected = True
        win.config.require_confirmation = False

        for handler in (
            win.on_update_security_only_clicked,
            win.on_update_selected_clicked,
            win.on_update_all_clicked,
        ):
            dialog_calls.clear()
            stream_calls.clear()
            handler()
            assert dialog_calls == [], f"{handler.__name__} unexpectedly prompted"
            assert len(stream_calls) == 1, f"{handler.__name__} did not proceed"

        # Routine updates prompt when require_confirmation=True
        win.config.require_confirmation = True
        for handler in (
            win.on_update_security_only_clicked,
            win.on_update_selected_clicked,
            win.on_update_all_clicked,
        ):
            dialog_calls.clear()
            stream_calls.clear()
            handler()
            assert len(dialog_calls) == 1, f"{handler.__name__} did not prompt when required"
            assert stream_calls == []

        # Critical warning: kernel update still prompts when require_confirmation=False
        win.config.require_confirmation = False
        repo.save_updates([
            UpdateRecord(
                ApplicationRecord(
                    SourceType.APT,
                    ScopeType.SYSTEM,
                    "linux-image-6.8.0-55-generic",
                    "Linux Kernel",
                    "6.8.0-50",
                ),
                "6.8.0-55",
                urgency="Security",
                download_size_bytes=1024,
            )
        ])
        win.reload_updates_data(run_home_diagnostics=False)
        win.upd_store.get_item(0).selected = True
        for handler in (
            win.on_update_security_only_clicked,
            win.on_update_selected_clicked,
            win.on_update_all_clicked,
        ):
            dialog_calls.clear()
            stream_calls.clear()
            handler()
            assert len(dialog_calls) == 1, f"{handler.__name__} skipped prompt for kernel update"
            assert stream_calls == []

        # Critical warning: large download still prompts when require_confirmation=False
        repo.save_updates([
            UpdateRecord(
                ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "big-pkg", "big-pkg", "1.0"),
                "2.0",
                urgency="Security",
                download_size_bytes=2 * 1024 * 1024 * 1024,
            )
        ])
        win.reload_updates_data(run_home_diagnostics=False)
        win.upd_store.get_item(0).selected = True
        for handler in (
            win.on_update_security_only_clicked,
            win.on_update_selected_clicked,
            win.on_update_all_clicked,
        ):
            dialog_calls.clear()
            stream_calls.clear()
            handler()
            assert len(dialog_calls) == 1, f"{handler.__name__} skipped prompt for large download"
            assert stream_calls == []
        conn.close()
    finally:
        win.destroy()
