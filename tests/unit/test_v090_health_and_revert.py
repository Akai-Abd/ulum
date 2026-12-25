"""Unit tests for v0.9.0 post-update systemd health baseline & diff (Task 8)."""

import subprocess
from unittest.mock import patch

from ulum.core.health_diff import capture_system_baseline, compute_health_diff


def test_capture_system_baseline_parses_failed_units_and_handles_missing_systemctl():
    out = (
        "nginx.service loaded failed failed A high performance web server\n"
        "bluetooth.service loaded failed failed Bluetooth\n"
    )
    with (
        patch("ulum.core.health_diff.command_exists", return_value=True),
        patch(
            "ulum.core.health_diff.run_cmd",
            return_value=subprocess.CompletedProcess(["systemctl"], 0, out, ""),
        ) as mock_run,
        patch(
            "ulum.core.health_diff.KernelCleaner.get_running_kernel",
            return_value="6.8.0-49-generic",
        ),
    ):
        base = capture_system_baseline()

    assert base == {
        "failed_units": ["bluetooth.service", "nginx.service"],
        "running_kernel": "6.8.0-49-generic",
    }
    mock_run.assert_called_once_with(
        ["systemctl", "--failed", "--plain", "--no-legend", "--no-pager"],
        timeout=5,
        env={"LC_ALL": "C.UTF-8"},
    )

    with (
        patch("ulum.core.health_diff.command_exists", return_value=False),
        patch(
            "ulum.core.health_diff.KernelCleaner.get_running_kernel",
            return_value="6.8.0-49-generic",
        ),
    ):
        missing_base = capture_system_baseline()
    assert missing_base == {
        "failed_units": [],
        "running_kernel": "6.8.0-49-generic",
    }


def test_capture_system_baseline_deduplicates_sorts_and_ignores_noise():
    out = (
        "\n"
        "UNIT LOAD ACTIVE SUB DESCRIPTION\n"
        "● zfs-mount.service loaded failed failed Mount ZFS filesystems\n"
        "apt-daily.timer loaded failed failed Daily apt download activities\n"
        "zfs-mount.service loaded failed failed Mount ZFS filesystems\n"
        "   \n"
        "2 loaded units listed.\n"
    )
    with (
        patch("ulum.core.health_diff.command_exists", return_value=True),
        patch(
            "ulum.core.health_diff.run_cmd",
            return_value=subprocess.CompletedProcess(["systemctl"], 0, out, ""),
        ),
        patch(
            "ulum.core.health_diff.KernelCleaner.get_running_kernel",
            return_value="6.8.0-50-generic",
        ),
    ):
        base = capture_system_baseline()

    assert base["failed_units"] == ["apt-daily.timer", "zfs-mount.service"]
    assert base["running_kernel"] == "6.8.0-50-generic"


def test_capture_system_baseline_fails_open_on_errors():
    for side_effect_or_result in (
        subprocess.CompletedProcess(["systemctl"], 1, "", "System has not been booted with systemd"),
        subprocess.TimeoutExpired(["systemctl"], 5),
        OSError("permission denied"),
        RuntimeError("unexpected failure"),
    ):
        kwargs = (
            {"side_effect": side_effect_or_result}
            if isinstance(side_effect_or_result, Exception)
            else {"return_value": side_effect_or_result}
        )
        with (
            patch("ulum.core.health_diff.command_exists", return_value=True),
            patch("ulum.core.health_diff.run_cmd", **kwargs),
            patch(
                "ulum.core.health_diff.KernelCleaner.get_running_kernel",
                return_value="6.8.0-49-generic",
            ),
        ):
            base = capture_system_baseline()

        assert base == {
            "failed_units": [],
            "running_kernel": "6.8.0-49-generic",
        }


def test_compute_health_diff_identifies_new_and_resolved_failures():
    diff = compute_health_diff(
        {"failed_units": ["old.service", "same.service"], "running_kernel": "6.8.0-49-generic"},
        {"failed_units": ["new-crash.service", "same.service", "alpha.socket"], "running_kernel": "6.8.0-49-generic"},
    )
    assert diff == {
        "new_failed_units": ["alpha.socket", "new-crash.service"],
        "resolved_units": ["old.service"],
        "kernel_changed": False,
        "has_regression": True,
    }


def test_compute_health_diff_detects_kernel_change_without_regression():
    diff = compute_health_diff(
        {"failed_units": ["existing.service"], "running_kernel": "6.8.0-49-generic"},
        {"failed_units": ["existing.service"], "running_kernel": "6.8.0-50-generic"},
    )
    assert diff == {
        "new_failed_units": [],
        "resolved_units": [],
        "kernel_changed": True,
        "has_regression": False,
    }


def test_compute_health_diff_handles_empty_and_missing_keys():
    assert compute_health_diff({}, {}) == {
        "new_failed_units": [],
        "resolved_units": [],
        "kernel_changed": False,
        "has_regression": False,
    }
    assert compute_health_diff(
        {"failed_units": None, "running_kernel": ""},
        {"running_kernel": "6.8.0-50-generic"},
    ) == {
        "new_failed_units": [],
        "resolved_units": [],
        "kernel_changed": False,
        "has_regression": False,
    }


# ---------------------------------------------------------------------------
# Task 9: Allow-listed revert actions, adapter hooks, and Orchestrator.revert_update()
# ---------------------------------------------------------------------------


def test_helper_validates_snap_revert_and_flatpak_commit():
    from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command

    # snap-revert resolve
    cmd, env, err = resolve_helper_command(["snap-revert", "firefox"])
    assert err == "" and cmd == ["snap", "revert", "firefox"]
    assert env == {"LC_ALL": "C.UTF-8"}

    for bad_args in (
        ["snap-revert"],
        ["snap-revert", "--bad"],
        ["snap-revert", "-r"],
        ["snap-revert", "firefox", "extra"],
        ["snap-revert", ""],
    ):
        bad_cmd, _, bad_err = resolve_helper_command(bad_args)
        assert bad_cmd is None and bad_err

    # snap-revert mapping
    assert map_command_to_helper_args(["snap", "revert", "firefox"]) == ["snap-revert", "firefox"]
    assert map_command_to_helper_args(["snap", "revert", "--bad"]) is None
    assert map_command_to_helper_args(["snap", "revert"]) is None
    assert map_command_to_helper_args(["snap", "revert", "a", "b"]) is None

    # flatpak-system-update-commit resolve (40-char and 64-char lowercase hex)
    for sha in ("a" * 40, "0123456789abcdef" * 4):
        fcmd, fenv, ferr = resolve_helper_command(
            ["flatpak-system-update-commit", "org.mozilla.firefox", sha]
        )
        assert ferr == ""
        assert fcmd == [
            "flatpak",
            "update",
            "-y",
            "--noninteractive",
            "--system",
            f"--commit={sha}",
            "org.mozilla.firefox",
        ]
        assert fenv == {"LC_ALL": "C.UTF-8"}

    # Rejected flatpak-system-update-commit cases
    valid_sha = "a" * 64
    for bad_fp in (
        ["flatpak-system-update-commit"],
        ["flatpak-system-update-commit", "org.mozilla.firefox"],
        ["flatpak-system-update-commit", "org.mozilla.firefox", valid_sha, "extra"],
        ["flatpak-system-update-commit", "org.mozilla.firefox", "not-a-sha"],
        ["flatpak-system-update-commit", "org.mozilla.firefox", "a" * 39],
        ["flatpak-system-update-commit", "org.mozilla.firefox", "a" * 65],
        ["flatpak-system-update-commit", "org.mozilla.firefox", "A" * 64],
        ["flatpak-system-update-commit", "org.mozilla.firefox", f"-{valid_sha}"],
        ["flatpak-system-update-commit", "-foo", valid_sha],
        ["flatpak-system-update-commit", "org.bad..ref", valid_sha],
        ["flatpak-system-update-commit", "org.bad\x00ref", valid_sha],
    ):
        bad_cmd, _, bad_err = resolve_helper_command(bad_fp)
        assert bad_cmd is None and bad_err, f"Expected rejection for {bad_fp!r}"

    # flatpak-system-update-commit mapping
    assert map_command_to_helper_args(
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={valid_sha}", "org.mozilla.firefox"]
    ) == ["flatpak-system-update-commit", "org.mozilla.firefox", valid_sha]
    assert map_command_to_helper_args(
        ["flatpak", "update", "--system", f"--commit={'b' * 40}", "org.mozilla.firefox"]
    ) == ["flatpak-system-update-commit", "org.mozilla.firefox", "b" * 40]

    # Rejected mappings
    for bad_native in (
        ["flatpak", "update", "-y", "--noninteractive", "--system", "--commit=short", "org.mozilla.firefox"],
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={'A' * 64}", "org.mozilla.firefox"],
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={valid_sha}", "--extra", "org.mozilla.firefox"],
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={valid_sha}", "-foo"],
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={valid_sha}", f"--commit={valid_sha}", "org.mozilla.firefox"],
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={valid_sha}"],
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={valid_sha}", "org.a", "org.b"],
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={valid_sha}", "org.bad..ref"],
    ):
        assert map_command_to_helper_args(bad_native) is None, f"Expected None for {bad_native!r}"


