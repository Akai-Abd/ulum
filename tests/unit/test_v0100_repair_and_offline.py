import datetime
import json
import subprocess
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from ulum.cli.app import app
from ulum.core.config import UlumConfig
from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord
from ulum.core.orchestrator import Orchestrator
from ulum.db.database import init_db
from ulum.db.repository import Repository
from ulum.utils.helper import map_command_to_helper_args

runner = CliRunner()


@pytest.fixture
def isolated_repo(tmp_path):
    db_path = tmp_path / "test_repair_offline.db"
    conn = init_db(db_path)
    repo = Repository(conn)
    yield repo, db_path
    conn.close()


def test_offline_backoff_exponential_and_skip_until_cooldown_expires(isolated_repo, monkeypatch):
    repo, _ = isolated_repo
    config = UlumConfig(enabled_adapters=["apt", "flatpak"])
    orc = Orchestrator(repo, config)

    apt_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.0")
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    apt_mock = MagicMock(return_value=[UpdateRecord(apt_app, "8.1")])
    monkeypatch.setattr(orc.adapters["apt"], "check_updates", apt_mock)

    fp_mock = MagicMock(side_effect=ConnectionError("network is unreachable"))
    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["flatpak"], "check_updates", fp_mock)

    t0 = datetime.datetime(2026, 12, 25, 12, 0, 0, tzinfo=datetime.timezone.utc)

    # 1st failure at t0 -> records failure #1 (60s cooldown)
    res1 = orc.check_updates_detailed(refresh=True, now=t0)
    assert res1["source_status"]["apt"]["status"] == "success"
    assert res1["source_status"]["flatpak"]["status"] == "failed"
    assert fp_mock.call_count == 1
    assert len(res1["updates"]) == 1

    # Check at t0 + 30s -> flatpak must be skipped without calling adapter
    res2 = orc.check_updates_detailed(refresh=True, now=t0 + datetime.timedelta(seconds=30))
    assert res2["source_status"]["apt"]["status"] == "success"
    assert res2["source_status"]["flatpak"]["status"] == "skipped"
    assert res2["source_status"]["flatpak"]["consecutive_failures"] == 1
    assert fp_mock.call_count == 1
    assert apt_mock.call_count == 2

    # Check at t0 + 61s -> cooldown expired; flatpak retried and fails (#2 -> 120s cooldown)
    t1 = t0 + datetime.timedelta(seconds=61)
    res3 = orc.check_updates_detailed(refresh=True, now=t1)
    assert res3["source_status"]["flatpak"]["status"] == "failed"
    assert fp_mock.call_count == 2

    # Check at t1 + 70s (>60s, <120s) -> still skipped due to exponential backoff
    res4 = orc.check_updates_detailed(refresh=True, now=t1 + datetime.timedelta(seconds=70))
    assert res4["source_status"]["flatpak"]["status"] == "skipped"
    assert res4["source_status"]["flatpak"]["consecutive_failures"] == 2
    assert fp_mock.call_count == 2


def test_offline_backoff_resets_on_success(isolated_repo, monkeypatch):
    repo, _ = isolated_repo
    config = UlumConfig(enabled_adapters=["flatpak"])
    orc = Orchestrator(repo, config)

    fp_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.test.App", "App", "1.0")
    fp_mock = MagicMock(
        side_effect=[
            subprocess.TimeoutExpired(["flatpak", "remote-ls"], 30),
            ConnectionError("offline"),
            [UpdateRecord(fp_app, "1.1")],
            ConnectionError("offline again"),
        ]
    )
    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["flatpak"], "check_updates", fp_mock)

    t0 = datetime.datetime(2026, 12, 25, 12, 0, 0, tzinfo=datetime.timezone.utc)
    orc.check_updates_detailed(refresh=True, now=t0)  # fail #1 -> 60s
    t1 = t0 + datetime.timedelta(seconds=61)
    orc.check_updates_detailed(refresh=True, now=t1)  # fail #2 -> 120s

    # Advance past 120s cooldown -> succeeds and resets counter
    t2 = t1 + datetime.timedelta(seconds=121)
    res_ok = orc.check_updates_detailed(refresh=True, now=t2)
    assert res_ok["source_status"]["flatpak"]["status"] == "success"
    assert len(res_ok["updates"]) == 1
    raw_state = json.loads(repo.get_setting("source_backoff_state") or "{}")
    assert "flatpak" not in raw_state

    # Next failure starts at 1 (60s cooldown), not 3 (240s)
    t3 = t2 + datetime.timedelta(seconds=10)
    orc.check_updates_detailed(refresh=True, now=t3)
    raw_state_after = json.loads(repo.get_setting("source_backoff_state") or "{}")
    assert raw_state_after["flatpak"]["failures"] == 1

    # At t3 + 61s it retries (not skipped for 240s)
    fp_mock.side_effect = None
    fp_mock.return_value = [UpdateRecord(fp_app, "1.2")]
    res_recovered = orc.check_updates_detailed(refresh=True, now=t3 + datetime.timedelta(seconds=61))
    assert res_recovered["source_status"]["flatpak"]["status"] == "success"


