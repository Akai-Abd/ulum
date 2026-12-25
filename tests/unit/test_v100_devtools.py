"""Unit tests for v1.0.0 opt-in user-space developer toolchain adapters."""
import json
import subprocess
from unittest.mock import patch

import pytest

from ulum.core.config import UlumConfig
from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UrgencyLevel
from ulum.core.orchestrator import Orchestrator


def test_source_type_and_default_config_exclude_devtools():
    assert SourceType.PIPX.value == "pipx"
    assert SourceType.UV.value == "uv"
    assert SourceType.NPM.value == "npm"
    assert SourceType.CARGO.value == "cargo"

    cfg = UlumConfig()
    for tool in ("pipx", "uv", "npm", "cargo"):
        assert tool not in cfg.enabled_adapters


def test_devtools_is_available_fast_and_no_subprocess():
    from ulum.adapters.devtools import (
        CargoAdapter,
        NpmGlobalAdapter,
        PipxAdapter,
        UvToolAdapter,
    )

    for cls in (PipxAdapter, UvToolAdapter, NpmGlobalAdapter, CargoAdapter):
        adapter = cls()
        with (
            patch("ulum.adapters.devtools.command_exists", return_value=False) as mock_exists,
            patch("ulum.adapters.devtools.run_cmd") as mock_run,
            patch("ulum.adapters.devtools.run_cmd_stream") as mock_stream,
        ):
            assert adapter.is_available() is False
            mock_exists.assert_called_once_with(adapter.name)
            mock_run.assert_not_called()
            mock_stream.assert_not_called()

        with (
            patch("ulum.adapters.devtools.command_exists", return_value=True),
            patch("ulum.adapters.devtools.run_cmd") as mock_run,
        ):
            assert adapter.is_available() is True
            mock_run.assert_not_called()


def test_pipx_adapter_list_update_remove_unprivileged():
    from ulum.adapters.devtools import PipxAdapter

    pipx_json = json.dumps(
        {
            "pipx_spec_version": "0.1",
            "venvs": {
                "black": {
                    "metadata": {
                        "main_package": {
                            "package": "black",
                            "package_version": "24.8.0",
                            "apps": ["black", "blackd"],
                        }
                    }
                },
                "ruff": {
                    "metadata": {
                        "main_package": {
                            "package": "ruff",
                            "package_version": "0.6.9",
                            "apps": ["ruff"],
                        }
                    }
                },
            },
        }
    )

    adapter = PipxAdapter()
    assert adapter.name == "pipx"

    def fake_run(cmd, **kwargs):
        assert kwargs.get("require_root") is False
        if cmd == ["pipx", "list", "--json"]:
            return subprocess.CompletedProcess(cmd, 0, pipx_json, "")
        if cmd == ["pipx", "upgrade-all"]:
            return subprocess.CompletedProcess(cmd, 0, "upgraded\n", "")
        if cmd == ["pipx", "upgrade", "black"]:
            return subprocess.CompletedProcess(cmd, 0, "upgraded black\n", "")
        if cmd == ["pipx", "uninstall", "black"]:
            return subprocess.CompletedProcess(cmd, 0, "uninstalled black\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        patch("ulum.adapters.devtools.command_exists", side_effect=lambda b: b == "pipx"),
        patch("ulum.adapters.devtools.run_cmd", side_effect=fake_run) as mock_run,
    ):
        apps = adapter.list_installed()
        by_id = {a.package_id: a for a in apps}
        assert set(by_id) == {"black", "ruff"}
        assert by_id["black"].source == SourceType.PIPX
        assert by_id["black"].source_scope == ScopeType.USER
        assert by_id["black"].installed_version == "24.8.0"
        assert by_id["black"].update_supported is True
        assert by_id["black"].remove_supported is True

        assert adapter.check_updates(refresh=True) == []
        assert adapter.build_update_command() == ["pipx", "upgrade-all"]
        assert adapter.build_update_command(["black"]) == ["pipx", "upgrade", "black"]
        assert adapter.execute_update().success is True
        assert adapter.execute_update(["black"]).success is True

        plan = adapter.build_removal_plan(by_id["black"])
        assert plan.native_command == ["pipx", "uninstall", "black"]
        assert adapter.execute_native_removal(plan).success is True
        assert adapter.verify_state("black") is True
        assert adapter.verify_state("missing") is False
        assert adapter.get_dependencies("black") == {"depends": [], "rdepends": []}

        assert all(call.kwargs.get("require_root") is False for call in mock_run.call_args_list)