def test_snap_adapter_get_active_revision_and_revert_package():
    from ulum.adapters.snap import SnapAdapter

    adapter = SnapAdapter()
    snap_list_out = (
        "Name     Version  Rev   Tracking       Publisher  Notes\n"
        "firefox  133.0    5437  latest/stable  mozilla**  -\n"
    )
    with (
        patch.object(adapter, "is_available", return_value=True),
        patch(
            "ulum.adapters.snap.run_cmd",
            return_value=subprocess.CompletedProcess(["snap"], 0, snap_list_out, ""),
        ) as mock_run,
    ):
        assert adapter.get_active_revision("firefox") == "5437"
    mock_run.assert_called_once_with(["snap", "list", "firefox"], env={"LC_ALL": "C.UTF-8"}, timeout=15)

    # Non-numeric revision or error fails open to None
    with (
        patch.object(adapter, "is_available", return_value=True),
        patch(
            "ulum.adapters.snap.run_cmd",
            return_value=subprocess.CompletedProcess(["snap"], 0, "Name Version Rev\nfirefox 133.0 x1\n", ""),
        ),
    ):
        assert adapter.get_active_revision("firefox") is None

    with (
        patch.object(adapter, "is_available", return_value=True),
        patch("ulum.adapters.snap.run_cmd", side_effect=OSError("boom")),
    ):
        assert adapter.get_active_revision("firefox") is None

    with patch.object(adapter, "is_available", return_value=False):
        assert adapter.get_active_revision("firefox") is None

    # revert_package executes with require_root=True
    with patch(
        "ulum.adapters.snap.run_cmd",
        return_value=subprocess.CompletedProcess(["snap"], 0, "firefox reverted to 132.0\n", ""),
    ) as mock_revert:
        res = adapter.revert_package("firefox")
    assert res.success is True and res.exit_code == 0
    assert "reverted" in res.stdout
    mock_revert.assert_called_once_with(
        ["snap", "revert", "firefox"],
        require_root=True,
        timeout=600,
        env={"LC_ALL": "C.UTF-8"},
    )

    with patch(
        "ulum.adapters.snap.run_cmd",
        return_value=subprocess.CompletedProcess(["snap"], 1, "", "no previous revision"),
    ):
        fail = adapter.revert_package("firefox")
    assert fail.success is False and fail.exit_code == 1
    assert "no previous revision" in (fail.error_summary or "")


def test_flatpak_adapter_get_active_commit_and_revert_to_commit():
    from ulum.adapters.flatpak import FlatpakAdapter

    adapter = FlatpakAdapter()
    sha = "c" * 64

    with (
        patch.object(adapter, "is_available", return_value=True),
        patch(
            "ulum.adapters.flatpak.run_cmd",
            return_value=subprocess.CompletedProcess(["flatpak"], 0, f"{sha}\n", ""),
        ) as mock_sys,
    ):
        assert adapter.get_active_commit("org.mozilla.firefox", scope="system") == sha
    mock_sys.assert_called_once_with(
        ["flatpak", "info", "--show-commit", "--system", "org.mozilla.firefox"],
        env=adapter._flatpak_env(),
        timeout=15,
    )

    with (
        patch.object(adapter, "is_available", return_value=True),
        patch.object(
            adapter,
            "_run_user_flatpak",
            return_value=subprocess.CompletedProcess(["flatpak"], 0, f"{sha}\n", ""),
        ) as mock_user,
    ):
        assert adapter.get_active_commit("org.mozilla.firefox", scope="user") == sha
    mock_user.assert_called_once_with(
        ["flatpak", "info", "--show-commit", "--user", "org.mozilla.firefox"],
        timeout=15,
    )

    # Invalid output or errors fail open to None
    with (
        patch.object(adapter, "is_available", return_value=True),
        patch(
            "ulum.adapters.flatpak.run_cmd",
            return_value=subprocess.CompletedProcess(["flatpak"], 0, "not-a-commit\n", ""),
        ),
    ):
        assert adapter.get_active_commit("org.mozilla.firefox") is None

    with (
        patch.object(adapter, "is_available", return_value=True),
        patch("ulum.adapters.flatpak.run_cmd", side_effect=RuntimeError("boom")),
    ):
        assert adapter.get_active_commit("org.mozilla.firefox") is None

    # revert_to_commit rejects invalid SHA or flag-like package ID without running any command
    with (
        patch("ulum.adapters.flatpak.run_cmd") as mock_cmd,
        patch.object(adapter, "_run_user_flatpak") as mock_user_cmd,
    ):
        bad_sha = adapter.revert_to_commit("org.mozilla.firefox", "bad-sha", scope="system")
        assert bad_sha.success is False and bad_sha.exit_code == 2
        bad_pkg = adapter.revert_to_commit("-bad", sha, scope="system")
        assert bad_pkg.success is False and bad_pkg.exit_code == 2
        bad_upper = adapter.revert_to_commit("org.mozilla.firefox", "C" * 64, scope="user")
        assert bad_upper.success is False and bad_upper.exit_code == 2
        mock_cmd.assert_not_called()
        mock_user_cmd.assert_not_called()

    # Valid system scope revert
    with patch(
        "ulum.adapters.flatpak.run_cmd",
        return_value=subprocess.CompletedProcess(["flatpak"], 0, "updated\n", ""),
    ) as mock_sys_rev:
        res_sys = adapter.revert_to_commit("org.mozilla.firefox", sha, scope="system")
    assert res_sys.success is True
    mock_sys_rev.assert_called_once_with(
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={sha}", "org.mozilla.firefox"],
        require_root=True,
        timeout=1800,
        env=adapter._flatpak_env(),
    )

    # Valid user scope revert
    with patch.object(
        adapter,
        "_run_user_flatpak",
        return_value=subprocess.CompletedProcess(["flatpak"], 0, "updated\n", ""),
    ) as mock_user_rev:
        res_user = adapter.revert_to_commit("org.mozilla.firefox", sha, scope="user")
    assert res_user.success is True
    mock_user_rev.assert_called_once_with(
        ["flatpak", "update", "-y", "--noninteractive", "--user", f"--commit={sha}", "org.mozilla.firefox"],
        timeout=1800,
    )


