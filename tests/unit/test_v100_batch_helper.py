"""Unit tests for v1.0.0 single-session ulum-helper batch-update."""
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ulum.core.config import UlumConfig
from ulum.core.models import (
    ApplicationRecord,
    ExecutionResult,
    ScopeType,
    SourceType,
    UpdateRecord,
)
from ulum.core.orchestrator import Orchestrator
from ulum.db.database import init_db
from ulum.db.repository import Repository
from ulum.utils.helper import (
    map_command_to_helper_args,
    resolve_helper_command,
    validate_batch_manifest,
)
import ulum.utils.helper as helper_mod
from ulum.utils.process import HELPER_BIN_PATH


class TestValidateBatchManifest:
    def test_should_accept_valid_update_batch(self):
        manifest = json.dumps([
            ["apt-update"],
            ["apt-upgrade"],
            ["snap-refresh"],
            ["flatpak-system-update"],
        ])
        steps, err = validate_batch_manifest(manifest)
        assert err == ""
        assert steps == [
            ["apt-update"],
            ["apt-upgrade"],
            ["snap-refresh"],
            ["flatpak-system-update"],
        ]

    def test_should_accept_exactly_32_steps(self):
        manifest = json.dumps([["apt-update"] for _ in range(32)])
        steps, err = validate_batch_manifest(manifest)
        assert err == ""
        assert steps is not None and len(steps) == 32

    def test_should_reject_more_than_32_steps(self):
        manifest = json.dumps([["apt-update"] for _ in range(33)])
        steps, err = validate_batch_manifest(manifest)
        assert steps is None
        assert "32" in err

    def test_should_accept_exact_64kb_payload(self):
        prefix = '[["apt-upgrade","'
        suffix = '"]]'
        pad_len = 65536 - len(prefix) - len(suffix)
        manifest = f"{prefix}{'a' * pad_len}{suffix}"
        assert len(manifest.encode("utf-8")) == 65536
        steps, err = validate_batch_manifest(manifest)
        assert err == ""
        assert steps == [["apt-upgrade", "a" * pad_len]]

    def test_should_reject_payload_over_64kb(self):
        padding = "a" * 65536
        manifest = json.dumps([["apt-upgrade", padding]])
        steps, err = validate_batch_manifest(manifest)
        assert steps is None
        assert "64" in err

    def test_should_reject_multibyte_utf8_payload_over_64kb_bytes(self):
        # Fewer than 65536 characters, but > 65536 UTF-8 bytes
        pad_chars = "é" * 33000  # 33000 chars, 66000 UTF-8 bytes
        manifest = json.dumps([["apt-upgrade", pad_chars]], ensure_ascii=False)
        assert len(manifest) < 65536
        assert len(manifest.encode("utf-8")) > 65536
        steps, err = validate_batch_manifest(manifest)
        assert steps is None
        assert "64" in err

    def test_should_reject_lone_unicode_surrogates_without_crashing(self, capsys):
        for bad in (
            '[["apt-upgrade", "\ud800"]]',
            '[["apt-upgrade", "\udc80"]]',
        ):
            steps, err = validate_batch_manifest(bad)
            assert steps is None
            assert "utf-8" in err.lower()
            assert map_command_to_helper_args([str(HELPER_BIN_PATH), "batch-update", bad]) is None
            with patch("ulum.utils.helper.subprocess.run") as mock_run:
                rc = helper_mod.main(["batch-update", bad])
            assert rc == 2
            mock_run.assert_not_called()
            assert "rejected" in capsys.readouterr().err.lower()

    def test_should_reject_nested_batch_update(self):
        inner = json.dumps([["apt-update"]])
        outer = json.dumps([["batch-update", inner]])
        steps, err = validate_batch_manifest(outer)
        assert steps is None
        assert "batch-update" in err.lower()
        assert resolve_helper_command(["batch-update", inner])[0] is None

    @pytest.mark.parametrize("raw", [
        "",
        "not json",
        "{}",
        '"apt-update"',
        "123",
        "null",
        "true",
        "[]",
        '["apt-update"]',
        "[[]]",
        "[[123]]",
        '[["apt-upgrade", 123]]',
        '[["apt-upgrade", null]]',
        '[["apt-upgrade", true]]',
        '[["apt-upgrade", ""]]',
        '[["apt-upgrade", "bad\\u0000pkg"]]',
        '[{"action": "apt-update", "env": {"PATH": "/tmp"}}]',
    ])
    def test_should_reject_malformed_manifests(self, raw: str):
        steps, err = validate_batch_manifest(raw)
        assert steps is None
        assert err != ""

    @pytest.mark.parametrize("step", [
        ["bash", "-c", "id"],
        ["rm", "-rf", "/"],
        ["env", "FOO=1", "apt-get", "update"],
        ["repo-copy", "/tmp/a.list", "/etc/apt/sources.list.d/a.list"],
        ["deb-install", "/tmp/ulum.deb"],
        ["rm-stale-lock", "/var/lib/dpkg/lock-frontend"],
        ["snap-clean-cache"],
        ["clear-crash-reports"],
        ["apt-upgrade", "--eval=bad"],
        ["apt-upgrade", "-o", "APT::Update::Pre-Invoke=id"],
        ["apt-update", "--dry-run"],
        ["snap-refresh", "--devmode", "foo"],
        ["flatpak-system-update", "--user", "org.test.App"],
        ["dnf-upgrade", "--nogpgcheck", "vim"],
        ["pacman-upgrade", "--overwrite", "*"],
        ["fwupd-update", "--allow-reinstall"],
    ])
    def test_should_reject_disallowed_or_injected_steps(self, step):
        manifest = json.dumps([step])
        steps, err = validate_batch_manifest(manifest)
        assert steps is None
        assert err != ""

    def test_map_command_to_helper_args_validates_batch_manifest(self):
        valid = json.dumps([["apt-update"], ["snap-refresh"]])
        assert map_command_to_helper_args([str(HELPER_BIN_PATH), "batch-update", valid]) == [
            "batch-update",
            valid,
        ]
        assert map_command_to_helper_args(["ulum-helper", "batch-update", valid]) == [
            "batch-update",
            valid,
        ]
        invalid = json.dumps([["bash", "-c", "id"]])
        assert map_command_to_helper_args([str(HELPER_BIN_PATH), "batch-update", invalid]) is None
        assert map_command_to_helper_args(["/tmp/ulum-helper", "batch-update", valid]) is None


