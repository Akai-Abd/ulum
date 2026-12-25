import hashlib
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from ulum.adapters.apt import AptAdapter
from ulum.adapters.flatpak import FlatpakAdapter
from ulum.adapters.snap import SnapAdapter
from ulum.cli.app import app
from ulum.core.models import (
    ApplicationRecord,
    ExecutionResult,
    RemovalPlan,
    ScopeType,
    SourceType,
    UpdateRecord,
)
from ulum.removal.leftovers import LeftoverScanner
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command
from ulum.utils.self_update import SelfUpdater

runner = CliRunner()


def test_item9_self_updater_handles_unwritable_rollback_dir(tmp_path, monkeypatch):
    rb_dir = tmp_path / "rollback"
    rb_dir.mkdir()
    monkeypatch.setattr(SelfUpdater, "get_rollback_dir", classmethod(lambda cls: rb_dir))
    monkeypatch.setattr("ulum.utils.self_update.os.access", lambda p, mode: False if Path(p) == rb_dir else True)

    fake_content = b"deb-bytes" * 200
    real_sha = hashlib.sha256(fake_content).hexdigest()
    mock_resp = MagicMock()
    mock_resp.read.side_effect = [fake_content, b""]
    mock_resp.__enter__.return_value = mock_resp

    mock_opener = MagicMock()
    mock_opener.open.return_value = mock_resp

    with patch("urllib.request.build_opener", return_value=mock_opener), \
         patch("ulum.utils.self_update.run_cmd", return_value=subprocess.CompletedProcess(["cmd"], 0, "ok", "")), \
         patch("subprocess.run", side_effect=AssertionError("dpkg-repack must not run when rollback_dir is unwritable")):
        res = SelfUpdater.apply_update(
            "https://github.com/Akai-Abd/ulum/releases/download/v9.9.9/ulum_9.9.9_all.deb",
            expected_sha256=real_sha,
            require_sha256=True,
        )
    assert res.success is True
    with patch("ulum.utils.self_update.run_cmd", return_value=subprocess.CompletedProcess(["dpkg-query"], 0, "install ok installed", "")), \
         patch("subprocess.run", side_effect=AssertionError("dpkg-repack must not run when rollback_dir is unwritable")):
        assert SelfUpdater.archive_current_package(rollback_dir=rb_dir) is None


def test_item10_helper_allows_only_strict_locks_and_repo_copies(tmp_path):
    # Stale lock allow-list
    lock = "/var/lib/dpkg/lock-frontend"
    assert resolve_helper_command(["rm-stale-lock", lock])[0] == ["rm", "-f", lock]
    assert map_command_to_helper_args(["rm", "-f", lock]) == ["rm-stale-lock", lock]
    assert resolve_helper_command(["rm-stale-lock", "/etc/passwd"])[0] is None
    assert map_command_to_helper_args(["rm", "-f", "/etc/passwd"]) is None

    # Repo copy allow-list (uses real file for src validation)
    src_file = tmp_path / "tmp_sources"
    src_file.write_text("deb http://example.com noble main\n", encoding="utf-8")
    target = "/etc/apt/sources.list.d/example.list"
    assert resolve_helper_command(["repo-copy", str(src_file), target])[0] == ["cp", str(src_file), target]
    assert map_command_to_helper_args(["cp", str(src_file), target]) == ["repo-copy", str(src_file), target]

    # Reject non-APT destination and symlinks
    assert resolve_helper_command(["repo-copy", str(src_file), "/etc/passwd"])[0] is None
    assert resolve_helper_command(["repo-copy", str(src_file), "/etc/apt/sources.list.d/../../etc/passwd"])[0] is None
    assert map_command_to_helper_args(["cp", str(src_file), "/etc/passwd"]) is None

    sym = tmp_path / "sym_src"
    os.symlink(src_file, sym)
    assert resolve_helper_command(["repo-copy", str(sym), target])[0] is None

    # Backup path next to APT source file is allowed
    backup = "/etc/apt/sources.list.d/example.list.ulum-backup-20261225-000000-123456"
    assert map_command_to_helper_args(["cp", target, backup]) == ["repo-copy", target, backup]


