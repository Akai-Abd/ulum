"""Unit tests for Batch 1-3 features: uninstall safety, selective cleanup, changelogs, snapshots, and helper gaps."""
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from ulum.adapters.apt import AptAdapter
from ulum.adapters.flatpak import FlatpakAdapter, is_flatpak_runtime
from ulum.adapters.snap import SnapAdapter, is_snap_base
from ulum.core.config import UlumConfig
from ulum.core.models import (
    ApplicationRecord,
    CleanupCandidate,
    ConfidenceLevel,
    RemovalPlan,
    ScopeType,
    SourceType,
)
from ulum.core.orchestrator import Orchestrator
from ulum.doctor.health import SystemDoctor
from ulum.removal.kernels import KernelCleaner
from ulum.removal.planner import RemovalPlanner
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["cmd"], returncode, stdout=stdout, stderr=stderr)


def test_parse_apt_removal_simulation_extracts_packages_orphans_and_freed_bytes():
    sample = """Reading package lists...
Building dependency tree...
The following packages were automatically installed and are no longer required:
  libfoo1 libbar2
Use 'apt autoremove' to remove them.
The following packages will be REMOVED:
  obs-studio* libobs0*
0 upgraded, 0 newly installed, 2 to remove and 1 not upgraded.
After this operation, 42.5 MB disk space will be freed.
Purg obs-studio [30.1.2-1]
Purg libobs0 [30.1.2-1]
"""
    removed, orphans, freed = AptAdapter.parse_apt_removal_simulation(sample, "obs-studio")
    assert removed == ["obs-studio", "libobs0"]
    assert orphans == ["libfoo1", "libbar2"]
    assert freed > 40 * 1024 * 1024


def test_apt_build_removal_plan_includes_dry_run_preview_and_freed_size(tmp_path):
    target = ApplicationRecord(
        source=SourceType.APT,
        source_scope=ScopeType.SYSTEM,
        package_id="obs-studio",
        display_name="OBS Studio",
        installed_version="30.1.2",
    )
    sim_out = """The following packages were automatically installed and are no longer required:
  libunused0
Use 'apt autoremove' to remove them.
The following packages will be REMOVED:
  obs-studio*
After this operation, 10 MB disk space will be freed.
Purg obs-studio [30.1.2]
"""
    adapter = AptAdapter()
    with patch("ulum.adapters.apt.run_cmd") as mock_run:
        def _fake_cmd(cmd, **_kw):
            if cmd[:3] == ["apt-get", "-s", "purge"]:
                return _cp(stdout=sim_out)
            if cmd[:2] == ["apt-cache", "rdepends"]:
                return _cp(stdout="obs-studio\nReverse Depends:\n")
            return _cp()

        mock_run.side_effect = _fake_cmd
        planner = RemovalPlanner(adapter)
        plan = planner.create_plan(target, complete=True)

    assert plan.packages_to_remove == ["obs-studio"]
    assert plan.dependencies_to_remove == ["libunused0"]
    assert plan.freed_package_bytes >= 9 * 1024 * 1024
    assert plan.estimated_freed_bytes >= plan.freed_package_bytes


def test_apt_execute_native_removal_runs_autoremove_when_opted_in():
    target = ApplicationRecord(
        source=SourceType.APT,
        source_scope=ScopeType.SYSTEM,
        package_id="obs-studio",
        display_name="OBS Studio",
        installed_version="30.1.2",
    )
    plan = RemovalPlan(
        application=target,
        complete=True,
        native_command=["apt-get", "purge", "-y", "obs-studio"],
        packages_to_remove=["obs-studio"],
        dependencies_to_remove=["libunused0"],
        cleanup_items=[],
        preserved_items=[],
        autoremove_orphans=True,
    )
    adapter = AptAdapter()
    with patch("ulum.adapters.apt.run_cmd", return_value=_cp(stdout="ok")) as mock_run:
        res = adapter.execute_native_removal(plan)

    assert res.success is True
    calls = [c.args[0] for c in mock_run.call_args_list]
    assert ["apt-get", "purge", "-y", "obs-studio"] in calls
    assert ["apt-get", "autoremove", "-y"] in calls
    assert "libunused0" in res.removed_items