def test_orchestrator_execute_updates_records_rollback_meta_and_health_diff(tmp_path):
    import json
    from unittest.mock import MagicMock

    from ulum.core.config import UlumConfig
    from ulum.core.models import ApplicationRecord, ExecutionResult, ScopeType, SourceType, UpdateRecord
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "test.db")
    repo = Repository(conn)
    orc = Orchestrator(repo, UlumConfig())

    sha = "d" * 64
    repo.save_updates(
        [
            UpdateRecord(
                application=ApplicationRecord(SourceType.SNAP, ScopeType.SYSTEM, "firefox", "Firefox", "132"),
                available_version="133",
            ),
            UpdateRecord(
                application=ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.test.App", "Test App", "1.0"),
                available_version="1.1",
            ),
        ]
    )

    orc.adapters["snap"].is_available = MagicMock(return_value=True)
    orc.adapters["snap"].get_active_revision = MagicMock(return_value="4001")
    orc.adapters["snap"].execute_update = MagicMock(return_value=ExecutionResult(True, 0, "ok"))

    orc.adapters["flatpak"].is_available = MagicMock(return_value=True)
    orc.adapters["flatpak"].get_active_commit = MagicMock(return_value=sha)
    orc.adapters["flatpak"].execute_update = MagicMock(return_value=ExecutionResult(True, 0, "ok"))

    baselines = [
        {"failed_units": ["old.service"], "running_kernel": "6.8.0-49-generic"},
        {"failed_units": ["old.service", "broken.service"], "running_kernel": "6.8.0-49-generic"},
    ]
    with patch("ulum.core.orchestrator.capture_system_baseline", side_effect=baselines):
        orc.execute_updates(
            targets=["snap:firefox", "flatpak:org.test.App"],
            target_scopes={"flatpak:org.test.App": "user"},
            dry_run=False,
        )

    assert orc._last_health_diff == {
        "new_failed_units": ["broken.service"],
        "resolved_units": [],
        "kernel_changed": False,
        "has_regression": True,
    }
    orc.adapters["flatpak"].get_active_commit.assert_called_once_with("org.test.App", scope="user")

    hist = repo.get_update_history(limit=10)
    by_pkg = {row["package_id"]: json.loads(row["metadata_json"]) for row in hist}
    assert by_pkg["firefox"]["prev_revision"] == "4001"
    assert by_pkg["org.test.App"]["prev_commit"] == sha
    assert by_pkg["org.test.App"]["source_scope"] == "user"

    # Dry-run resets _last_health_diff to None and does not capture baseline
    with patch("ulum.core.orchestrator.capture_system_baseline") as mock_base:
        orc.execute_updates(targets=["snap:firefox"], dry_run=True)
    assert orc._last_health_diff is None
    mock_base.assert_not_called()


def test_orchestrator_revert_update_snap_flatpak_and_apt_guidance(tmp_path):
    import json
    from unittest.mock import MagicMock

    from ulum.core.config import UlumConfig
    from ulum.core.models import ExecutionResult
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "test.db")
    repo = Repository(conn)
    orc = Orchestrator(repo, UlumConfig())

    # Snap revert
    snap_id = repo.record_update_history(
        "snap",
        "firefox",
        "124",
        "125",
        "success",
        0,
        "2026-12-25T00:00:00Z",
        "2026-12-25T00:01:00Z",
        metadata_json=json.dumps({"prev_revision": "4001"}),
    )
    orc.adapters["snap"].is_available = MagicMock(return_value=True)
    orc.adapters["snap"].revert_package = MagicMock(return_value=ExecutionResult(True, 0, "reverted"))

    dry_snap = orc.revert_update(snap_id, dry_run=True)
    assert dry_snap.success is True and "snap revert firefox" in dry_snap.stdout
    orc.adapters["snap"].revert_package.assert_not_called()

    res_snap = orc.revert_update(snap_id, dry_run=False)
    assert res_snap.success is True
    orc.adapters["snap"].revert_package.assert_called_once_with("firefox")

    # Flatpak revert (with prev_commit)
    sha = "b" * 64
    fp_id = repo.record_update_history(
        "flatpak",
        "org.mozilla.firefox",
        "124",
        "125",
        "success",
        0,
        "2026-12-25T00:00:00Z",
        "2026-12-25T00:01:00Z",
        metadata_json=json.dumps({"source_scope": "user", "prev_commit": sha}),
    )
    orc.adapters["flatpak"].is_available = MagicMock(return_value=True)
    orc.adapters["flatpak"].revert_to_commit = MagicMock(return_value=ExecutionResult(True, 0, "pinned"))

    dry_fp = orc.revert_update(fp_id, dry_run=True)
    assert dry_fp.success is True and f"--commit={sha}" in dry_fp.stdout and "--user" in dry_fp.stdout
    orc.adapters["flatpak"].revert_to_commit.assert_not_called()

    res_fp = orc.revert_update(fp_id, dry_run=False)
    assert res_fp.success is True
    orc.adapters["flatpak"].revert_to_commit.assert_called_once_with("org.mozilla.firefox", sha, scope="user")

    # Flatpak revert without prev_commit
    fp_missing_id = repo.record_update_history(
        "flatpak",
        "org.mozilla.firefox",
        "124",
        "125",
        "success",
        0,
        "2026-12-25T00:00:00Z",
        "2026-12-25T00:01:00Z",
    )
    res_fp_missing = orc.revert_update(fp_missing_id, dry_run=False)
    assert res_fp_missing.success is False and res_fp_missing.exit_code == 1
    assert "commit" in (res_fp_missing.error_summary or "").lower()

    # APT advisory guidance (cached .deb + snapshot tool)
    cache_dir = tmp_path / "apt_cache"
    cache_dir.mkdir()
    cached_deb = cache_dir / "curl_8.5.0-1_amd64.deb"
    cached_deb.write_bytes(b"deb")
    apt_id = repo.record_update_history(
        "apt",
        "curl:amd64",
        "8.5.0-1",
        "8.6.0-1",
        "success",
        0,
        "2026-12-25T00:00:00Z",
        "2026-12-25T00:01:00Z",
    )
    with (
        patch("ulum.core.orchestrator._APT_CACHE_DIR", cache_dir),
        patch("ulum.core.orchestrator.KernelCleaner.detect_snapshot_tool", return_value="timeshift"),
    ):
        res_apt = orc.revert_update(apt_id, dry_run=False)
    assert res_apt.success is False and res_apt.exit_code == 0
    assert "8.5.0-1" in res_apt.stdout
    assert str(cached_deb) in res_apt.stdout
    assert "timeshift" in res_apt.stdout.lower()
    assert res_apt.error_summary == "Manual APT downgrade required"

    # Missing ID, non-success status, unsupported source
    res_missing = orc.revert_update(99999, dry_run=False)
    assert res_missing.success is False and res_missing.exit_code == 1
    assert "not found" in (res_missing.error_summary or "").lower()

    failed_id = repo.record_update_history(
        "snap",
        "vlc",
        "3.0",
        "3.1",
        "failed",
        1,
        "2026-12-25T00:00:00Z",
        "2026-12-25T00:01:00Z",
    )
    res_non_ok = orc.revert_update(failed_id, dry_run=False)
    assert res_non_ok.success is False and res_non_ok.exit_code == 1
    assert "failed" in (res_non_ok.error_summary or "").lower()

    appimage_id = repo.record_update_history(
        "appimage",
        "obsidian",
        "1.6",
        "1.7",
        "success",
        0,
        "2026-12-25T00:00:00Z",
        "2026-12-25T00:01:00Z",
    )
    res_unsup = orc.revert_update(appimage_id, dry_run=False)
    assert res_unsup.success is False and res_unsup.exit_code == 1

    # Verify operation_history rows recorded with operation_type="revert" (dry-runs NOT recorded)
    ops = repo.conn.execute(
        "SELECT operation_type, target_id, source, status FROM operation_history WHERE operation_type = 'revert' ORDER BY id ASC"
    ).fetchall()
    assert [(r["operation_type"], r["target_id"], r["source"], r["status"]) for r in ops] == [
        ("revert", "snap:firefox", "snap", "success"),
        ("revert", "flatpak:org.mozilla.firefox", "flatpak", "success"),
        ("revert", "flatpak:org.mozilla.firefox", "flatpak", "failed"),
        ("revert", "apt:curl:amd64", "apt", "failed"),
        ("revert", "appimage:obsidian", "appimage", "failed"),
    ]


