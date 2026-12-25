import subprocess
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from ulum.adapters.apt import AptAdapter
from ulum.adapters.flatpak import FlatpakAdapter
from ulum.adapters.snap import SnapAdapter
from ulum.cli.app import app
from ulum.core.config import UlumConfig
from ulum.core.models import (
    ApplicationRecord,
    ExecutionResult,
    RemovalPlan,
    ScopeType,
    SourceType,
    UpdateRecord,
)
from ulum.core.orchestrator import Orchestrator
from ulum.removal.kernels import KernelCleaner
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command

runner = CliRunner()


def test_flatpak_complete_removal_avoids_delete_data_and_uses_noninteractive(tmp_path, monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    monkeypatch.setattr("ulum.adapters.flatpak.get_user_home", lambda: tmp_path)

    var_app = tmp_path / ".var" / "app" / "org.example.App"
    var_app.mkdir(parents=True)

    import ulum.adapters.flatpak as flatpak_module
    monkeypatch.setattr(
        flatpak_module,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, "org.example.App\tExample\t1.0\tstable\tsystem\t11111111\n", ""
        ),
    )

    target = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.App", "Example", "1.0")
    plan = adapter.build_removal_plan(target, complete=True)

    assert "--delete-data" not in plan.native_command
    assert "--noninteractive" in plan.native_command
    assert "--system" in plan.native_command
    assert [c.path for c in plan.cleanup_items] == [var_app]

    # Helper accepts --noninteractive and emits it
    helper_args = map_command_to_helper_args(plan.native_command)
    assert helper_args == ["flatpak-system-uninstall", "org.example.App"]
    cmd, _env, err = resolve_helper_command(helper_args)
    assert err == ""
    assert cmd == ["flatpak", "uninstall", "-y", "--noninteractive", "--system", "org.example.App"]


def test_flatpak_removal_disambiguates_multibranch_stable_ref(monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    import ulum.adapters.flatpak as flatpak_module
    monkeypatch.setattr(
        flatpak_module,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd,
            0,
            (
                "org.nickvision.tubeconverter\tParabolic\t2026.5\tstable\tsystem\t11111111\n"
                "org.nickvision.tubeconverter\tParabolic\t2026.5\tmaster\tsystem\t22222222\n"
            ),
            "",
        ),
    )

    stable = ApplicationRecord(
        SourceType.FLATPAK, ScopeType.SYSTEM, "org.nickvision.tubeconverter", "Parabolic", "2026.5"
    )
    plan = adapter.build_removal_plan(stable, complete=False)
    assert plan.native_command == [
        "flatpak", "uninstall", "-y", "--noninteractive", "--system", "org.nickvision.tubeconverter//stable"
    ]
    assert plan.packages_to_remove == ["org.nickvision.tubeconverter//stable"]


def test_flatpak_complete_removal_preserves_shared_data_when_other_branch_or_scope_installed(tmp_path, monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    monkeypatch.setattr("ulum.adapters.flatpak.get_user_home", lambda: tmp_path)

    var_app = tmp_path / ".var" / "app" / "org.nickvision.tubeconverter"
    var_app.mkdir(parents=True)

    import ulum.adapters.flatpak as flatpak_module
    # Both stable and master installed
    monkeypatch.setattr(
        flatpak_module,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd,
            0,
            (
                "org.nickvision.tubeconverter\tParabolic\t2026.5\tstable\tsystem\t11111111\n"
                "org.nickvision.tubeconverter\tParabolic\t2026.5\tmaster\tsystem\t22222222\n"
            ),
            "",
        ),
    )

    master = ApplicationRecord(
        SourceType.FLATPAK, ScopeType.SYSTEM, "org.nickvision.tubeconverter//master", "Parabolic", "2026.5"
    )
    plan_multi = adapter.build_removal_plan(master, complete=True)
    assert plan_multi.cleanup_items == []
    assert any(str(var_app) in p for p in plan_multi.preserved_items)
    assert any("shared" in w.lower() for w in plan_multi.safety_warnings)

    # Also protect when same ID exists across system and user scopes
    monkeypatch.setattr(
        flatpak_module,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd,
            0,
            (
                "org.nickvision.tubeconverter\tParabolic\t2026.5\tstable\tsystem\t11111111\n"
                "org.nickvision.tubeconverter\tParabolic\t2026.5\tstable\tuser\t22222222\n"
            ),
            "",
        ),
    )
    sys_only = ApplicationRecord(
        SourceType.FLATPAK, ScopeType.SYSTEM, "org.nickvision.tubeconverter", "Parabolic", "2026.5"
    )
    plan_dual_scope = adapter.build_removal_plan(sys_only, complete=True)
    assert plan_dual_scope.cleanup_items == []
    assert any(str(var_app) in p for p in plan_dual_scope.preserved_items)