class TestHelperBatchExecution:
    def test_should_execute_valid_batch_and_emit_phase_markers_with_isolated_env(
        self, capsys, monkeypatch
    ):
        manifest = json.dumps([
            ["apt-update"],
            ["apt-upgrade"],
            ["snap-refresh"],
            ["flatpak-system-update"],
        ])
        monkeypatch.delenv("DEBIAN_FRONTEND", raising=False)
        calls = []

        def fake_run(cmd, env=None, **kwargs):
            calls.append((cmd, dict(env or {})))
            return subprocess.CompletedProcess(cmd, 0)

        with patch("ulum.utils.helper.shutil.which", side_effect=lambda b: f"/usr/bin/{b}"), \
             patch("ulum.utils.helper.subprocess.run", side_effect=fake_run):
            rc = helper_mod.main(["batch-update", manifest])

        assert rc == 0
        assert len(calls) == 4
        assert calls[0][0] == ["apt-get", "update"]
        assert calls[0][1]["DEBIAN_FRONTEND"] == "noninteractive"
        assert calls[1][0][:3] == ["apt-get", "dist-upgrade", "-y"]
        assert calls[1][1]["DEBIAN_FRONTEND"] == "noninteractive"
        assert calls[2][0] == ["snap", "refresh"]
        assert "DEBIAN_FRONTEND" not in calls[2][1]
        assert calls[3][0] == ["flatpak", "update", "-y", "--noninteractive", "--system"]
        assert "DEBIAN_FRONTEND" not in calls[3][1]
        assert "DEBIAN_FRONTEND" not in os.environ

        out = capsys.readouterr().out.splitlines()
        assert out == [
            "[ULUM_PHASE:apt]",
            "[ULUM_PHASE_DONE:apt:0]",
            "[ULUM_PHASE:apt]",
            "[ULUM_PHASE_DONE:apt:0]",
            "[ULUM_PHASE:snap]",
            "[ULUM_PHASE_DONE:snap:0]",
            "[ULUM_PHASE:flatpak]",
            "[ULUM_PHASE_DONE:flatpak:0]",
        ]

    @pytest.mark.parametrize("argv", [
        ["batch-update"],
        ["batch-update", '[["apt-update"]]', "extra"],
        ["batch-update", "not json"],
        ["batch-update", json.dumps([["apt-update"], ["batch-update", '[["snap-refresh"]]']])],
        ["batch-update", json.dumps([["apt-update"] for _ in range(33)])],
        ["batch-update", json.dumps([["apt-upgrade", "x" * 66000]])],
        ["batch-update", json.dumps([["apt-update"], ["rm-stale-lock", "/var/lib/dpkg/lock"]])],
        ["batch-update", json.dumps([["apt-update"], ["snap-clean-cache"]])],
        ["batch-update", json.dumps([["apt-update"], ["clear-crash-reports"]])],
    ])
    def test_should_exit_2_without_running_any_subcommand_on_invalid_batch(self, argv, capsys):
        with patch("ulum.utils.helper.subprocess.run") as mock_run:
            rc = helper_mod.main(argv)

        assert rc == 2
        mock_run.assert_not_called()
        assert "rejected" in capsys.readouterr().err.lower()

    def test_should_stop_on_nonzero_subcommand_and_emit_done_marker(self, capsys):
        manifest = json.dumps([
            ["apt-update"],
            ["apt-upgrade"],
            ["snap-refresh"],
        ])
        calls = []

        def fake_run(cmd, env=None, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 100 if cmd[0] == "apt-get" else 0)

        with patch("ulum.utils.helper.shutil.which", side_effect=lambda b: f"/usr/bin/{b}"), \
             patch("ulum.utils.helper.subprocess.run", side_effect=fake_run):
            rc = helper_mod.main(["batch-update", manifest])

        assert rc == 100
        assert calls == [["apt-get", "update"]]
        out = capsys.readouterr().out.splitlines()
        assert out == [
            "[ULUM_PHASE:apt]",
            "[ULUM_PHASE_DONE:apt:100]",
        ]

    def test_should_return_127_when_step_binary_missing(self, capsys):
        manifest = json.dumps([["dnf-upgrade"], ["snap-refresh"]])

        with patch("ulum.utils.helper.shutil.which", return_value=None), \
             patch("ulum.utils.helper.subprocess.run") as mock_run:
            rc = helper_mod.main(["batch-update", manifest])

        assert rc == 127
        mock_run.assert_not_called()
        captured = capsys.readouterr()
        assert captured.out.splitlines() == [
            "[ULUM_PHASE:dnf]",
            "[ULUM_PHASE_DONE:dnf:127]",
        ]
        assert "binary not found" in captured.err.lower()