def test_helper_and_flatpak_reject_trailing_newlines():
    from ulum.adapters.flatpak import FlatpakAdapter
    from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command

    valid_sha = "a" * 64
    sha_with_nl = valid_sha + "\n"

    # Helper resolve rejections for trailing newlines
    for bad in (
        ["snap-revert", "firefox\n"],
        ["flatpak-system-update-commit", "org.mozilla.firefox\n", valid_sha],
        ["flatpak-system-update-commit", "org.mozilla.firefox", sha_with_nl],
    ):
        cmd, _, err = resolve_helper_command(bad)
        assert cmd is None and err, f"Expected rejection for {bad!r}"

    # Helper map rejections for trailing newlines
    for bad_native in (
        ["snap", "revert", "firefox\n"],
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={sha_with_nl}", "org.mozilla.firefox"],
        ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={valid_sha}", "org.mozilla.firefox\n"],
    ):
        assert map_command_to_helper_args(bad_native) is None, f"Expected None for {bad_native!r}"

    # FlatpakAdapter.revert_to_commit rejects trailing newline in SHA or ref
    adapter = FlatpakAdapter()
    with (
        patch("ulum.adapters.flatpak.run_cmd") as mock_cmd,
        patch.object(adapter, "_run_user_flatpak") as mock_user_cmd,
    ):
        res_nl_sha = adapter.revert_to_commit("org.mozilla.firefox", sha_with_nl, scope="system")
        res_nl_ref = adapter.revert_to_commit("org.mozilla.firefox\n", valid_sha, scope="system")
        assert res_nl_sha.success is False and res_nl_sha.exit_code == 2
        assert res_nl_ref.success is False and res_nl_ref.exit_code == 2
        mock_cmd.assert_not_called()
        mock_user_cmd.assert_not_called()


def test_orchestrator_apt_cache_matching_strict_version_epoch_and_file_type(tmp_path):
    import json
    from unittest.mock import MagicMock

    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "test.db")
    repo = Repository(conn)
    orc = Orchestrator(repo, UlumConfig())

    cache_dir = tmp_path / "apt_cache"
    cache_dir.mkdir()

    # Longer version prefixes must NOT match 8.5.0-1
    (cache_dir / "curl_8.5.0-10_amd64.deb").write_bytes(b"deb")
    (cache_dir / "curl_8.5.0-1ubuntu2_amd64.deb").write_bytes(b"deb")

    # Directory and symlink ending in .deb for exact version must NOT match
    (cache_dir / "wget_1.21-1_amd64.deb").mkdir()
    real_target = tmp_path / "other.deb"
    real_target.write_bytes(b"deb")
    (cache_dir / "sed_4.9-1_amd64.deb").symlink_to(real_target)

    # Epoch colon encoded as %3a MUST match
    epoch_deb = cache_dir / "ffmpeg_1%3a2.3_amd64.deb"
    epoch_deb.write_bytes(b"deb")

    curl_id = repo.record_update_history(
        "apt", "curl", "8.5.0-1", "8.6.0-1", "success", 0,
        "2026-12-25T00:00:00Z", "2026-12-25T00:01:00Z",
    )
    wget_id = repo.record_update_history(
        "apt", "wget", "1.21-1", "1.22-1", "success", 0,
        "2026-12-25T00:00:00Z", "2026-12-25T00:01:00Z",
    )
    sed_id = repo.record_update_history(
        "apt", "sed", "4.9-1", "4.10-1", "success", 0,
        "2026-12-25T00:00:00Z", "2026-12-25T00:01:00Z",
    )
    ffmpeg_id = repo.record_update_history(
        "apt", "ffmpeg", "1:2.3", "1:2.4", "success", 0,
        "2026-12-25T00:00:00Z", "2026-12-25T00:01:00Z",
    )

    # Also verify Orchestrator.revert_update rejects Flatpak prev_commit with trailing newline
    fp_nl_id = repo.record_update_history(
        "flatpak", "org.mozilla.firefox", "124", "125", "success", 0,
        "2026-12-25T00:00:00Z", "2026-12-25T00:01:00Z",
        metadata_json=json.dumps({"source_scope": "system", "prev_commit": "e" * 64 + "\n"}),
    )
    orc.adapters["flatpak"].revert_to_commit = MagicMock()

    with (
        patch("ulum.core.orchestrator._APT_CACHE_DIR", cache_dir),
        patch("ulum.core.orchestrator.KernelCleaner.detect_snapshot_tool", return_value=None),
    ):
        res_curl = orc.revert_update(curl_id, dry_run=True)
        res_wget = orc.revert_update(wget_id, dry_run=True)
        res_sed = orc.revert_update(sed_id, dry_run=True)
        res_ffmpeg = orc.revert_update(ffmpeg_id, dry_run=True)
        res_fp_nl = orc.revert_update(fp_nl_id, dry_run=True)

    assert "Cached package found" not in res_curl.stdout
    assert "8.5.0-10" not in res_curl.stdout and "8.5.0-1ubuntu2" not in res_curl.stdout
    assert "Cached package found" not in res_wget.stdout
    assert "Cached package found" not in res_sed.stdout
    assert str(epoch_deb) in res_ffmpeg.stdout
    assert res_fp_nl.success is False and res_fp_nl.exit_code == 1
    orc.adapters["flatpak"].revert_to_commit.assert_not_called()


# ---------------------------------------------------------------------------
# Task 10: CLI `ulum revert`, versioned history table, GUI revert & health alert
# ---------------------------------------------------------------------------


def test_cli_revert_command_invokes_orchestrator_with_yes_and_dry_run():
    from typer.testing import CliRunner
    from ulum.cli.app import app
    from ulum.core.models import ExecutionResult

    runner = CliRunner()
    with patch("ulum.cli.app.get_orchestrator") as mock_orc:
        mock_orc.return_value.revert_update.return_value = ExecutionResult(True, 0, "Reverted snap firefox")
        res = runner.invoke(app, ["revert", "7", "--yes"])
    assert res.exit_code == 0
    mock_orc.return_value.revert_update.assert_called_once_with(7, dry_run=False)
    assert "Reverted" in res.stdout

    with (
        patch("ulum.cli.app.get_orchestrator") as mock_orc,
        patch("ulum.cli.app.typer.confirm") as mock_confirm,
    ):
        mock_orc.return_value.revert_update.return_value = ExecutionResult(
            True, 0, "Dry-run command: snap revert firefox"
        )
        res_dry = runner.invoke(app, ["revert", "8", "--dry-run"])
    assert res_dry.exit_code == 0
    mock_confirm.assert_not_called()
    mock_orc.return_value.revert_update.assert_called_once_with(8, dry_run=True)
    assert "snap revert firefox" in res_dry.stdout