def test_item12_apt_execute_native_removal_sets_noninteractive(monkeypatch):
    seen_env = {}

    def fake_run_cmd(cmd, **kw):
        seen_env.update(kw.get("env") or {})
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr("ulum.adapters.apt.run_cmd", fake_run_cmd)
    plan = RemovalPlan(
        application=ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "nano", "nano", "7.0"),
        complete=True,
        native_command=["apt-get", "purge", "-y", "nano"],
        packages_to_remove=["nano"],
        dependencies_to_remove=[],
        cleanup_items=[],
        preserved_items=[],
    )
    res = AptAdapter().execute_native_removal(plan)
    assert res.success is True
    assert seen_env.get("DEBIAN_FRONTEND") == "noninteractive"
    assert seen_env.get("LC_ALL") == "C.UTF-8"


def test_item13_apt_and_leftovers_include_local_state_and_ignore_desktop_dirs(temp_db, tmp_path, monkeypatch):
    monkeypatch.setattr("ulum.adapters.apt.get_user_home", lambda: tmp_path)
    monkeypatch.setattr("ulum.removal.leftovers.get_user_home", lambda: tmp_path)
    monkeypatch.setattr("ulum.removal.safety.get_user_home", lambda: tmp_path)
    monkeypatch.setattr(
        "ulum.adapters.apt.run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""),
    )

    state_pkg = tmp_path / ".local" / "state" / "mytool"
    state_pkg.mkdir(parents=True)
    plan = AptAdapter().build_removal_plan(
        ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "mytool", "mytool", "1.0"),
        complete=True,
    )
    assert [c.path for c in plan.cleanup_items] == [state_pkg]
    assert plan.cleanup_items[0].candidate_type == "state"

    repo, _ = temp_db
    repo.save_applications([ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "bash", "bash", "5.2")])
    for generic in ("pipewire", "wireplumber", "xdg-desktop-portal", "gvfs"):
        (tmp_path / ".config" / generic).mkdir(parents=True)

    cands = LeftoverScanner(repo).scan_leftovers()
    paths = [str(c.path) for c in cands]
    assert str(state_pkg) in paths
    for generic in ("pipewire", "wireplumber", "xdg-desktop-portal", "gvfs"):
        assert str(tmp_path / ".config" / generic) not in paths


def test_item14_cli_cleanup_cache_label_clarifies_autoclean(tmp_path, monkeypatch):
    monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "c.db"))
    monkeypatch.setattr(
        "ulum.removal.system_cleanup.SystemCleaner.plan_cleanup",
        classmethod(
            lambda cls, include_orphans=True, include_cache=True: {
                "apt_orphans": [],
                "flatpak_unused": [],
                "snap_disabled": [],
                "apt_cache_bytes": 1024 * 1024,
                "apt_cache_formatted": "1.0 MB",
                "has_actions": True,
            }
        ),
    )
    res = runner.invoke(app, ["cleanup", "--cache", "--dry-run"])
    assert res.exit_code == 0
    assert "obsolete" in res.stdout.lower()
    assert "total" in res.stdout.lower()


