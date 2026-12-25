import subprocess
from pathlib import Path
from unittest.mock import patch

from ulum.core.config import UlumConfig
from ulum.core.models import (
    ApplicationRecord,
    ExecutionResult,
    ScopeType,
    SourceType,
    UpdateRecord,
)
from ulum.core.orchestrator import Orchestrator
from ulum.gui.health import calculate_health_score
from ulum.removal.system_cleanup import SystemCleaner


def test_security_only_skips_excluded_packages(temp_db, monkeypatch):
    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt"], excluded_packages=["apt:held-sec"]))
    held_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "held-sec", "held-sec", "1.0")
    ok_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "openssl", "openssl", "3.0")
    repo.save_updates(
        [UpdateRecord(held_app, "1.1", urgency="Security"), UpdateRecord(ok_app, "3.1", urgency="Security")]
    )

    called_with = []
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(
        orc.adapters["apt"],
        "execute_update",
        lambda targets=None: called_with.append(targets) or ExecutionResult(success=True, exit_code=0),
    )

    orc.execute_updates(security_only=True, dry_run=False)
    assert called_with == [["openssl"]]


def test_health_score_ignores_excluded_security_updates(temp_db):
    repo, _ = temp_db
    held_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "held-sec", "held-sec", "1.0")
    repo.save_updates([UpdateRecord(held_app, "1.1", urgency="Security")])

    res_unfiltered = calculate_health_score(repo)
    assert res_unfiltered["score"] == 95

    res_filtered = calculate_health_score(repo, excluded_packages={"apt:held-sec"})
    assert res_filtered["score"] == 100
    assert res_filtered["deductions"] == []


def test_get_unused_flatpaks_preserves_env_and_parses_output(monkeypatch):
    monkeypatch.setenv("HOME", "/tmp/custom-ulum-home")
    monkeypatch.setenv("XDG_DATA_HOME", "/tmp/custom-xdg")
    monkeypatch.setattr("ulum.removal.system_cleanup.command_exists", lambda _b: True)

    seen_envs = []

    def fake_run(cmd, **kw):
        seen_envs.append((cmd, kw.get("env", {})))
        if "--system" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=(
                    "        ID                          Branch   Op\n"
                    " 1.     org.freedesktop.Platform    23.08    r\n"
                    " 2.     org.gnome.Platform          45       r\n"
                    "Proceed with these changes to the system installation? [Y/n]: "
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="Nothing unused to uninstall\n", stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    unused = SystemCleaner.get_unused_flatpaks()

    assert unused == [
        {"ref": "org.freedesktop.Platform//23.08", "scope": "system"},
        {"ref": "org.gnome.Platform//45", "scope": "system"},
    ]
    assert len(seen_envs) == 2
    for _cmd, env in seen_envs:
        assert env.get("HOME") == "/tmp/custom-ulum-home"
        assert env.get("XDG_DATA_HOME") == "/tmp/custom-xdg"
        assert env.get("LC_ALL") == "C.UTF-8"


def test_ignore_leftover_normalizes_home_and_relative_paths(temp_db, tmp_path, monkeypatch):
    repo, _ = temp_db
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setattr("ulum.core.config.get_user_home", lambda: tmp_path)

    target = tmp_path / ".config" / "ghost-app"
    target.mkdir(parents=True)
    orc = Orchestrator(repo, UlumConfig())

    saved = orc.ignore_leftover("~/.config/ghost-app")
    assert saved == str(target.resolve())
    assert orc.config.ignored_leftovers == [str(target.resolve())]
    assert orc.unignore_leftover("~/.config/ghost-app") is True
    assert orc.config.ignored_leftovers == []


def test_preflight_info_never_runs_live_scan_when_uncached(temp_db, monkeypatch):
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
        win.orchestrator._last_download_summary = None

        def fail_if_called(**_kw):
            raise AssertionError("get_update_download_summary must not run synchronously when uncached")

        monkeypatch.setattr(win.orchestrator, "get_update_download_summary", fail_if_called)
        total, is_large, has_kernel = win._preflight_info(["apt:linux-image-6.8.0-50-generic"], row_sizes=[4096])
        assert total == 4096
        assert is_large is False
        assert has_kernel is True
    finally:
        win.destroy()


def test_security_only_deduplicates_dual_scope_flatpak_updates(temp_db, monkeypatch):
    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["flatpak"]))
    sys_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.Sec", "Sec", "1.0")
    usr_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.example.Sec", "Sec", "1.0")
    repo.save_updates(
        [
            UpdateRecord(sys_app, "1.1", urgency="Security"),
            UpdateRecord(usr_app, "1.1", urgency="Security"),
        ]
    )

    called_targets = []
    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(
        orc.adapters["flatpak"],
        "execute_update",
        lambda targets=None: called_targets.append(list(targets or [])) or ExecutionResult(success=True, exit_code=0),
    )

    orc.execute_updates(security_only=True, dry_run=False)
    # Dual-scope Flatpak must be invoked once (FlatpakAdapter.execute_update handles both scopes)
    assert called_targets == [["org.example.Sec"]]
    # Both scope rows are cleared cleanly
    assert repo.get_updates(source="flatpak") == []


def test_system_cleaner_user_flatpak_uses_run_user_helper(monkeypatch):
    called = []

    def fake_run_user(self, cmd, timeout=300, on_line=None, cancel_event=None):
        called.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr("ulum.adapters.flatpak.FlatpakAdapter._run_user_flatpak", fake_run_user)
    monkeypatch.setattr(
        "ulum.removal.system_cleanup.run_cmd",
        lambda cmd, **kw: (_ for _ in ()).throw(AssertionError(f"Should use _run_user_flatpak, not run_cmd: {cmd}")),
    )

    plan = {
        "apt_orphans": [],
        "apt_cache_bytes": 0,
        "flatpak_unused": [{"ref": "org.gnome.Platform//46", "scope": "user"}],
        "snap_disabled": [],
    }
    res = SystemCleaner.execute_cleanup(plan)
    assert res.success is True
    assert called == [["flatpak", "uninstall", "-y", "--noninteractive", "--user", "--unused"]]