def test_execute_updates_dry_run_does_not_record_history(temp_db, monkeypatch):
    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt"]))
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)

    orc.execute_updates(targets=["apt:curl"], dry_run=True)
    orc.execute_updates(dry_run=True)

    assert repo.get_update_history() == []
    assert repo.get_operation_history() == []


def test_kernel_cleaner_clean_system_is_safe_and_cli_exits_zero(tmp_path, monkeypatch):
    monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "k.db"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    only_running = [
        {"package": "linux-image-7.0.0-56-generic", "version": "7.0.0-56", "status": "install ok installed", "size_bytes": 1000},
    ]
    with patch.object(KernelCleaner, "get_running_kernel", return_value="7.0.0-56-generic"), \
         patch.object(KernelCleaner, "list_kernel_packages", return_value=only_running), \
         patch.object(KernelCleaner, "check_dkms_modules", return_value=[]):
        plan = KernelCleaner.plan_cleanup()
        assert plan["packages_to_remove"] == []
        assert plan["is_safe"] is True

        res = runner.invoke(app, ["cleanup", "--kernels"])
        assert res.exit_code == 0
        assert "No obsolete kernels found" in res.stdout


def test_apt_rdepends_ignores_indented_alts_deduplicates_and_uses_hard_depends(monkeypatch):
    adapter = AptAdapter()
    import ulum.adapters.apt as apt_module

    seen_cmds = []

    def mock_run_cmd(cmd, **kw):
        seen_cmds.append(cmd)
        stdout = (
            "curl\n"
            "Reverse Depends:\n"
            "  docker-desktop\n"
            "    curl:i386\n"
            "  yt-dlp\n"
            "    curl:i386\n"
            "  yt-dlp\n"
            "    curl:i386\n"
        )
        return subprocess.CompletedProcess(cmd, 0, stdout, "")

    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd)
    target = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.0")
    plan = adapter.build_removal_plan(target, complete=False)

    assert "--no-suggests" in seen_cmds[0]
    assert "--no-recommends" in seen_cmds[0]
    assert "--no-enhances" in seen_cmds[0]
    assert not plan.is_safe
    assert plan.safety_warnings == [
        "Warning: 2 installed package(s) depend on curl: docker-desktop, yt-dlp"
    ]

    deps = adapter.get_dependencies("curl")
    assert deps["rdepends"] == ["docker-desktop", "yt-dlp"]


def test_adapters_return_empty_removed_items_on_removal_failure(monkeypatch):
    fail_proc = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "boom")

    monkeypatch.setattr("ulum.adapters.apt.run_cmd", fail_proc)
    monkeypatch.setattr("ulum.adapters.flatpak.run_cmd", fail_proc)
    monkeypatch.setattr("ulum.adapters.snap.run_cmd", fail_proc)

    for adapter, src, pkg in (
        (AptAdapter(), SourceType.APT, "nano"),
        (FlatpakAdapter(), SourceType.FLATPAK, "org.example.App"),
        (SnapAdapter(), SourceType.SNAP, "vlc"),
    ):
        target = ApplicationRecord(src, ScopeType.SYSTEM, pkg, pkg, "1.0")
        plan = RemovalPlan(
            application=target,
            complete=True,
            native_command=["true"],
            packages_to_remove=[pkg],
            dependencies_to_remove=[],
            cleanup_items=[],
            preserved_items=[],
        )
        res = adapter.execute_native_removal(plan)
        assert res.success is False
        assert res.removed_items == []