def test_offline_backoff_persists_across_orchestrator_instances(isolated_repo, monkeypatch):
    repo, _ = isolated_repo
    config = UlumConfig(enabled_adapters=["snap"])
    t0 = datetime.datetime(2026, 12, 25, 12, 0, 0, tzinfo=datetime.timezone.utc)

    orc1 = Orchestrator(repo, config)
    snap_mock_1 = MagicMock(side_effect=RuntimeError("cannot communicate with server: dial tcp timeout"))
    monkeypatch.setattr(orc1.adapters["snap"], "is_available", lambda: True)
    monkeypatch.setattr(orc1.adapters["snap"], "check_updates", snap_mock_1)

    res1 = orc1.check_updates_detailed(refresh=True, now=t0)
    assert res1["source_status"]["snap"]["status"] == "failed"

    # New Orchestrator instance reading same DB repo
    orc2 = Orchestrator(repo, config)
    snap_mock_2 = MagicMock(return_value=[])
    monkeypatch.setattr(orc2.adapters["snap"], "is_available", lambda: True)
    monkeypatch.setattr(orc2.adapters["snap"], "check_updates", snap_mock_2)

    res2 = orc2.check_updates_detailed(refresh=True, now=t0 + datetime.timedelta(seconds=20))
    assert res2["source_status"]["snap"]["status"] == "skipped"
    assert snap_mock_2.call_count == 0


def test_offline_backoff_explicit_source_check(isolated_repo, monkeypatch):
    repo, _ = isolated_repo
    config = UlumConfig(enabled_adapters=["flatpak"])
    orc = Orchestrator(repo, config)
    t0 = datetime.datetime(2026, 12, 25, 12, 0, 0, tzinfo=datetime.timezone.utc)

    fp_mock = MagicMock(side_effect=subprocess.TimeoutExpired(["flatpak", "remote-ls"], 30))
    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["flatpak"], "check_updates", fp_mock)

    assert orc.check_updates(refresh=True, source="flatpak", now=t0) == []
    assert fp_mock.call_count == 1

    detailed = orc.check_updates_detailed(source="flatpak", now=t0 + datetime.timedelta(seconds=15))
    assert detailed["updates"] == []
    assert detailed["source_status"]["flatpak"]["status"] == "skipped"
    assert fp_mock.call_count == 1


def test_non_network_error_does_not_trip_offline_backoff(isolated_repo, monkeypatch):
    repo, _ = isolated_repo
    config = UlumConfig(enabled_adapters=["apt"])
    orc = Orchestrator(repo, config)
    t0 = datetime.datetime(2026, 12, 25, 12, 0, 0, tzinfo=datetime.timezone.utc)

    apt_mock = MagicMock(side_effect=ValueError("malformed package metadata"))
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["apt"], "check_updates", apt_mock)

    res1 = orc.check_updates_detailed(refresh=True, now=t0)
    assert res1["source_status"]["apt"]["status"] == "failed"

    res2 = orc.check_updates_detailed(refresh=True, now=t0 + datetime.timedelta(seconds=10))
    assert res2["source_status"]["apt"]["status"] == "failed"
    assert apt_mock.call_count == 2