def test_flatpak_runtime_detection_and_dependent_warning():
    runtime = ApplicationRecord(
        source=SourceType.FLATPAK,
        source_scope=ScopeType.SYSTEM,
        package_id="org.gnome.Platform//46",
        display_name="GNOME Platform",
        installed_version="46",
        install_location="/var/lib/flatpak/runtime/org.gnome.Platform",
    )
    app = ApplicationRecord(
        source=SourceType.FLATPAK,
        source_scope=ScopeType.SYSTEM,
        package_id="org.gnome.TextEditor",
        display_name="Text Editor",
        installed_version="46",
        install_location="/var/lib/flatpak/app/org.gnome.TextEditor",
    )
    assert is_flatpak_runtime(runtime) is True
    assert is_flatpak_runtime(app) is False
    assert is_snap_base("core22") is True
    assert is_snap_base("firefox") is False

    adapter = FlatpakAdapter()
    with (
        patch.object(adapter, "list_installed", return_value=[runtime, app]),
        patch("ulum.adapters.flatpak.run_cmd", return_value=_cp(stdout="org.gnome.TextEditor\torg.gnome.Platform/x86_64/46\n")),
    ):
        plan = adapter.build_removal_plan(runtime, complete=True)

    assert plan.permission_reset_id is None
    assert any("org.gnome.TextEditor" in w for w in plan.safety_warnings)


def test_flatpak_complete_uninstall_runs_permission_reset_as_desktop_user():
    app = ApplicationRecord(
        source=SourceType.FLATPAK,
        source_scope=ScopeType.SYSTEM,
        package_id="org.mozilla.firefox",
        display_name="Firefox",
        installed_version="130",
        install_location="/var/lib/flatpak/app/org.mozilla.firefox",
    )
    adapter = FlatpakAdapter()
    with (
        patch.object(adapter, "list_installed", return_value=[app]),
        patch("ulum.adapters.flatpak.get_user_home", return_value=Path("/tmp/nonexistent-ulum-home")),
    ):
        plan = adapter.build_removal_plan(app, complete=True)

    assert plan.permission_reset_id == "org.mozilla.firefox"

    with (
        patch("ulum.adapters.flatpak.run_cmd", return_value=_cp(stdout="uninstalled")) as mock_root,
        patch.object(adapter, "_run_user_flatpak", return_value=_cp(stdout="reset")) as mock_user,
    ):
        res = adapter.execute_native_removal(plan)

    assert res.success is True
    mock_root.assert_called_once()
    mock_user.assert_called_once_with(["flatpak", "permission-reset", "org.mozilla.firefox"])
    assert "flatpak-permissions:org.mozilla.firefox" in res.removed_items


def test_changelogs_across_apt_flatpak_snap_and_orchestrator(temp_db):
    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig())

    with patch("ulum.adapters.apt.run_cmd", return_value=_cp(stdout="firefox (130) unstable; urgency=high\n")), \
         patch.object(orc.adapters["apt"], "is_available", return_value=True):
        assert "firefox (130)" in orc.get_changelog("apt:firefox")

    with patch("ulum.adapters.snap.run_cmd", return_value=_cp(stdout="name: vlc\nsummary: Media player\n")), \
         patch.object(orc.adapters["snap"], "is_available", return_value=True):
        assert "Media player" in orc.get_changelog("snap:vlc")

    flat_adp = orc.adapters["flatpak"]
    with patch.object(flat_adp, "is_available", return_value=True), \
         patch.object(flat_adp, "list_installed", return_value=[]), \
         patch("ulum.adapters.flatpak.run_cmd") as mock_fp:
        mock_fp.side_effect = [
            _cp(stdout="flathub\n"),
            _cp(stdout="Commit: abc123\nSubject: Fix crash\n"),
        ]
        assert "Fix crash" in orc.get_changelog("flatpak:org.mozilla.firefox", scope="system")


def test_snapshot_helper_allowlist_and_create_snapshot():
    assert resolve_helper_command(["snapshot-create", "timeshift", "ULUM pre-update"])[0] == [
        "timeshift", "--create", "--comments", "ULUM pre-update", "--tags", "O"
    ]
    assert resolve_helper_command(["snapshot-create", "snapper", "ULUM pre-update"])[0] == [
        "snapper", "create", "--description", "ULUM pre-update"
    ]
    # Reject unsupported tools and flag injection in comment
    assert resolve_helper_command(["snapshot-create", "rm", "oops"])[0] is None
    assert resolve_helper_command(["snapshot-create", "timeshift", "--delete-all"])[0] is None
    assert map_command_to_helper_args(
        ["timeshift", "--create", "--comments", "ULUM pre-update", "--tags", "O"]
    ) == ["snapshot-create", "timeshift", "ULUM pre-update"]

    with patch("ulum.removal.kernels.run_cmd", return_value=_cp(stdout="Snapshot created")) as mock_run:
        res = KernelCleaner.create_snapshot(tool="timeshift", comment="ULUM test")
    assert res.success is True
    assert mock_run.call_args.args[0][0] == "timeshift"

    btrfs_res = KernelCleaner.create_snapshot(tool="btrfs", comment="ULUM test")
    assert btrfs_res.success is False
    assert "Timeshift or Snapper" in (btrfs_res.error_summary or "")