def test_repository_and_orchestrator_scope_aware_removal(temp_db, monkeypatch):
    repo, _ = temp_db
    sys_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.Dual", "Dual", "1.0")
    usr_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.example.Dual", "Dual", "1.0")
    repo.save_applications([sys_app, usr_app])
    repo.save_updates([UpdateRecord(sys_app, "1.1"), UpdateRecord(usr_app, "1.2")])

    picked_user = repo.get_application_by_id("flatpak:org.example.Dual", scope="user")
    assert picked_user is not None and picked_user.source_scope == ScopeType.USER

    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["flatpak"]))
    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(
        "ulum.adapters.flatpak.run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd,
            0,
            (
                "org.example.Dual\tDual\t1.0\tstable\tsystem\t11111111\n"
                "org.example.Dual\tDual\t1.0\tstable\tuser\t22222222\n"
            ),
            "",
        ),
    )

    app_rec, plan = orc.plan_removal("flatpak:org.example.Dual", complete=False, scope="user")
    assert app_rec.source_scope == ScopeType.USER
    assert "--user" in plan.native_command

    monkeypatch.setattr(
        orc.adapters["flatpak"],
        "execute_native_removal",
        lambda p: ExecutionResult(success=True, exit_code=0, removed_items=p.packages_to_remove),
    )
    res = orc.execute_removal(plan, dry_run=False)
    assert res.success is True

    remaining_apps = repo.get_applications(source="flatpak")
    assert len(remaining_apps) == 1
    assert remaining_apps[0].source_scope == ScopeType.SYSTEM

    remaining_upds = repo.get_updates(source="flatpak")
    assert len(remaining_upds) == 1
    assert remaining_upds[0]["source_scope"] == "system"


def test_flatpak_complete_removal_explicit_stable_single_install_cleans_data(tmp_path, monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    monkeypatch.setattr("ulum.adapters.flatpak.get_user_home", lambda: tmp_path)

    var_app = tmp_path / ".var" / "app" / "org.example.App"
    var_app.mkdir(parents=True)

    import ulum.adapters.flatpak as flatpak_module
    monkeypatch.setattr(
        flatpak_module,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, "org.example.App\tExample\t1.0\tstable\tsystem\t11111111\n", ""
        ),
    )

    target = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.App//stable", "Example", "1.0")
    plan = adapter.build_removal_plan(target, complete=True)
    assert [c.path for c in plan.cleanup_items] == [var_app]
    assert plan.safety_warnings == []


def test_flatpak_complete_removal_preserves_data_when_list_installed_fails(tmp_path, monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    monkeypatch.setattr("ulum.adapters.flatpak.get_user_home", lambda: tmp_path)

    var_app = tmp_path / ".var" / "app" / "org.example.App"
    var_app.mkdir(parents=True)

    import ulum.adapters.flatpak as flatpak_module
    monkeypatch.setattr(
        flatpak_module,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "error: flatpak failed"),
    )

    target = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.App//master", "Example", "1.0")
    plan = adapter.build_removal_plan(target, complete=True)
    assert plan.cleanup_items == []
    assert any(str(var_app) in p for p in plan.preserved_items)
    assert any("could not verify" in w.lower() for w in plan.safety_warnings)


def test_helper_rejects_flatpak_delete_data():
    cmd, _env, err = resolve_helper_command(["flatpak-system-uninstall", "--delete-data", "org.example.App"])
    assert cmd is None
    assert err != ""
    assert map_command_to_helper_args(
        ["flatpak", "uninstall", "-y", "--noninteractive", "--system", "--delete-data", "org.example.App"]
    ) is None


def test_plan_removal_normalizes_and_validates_scope(temp_db, monkeypatch):
    import pytest

    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["flatpak"]))
    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(
        "ulum.adapters.flatpak.run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""),
    )

    app_rec, plan = orc.plan_removal("flatpak:org.example.New", complete=False, scope=" USER ")
    assert app_rec.source_scope == ScopeType.USER
    assert "--user" in plan.native_command

    with pytest.raises(ValueError, match="Invalid scope"):
        orc.plan_removal("flatpak:org.example.New", complete=False, scope="usr")