def test_cli_revert_command_confirm_decline_apt_guidance_and_failure():
    from typer.testing import CliRunner
    from ulum.cli.app import app
    from ulum.core.models import ExecutionResult

    runner = CliRunner()

    # Declined confirmation exits 0 without invoking orchestrator
    with (
        patch("ulum.cli.app.get_orchestrator") as mock_orc,
        patch("ulum.cli.app.typer.confirm", return_value=False) as mock_confirm,
    ):
        res_cancel = runner.invoke(app, ["revert", "9"])
    assert res_cancel.exit_code == 0
    mock_confirm.assert_called_once()
    mock_orc.assert_not_called()

    # APT manual guidance exits 0 cleanly and prints advisory
    with patch("ulum.cli.app.get_orchestrator") as mock_orc:
        mock_orc.return_value.revert_update.return_value = ExecutionResult(
            False,
            0,
            stdout="Manual command: sudo apt-get install curl=8.5.0-1",
            error_summary="Manual APT downgrade required",
        )
        res_apt = runner.invoke(app, ["revert", "10", "--yes"])
    assert res_apt.exit_code == 0
    assert "sudo apt-get install curl=8.5.0-1" in res_apt.stdout
    assert "Manual APT downgrade required" in res_apt.stdout

    # Real error exits non-zero
    with patch("ulum.cli.app.get_orchestrator") as mock_orc:
        mock_orc.return_value.revert_update.return_value = ExecutionResult(
            False,
            1,
            stderr="no previous revision",
            error_summary="no previous revision",
        )
        res_fail = runner.invoke(app, ["revert", "11", "--yes"])
    assert res_fail.exit_code == 1
    assert "no previous revision" in res_fail.stdout


def test_cli_update_prints_health_diff_warning_on_regression():
    from typer.testing import CliRunner
    from ulum.cli.app import app
    from ulum.core.config import UlumConfig
    from ulum.core.models import ExecutionResult

    runner = CliRunner()
    with (
        patch("ulum.cli.app.get_orchestrator") as mock_orc,
        patch("ulum.cli.app._evaluate_preflight_safe", return_value={"warnings": [], "has_critical_warning": False}),
        patch("ulum.cli.app.get_reboot_status", return_value={"required": False, "packages": []}),
    ):
        orc = mock_orc.return_value
        orc.config = UlumConfig(require_confirmation=False)
        orc.get_update_download_summary.return_value = {
            "total_bytes": 0,
            "formatted_size": "0.0 B",
            "is_large_download": False,
            "warning": None,
        }
        orc.execute_updates.return_value = [("snap", ExecutionResult(True, 0, "ok"))]
        orc._last_health_diff = {
            "new_failed_units": ["nginx.service", "foo.timer"],
            "resolved_units": [],
            "kernel_changed": False,
            "has_regression": True,
        }
        res = runner.invoke(app, ["update", "snap:firefox", "--yes"])
    assert res.exit_code == 0
    assert "nginx.service" in res.stdout
    assert "foo.timer" in res.stdout


def test_print_history_table_shows_id_and_version_transition(capsys):
    from ulum.cli.display import print_history_table

    print_history_table(
        [
            {
                "id": 3,
                "source": "apt",
                "package_id": "curl",
                "previous_version": "8.5",
                "new_version": "8.6",
                "status": "success",
                "started_at": "2026-12-25T01:00:00",
            },
            {
                "id": 4,
                "source": "snap",
                "package_id": "firefox",
                "previous_version": None,
                "new_version": "",
                "status": "success",
                "started_at": "2026-12-25T01:05:00",
            },
        ],
        kind="update",
    )
    out = capsys.readouterr().out
    assert "ID" in out
    assert "Versions" in out
    assert "8.5 → 8.6" in out
    assert "3" in out and "4" in out
    assert "-" in out

    print_history_table(
        [
            {
                "id": 5,
                "source": "apt",
                "package_id": "nano",
                "status": "success",
                "started_at": "2026-12-25T01:10:00",
            }
        ],
        kind="removal",
    )
    rem_out = capsys.readouterr().out
    assert "Versions" not in rem_out


def test_gui_history_version_transition_can_revert_and_health_diff_alert(tmp_path):
    import json
    import pytest

    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.gui.models import HistoryItem
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    # HistoryItem defaults
    default_item = HistoryItem("1", "snap", "firefox", "success", "2026-12-25")
    assert default_item.version_transition == "-"
    assert default_item.can_revert is False

    conn = init_db(tmp_path / "gui_hist.db")
    repo = Repository(conn)
    valid_sha = "a" * 64
    snap_ok_id = repo.record_update_history(
        "snap", "firefox", "132", "133", "success", 0, "2026-12-25T01:00:00Z", "2026-12-25T01:01:00Z"
    )
    fp_ok_id = repo.record_update_history(
        "flatpak",
        "org.mozilla.firefox",
        "1.0",
        "1.1",
        "success",
        0,
        "2026-12-25T01:02:00Z",
        "2026-12-25T01:03:00Z",
        metadata_json=json.dumps({"prev_commit": valid_sha, "source_scope": "user"}),
    )
    fp_bad_sha_id = repo.record_update_history(
        "flatpak",
        "org.test.BadSha",
        "1.0",
        "1.1",
        "success",
        0,
        "2026-12-25T01:04:00Z",
        "2026-12-25T01:05:00Z",
        metadata_json=json.dumps({"prev_commit": "short"}),
    )
    apt_id = repo.record_update_history(
        "apt", "curl", "8.5", "8.6", "success", 0, "2026-12-25T01:06:00Z", "2026-12-25T01:07:00Z"
    )
    bulk_id = repo.record_update_history(
        "snap", "<bulk>", "1", "2", "success", 0, "2026-12-25T01:08:00Z", "2026-12-25T01:09:00Z"
    )
    failed_id = repo.record_update_history(
        "snap", "vlc", "3.0", "3.1", "failed", 1, "2026-12-25T01:10:00Z", "2026-12-25T01:11:00Z"
    )

    try:
        with (
            patch.object(MainWindow, "_refresh_home_async"),
            patch.object(MainWindow, "_auto_check_updates_async"),
        ):
            win = MainWindow()
        try:
            win.repo = repo
            win.orchestrator.repo = repo
            win.btn_hist_upd.set_active(True)
            win.reload_history_data()

            by_id = {}
            for i in range(win.hist_store.get_n_items()):
                it = win.hist_store.get_item(i)
                by_id[int(it.row_id)] = it

            assert by_id[snap_ok_id].can_revert is True
            assert by_id[snap_ok_id].version_transition == "132 → 133"
            assert by_id[fp_ok_id].can_revert is True
            assert by_id[fp_ok_id].version_transition == "1.0 → 1.1"
            assert by_id[fp_bad_sha_id].can_revert is False
            assert by_id[apt_id].can_revert is False
            assert by_id[bulk_id].can_revert is False
            assert by_id[failed_id].can_revert is False

            # Verify button sensitivity tracks selected item
            snap_pos = None
            for pos in range(win.hist_sort_model.get_n_items()):
                it = win.hist_sort_model.get_item(pos)
                win.hist_selection.set_selected(pos)
                win._sync_history_revert_button()
                assert win.btn_hist_revert.get_sensitive() is it.can_revert
                if int(it.row_id) == snap_ok_id:
                    snap_pos = pos

            # Verify revert click opens confirmation dialog and dispatches revert_update on confirm
            from ulum.core.models import ExecutionResult
            assert snap_pos is not None
            win.hist_selection.set_selected(snap_pos)
            win._sync_history_revert_button()
            with (
                patch("ulum.gui.window.show_confirm_dialog") as mock_confirm,
                patch.object(win, "run_in_background", side_effect=lambda task, done: done(task(), None)),
                patch.object(win.orchestrator, "revert_update", return_value=ExecutionResult(True, 0, "reverted")) as mock_rev,
            ):
                win._on_history_revert_clicked()
                mock_confirm.assert_called_once()
                on_confirm = mock_confirm.call_args.kwargs["on_confirm"]
                on_confirm()
            mock_rev.assert_called_once_with(snap_ok_id, dry_run=False)

            # Verify non-update tab disables revert button
            win.btn_hist_all.set_active(True)
            win.reload_history_data()
            assert win.btn_hist_revert.get_sensitive() is False

            # Verify health-diff warning formatting and stale reset
            win.orchestrator._last_health_diff = {
                "new_failed_units": ["docker.service", "caddy.service"],
                "resolved_units": [],
                "kernel_changed": False,
                "has_regression": True,
            }
            consumed = win._consume_health_diff()
            assert win.orchestrator._last_health_diff is None
            warning_txt = win._format_health_diff_warning(consumed)
            assert "Health Warning" in warning_txt
            assert "docker.service" in warning_txt and "caddy.service" in warning_txt

            # Subsequent consume without new regression produces no warning
            assert win._consume_health_diff() is None
            assert win._format_health_diff_warning(None) == ""
            assert (
                win._format_health_diff_warning(
                    {
                        "new_failed_units": [],
                        "resolved_units": [],
                        "kernel_changed": False,
                        "has_regression": False,
                    }
                )
                == ""
            )
        finally:
            win.destroy()
    except Exception as e:
        if "display" in str(e).lower():
            pytest.skip(f"GTK4 display not available: {e}")
        raise


