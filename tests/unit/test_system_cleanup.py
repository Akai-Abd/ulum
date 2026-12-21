import json
import subprocess
from typer.testing import CliRunner

from ulum.cli.app import app
from ulum.core.config import UlumConfig, load_config, save_config
from ulum.core.models import ApplicationRecord, ScopeType, SourceType
from ulum.removal.leftovers import LeftoverScanner
from ulum.removal.system_cleanup import SystemCleaner
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command

runner = CliRunner()


def test_helper_allows_new_cleanup_actions_and_blocks_bad_revs():
    assert resolve_helper_command(["apt-autoremove"])[0] == ["apt-get", "autoremove", "-y"]
    assert resolve_helper_command(["apt-autoclean"])[0] == ["apt-get", "autoclean"]
    assert resolve_helper_command(["flatpak-system-uninstall-unused"])[0] == [
        "flatpak", "uninstall", "-y", "--noninteractive", "--system", "--unused"
    ]
    assert resolve_helper_command(["snap-remove-revision", "firefox", "4848"])[0] == [
        "snap", "remove", "firefox", "--revision=4848"
    ]
    # Reject non-numeric revision and extra args
    assert resolve_helper_command(["snap-remove-revision", "firefox", "abc;rm"])[0] is None
    assert resolve_helper_command(["apt-autoremove", "curl"])[0] is None

    assert map_command_to_helper_args(["apt-get", "autoremove", "-y"]) == ["apt-autoremove"]
    assert map_command_to_helper_args(["apt-get", "autoclean"]) == ["apt-autoclean"]
    assert map_command_to_helper_args(
        ["flatpak", "uninstall", "-y", "--noninteractive", "--system", "--unused"]
    ) == ["flatpak-system-uninstall-unused"]
    assert map_command_to_helper_args(["snap", "remove", "firefox", "--revision=4848"]) == [
        "snap-remove-revision", "firefox", "4848"
    ]


def test_system_cleaner_plan_and_execute(tmp_path, monkeypatch):
    deb = tmp_path / "pkg.deb"
    deb.write_bytes(b"x" * 2048)
    assert SystemCleaner.get_apt_cache_size(tmp_path) == 2048

    monkeypatch.setattr("ulum.removal.system_cleanup.command_exists", lambda _b: True)
    calls = []

    def fake_run_cmd(cmd, **kw):
        calls.append(cmd)
        if cmd[:3] == ["apt-get", "-s", "autoremove"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="Remv libfoo1 [1.0]\nRemv libbar2 [2.0]\n", stderr="")
        if cmd[:3] == ["snap", "list", "--all"]:
            out = (
                "Name     Version  Rev   Tracking       Publisher   Notes\n"
                "firefox  130.0    4848  latest/stable  mozilla     disabled\n"
                "firefox  131.0    4900  latest/stable  mozilla     -\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr("ulum.removal.system_cleanup.run_cmd", fake_run_cmd)
    monkeypatch.setattr(
        "ulum.removal.system_cleanup.SystemCleaner.get_unused_flatpaks",
        classmethod(lambda cls: [{"ref": "org.gnome.Platform//46", "scope": "system"}]),
    )
    monkeypatch.setattr(
        "ulum.removal.system_cleanup.SystemCleaner.get_apt_cache_size",
        classmethod(lambda cls, cache_dir=None: 2048),
    )

    plan = SystemCleaner.plan_cleanup(include_orphans=True, include_cache=True)
    assert plan["apt_orphans"] == ["libbar2", "libfoo1"]
    assert plan["snap_disabled"] == [{"name": "firefox", "revision": "4848"}]
    assert plan["apt_cache_bytes"] == 2048
    assert plan["has_actions"] is True

    res = SystemCleaner.execute_cleanup(plan)
    assert res.success is True
    assert len(res.removed_items) == 4


def test_ignored_leftovers_config_and_scanner(temp_db, tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.toml"
    cfg = UlumConfig(ignored_leftovers=[str(tmp_path / ".config" / "ignored-app")])
    save_config(cfg, cfg_path)
    loaded = load_config(cfg_path)
    assert loaded.ignored_leftovers == [str(tmp_path / ".config" / "ignored-app")]

    repo, _ = temp_db
    repo.save_applications([ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "bash", "bash", "5.2")])
    monkeypatch.setattr("ulum.removal.leftovers.get_user_home", lambda: tmp_path)
    monkeypatch.setattr("ulum.removal.safety.get_user_home", lambda: tmp_path)

    ignored_dir = tmp_path / ".config" / "ignored-app"
    kept_dir = tmp_path / ".config" / "orphan-app"
    ignored_dir.mkdir(parents=True)
    kept_dir.mkdir(parents=True)

    scanner = LeftoverScanner(repo, ignored_paths=[str(ignored_dir)])
    cands = scanner.scan_leftovers()
    paths = [str(c.path) for c in cands]
    assert str(ignored_dir) not in paths
    assert str(kept_dir) in paths


def test_cli_cleanup_orphans_json(monkeypatch):
    monkeypatch.setattr(
        "ulum.removal.system_cleanup.SystemCleaner.plan_cleanup",
        classmethod(
            lambda cls, include_orphans=True, include_cache=True: {
                "apt_orphans": ["libold1"],
                "flatpak_unused": [],
                "snap_disabled": [],
                "apt_cache_bytes": 4096,
                "apt_cache_formatted": "4.0 KB",
                "has_actions": True,
            }
        ),
    )
    res = runner.invoke(app, ["cleanup", "--orphans", "--cache", "--json"])
    assert res.exit_code == 0
    data = json.loads(res.stdout)
    assert data["apt_orphans"] == ["libold1"]
    assert data["has_actions"] is True