def test_repair_dry_run_displays_history_and_recovery_commands(tmp_path, monkeypatch):
    db_path = tmp_path / "cli_repair.db"
    monkeypatch.setenv("ULUM_DB_PATH", str(db_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    conn = init_db(db_path)
    repo = Repository(conn)
    repo.record_operation_history(
        operation_type="update",
        target_id="apt:linux-image-6.8.0-50-generic",
        source="apt",
        status="failed",
        exit_code=100,
        approved_plan_summary="Bulk update apt",
        snapshot_id="2026-12-25_01-00-00",
        error_summary="dpkg interrupted",
    )
    repo.record_operation_history(
        operation_type="update",
        target_id="snap:firefox",
        source="snap",
        status="success",
        exit_code=0,
        approved_plan_summary="Update snap:firefox",
    )
    conn.close()

    monkeypatch.setattr("ulum.removal.kernels.KernelCleaner.detect_snapshot_tool", classmethod(lambda cls: "timeshift"))
    monkeypatch.setattr(
        "ulum.utils.process.run_cmd",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Dry-run must not run commands")),
    )

    result = runner.invoke(app, ["repair", "--dry-run"])
    assert result.exit_code == 0, result.stdout
    out = result.stdout
    assert "apt:linux-image-6.8.0-50-generic" in out
    assert "dpkg interrupted" in out
    assert "dpkg --configure -a" in out
    assert "apt-get install -f" in out
    assert "snap revert firefox" in out
    assert "timeshift --restore" in out
    assert "2026-12-25_01-00-00" in out


def test_repair_dry_run_no_snapshot_tool_prints_guidance(tmp_path, monkeypatch):
    db_path = tmp_path / "cli_repair_nosnap.db"
    monkeypatch.setenv("ULUM_DB_PATH", str(db_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    init_db(db_path).close()

    monkeypatch.setattr("ulum.removal.kernels.KernelCleaner.detect_snapshot_tool", classmethod(lambda cls: None))
    monkeypatch.setattr(
        "ulum.utils.process.run_cmd",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Dry-run must not run commands")),
    )

    result = runner.invoke(app, ["repair", "--dry-run"])
    assert result.exit_code == 0, result.stdout
    out = result.stdout
    assert "No snapshot tool" in out
    assert "dpkg --configure -a" in out
    assert "apt-get install -f" in out
    assert "snap revert" in out


def test_repair_dry_run_json_output_is_valid_json(tmp_path, monkeypatch):
    db_path = tmp_path / "cli_repair_json.db"
    monkeypatch.setenv("ULUM_DB_PATH", str(db_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    conn = init_db(db_path)
    repo = Repository(conn)
    repo.record_operation_history(
        operation_type="update",
        target_id="apt:curl",
        source="apt",
        status="failed",
        exit_code=1,
        approved_plan_summary="Update apt:curl",
        error_summary="broken dependency",
    )
    conn.close()

    monkeypatch.setattr("ulum.removal.kernels.KernelCleaner.detect_snapshot_tool", classmethod(lambda cls: "snapper"))
    monkeypatch.setattr(
        "ulum.utils.process.run_cmd",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Dry-run JSON must not run commands")),
    )

    result = runner.invoke(app, ["repair", "--dry-run", "--json"])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    assert payload["dry_run"] is True
    assert payload["snapshot_tool"] == "snapper"
    assert len(payload["operation_history"]) == 1
    assert payload["operation_history"][0]["target_id"] == "apt:curl"
    cmds = [c["command"] for c in payload["recovery_commands"]]
    assert any("dpkg --configure -a" in c for c in cmds)
    assert any("apt-get install -f" in c for c in cmds)
    assert any("snapper" in c for c in cmds)


def test_repair_requires_confirmation_and_uses_allowlisted_helper_commands(tmp_path, monkeypatch):
    db_path = tmp_path / "cli_repair_exec.db"
    monkeypatch.setenv("ULUM_DB_PATH", str(db_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    init_db(db_path).close()

    executed = []

    def fake_run_cmd(cmd, **kwargs):
        executed.append((list(cmd), kwargs.get("require_root")))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr("ulum.utils.process.run_cmd", fake_run_cmd)
    monkeypatch.setattr("ulum.utils.process.command_exists", lambda _b: True)
    monkeypatch.setattr("ulum.removal.kernels.KernelCleaner.detect_snapshot_tool", classmethod(lambda cls: None))

    # Declining confirmation runs zero privileged commands
    with patch("ulum.cli.app.Confirm.ask", return_value=False):
        res_declined = runner.invoke(app, ["repair"])
    assert res_declined.exit_code == 0
    assert executed == []

    # EOF / non-interactive stdin without --yes safely declines instead of crashing
    with patch("ulum.cli.app.Confirm.ask", side_effect=EOFError):
        res_eof = runner.invoke(app, ["repair"])
    assert res_eof.exit_code == 0
    assert executed == []

    # Explicit --yes executes only allow-listed dpkg/apt repair commands via require_root=True
    res_yes = runner.invoke(app, ["repair", "--yes"])
    assert res_yes.exit_code == 0, res_yes.stdout
    assert executed == [
        (["dpkg", "--configure", "-a"], True),
        (["apt-get", "install", "-f", "-y"], True),
    ]
    for cmd, req_root in executed:
        assert req_root is True
        assert map_command_to_helper_args(cmd) is not None

    conn = init_db(db_path)
    hist = Repository(conn).get_operation_history(operation_type="repair", limit=5)
    conn.close()
    assert len(hist) == 1
    assert hist[0]["status"] == "success"


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: PermissionError("Root privileges required"),
        lambda: subprocess.TimeoutExpired(["dpkg", "--configure", "-a"], 600),
        lambda: OSError("execution failed"),
    ],
)
def test_repair_handles_run_cmd_exceptions_with_valid_json_and_failed_history(tmp_path, monkeypatch, exc_factory):
    db_path = tmp_path / "cli_repair_exc.db"
    monkeypatch.setenv("ULUM_DB_PATH", str(db_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    init_db(db_path).close()

    monkeypatch.setattr("ulum.utils.process.command_exists", lambda _b: True)
    monkeypatch.setattr("ulum.utils.process.run_cmd", lambda *a, **kw: (_ for _ in ()).throw(exc_factory()))
    monkeypatch.setattr("ulum.removal.kernels.KernelCleaner.detect_snapshot_tool", classmethod(lambda cls: None))

    res = runner.invoke(app, ["repair", "--yes", "--json"])
    assert res.exit_code == 1
    payload = json.loads(res.stdout)
    assert payload["dry_run"] is False
    assert payload["success"] is False
    assert len(payload["executed_actions"]) == 2
    assert all(act["success"] is False and act["error"] for act in payload["executed_actions"])

    conn = init_db(db_path)
    hist = Repository(conn).get_operation_history(operation_type="repair", limit=5)
    conn.close()
    assert len(hist) == 1
    assert hist[0]["status"] == "failed"
    assert hist[0]["exit_code"] == 1
    assert hist[0]["error_summary"]


def test_offline_backoff_handles_corrupt_non_numeric_failures(isolated_repo, monkeypatch):
    repo, _ = isolated_repo
    config = UlumConfig(enabled_adapters=["apt", "flatpak"])
    orc = Orchestrator(repo, config)

    t0 = datetime.datetime(2026, 12, 25, 12, 0, 0, tzinfo=datetime.timezone.utc)
    corrupt_state = {
        "apt": {
            "failures": "not-a-number",
            "next_retry_at": (t0 + datetime.timedelta(seconds=60)).isoformat(),
        },
        "flatpak": {
            "failures": ["bad"],
            "next_retry_at": (t0 - datetime.timedelta(seconds=10)).isoformat(),
        },
    }
    repo.set_setting("source_backoff_state", json.dumps(corrupt_state))

    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["apt"], "check_updates", MagicMock(return_value=[]))
    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(
        orc.adapters["flatpak"],
        "check_updates",
        MagicMock(side_effect=ConnectionError("network is unreachable")),
    )

    res = orc.check_updates_detailed(refresh=True, now=t0)
    assert res["source_status"]["apt"]["status"] == "skipped"
    assert res["source_status"]["apt"]["consecutive_failures"] == 1
    assert res["source_status"]["flatpak"]["status"] == "failed"
    assert res["source_status"]["flatpak"]["consecutive_failures"] == 1

    saved = json.loads(repo.get_setting("source_backoff_state") or "{}")
    assert saved["flatpak"]["failures"] == 1