def test_cli_remove_supports_scope_option(temp_db, tmp_path, monkeypatch):
    monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "cli_scope.db"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))

    repo, _ = temp_db
    sys_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.Dual", "Dual", "1.0")
    usr_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.example.Dual", "Dual", "1.0")
    repo.save_applications([sys_app, usr_app])
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["flatpak"]))
    monkeypatch.setattr("ulum.cli.app.get_orchestrator", lambda: orc)
    monkeypatch.setattr(
        "ulum.adapters.flatpak.run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd,
            0,
            (
                "org.example.Dual\tDual\t1.0\tstable\tsystem\t11111111\n"
                "org.example.Dual\tDual\t1.0\tstable\tuser\t22222222\n"
            ),
            "",
        ),
    )

    res = runner.invoke(app, ["remove", "flatpak:org.example.Dual", "--scope", "user", "--dry-run"])
    assert res.exit_code == 0
    assert "--user" in res.stdout


def test_gui_on_remove_clicked_blocks_unsafe_and_wires_scope_and_updates_reload(monkeypatch):
    import pytest

    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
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
        class DummyItem:
            qualified_id = "flatpak:org.example.Dual"
            source_scope = "user"

        seen_plan_calls = []
        shown_errors = []
        exec_calls = []
        reloaded = []

        unsafe_plan = RemovalPlan(
            application=ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.example.Dual", "Dual", "1.0"),
            complete=True,
            native_command=["flatpak", "uninstall", "-y", "--noninteractive", "--user", "org.example.Dual"],
            packages_to_remove=["org.example.Dual"],
            dependencies_to_remove=[],
            cleanup_items=[],
            preserved_items=[],
            is_safe=False,
            safety_warnings=["Blocked by test rdep"],
        )

        monkeypatch.setattr(win.inst_selection, "get_selected_item", lambda: DummyItem())
        monkeypatch.setattr(
            win.orchestrator,
            "plan_removal",
            lambda qid, complete=False, scope=None: seen_plan_calls.append((qid, complete, scope)) or (unsafe_plan.application, unsafe_plan),
        )
        monkeypatch.setattr(win.orchestrator, "execute_removal", lambda *a, **kw: exec_calls.append(a))
        monkeypatch.setattr("ulum.gui.window.show_error_dialog", lambda _p, title, body: shown_errors.append((title, body)))
        monkeypatch.setattr(win, "run_in_background", lambda task, done: done(task(), None))

        win.on_remove_clicked(complete=True)
        assert seen_plan_calls == [("flatpak:org.example.Dual", True, "user")]
        assert exec_calls == []
        assert len(shown_errors) == 1 and "Blocked" in shown_errors[0][0]

        # Now test safe path calls run_operation_stream and reloads updates view
        safe_plan = RemovalPlan(
            application=unsafe_plan.application,
            complete=True,
            native_command=unsafe_plan.native_command,
            packages_to_remove=unsafe_plan.packages_to_remove,
            dependencies_to_remove=[],
            cleanup_items=[],
            preserved_items=[],
            is_safe=True,
        )
        monkeypatch.setattr(
            win.orchestrator,
            "plan_removal",
            lambda qid, complete=False, scope=None: (safe_plan.application, safe_plan),
        )
        monkeypatch.setattr(
            "ulum.gui.window.show_removal_confirm_dialog",
            lambda _p, _plan, on_confirm=None, on_confirm_plan=None: (
                on_confirm_plan(_plan) if on_confirm_plan else on_confirm()
            ),
        )
        monkeypatch.setattr(
            win,
            "run_operation_stream",
            lambda _title, _task, done: done(ExecutionResult(success=True, exit_code=0, removed_items=["org.example.Dual"]), None),
        )
        monkeypatch.setattr(win, "reload_installed_data", lambda: reloaded.append("installed"))
        monkeypatch.setattr(win, "reload_updates_data", lambda **kw: reloaded.append(("updates", kw)))
        monkeypatch.setattr(win, "reload_history_data", lambda: reloaded.append("history"))
        monkeypatch.setattr(win, "_refresh_home_async", lambda: reloaded.append("home"))
        monkeypatch.setattr(win, "toast", lambda _msg: None)

        win.on_remove_clicked(complete=True)
        assert ("updates", {"run_home_diagnostics": False}) in reloaded
        assert "installed" in reloaded and "history" in reloaded and "home" in reloaded
    finally:
        win.destroy()