def test_uv_tool_adapter_list_update_remove_unprivileged():
    from ulum.adapters.devtools import UvToolAdapter

    uv_stdout = (
        "ruff v0.6.9\n"
        "- ruff\n"
        "httpie 3.2.3\n"
        "- http\n"
        "- https\n"
        "- httpie\n"
    )

    adapter = UvToolAdapter()
    assert adapter.name == "uv"

    def fake_run(cmd, **kwargs):
        assert kwargs.get("require_root") is False
        if cmd == ["uv", "tool", "list"]:
            return subprocess.CompletedProcess(cmd, 0, uv_stdout, "")
        if cmd == ["uv", "tool", "upgrade", "--all"]:
            return subprocess.CompletedProcess(cmd, 0, "Updated\n", "")
        if cmd == ["uv", "tool", "upgrade", "ruff"]:
            return subprocess.CompletedProcess(cmd, 0, "Updated ruff\n", "")
        if cmd == ["uv", "tool", "uninstall", "ruff"]:
            return subprocess.CompletedProcess(cmd, 0, "Uninstalled ruff\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        patch("ulum.adapters.devtools.command_exists", side_effect=lambda b: b == "uv"),
        patch("ulum.adapters.devtools.run_cmd", side_effect=fake_run) as mock_run,
    ):
        apps = adapter.list_installed()
        by_id = {a.package_id: a for a in apps}
        assert set(by_id) == {"ruff", "httpie"}
        assert by_id["ruff"].source == SourceType.UV
        assert by_id["ruff"].source_scope == ScopeType.USER
        assert by_id["ruff"].installed_version == "0.6.9"
        assert by_id["httpie"].installed_version == "3.2.3"

        assert adapter.check_updates() == []
        assert adapter.build_update_command() == ["uv", "tool", "upgrade", "--all"]
        assert adapter.build_update_command(["ruff"]) == ["uv", "tool", "upgrade", "ruff"]
        assert adapter.execute_update().success is True
        assert adapter.execute_update(["ruff"]).success is True

        plan = adapter.build_removal_plan(by_id["ruff"])
        assert plan.native_command == ["uv", "tool", "uninstall", "ruff"]
        assert adapter.execute_native_removal(plan).success is True
        assert adapter.verify_state("ruff") is True
        assert adapter.verify_state("missing") is False

        assert all(call.kwargs.get("require_root") is False for call in mock_run.call_args_list)


def test_uv_tool_adapter_empty_list_message():
    from ulum.adapters.devtools import UvToolAdapter

    adapter = UvToolAdapter()
    with (
        patch("ulum.adapters.devtools.command_exists", side_effect=lambda b: b == "uv"),
        patch(
            "ulum.adapters.devtools.run_cmd",
            return_value=subprocess.CompletedProcess(["uv", "tool", "list"], 0, "No tools installed\n", ""),
        ),
    ):
        assert adapter.list_installed() == []


def test_npm_global_adapter_list_outdated_exit_1_update_remove():
    from ulum.adapters.devtools import NpmGlobalAdapter

    npm_list_json = json.dumps(
        {
            "name": "lib",
            "dependencies": {
                "typescript": {"version": "5.5.4"},
                "@types/node": {"version": "22.5.0"},
            },
        }
    )
    npm_outdated_json = json.dumps(
        {
            "typescript": {
                "current": "5.5.4",
                "wanted": "5.6.2",
                "latest": "5.6.2",
                "location": "node_modules/typescript",
            },
            "@types/node": {
                "current": "22.5.0",
                "wanted": "22.5.0",
                "latest": "22.5.0",
                "location": "node_modules/@types/node",
            },
        }
    )

    adapter = NpmGlobalAdapter()
    assert adapter.name == "npm"

    def fake_run(cmd, **kwargs):
        assert kwargs.get("require_root") is False
        if cmd == ["npm", "list", "-g", "--depth=0", "--json"]:
            return subprocess.CompletedProcess(cmd, 0, npm_list_json, "")
        if cmd == ["npm", "outdated", "-g", "--json"]:
            # npm outdated exits 1 whenever outdated packages exist
            return subprocess.CompletedProcess(cmd, 1, npm_outdated_json, "")
        if cmd == ["npm", "update", "-g"]:
            return subprocess.CompletedProcess(cmd, 0, "updated\n", "")
        if cmd == ["npm", "update", "-g", "@types/node"]:
            return subprocess.CompletedProcess(cmd, 0, "updated node types\n", "")
        if cmd == ["npm", "uninstall", "-g", "@types/node"]:
            return subprocess.CompletedProcess(cmd, 0, "removed\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        patch("ulum.adapters.devtools.command_exists", side_effect=lambda b: b == "npm"),
        patch("ulum.adapters.devtools.run_cmd", side_effect=fake_run) as mock_run,
    ):
        apps = adapter.list_installed()
        by_id = {a.package_id: a for a in apps}
        assert set(by_id) == {"typescript", "@types/node"}
        assert by_id["@types/node"].source == SourceType.NPM
        assert by_id["@types/node"].source_scope == ScopeType.USER
        assert by_id["@types/node"].installed_version == "22.5.0"

        updates = adapter.check_updates(refresh=True)
        assert len(updates) == 1
        assert updates[0].application.package_id == "typescript"
        assert updates[0].application.installed_version == "5.5.4"
        assert updates[0].available_version == "5.6.2"
        assert updates[0].urgency == UrgencyLevel.UNKNOWN.value

        assert adapter.build_update_command() == ["npm", "update", "-g"]
        assert adapter.build_update_command(["@types/node"]) == ["npm", "update", "-g", "@types/node"]
        assert adapter.execute_update().success is True
        assert adapter.execute_update(["@types/node"]).success is True

        plan = adapter.build_removal_plan(by_id["@types/node"])
        assert plan.native_command == ["npm", "uninstall", "-g", "@types/node"]
        assert adapter.execute_native_removal(plan).success is True
        assert adapter.verify_state("@types/node") is True
        assert adapter.verify_state("missing") is False

        assert all(call.kwargs.get("require_root") is False for call in mock_run.call_args_list)