def test_gui_update_selected_aggregates_health_diff_single_dialog_and_clears_stale():
    import threading
    import pytest

    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.core.models import ExecutionResult
        from ulum.gui.models import UpdateItem
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    try:
        with (
            patch.object(MainWindow, "_refresh_home_async"),
            patch.object(MainWindow, "_auto_check_updates_async"),
        ):
            win = MainWindow()
        try:
            items = [
                UpdateItem("snap", "system", "pkg1", "snap:pkg1", "Normal", "1.0", "1.1", selected=True),
                UpdateItem("snap", "system", "pkg2", "snap:pkg2", "Normal", "2.0", "2.1", selected=True),
            ]
            # Seed stale regression BEFORE running updates
            win.orchestrator._last_health_diff = {
                "has_regression": True,
                "new_failed_units": ["stale.service"],
            }

            diffs_by_target = {
                "snap:pkg1": {"has_regression": True, "new_failed_units": ["nginx.service", "alpha.timer"]},
                "snap:pkg2": {"has_regression": False, "new_failed_units": []},
            }

            def fake_execute(targets, **_kwargs):
                qid = targets[0]
                win.orchestrator._last_health_diff = diffs_by_target[qid]
                return [("snap", ExecutionResult(True, 0, f"updated {qid}"))]

            def run_stream_sync(_label, task, done):
                res = task(lambda _l: None, threading.Event())
                done(res, None)

            with (
                patch.object(win, "_get_target_update_items", return_value=items),
                patch.object(win, "_preflight_info", return_value=(0, False, False)),
                patch.object(win, "_snapshot_preflight_tool", return_value=None),
                patch.object(win, "_confirm_or_proceed_update", side_effect=lambda **kw: kw["on_confirm_options"](False)),
                patch.object(win, "_sync_after_update", side_effect=lambda r: r),
                patch.object(win, "reload_updates_data"),
                patch.object(win, "reload_installed_data"),
                patch.object(win, "reload_history_data"),
                patch.object(win, "run_operation_stream", side_effect=run_stream_sync),
                patch.object(win.orchestrator, "execute_updates", side_effect=fake_execute),
                patch("ulum.gui.window.get_reboot_status", return_value={"required": False, "packages": []}),
                patch("ulum.gui.window.show_info_dialog") as mock_info,
                patch("ulum.gui.window.show_error_dialog") as mock_err,
            ):
                win.on_update_selected_clicked()

            # Single combined dialog containing both completion summary AND pkg1's regression units (no stale.service!)
            mock_err.assert_not_called()
            mock_info.assert_called_once()
            _, heading, body = mock_info.call_args.args
            assert heading == "Update Complete"
            assert "Successfully updated 2 package(s)." in body
            assert "alpha.timer" in body and "nginx.service" in body
            assert "stale.service" not in body
            assert win.orchestrator._last_health_diff is None

            # Subsequent clean run must NOT re-alert stale regression
            win.orchestrator._last_health_diff = {
                "has_regression": True,
                "new_failed_units": ["stale-before-snap.service"],
            }
            with (
                patch.object(win, "_get_target_update_items", return_value=[items[0]]),
                patch.object(win, "_preflight_info", return_value=(0, False, False)),
                patch.object(win, "_snapshot_preflight_tool", return_value="timeshift"),
                patch.object(win, "_confirm_or_proceed_update", side_effect=lambda **kw: kw["on_confirm_options"](True)),
                patch.object(win, "reload_updates_data"),
                patch.object(win, "reload_installed_data"),
                patch.object(win, "reload_history_data"),
                patch.object(win, "run_operation_stream", side_effect=run_stream_sync),
                patch("ulum.gui.window.KernelCleaner.create_snapshot", return_value=ExecutionResult(False, 1, stderr="snap failed", error_summary="snap failed")),
                patch("ulum.gui.window.show_info_dialog") as mock_info2,
                patch("ulum.gui.window.show_error_dialog") as mock_err2,
            ):
                win.on_update_selected_clicked()

            mock_info2.assert_not_called()
            mock_err2.assert_called_once()
            _, _, err_body = mock_err2.call_args.args
            assert "stale-before-snap.service" not in err_body
            assert win.orchestrator._last_health_diff is None
        finally:
            win.destroy()
    except Exception as e:
        if "display" in str(e).lower():
            pytest.skip(f"GTK4 display not available: {e}")
        raise


# ---------------------------------------------------------------------------
# Phase 4 final-review hardening regressions
# ---------------------------------------------------------------------------


def test_snap_adapter_rejects_bad_ids_and_non_matching_list_rows():
    from ulum.adapters.snap import SnapAdapter

    adapter = SnapAdapter()
    with (
        patch.object(adapter, "is_available", return_value=True),
        patch("ulum.adapters.snap.run_cmd") as mock_run,
    ):
        for bad_id in ("", "-bad", "foo\nbar", "foo\rbar"):
            assert adapter.get_active_revision(bad_id) is None
        mock_run.assert_not_called()

    # Non-matching snap list row must NOT fall back to first_data
    mismatched_out = (
        "Name     Version  Rev   Tracking       Publisher  Notes\n"
        "other    1.0      9999  latest/stable  other      -\n"
    )
    with (
        patch.object(adapter, "is_available", return_value=True),
        patch(
            "ulum.adapters.snap.run_cmd",
            return_value=subprocess.CompletedProcess(["snap"], 0, mismatched_out, ""),
        ),
    ):
        assert adapter.get_active_revision("firefox") is None

    # revert_package("-bad") returns failure without invoking run_cmd
    with patch("ulum.adapters.snap.run_cmd") as mock_revert_run:
        res_bad = adapter.revert_package("-bad")
    assert res_bad.success is False and res_bad.exit_code == 2
    mock_revert_run.assert_not_called()


