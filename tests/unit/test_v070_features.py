import datetime
import json
from typer.testing import CliRunner

from ulum.cli.app import app
from ulum.core.config import UlumConfig, normalize_qualified_id
from ulum.core.models import (
    ApplicationRecord,
    ExecutionResult,
    ScopeType,
    SourceType,
    UpdateRecord,
)
from ulum.core.orchestrator import Orchestrator
from ulum.core.system import get_reboot_status

runner = CliRunner()


def test_get_reboot_status(tmp_path):
    flag = tmp_path / "reboot-required"
    pkgs = tmp_path / "reboot-required.pkgs"

    assert get_reboot_status(flag, pkgs) == {"required": False, "packages": []}

    flag.write_text("*** System restart required ***\n", encoding="utf-8")
    pkgs.write_text("linux-image-6.8.0-50-generic\nlibc6\nlibc6\n\n", encoding="utf-8")
    res = get_reboot_status(flag, pkgs)
    assert res["required"] is True
    assert res["packages"] == ["linux-image-6.8.0-50-generic", "libc6"]


def test_normalize_qualified_id():
    assert normalize_qualified_id("curl") == "apt:curl"
    assert normalize_qualified_id("FLATPAK:org.mozilla.firefox") == "flatpak:org.mozilla.firefox"
    try:
        normalize_qualified_id("   ")
        assert False, "Expected ValueError"
    except ValueError:
        pass


def test_scope_aware_delete_update_on_execute(temp_db, monkeypatch):
    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["flatpak"]))
    sys_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.App", "App", "1.0")
    usr_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.example.App", "App", "1.0")
    repo.save_updates([UpdateRecord(sys_app, "1.1"), UpdateRecord(usr_app, "1.1")])

    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(
        orc.adapters["flatpak"],
        "execute_update",
        lambda targets=None: ExecutionResult(success=True, exit_code=0),
    )

    orc.execute_updates(
        targets=["flatpak:org.example.App"],
        target_scopes={"flatpak:org.example.App": "user"},
        dry_run=False,
    )
    remaining = repo.get_updates(source="flatpak")
    assert len(remaining) == 1
    assert remaining[0]["source_scope"] == "system"


def test_bulk_update_refreshes_when_cache_stale_and_exclusions_set(temp_db, monkeypatch):
    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt"], excluded_packages=["apt:held"]))

    old_ts = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=5)).isoformat()
    stale_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "stale-pkg", "stale-pkg", "1.0")
    fresh_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "fresh-pkg", "fresh-pkg", "1.0")
    held_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "held", "held", "1.0")
    repo.save_updates([UpdateRecord(stale_app, "1.1")])
    repo.set_setting("last_check_at", old_ts)

    called_with = []
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(
        orc.adapters["apt"],
        "check_updates",
        lambda refresh=False: [UpdateRecord(fresh_app, "2.0"), UpdateRecord(held_app, "3.0")],
    )
    monkeypatch.setattr(
        orc.adapters["apt"],
        "execute_update",
        lambda targets=None: called_with.append(targets) or ExecutionResult(success=True, exit_code=0),
    )

    orc.execute_updates(dry_run=False)
    assert called_with == [["fresh-pkg"]]


def test_cli_json_outputs_and_hold_command(temp_db, monkeypatch, tmp_path):
    repo, _ = temp_db
    cfg_path = tmp_path / "config.toml"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    # Seed app and update
    app_rec = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.0")
    repo.save_applications([app_rec])
    repo.save_updates([UpdateRecord(app_rec, "8.1", urgency="Security")])

    orc = Orchestrator(repo, UlumConfig())
    monkeypatch.setattr("ulum.cli.app.get_orchestrator", lambda: orc)
    monkeypatch.setattr(
        orc,
        "check_updates_detailed",
        lambda refresh=False, source=None: {
            "updates": [UpdateRecord(app_rec, "8.1", urgency="Security")],
            "source_status": {"apt": {"status": "success", "elapsed": 0.1, "count": 1, "error": None}},
            "download_summary": {"total_bytes": 1024, "formatted_size": "1.0 KB", "is_large_download": False, "warning": None, "breakdown": {}},
            "is_cached": False,
            "cache_age_seconds": 0.0,
        },
    )
    monkeypatch.setattr(orc, "get_apt_holds", lambda: ["linux-generic"])

    res_check = runner.invoke(app, ["check", "--json"])
    assert res_check.exit_code == 0
    data = json.loads(res_check.stdout)
    assert data["count"] == 1
    assert data["updates"][0]["qualified_id"] == "apt:curl"
    assert "reboot_required" in data

    res_list = runner.invoke(app, ["list", "--updates", "--json"])
    assert res_list.exit_code == 0
    assert json.loads(res_list.stdout)[0]["package_id"] == "curl"

    res_add = runner.invoke(app, ["hold", "--add", "firefox"])
    assert res_add.exit_code == 0
    assert "apt:firefox" in orc.config.excluded_packages

    res_hold_json = runner.invoke(app, ["hold", "--json"])
    assert res_hold_json.exit_code == 0
    hdata = json.loads(res_hold_json.stdout)
    assert hdata["excluded_packages"] == ["apt:firefox"]
    assert hdata["apt_holds"] == ["linux-generic"]

    res_rm = runner.invoke(app, ["hold", "--remove", "apt:firefox"])
    assert res_rm.exit_code == 0
    assert orc.config.excluded_packages == []
    assert cfg_path.parent.exists()


def test_cli_schedule_unit_uses_json(tmp_path, monkeypatch):
    monkeypatch.setattr("ulum.cli.app.get_user_home", lambda: tmp_path)
    calls = []

    class DummyProc:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr("subprocess.run", lambda cmd, **kw: calls.append(cmd) or DummyProc())
    res = runner.invoke(app, ["schedule", "--install"])
    assert res.exit_code == 0
    svc = (tmp_path / ".config" / "systemd" / "user" / "ulum-check.service").read_text(encoding="utf-8")
    assert "background-run" in svc
    assert "grep -E" not in svc
    assert "check --json" not in svc