def test_npm_outdated_error_payload_and_exit_code():
    from ulum.adapters.devtools import NpmGlobalAdapter

    adapter = NpmGlobalAdapter()
    err_json = json.dumps({"error": {"code": "ENOTFOUND", "summary": "registry unreachable"}})
    with (
        patch("ulum.adapters.devtools.command_exists", side_effect=lambda b: b == "npm"),
        patch(
            "ulum.adapters.devtools.run_cmd",
            return_value=subprocess.CompletedProcess(["npm", "outdated", "-g", "--json"], 1, err_json, ""),
        ),
    ):
        with pytest.raises(RuntimeError, match="registry unreachable"):
            adapter.check_updates()

    with (
        patch("ulum.adapters.devtools.command_exists", side_effect=lambda b: b == "npm"),
        patch(
            "ulum.adapters.devtools.run_cmd",
            return_value=subprocess.CompletedProcess(["npm", "outdated", "-g", "--json"], 0, "{}", ""),
        ),
    ):
        assert adapter.check_updates() == []


def test_cargo_adapter_readonly_without_cargo_install_update():
    from ulum.adapters.devtools import CargoAdapter

    cargo_stdout = (
        "ripgrep v14.1.0:\n"
        "    rg\n"
        "fd-find v10.2.0 (/home/user/.cargo/bin):\n"
        "    fd\n"
    )
    adapter = CargoAdapter()
    assert adapter.name == "cargo"

    def fake_run(cmd, **kwargs):
        assert kwargs.get("require_root") is False
        if cmd == ["cargo", "install", "--list"]:
            return subprocess.CompletedProcess(cmd, 0, cargo_stdout, "")
        if cmd == ["cargo", "uninstall", "ripgrep"]:
            return subprocess.CompletedProcess(cmd, 0, "Removing rg\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        patch("ulum.adapters.devtools.command_exists", side_effect=lambda b: b == "cargo"),
        patch("ulum.adapters.devtools.run_cmd", side_effect=fake_run) as mock_run,
    ):
        apps = adapter.list_installed()
        by_id = {a.package_id: a for a in apps}
        assert set(by_id) == {"ripgrep", "fd-find"}
        assert by_id["ripgrep"].source == SourceType.CARGO
        assert by_id["ripgrep"].source_scope == ScopeType.USER
        assert by_id["ripgrep"].installed_version == "14.1.0"
        assert by_id["ripgrep"].update_supported is False
        assert by_id["fd-find"].update_supported is False

        assert adapter.check_updates() == []
        assert adapter.last_notice is not None
        assert "cargo-install-update" in adapter.last_notice
        assert adapter.build_update_command() == []

        res = adapter.execute_update()
        assert res.success is False
        assert "cargo-install-update" in (res.error_summary or "")

        plan = adapter.build_removal_plan(by_id["ripgrep"])
        assert plan.native_command == ["cargo", "uninstall", "ripgrep"]
        assert adapter.execute_native_removal(plan).success is True
        assert all(call.kwargs.get("require_root") is False for call in mock_run.call_args_list)