def test_orchestrator_execute_updates_computes_health_diff_on_mid_run_exception(tmp_path):
    from unittest.mock import MagicMock
    import pytest

    from ulum.core.config import UlumConfig
    from ulum.core.models import ExecutionResult
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "mid_exc.db")
    repo = Repository(conn)
    orc = Orchestrator(repo, UlumConfig())

    orc.adapters["snap"].is_available = MagicMock(return_value=True)
    orc.adapters["snap"].get_active_revision = MagicMock(return_value="100")
    orc.adapters["snap"].execute_update = MagicMock(return_value=ExecutionResult(True, 0, "ok"))

    orc.adapters["flatpak"].is_available = MagicMock(return_value=True)
    orc.adapters["flatpak"].get_active_commit = MagicMock(return_value="a" * 64)
    orc.adapters["flatpak"].execute_update = MagicMock(side_effect=RuntimeError("boom on source 2"))

    baselines = [
        {"failed_units": ["old.service"], "running_kernel": "6.8.0-49-generic"},
        {"failed_units": ["old.service", "new-crash.service"], "running_kernel": "6.8.0-49-generic"},
    ]
    with (
        patch("ulum.core.orchestrator.capture_system_baseline", side_effect=baselines),
        pytest.raises(RuntimeError, match="boom on source 2"),
    ):
        orc.execute_updates(
            targets=["snap:firefox", "flatpak:org.test.App"],
            dry_run=False,
        )

    assert orc._last_health_diff == {
        "new_failed_units": ["new-crash.service"],
        "resolved_units": [],
        "kernel_changed": False,
        "has_regression": True,
    }


def test_orchestrator_apt_multiarch_cache_and_shlex_quote(tmp_path):
    import shlex

    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "multiarch.db")
    repo = Repository(conn)
    orc = Orchestrator(repo, UlumConfig())

    cache_dir = tmp_path / "apt cache dir"
    cache_dir.mkdir()
    amd64_deb = cache_dir / "curl_8.5.0-1_amd64.deb"
    amd64_deb.write_bytes(b"amd64")

    i386_id = repo.record_update_history(
        "apt", "curl:i386", "8.5.0-1", "8.6.0-1", "success", 0,
        "2026-12-25T00:00:00Z", "2026-12-25T00:01:00Z",
    )
    special_id = repo.record_update_history(
        "apt", "badpkg;echo", "1.0$(id)", "2.0", "success", 0,
        "2026-12-25T00:00:00Z", "2026-12-25T00:01:00Z",
    )

    with (
        patch("ulum.core.orchestrator._APT_CACHE_DIR", cache_dir),
        patch("ulum.core.orchestrator.KernelCleaner.detect_snapshot_tool", return_value=None),
    ):
        # curl:i386 must NOT match curl_8.5.0-1_amd64.deb
        res_no_match = orc.revert_update(i386_id, dry_run=True)
        assert str(amd64_deb) not in res_no_match.stdout
        assert "Cached package found" not in res_no_match.stdout
        assert f"sudo apt-get install {shlex.quote('curl:i386=8.5.0-1')}" in res_no_match.stdout

        # Now add _all.deb and verify it matches
        all_deb = cache_dir / "curl_8.5.0-1_all.deb"
        all_deb.write_bytes(b"all")
        res_all = orc.revert_update(i386_id, dry_run=True)
        assert str(all_deb) in res_all.stdout
        assert f"sudo apt-get install --allow-downgrades {shlex.quote(str(all_deb))}" in res_all.stdout

        # Add exact _i386.deb (sorts after _all.deb, just confirm amd64 never appears and command quotes spaces)
        cmd_line = next(line for line in res_all.stdout.splitlines() if line.startswith("Manual command: "))
        parsed = shlex.split(cmd_line.removeprefix("Manual command: "))
        assert parsed == ["sudo", "apt-get", "install", "--allow-downgrades", str(all_deb)]

        # Verify _i386.deb matches when _all.deb is removed
        all_deb.unlink()
        i386_deb = cache_dir / "curl_8.5.0-1_i386.deb"
        i386_deb.write_bytes(b"i386")
        res_i386 = orc.revert_update(i386_id, dry_run=True)
        assert str(i386_deb) in res_i386.stdout
        assert str(amd64_deb) not in res_i386.stdout

        # Verify shlex.quote protects pkg=prev_ver fallback
        res_special = orc.revert_update(special_id, dry_run=True)
        spec_line = next(line for line in res_special.stdout.splitlines() if line.startswith("Manual command: "))
        assert shlex.split(spec_line.removeprefix("Manual command: ")) == [
            "sudo",
            "apt-get",
            "install",
            "badpkg;echo=1.0$(id)",
        ]


def test_orchestrator_bulk_execute_updates_captures_dual_scope_rollback_meta(tmp_path):
    import json
    from unittest.mock import MagicMock

    from ulum.core.config import UlumConfig
    from ulum.core.models import ApplicationRecord, ExecutionResult, ScopeType, SourceType, UpdateRecord
    from ulum.core.orchestrator import Orchestrator
    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "bulk_rollback.db")
    repo = Repository(conn)
    orc = Orchestrator(repo, UlumConfig())

    sys_sha = "1" * 64
    usr_sha = "2" * 64
    repo.save_updates(
        [
            UpdateRecord(
                application=ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.dup.App", "Dup", "1.0"),
                available_version="1.1",
            ),
            UpdateRecord(
                application=ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.dup.App", "Dup", "1.0"),
                available_version="1.2",
            ),
        ]
    )
    repo.set_setting("last_check_at", "2099-01-01T00:00:00+00:00")

    fp = orc.adapters["flatpak"]
    fp.is_available = MagicMock(return_value=True)
    fp.execute_update = MagicMock(return_value=ExecutionResult(True, 0, "ok"))
    fp.get_active_commit = MagicMock(side_effect=lambda _pkg, scope="system": usr_sha if scope == "user" else sys_sha)

    with (
        patch.object(orc, "_is_update_cache_stale", return_value=False),
        patch("ulum.core.orchestrator.capture_system_baseline", return_value={"failed_units": [], "running_kernel": "6.8"}),
    ):
        orc.execute_updates(targets=None, source="flatpak", dry_run=False)

    hist = repo.get_update_history(limit=10)
    by_scope = {}
    for row in hist:
        meta = json.loads(row["metadata_json"])
        by_scope[meta["source_scope"]] = meta
    assert by_scope["system"]["prev_commit"] == sys_sha
    assert by_scope["user"]["prev_commit"] == usr_sha