def test_item15_gui_home_pills_case_insensitive_and_item11_async_stream_removal(temp_db, monkeypatch):
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.doctor.health import DoctorReport, HealthCheckResult
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    try:
        with patch.object(MainWindow, "_refresh_home_async"), patch.object(
            MainWindow, "_auto_check_updates_async"
        ):
            win = MainWindow()
    except Exception as e:
        pytest.skip(f"GTK4 display not available: {e}")

    try:
        repo, _ = temp_db
        win.repo = repo
        win.orchestrator.repo = repo
        repo.save_updates([
            UpdateRecord(ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "a", "a", "1"), "2", urgency="security"),
            UpdateRecord(ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "b", "b", "1"), "2", urgency="CRITICAL"),
        ])
        dummy_rep = DoctorReport(
            timestamp="2026-12-25T00:00:00+00:00",
            overall_status="healthy",
            exit_code=0,
            failing_checks=[],
            checks=[HealthCheckResult("boot_health", "Boot", "ok", "ok", {"free_mb": 500, "total_mb": 1000, "installed_kernels_count": 2, "booted_kernel": "6.8"})],
        )
        win.reload_home_data(doctor_rep=dummy_rep)
        assert win.btn_pill_sec.get_label() == "Security: 1"
        assert win.btn_pill_crit.get_label() == "Critical: 1"

        # Item 11: on_remove_clicked plans asynchronously and executes via run_operation_stream
        class DummyItem:
            qualified_id = "apt:nano"
            source_scope = "system"

        safe_plan = RemovalPlan(
            application=ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "nano", "nano", "7.0"),
            complete=True,
            native_command=["apt-get", "purge", "-y", "nano"],
            packages_to_remove=["nano"],
            dependencies_to_remove=[],
            cleanup_items=[],
            preserved_items=[],
            is_safe=True,
        )
        used_bg = []
        used_stream = []
        monkeypatch.setattr(win.inst_selection, "get_selected_item", lambda: DummyItem())
        monkeypatch.setattr(win.orchestrator, "plan_removal", lambda *a, **kw: (safe_plan.application, safe_plan))
        monkeypatch.setattr(win, "run_in_background", lambda task, done: used_bg.append(True) or done(task(), None))
        monkeypatch.setattr("ulum.gui.window.show_removal_confirm_dialog", lambda _p, _pl, on_confirm=None, on_confirm_plan=None: (on_confirm_plan(_pl) if on_confirm_plan else on_confirm()))
        monkeypatch.setattr(
            win,
            "run_operation_stream",
            lambda title, task, done: used_stream.append(title),
        )

        win.on_remove_clicked(complete=True)
        assert used_bg == [True]
        assert len(used_stream) == 1
        assert "nano" in used_stream[0]
    finally:
        win.destroy()


def test_item16_no_stale_v04_messages(tmp_path, monkeypatch):
    monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "u.db"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    res = runner.invoke(app, ["update", "--security-only", "--dry-run", "--yes"])
    assert "v0.4" not in res.stdout

    res_sha = SelfUpdater.apply_update(
        "https://github.com/Akai-Abd/ulum/releases/download/v9.9.9/ulum_9.9.9_all.deb",
        expected_sha256=None,
        require_sha256=True,
    )
    assert "v0.4" not in res_sha.stderr
    assert "SHA256 checksum is mandatory" in res_sha.stderr


def test_item17_snap_and_flatpak_runtime_warnings(monkeypatch):
    snap = SnapAdapter()
    core_plan = snap.build_removal_plan(
        ApplicationRecord(SourceType.SNAP, ScopeType.SYSTEM, "core24", "core24", "2026"),
        complete=True,
    )
    assert any("base" in w.lower() or "core" in w.lower() for w in core_plan.safety_warnings)
    assert all("unless purged" not in p.lower() for p in core_plan.preserved_items)

    fp = FlatpakAdapter()
    monkeypatch.setattr(
        "ulum.adapters.flatpak.run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, "org.gnome.Platform\tGNOME Platform\t\t51\tsystem\t11111111\n", ""
        ),
    )
    rt_plan = fp.build_removal_plan(
        ApplicationRecord(
            SourceType.FLATPAK,
            ScopeType.SYSTEM,
            "org.gnome.Platform//51",
            "GNOME Platform",
            "51",
            install_location="/var/lib/flatpak/runtime/org.gnome.Platform",
        ),
        complete=False,
    )
    assert any("runtime" in w.lower() for w in rt_plan.safety_warnings)


def test_item18_cli_single_target_update_skips_full_download_summary(tmp_path, monkeypatch):
    monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "u18.db"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))

    called = []
    monkeypatch.setattr(
        "ulum.core.orchestrator.Orchestrator.get_update_download_summary",
        lambda self, use_cached=False: called.append(use_cached) or {"total_bytes": 0, "is_large_download": False, "formatted_size": "0 B", "warning": None},
    )
    res = runner.invoke(app, ["update", "apt:curl", "--dry-run", "--yes"])
    assert res.exit_code == 0
    assert called == []