def test_cargo_adapter_with_cargo_install_update_enabled():
    from ulum.adapters.devtools import CargoAdapter

    cargo_stdout = "ripgrep v14.1.0:\n    rg\nfd-find v10.2.0:\n    fd\n"
    update_list_stdout = (
        "Package        Installed  Latest   Needs update\n"
        "ripgrep        v14.1.0    v14.1.1  Yes\n"
        "fd-find        v10.2.0    v10.2.0  No\n"
    )
    adapter = CargoAdapter()

    def fake_run(cmd, **kwargs):
        assert kwargs.get("require_root") is False
        if cmd == ["cargo", "install", "--list"]:
            return subprocess.CompletedProcess(cmd, 0, cargo_stdout, "")
        if cmd == ["cargo", "install-update", "--list"]:
            return subprocess.CompletedProcess(cmd, 0, update_list_stdout, "")
        if cmd == ["cargo", "install-update", "-a"]:
            return subprocess.CompletedProcess(cmd, 0, "updated\n", "")
        if cmd == ["cargo", "install-update", "ripgrep"]:
            return subprocess.CompletedProcess(cmd, 0, "updated ripgrep\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        patch(
            "ulum.adapters.devtools.command_exists",
            side_effect=lambda b: b in ("cargo", "cargo-install-update"),
        ),
        patch("ulum.adapters.devtools.run_cmd", side_effect=fake_run) as mock_run,
    ):
        apps = adapter.list_installed()
        assert all(a.update_supported is True for a in apps)

        updates = adapter.check_updates(refresh=True)
        assert len(updates) == 1
        assert updates[0].application.package_id == "ripgrep"
        assert updates[0].application.installed_version == "14.1.0"
        assert updates[0].available_version == "14.1.1"
        assert updates[0].application.update_supported is True

        assert adapter.build_update_command() == ["cargo", "install-update", "-a"]
        assert adapter.build_update_command(["ripgrep"]) == ["cargo", "install-update", "ripgrep"]
        assert adapter.execute_update().success is True
        assert adapter.execute_update(["ripgrep"]).success is True
        assert all(call.kwargs.get("require_root") is False for call in mock_run.call_args_list)


def test_devtools_reject_invalid_package_ids():
    from ulum.adapters.devtools import (
        CargoAdapter,
        NpmGlobalAdapter,
        PipxAdapter,
        UvToolAdapter,
    )
    from ulum.core.models import RemovalPlan

    bad_ids = ("", "-y", "--all", "../evil", "pkg;id", "pkg\nflag")
    for cls, source in (
        (PipxAdapter, SourceType.PIPX),
        (UvToolAdapter, SourceType.UV),
        (NpmGlobalAdapter, SourceType.NPM),
        (CargoAdapter, SourceType.CARGO),
    ):
        adapter = cls()
        with (
            patch("ulum.adapters.devtools.command_exists", return_value=True),
            patch("ulum.adapters.devtools.run_cmd") as mock_run,
        ):
            for bad in bad_ids:
                with pytest.raises(ValueError):
                    adapter.build_update_command([bad])
                app = ApplicationRecord(
                    source=source,
                    source_scope=ScopeType.USER,
                    package_id=bad,
                    display_name=bad,
                    installed_version="1.0",
                )
                with pytest.raises(ValueError):
                    adapter.build_removal_plan(app)
                assert adapter.verify_state(bad) is False

            valid_app = ApplicationRecord(
                source=source,
                source_scope=ScopeType.USER,
                package_id="ripgrep",
                display_name="ripgrep",
                installed_version="1.0",
            )
            crafted_cmds = [
                [],
                [adapter.name],
                [adapter.name, "run", "evil"],
                [adapter.name, "exec", "-g", "evil"],
                [*adapter._uninstall_args],
                [*adapter._uninstall_args, "a", "b"],
                [*adapter._uninstall_args, "--all"],
                [*adapter._uninstall_args, "../evil"],
                [*adapter._uninstall_args, "pkg;id"],
            ]
            for crafted in crafted_cmds:
                crafted_plan = RemovalPlan(
                    application=valid_app,
                    complete=False,
                    native_command=crafted,
                    packages_to_remove=["ripgrep"],
                    dependencies_to_remove=[],
                    cleanup_items=[],
                    preserved_items=[],
                )
                res = adapter.execute_native_removal(crafted_plan)
                assert res.success is False
                assert res.exit_code == 1
                assert "Invalid removal command" in (res.error_summary or "")
        mock_run.assert_not_called()