class TestOrchestratorExecuteUpdatesBatch:
    @pytest.fixture(autouse=True)
    def _mock_baseline(self, monkeypatch):
        monkeypatch.setattr("ulum.core.orchestrator.capture_system_baseline", lambda: {})
        monkeypatch.setattr("ulum.core.orchestrator.compute_health_diff", lambda _a, _b: {})
        monkeypatch.setattr("ulum.core.orchestrator._is_helper_available", lambda: True)

    def _make_orchestrator(self, tmp_path: Path, enabled):
        conn = init_db(tmp_path / "ulum.db")
        repo = Repository(conn)
        cfg = UlumConfig(enabled_adapters=list(enabled))
        return Orchestrator(repo, cfg)

    def test_should_invoke_batch_update_once_and_stream_phase_markers(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["apt", "snap", "flatpak"])
        for name in ("apt", "snap", "flatpak"):
            orc.adapters[name].is_available = lambda: True

        streamed = []

        def fake_stream(cmd, require_root=False, timeout=1800, env=None, on_line=None, cancel_event=None):
            assert require_root is True
            assert cmd[0] == str(HELPER_BIN_PATH)
            assert cmd[1] == "batch-update"
            steps = json.loads(cmd[2])
            assert steps == [
                ["apt-update"],
                ["apt-upgrade"],
                ["flatpak-system-update"],
                ["snap-refresh"],
            ]
            lines = [
                "[ULUM_PHASE:apt]",
                "Hit:1 https://archive.ubuntu.com noble InRelease",
                "[ULUM_PHASE_DONE:apt:0]",
                "[ULUM_PHASE:flatpak]",
                "[ULUM_PHASE_DONE:flatpak:0]",
                "[ULUM_PHASE:snap]",
                "[ULUM_PHASE_DONE:snap:0]",
            ]
            for line in lines:
                if on_line:
                    on_line(line)
            return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(lines), stderr="")

        with patch("ulum.core.orchestrator.run_cmd_stream", side_effect=fake_stream) as mock_stream:
            results = orc.execute_updates_batch(on_line=streamed.append)

        assert mock_stream.call_count == 1
        assert [src for src, _ in results] == ["apt", "flatpak", "snap"]
        assert all(res.success and res.exit_code == 0 for _, res in results)
        assert "[ULUM_PHASE:apt]" in streamed
        assert "[ULUM_PHASE_DONE:flatpak:0]" in streamed

    def test_should_support_dry_run_without_calling_run_cmd_stream(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["apt", "snap"])
        orc.adapters["apt"].is_available = lambda: True
        orc.adapters["snap"].is_available = lambda: True

        with patch("ulum.core.orchestrator.run_cmd_stream") as mock_stream:
            results = orc.execute_updates_batch(dry_run=True)

        mock_stream.assert_not_called()
        assert [src for src, _ in results] == ["apt", "snap"]
        assert all(res.success and "batch-update" in res.stdout for _, res in results)

    def test_should_skip_batch_helper_when_no_privileged_steps(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["pipx"])
        orc.adapters["pipx"].is_available = lambda: True
        orc.adapters["pipx"].execute_update = MagicMock(
            return_value=ExecutionResult(success=True, exit_code=0, stdout="pipx ok")
        )

        with patch("ulum.core.orchestrator.run_cmd_stream") as mock_stream:
            results = orc.execute_updates_batch()

        mock_stream.assert_not_called()
        assert len(results) == 1
        assert results[0][0] == "pipx"
        assert results[0][1].success is True
        orc.adapters["pipx"].execute_update.assert_called_once()

    def test_should_record_failed_and_aborted_sources_on_batch_failure(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["apt", "snap"])
        orc.adapters["apt"].is_available = lambda: True
        orc.adapters["snap"].is_available = lambda: True

        def fake_stream(cmd, on_line=None, **kwargs):
            for line in ("[ULUM_PHASE:apt]", "[ULUM_PHASE_DONE:apt:100]"):
                if on_line:
                    on_line(line)
            return subprocess.CompletedProcess(cmd, 100, stdout="", stderr="apt failed")

        with patch("ulum.core.orchestrator.run_cmd_stream", side_effect=fake_stream):
            results = orc.execute_updates_batch()

        by_src = dict(results)
        assert by_src["apt"].success is False
        assert by_src["apt"].exit_code == 100
        assert by_src["snap"].success is False
        assert by_src["snap"].exit_code == 100
        assert "aborted" in (by_src["snap"].error_summary or "").lower()

    def test_should_block_fwupd_in_unattended_mode(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["apt", "fwupd"])
        orc.adapters["apt"].is_available = lambda: True
        orc.adapters["fwupd"].is_available = lambda: True

        with patch("ulum.core.orchestrator.run_cmd_stream") as mock_stream:
            results = orc.execute_updates_batch(targets=["fwupd:abc123"], unattended=True)

        mock_stream.assert_not_called()
        assert len(results) == 1
        assert results[0][0] == "fwupd"
        assert results[0][1].success is False
        assert "unattended" in (results[0][1].error_summary or "").lower()

    def test_should_keep_targeted_updates_in_single_batch_without_redundant_apt_update(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["apt", "snap"])
        orc.adapters["apt"].is_available = lambda: True
        orc.adapters["snap"].is_available = lambda: True

        def fake_stream(cmd, **kwargs):
            assert json.loads(cmd[2]) == [
                ["apt-upgrade", "curl"],
                ["snap-refresh", "firefox"],
            ]
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("ulum.core.orchestrator.run_cmd_stream", side_effect=fake_stream) as mock_stream:
            results = orc.execute_updates_batch(targets=["apt:curl", "snap:firefox"])

        assert mock_stream.call_count == 1
        assert [src for src, _ in results] == ["apt", "snap"]
        assert all(res.success for _, res in results)

    def test_should_fall_back_to_execute_updates_when_helper_binary_missing(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["apt", "snap"])
        orc.adapters["apt"].is_available = lambda: True
        orc.adapters["snap"].is_available = lambda: True

        fallback_calls = []

        def fake_exec_updates(**kwargs):
            fallback_calls.append(kwargs)
            return [(kwargs["source"], ExecutionResult(success=True, exit_code=0, stdout="fallback"))]

        with patch("ulum.core.orchestrator._is_helper_available", return_value=False), \
             patch("ulum.core.orchestrator.run_cmd_stream") as mock_stream, \
             patch.object(orc, "execute_updates", side_effect=fake_exec_updates):
            results = orc.execute_updates_batch()

        mock_stream.assert_not_called()
        assert len(fallback_calls) == 2
        assert [src for src, _ in results] == ["apt", "snap"]
        assert all(res.success for _, res in results)

    def test_should_preserve_user_flatpak_rows_on_bulk_update_when_user_update_fails(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["flatpak"])
        orc.adapters["flatpak"].is_available = lambda: True
        orc.repo.save_updates([
            UpdateRecord(
                application=ApplicationRecord(
                    source=SourceType.FLATPAK,
                    source_scope=ScopeType.SYSTEM,
                    package_id="org.example.Sys",
                    display_name="Sys",
                    installed_version="1.0",
                ),
                available_version="1.1",
            ),
            UpdateRecord(
                application=ApplicationRecord(
                    source=SourceType.FLATPAK,
                    source_scope=ScopeType.USER,
                    package_id="org.example.User",
                    display_name="User",
                    installed_version="1.0",
                ),
                available_version="1.1",
            ),
        ])
        orc.adapters["flatpak"].execute_update = MagicMock(
            return_value=ExecutionResult(success=False, exit_code=1, stderr="user failed")
        )

        def fake_stream(cmd, **kwargs):
            assert json.loads(cmd[2]) == [["flatpak-system-update"]]
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("ulum.core.orchestrator.run_cmd_stream", side_effect=fake_stream):
            results = orc.execute_updates_batch()

        assert len(results) == 2
        assert results[0][1].success is True
        assert results[1][1].success is False
        orc.adapters["flatpak"].execute_update.assert_called_once()
        assert orc.adapters["flatpak"].execute_update.call_args[0][0] == ["org.example.User"]
        remaining = {(r["source_scope"], r["package_id"]) for r in orc.repo.get_updates(source="flatpak")}
        assert remaining == {("user", "org.example.User")}

    def test_should_route_dual_scope_flatpak_target_without_unprivileged_system_update(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["flatpak"])
        dual_sys = ApplicationRecord(
            source=SourceType.FLATPAK,
            source_scope=ScopeType.SYSTEM,
            package_id="org.example.Dual",
            display_name="Dual",
            installed_version="1.0",
        )
        dual_user = ApplicationRecord(
            source=SourceType.FLATPAK,
            source_scope=ScopeType.USER,
            package_id="org.example.Dual",
            display_name="Dual",
            installed_version="1.0",
        )
        orc.adapters["flatpak"].is_available = lambda: True
        orc.adapters["flatpak"].list_installed = lambda: [dual_sys, dual_user]
        orc.repo.save_updates([
            UpdateRecord(application=dual_sys, available_version="2.0"),
            UpdateRecord(application=dual_user, available_version="2.0"),
        ])

        batch_cmds = []
        flatpak_cmds = []

        def fake_stream(cmd, **kwargs):
            batch_cmds.append(cmd)
            assert json.loads(cmd[2]) == [["flatpak-system-update", "org.example.Dual"]]
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        def fake_flatpak_run(cmd, **kwargs):
            if cmd[:2] == ["flatpak", "update"]:
                flatpak_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        with patch("ulum.core.orchestrator.run_cmd_stream", side_effect=fake_stream), \
             patch("ulum.adapters.flatpak.run_cmd", side_effect=fake_flatpak_run):
            results = orc.execute_updates_batch(targets=["flatpak:org.example.Dual"])

        assert len(batch_cmds) == 1
        assert flatpak_cmds == [
            ["flatpak", "update", "-y", "--noninteractive", "--user", "org.example.Dual"]
        ]
        assert len(results) == 2
        assert all(res.success for _, res in results)
        assert orc.repo.get_updates(source="flatpak") == []

    def test_should_run_each_scope_once_for_dual_scope_flatpak_in_missing_helper_fallback(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["flatpak"])
        dual_sys = ApplicationRecord(
            source=SourceType.FLATPAK,
            source_scope=ScopeType.SYSTEM,
            package_id="org.example.Dual",
            display_name="Dual",
            installed_version="1.0",
        )
        dual_user = ApplicationRecord(
            source=SourceType.FLATPAK,
            source_scope=ScopeType.USER,
            package_id="org.example.Dual",
            display_name="Dual",
            installed_version="1.0",
        )
        user_only = ApplicationRecord(
            source=SourceType.FLATPAK,
            source_scope=ScopeType.USER,
            package_id="org.example.UserOnly",
            display_name="UserOnly",
            installed_version="1.0",
        )
        orc.adapters["flatpak"].is_available = lambda: True
        orc.adapters["flatpak"].list_installed = lambda: [dual_sys, dual_user, user_only]
        orc.repo.save_updates([
            UpdateRecord(application=dual_sys, available_version="2.0"),
            UpdateRecord(application=dual_user, available_version="2.0"),
            UpdateRecord(application=user_only, available_version="2.0"),
        ])

        flatpak_cmds = []

        def fake_flatpak_run(cmd, **kwargs):
            if cmd[:2] == ["flatpak", "update"]:
                flatpak_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        with patch("ulum.core.orchestrator._is_helper_available", return_value=False), \
             patch("ulum.core.orchestrator.run_cmd_stream") as mock_stream, \
             patch("ulum.adapters.flatpak.run_cmd", side_effect=fake_flatpak_run):
            results = orc.execute_updates_batch(
                targets=["flatpak:org.example.Dual", "flatpak:org.example.UserOnly"]
            )

        mock_stream.assert_not_called()
        # Unscoped fallback invokes FlatpakAdapter._disambiguate_ref across both scopes (appending //stable).
        assert flatpak_cmds == [
            ["flatpak", "update", "-y", "--noninteractive", "--system", "org.example.Dual//stable"],
            ["flatpak", "update", "-y", "--noninteractive", "--user", "org.example.Dual//stable"],
            ["flatpak", "update", "-y", "--noninteractive", "--user", "org.example.UserOnly"],
        ]
        assert len(results) == 2
        assert all(res.success for _, res in results)
        assert orc.repo.get_updates(source="flatpak") == []

    def test_should_reject_invalid_scope_in_flatpak_execute_update(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["flatpak"])
        with pytest.raises(ValueError, match="Invalid flatpak scope"):
            orc.adapters["flatpak"].execute_update(["org.example.App"], scope="global")

    def test_should_not_run_system_flatpak_update_for_bulk_user_item(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["flatpak"])
        dual_sys = ApplicationRecord(
            source=SourceType.FLATPAK,
            source_scope=ScopeType.SYSTEM,
            package_id="org.example.Dual",
            display_name="Dual",
            installed_version="1.0",
        )
        dual_user = ApplicationRecord(
            source=SourceType.FLATPAK,
            source_scope=ScopeType.USER,
            package_id="org.example.Dual",
            display_name="Dual",
            installed_version="1.0",
        )
        orc.adapters["flatpak"].is_available = lambda: True
        orc.adapters["flatpak"].list_installed = lambda: [dual_sys, dual_user]
        orc.repo.save_updates([
            UpdateRecord(application=dual_sys, available_version="2.0"),
            UpdateRecord(application=dual_user, available_version="2.0"),
        ])

        flatpak_cmds = []

        def fake_stream(cmd, **kwargs):
            assert json.loads(cmd[2]) == [["flatpak-system-update"]]
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        def fake_flatpak_run(cmd, **kwargs):
            if cmd[:2] == ["flatpak", "update"]:
                flatpak_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        with patch("ulum.core.orchestrator.run_cmd_stream", side_effect=fake_stream), \
             patch("ulum.adapters.flatpak.run_cmd", side_effect=fake_flatpak_run):
            results = orc.execute_updates_batch()

        assert flatpak_cmds == [
            ["flatpak", "update", "-y", "--noninteractive", "--user", "org.example.Dual"]
        ]
        assert len(results) == 2
        assert all(res.success for _, res in results)
        assert orc.repo.get_updates(source="flatpak") == []

    def test_should_delete_and_record_history_for_unprivileged_and_batch_updates_with_rollback_meta(
        self, tmp_path: Path
    ):
        orc = self._make_orchestrator(tmp_path, ["flatpak", "snap", "pipx"])
        orc.adapters["flatpak"].is_available = lambda: True
        orc.adapters["snap"].is_available = lambda: True
        orc.adapters["pipx"].is_available = lambda: True
        commit_sha = "a" * 40
        orc.adapters["flatpak"].get_active_commit = MagicMock(return_value=commit_sha)
        orc.adapters["snap"].get_active_revision = MagicMock(return_value="42")
        orc.adapters["pipx"].execute_update = MagicMock(
            return_value=ExecutionResult(success=True, exit_code=0, stdout="pipx ok")
        )
        orc.repo.save_updates([
            UpdateRecord(
                application=ApplicationRecord(
                    source=SourceType.FLATPAK,
                    source_scope=ScopeType.SYSTEM,
                    package_id="org.example.App",
                    display_name="App",
                    installed_version="1.0",
                ),
                available_version="1.1",
            ),
            UpdateRecord(
                application=ApplicationRecord(
                    source=SourceType.SNAP,
                    source_scope=ScopeType.SYSTEM,
                    package_id="firefox",
                    display_name="Firefox",
                    installed_version="120",
                ),
                available_version="121",
            ),
            UpdateRecord(
                application=ApplicationRecord(
                    source=SourceType.PIPX,
                    source_scope=ScopeType.USER,
                    package_id="black",
                    display_name="black",
                    installed_version="24.1",
                ),
                available_version="24.2",
            ),
        ])

        def fake_stream(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("ulum.core.orchestrator.run_cmd_stream", side_effect=fake_stream):
            results = orc.execute_updates_batch()

        assert [src for src, _ in results] == ["flatpak", "snap", "pipx"]
        assert all(res.success for _, res in results)
        assert orc.repo.get_updates() == []

        hist = {(h["source"], h["package_id"]): h for h in orc.repo.get_update_history(limit=20)}
        assert ("flatpak", "org.example.App") in hist
        assert ("snap", "firefox") in hist
        assert ("pipx", "black") in hist
        assert json.loads(hist[("flatpak", "org.example.App")]["metadata_json"])["prev_commit"] == commit_sha
        assert json.loads(hist[("snap", "firefox")]["metadata_json"])["prev_revision"] == "42"
        op_sources = {h["source"] for h in orc.repo.get_operation_history(operation_type="update", limit=20)}
        assert {"flatpak", "snap", "pipx"}.issubset(op_sources)

    def test_should_skip_empty_fwupd_bulk_without_running_adapter_or_dry_run_command(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["fwupd"])
        orc.adapters["fwupd"].is_available = lambda: True
        orc.adapters["fwupd"].check_updates = MagicMock(return_value=[])
        orc.adapters["fwupd"].execute_update = MagicMock()

        with patch("ulum.core.preflight.check_power_state", return_value={"on_ac": True, "battery_percent": 100}), \
             patch("ulum.core.orchestrator.run_cmd_stream") as mock_stream:
            dry_res = orc.execute_updates_batch(dry_run=True)
            live_res = orc.execute_updates_batch(dry_run=False)

        assert dry_res == []
        assert live_res == []
        mock_stream.assert_not_called()
        orc.adapters["fwupd"].execute_update.assert_not_called()

    def test_should_fail_closed_with_exit_2_on_unmapped_privileged_command(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["snap"])
        orc.adapters["snap"].is_available = lambda: True
        orc.adapters["snap"].execute_update = MagicMock()

        with patch("ulum.core.orchestrator.run_cmd_stream") as mock_stream:
            results = orc.execute_updates_batch(targets=["snap:--devmode"])

        mock_stream.assert_not_called()
        orc.adapters["snap"].execute_update.assert_not_called()
        assert len(results) == 1
        assert results[0][0] == "snap"
        assert results[0][1].success is False
        assert results[0][1].exit_code == 2
        assert "unmapped" in (results[0][1].error_summary or "").lower()

    def test_should_split_flatpak_system_and_user_targets_without_deleting_failed_user_update(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["flatpak"])
        orc.adapters["flatpak"].is_available = lambda: True
        orc.repo.save_updates([
            UpdateRecord(
                application=ApplicationRecord(
                    source=SourceType.FLATPAK,
                    source_scope=ScopeType.SYSTEM,
                    package_id="org.example.Sys",
                    display_name="Sys",
                    installed_version="1.0",
                ),
                available_version="1.1",
            ),
            UpdateRecord(
                application=ApplicationRecord(
                    source=SourceType.FLATPAK,
                    source_scope=ScopeType.USER,
                    package_id="org.example.User",
                    display_name="User",
                    installed_version="1.0",
                ),
                available_version="1.1",
            ),
        ])
        orc.adapters["flatpak"].execute_update = MagicMock(
            return_value=ExecutionResult(success=False, exit_code=1, stderr="user failed")
        )

        def fake_stream(cmd, **kwargs):
            assert json.loads(cmd[2]) == [["flatpak-system-update", "org.example.Sys"]]
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with patch("ulum.core.orchestrator.run_cmd_stream", side_effect=fake_stream):
            results = orc.execute_updates_batch(
                targets=["flatpak:org.example.Sys", "flatpak:org.example.User"]
            )

        assert len(results) == 2
        assert results[0][1].success is True
        assert results[1][1].success is False
        orc.adapters["flatpak"].execute_update.assert_called_once()
        assert orc.adapters["flatpak"].execute_update.call_args[0][0] == ["org.example.User"]
        remaining = {(r["source_scope"], r["package_id"]) for r in orc.repo.get_updates(source="flatpak")}
        assert remaining == {("user", "org.example.User")}

    def test_should_block_fwupd_when_power_guard_fails(self, tmp_path: Path):
        orc = self._make_orchestrator(tmp_path, ["fwupd"])
        orc.adapters["fwupd"].is_available = lambda: True

        with patch("ulum.core.preflight.check_power_state", return_value={"on_ac": False, "battery_percent": 15}), \
             patch("ulum.core.orchestrator.run_cmd_stream") as mock_stream:
            results = orc.execute_updates_batch(targets=["fwupd:abc123"])

        mock_stream.assert_not_called()
        assert len(results) == 1
        assert results[0][0] == "fwupd"
        assert results[0][1].success is False
        assert "battery" in (results[0][1].error_summary or "").lower()


class TestOperationDrawerPhaseMarkers:
    def test_parse_phase_marker(self):
        from ulum.gui.drawer import parse_phase_marker

        assert parse_phase_marker("[ULUM_PHASE:apt]") == ("phase", "apt", None)
        assert parse_phase_marker("  [ULUM_PHASE:flatpak]  ") == ("phase", "flatpak", None)
        assert parse_phase_marker("[ULUM_PHASE_DONE:snap:0]") == ("phase_done", "snap", 0)
        assert parse_phase_marker("[ULUM_PHASE_DONE:apt:100]") == ("phase_done", "apt", 100)
        assert parse_phase_marker("Hit:1 https://archive.ubuntu.com noble InRelease") is None
        assert parse_phase_marker("[ULUM_PHASE:bad space]") is None

    def test_append_line_updates_progress_label_for_phase_markers(self):
        from ulum.gui.drawer import OperationDrawer

        drawer = OperationDrawer(on_cancel=lambda: None)
        drawer.start("System Update")

        drawer.append_line("[ULUM_PHASE:apt]")
        assert drawer.current_phase == "apt"
        assert drawer.progress.get_text() == "Updating APT..."

        drawer.append_line("Reading package lists...")
        assert drawer.progress.get_text() == "Reading package lists..."

        drawer.append_line("[ULUM_PHASE_DONE:apt:0]")
        assert drawer.progress.get_text() == "APT complete"

        drawer.append_line("[ULUM_PHASE:snap]")
        assert drawer.current_phase == "snap"
        assert drawer.progress.get_text() == "Updating SNAP..."

        drawer.append_line("[ULUM_PHASE_DONE:snap:1]")
        assert drawer.progress.get_text() == "SNAP failed (exit 1)"