def test_cli_rich_markup_escaping_and_empty_regression_units(capsys):
    from typer.testing import CliRunner
    from ulum.cli.app import app
    from ulum.cli.display import print_history_table
    from ulum.core.config import UlumConfig
    from ulum.core.models import ExecutionResult

    # print_history_table escapes markup tokens in every field
    print_history_table(
        [
            {
                "id": 1,
                "source": "[red]apt[/]",
                "package_id": "pkg[/][bold]",
                "previous_version": "1.0[red]",
                "new_version": "2.0[/]",
                "status": "failed[/red]",
                "started_at": "2026-12-25[red]T01:00",
            }
        ],
        kind="update",
    )
    out = capsys.readouterr().out
    assert "[red]apt[/]" in out
    assert "pkg[/][bold]" in out

    runner = CliRunner()
    # revert_cmd prints raw stdout with markup=False and escapes error_summary
    with patch("ulum.cli.app.get_orchestrator") as mock_orc:
        mock_orc.return_value.revert_update.return_value = ExecutionResult(
            False, 1, stdout="out [red]raw[/]", stderr="[bold]err[/]", error_summary="[red]bad[/]"
        )
        res_rev = runner.invoke(app, ["revert", "42", "--yes"])
    assert res_rev.exit_code == 1
    assert "out [red]raw[/]" in res_rev.stdout
    assert "[red]bad[/]" in res_rev.stdout

    # update_cmd escapes unit names AND avoids trailing colon when new_failed_units is empty
    with (
        patch("ulum.cli.app.get_orchestrator") as mock_orc,
        patch("ulum.cli.app._evaluate_preflight_safe", return_value={"warnings": [], "has_critical_warning": False}),
        patch("ulum.cli.app.get_reboot_status", return_value={"required": False, "packages": []}),
    ):
        orc = mock_orc.return_value
        orc.config = UlumConfig(require_confirmation=False)
        orc.get_update_download_summary.return_value = {
            "total_bytes": 0,
            "formatted_size": "0.0 B",
            "is_large_download": False,
            "warning": None,
        }
        orc.execute_updates.return_value = [("snap", ExecutionResult(True, 0, "ok"))]
        orc._last_health_diff = {
            "new_failed_units": ["[red]evil.service[/]"],
            "resolved_units": [],
            "kernel_changed": False,
            "has_regression": True,
        }
        res_upd = runner.invoke(app, ["update", "snap:firefox", "--yes"])
    assert res_upd.exit_code == 0
    assert "[red]evil.service[/]" in res_upd.stdout

    with (
        patch("ulum.cli.app.get_orchestrator") as mock_orc,
        patch("ulum.cli.app._evaluate_preflight_safe", return_value={"warnings": [], "has_critical_warning": False}),
        patch("ulum.cli.app.get_reboot_status", return_value={"required": False, "packages": []}),
    ):
        orc = mock_orc.return_value
        orc.config = UlumConfig(require_confirmation=False)
        orc.get_update_download_summary.return_value = {
            "total_bytes": 0,
            "formatted_size": "0.0 B",
            "is_large_download": False,
            "warning": None,
        }
        orc.execute_updates.return_value = [("snap", ExecutionResult(True, 0, "ok"))]
        orc._last_health_diff = {
            "new_failed_units": [],
            "resolved_units": [],
            "kernel_changed": False,
            "has_regression": True,
        }
        res_empty = runner.invoke(app, ["update", "snap:firefox", "--yes"])
    assert res_empty.exit_code == 0
    assert "after update." in res_empty.stdout
    assert "after update:" not in res_empty.stdout


def test_gui_revert_double_click_guard_and_cancel_health_warning(tmp_path):
    import threading
    import pytest

    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.core.models import ExecutionResult
        from ulum.gui.models import UpdateItem
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    from ulum.db.database import init_db
    from ulum.db.repository import Repository

    conn = init_db(tmp_path / "revert_race.db")
    repo = Repository(conn)
    snap_id = repo.record_update_history(
        "snap", "firefox", "132", "133", "success", 0, "2026-12-25T01:00:00Z", "2026-12-25T01:01:00Z"
    )

    try:
        with (
            patch.object(MainWindow, "_refresh_home_async"),
            patch.object(MainWindow, "_auto_check_updates_async"),
        ):
            win = MainWindow()
        try:
            win.repo = repo
            win.orchestrator.repo = repo
            win.btn_hist_upd.set_active(True)
            win.reload_history_data()
            win.hist_selection.set_selected(0)
            win._sync_history_revert_button()
            assert win.btn_hist_revert.get_sensitive() is True

            captured_done = []

            def capture_bg(_task, done):
                captured_done.append(done)

            with (
                patch("ulum.gui.window.show_confirm_dialog") as mock_confirm,
                patch.object(win, "run_in_background", side_effect=capture_bg) as mock_bg,
            ):
                win._on_history_revert_clicked()
                mock_confirm.assert_called_once()
                on_confirm = mock_confirm.call_args.kwargs["on_confirm"]
                on_confirm()

                # While in flight, button is disabled and second click is ignored
                assert win._revert_in_progress is True
                assert win.btn_hist_revert.get_sensitive() is False
                win._on_history_revert_clicked()
                assert mock_confirm.call_count == 1
                assert mock_bg.call_count == 1

            # Even if reload_history_data raises inside done(), flag resets and button re-syncs
            with (
                patch.object(win, "reload_history_data", side_effect=RuntimeError("db boom")),
                pytest.raises(RuntimeError, match="db boom"),
            ):
                captured_done[0](ExecutionResult(True, 0, "ok"), None)
            assert win._revert_in_progress is False
            assert win.btn_hist_revert.get_sensitive() is True

            # Verify cancelled update branch still surfaces health_warning dialog for all 3 handlers
            from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord

            repo.save_updates(
                [
                    UpdateRecord(
                        application=ApplicationRecord(SourceType.SNAP, ScopeType.SYSTEM, "pkg1", "Pkg1", "1.0"),
                        available_version="1.1",
                        urgency="Security",
                    )
                ]
            )
            item = UpdateItem("snap", "system", "pkg1", "snap:pkg1", "Security", "1.0", "1.1", selected=True)
            win.upd_store.remove_all()
            win.upd_store.append(item)

            def run_stream_cancelled(_label, task, done):
                res = task(lambda _l: None, threading.Event())
                done(res, None)

            def fake_cancel_exec(**_kwargs):
                win.orchestrator._last_health_diff = {
                    "has_regression": True,
                    "new_failed_units": ["sshd.service"],
                }
                return [("snap", ExecutionResult(False, 130, stderr="cancelled", error_summary="Cancelled by user"))]

            for handler_name in (
                "on_update_security_only_clicked",
                "on_update_selected_clicked",
                "on_update_all_clicked",
            ):
                with (
                    patch.object(win, "_get_target_update_items", return_value=[item]),
                    patch.object(win, "_preflight_info", return_value=(0, False, False)),
                    patch.object(win, "_snapshot_preflight_tool", return_value=None),
                    patch.object(
                        win,
                        "_confirm_or_proceed_update",
                        side_effect=lambda **kw: kw["on_confirm_options"](False)
                        if kw.get("on_confirm_options")
                        else kw["on_proceed"](),
                    ),
                    patch.object(win, "_sync_after_update", side_effect=lambda r: r),
                    patch.object(win, "_is_cancelled_result", return_value=True),
                    patch.object(win, "reload_updates_data"),
                    patch.object(win, "reload_installed_data"),
                    patch.object(win, "reload_history_data"),
                    patch.object(win, "toast") as mock_toast,
                    patch.object(win, "run_operation_stream", side_effect=run_stream_cancelled),
                    patch.object(win.orchestrator, "execute_updates", side_effect=fake_cancel_exec),
                    patch("ulum.gui.window.show_info_dialog") as mock_info,
                ):
                    getattr(win, handler_name)()

                mock_toast.assert_called()
                mock_info.assert_called_once()
                _, heading, body = mock_info.call_args.args
                assert heading == "Update Cancelled"
                assert "Update cancelled." in body
                assert "sshd.service" in body
        finally:
            win.destroy()
    except Exception as e:
        if "display" in str(e).lower():
            pytest.skip(f"GTK4 display not available: {e}")
        raise