def test_orchestrator_registers_devtools_but_excludes_unless_opted_in(temp_db):
    repo, _ = temp_db
    default_cfg = UlumConfig()
    orch = Orchestrator(repo, default_cfg)
    for tool in ("pipx", "uv", "npm", "cargo"):
        assert tool in orch.adapters

    with patch("ulum.adapters.devtools.command_exists", return_value=True):
        avail_default = orch.get_available_adapters()
        for tool in ("pipx", "uv", "npm", "cargo"):
            assert tool not in avail_default

    opted_in_cfg = UlumConfig(enabled_adapters=["apt", "pipx", "uv", "npm", "cargo"])
    orch_opted = Orchestrator(repo, opted_in_cfg)
    with patch("ulum.adapters.devtools.command_exists", return_value=True):
        avail_opted = orch_opted.get_available_adapters()
        for tool in ("pipx", "uv", "npm", "cargo"):
            assert tool in avail_opted


def test_settings_view_renders_collapsed_developer_tools_expander(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "test.db"))
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw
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
        assert hasattr(win, "devtools_expander_row")
        assert isinstance(win.devtools_expander_row, Adw.ExpanderRow)
        assert win.devtools_expander_row.get_title() == "Developer Tools"
        assert win.devtools_expander_row.get_expanded() is False
        assert win.devtools_expander_row.get_use_markup() is False

        for tool in ("pipx", "uv", "npm", "cargo"):
            assert tool in win._adapter_switches
            assert isinstance(win._adapter_switches[tool], Adw.SwitchRow)
            assert win._adapter_switches[tool].get_active() is False
            assert win._adapter_switches[tool].get_use_markup() is False

        saved = []
        monkeypatch.setattr("ulum.gui.window.save_config", lambda cfg: saved.append(list(cfg.enabled_adapters)))
        monkeypatch.setattr(win, "toast", lambda _m: None)

        win._adapter_switches["pipx"].set_active(True)
        assert saved
        assert "pipx" in saved[-1]
        assert "apt" in saved[-1]
    finally:
        win.destroy()


def test_orchestrator_skips_readonly_cargo_in_bulk_update_and_reports_dry_run_notice(temp_db):
    repo, _ = temp_db
    cfg = UlumConfig(enabled_adapters=["pipx", "cargo"])
    orch = Orchestrator(repo, cfg)
    lines = []

    def fake_run(cmd, **kwargs):
        assert kwargs.get("require_root") is False
        if cmd == ["pipx", "upgrade-all"]:
            return subprocess.CompletedProcess(cmd, 0, "upgraded\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        patch("ulum.adapters.devtools.command_exists", side_effect=lambda b: b in ("pipx", "cargo")),
        patch("ulum.adapters.devtools.run_cmd", side_effect=fake_run) as mock_run,
    ):
        # check_updates_detailed surfaces adapter last_notice in source_status
        detailed = orch.check_updates_detailed(refresh=True)
        assert "cargo-install-update" in detailed["source_status"]["cargo"].get("notice", "")

        # Bulk update skips read-only cargo cleanly instead of failing the run
        bulk_res = orch.execute_updates(dry_run=False, on_line=lines.append)
        assert [src for src, _ in bulk_res] == ["pipx"]
        assert bulk_res[0][1].success is True
        assert any("CARGO" in ln and "Skipped" in ln and "cargo-install-update" in ln for ln in lines)

        # Bulk dry-run reports a clear skip notice instead of "Dry-run command: "
        bulk_dry = orch.execute_updates(dry_run=True)
        dry_by_src = dict(bulk_dry)
        assert dry_by_src["pipx"].stdout == "Dry-run command: pipx upgrade-all"
        assert dry_by_src["cargo"].success is True
        assert "Dry-run command:" not in dry_by_src["cargo"].stdout
        assert "cargo-install-update" in dry_by_src["cargo"].stdout

        # Targeted dry-run also reports clear skip notice
        targ_dry = orch.execute_updates(targets=["cargo:ripgrep"], dry_run=True)
        assert targ_dry[0][1].success is True
        assert "Dry-run command:" not in targ_dry[0][1].stdout
        assert "cargo-install-update" in targ_dry[0][1].stdout

        # Explicit single-source live call still returns an error for read-only cargo
        single_res = orch.execute_updates(source="cargo", dry_run=False)
        assert len(single_res) == 1
        assert single_res[0][0] == "cargo"
        assert single_res[0][1].success is False
        assert single_res[0][1].exit_code == 1
        assert "cargo-install-update" in (single_res[0][1].error_summary or "")

        assert all(call.args[0] == ["pipx", "upgrade-all"] for call in mock_run.call_args_list)