def test_repair_stale_locks_supports_pkexec_only_environment(tmp_path):
    fake_lock = tmp_path / "lock"
    fake_lock.write_text("", encoding="utf-8")

    with (
        patch("ulum.doctor.health.Path", side_effect=lambda p: fake_lock if str(p).endswith("lock-frontend") else tmp_path / "missing"),
        patch.object(SystemDoctor, "get_holding_pids", return_value=[999999]),
        patch("ulum.doctor.health.os.kill", side_effect=ProcessLookupError()),
        patch("ulum.doctor.health.is_root", return_value=False),
        patch("ulum.doctor.health.command_exists", side_effect=lambda cmd: cmd in ("pkexec", "dpkg", "apt-get")),
        patch("ulum.doctor.health.run_cmd", return_value=_cp()) as mock_run,
    ):
        res = SystemDoctor.repair_stale_locks()

    assert res["success"] is True
    assert str(fake_lock) in res["removed_stale_locks"]
    assert any(c.args[0][:2] == ["rm", "-f"] for c in mock_run.call_args_list)


def test_update_channel_config_and_nightly_self_update(tmp_path):
    import json
    from ulum.core.config import load_config, save_config
    from ulum.utils.self_update import SelfUpdater

    cfg_path = tmp_path / "config.toml"
    cfg = UlumConfig(update_channel="nightly")
    save_config(cfg, config_path=cfg_path)
    loaded = load_config(config_path=cfg_path)
    assert loaded.update_channel == "nightly"

    # Invalid channel falls back safely to stable
    cfg_path.write_text('update_channel = "bogus"\n', encoding="utf-8")
    assert load_config(config_path=cfg_path).update_channel == "stable"

    fake_sha = "a" * 64
    payload = {
        "tag_name": "nightly",
        "name": "ULUM Nightly (Rolling Build)",
        "body": f"Rolling build\nSHA256: `{fake_sha}`",
        "html_url": "https://github.com/Akai-Abd/ulum/releases/tag/nightly",
        "assets": [
            {
                "name": "ulum_0.8.0+nightly.abc1234_all.deb",
                "browser_download_url": "https://github.com/Akai-Abd/ulum/releases/download/nightly/ulum_0.8.0+nightly.abc1234_all.deb",
            }
        ],
    }

    class _FakeResp:
        status = 200

        def read(self, _n=-1):
            return json.dumps(payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    mock_opener = MagicMock()
    mock_opener.open.return_value = _FakeResp()
    with patch("ulum.utils.self_update.urllib.request.build_opener", return_value=mock_opener):
        res_new = SelfUpdater.check_latest_release(current_version="0.8.0", channel="nightly")
        res_same = SelfUpdater.check_latest_release(current_version="0.8.0+nightly.abc1234", channel="nightly")

    assert "/releases/tags/nightly" in mock_opener.open.call_args.args[0].full_url
    assert res_new["success"] is True
    assert res_new["update_available"] is True
    assert res_new["latest_version"] == "0.8.0+nightly.abc1234"
    assert res_new["sha256"] == fake_sha
    assert res_same["update_available"] is False


def test_format_relative_time():
    import datetime
    import pytest
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.gui.window import format_relative_time
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    assert format_relative_time(None) == "Never"
    now = datetime.datetime.now(datetime.timezone.utc)
    assert format_relative_time((now - datetime.timedelta(seconds=10)).isoformat()) == "just now"
    assert format_relative_time((now - datetime.timedelta(minutes=12)).isoformat()) == "12m ago"
    assert format_relative_time((now - datetime.timedelta(hours=3)).isoformat()) == "3h ago"
    assert format_relative_time((now - datetime.timedelta(days=2)).isoformat()) == "2d ago"
