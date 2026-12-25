import json
import subprocess
from unittest.mock import patch

import pytest

from ulum.adapters.fwupd import FwupdAdapter
from ulum.core.config import UlumConfig
from ulum.core.models import SourceType
from ulum.core.orchestrator import Orchestrator
from ulum.db.database import init_db
from ulum.db.repository import Repository
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command


def test_helper_validates_fwupd_actions():
    cmd, _, err = resolve_helper_command(["fwupd-refresh"])
    assert err == "" and cmd == ["fwupdmgr", "refresh", "--force"]
    dev_id = "0123456789abcdef" * 2 + "01234567"
    ucmd, _, uerr = resolve_helper_command(["fwupd-update", dev_id])
    assert uerr == "" and ucmd == ["fwupdmgr", "update", "-y", dev_id]
    bad, _, _ = resolve_helper_command(["fwupd-update", "--allow-reinstall"])
    assert bad is None


def test_helper_rejects_invalid_fwupd_args_and_maps_native():
    dev_id = "0123456789abcdef" * 2 + "01234567"
    assert resolve_helper_command(["fwupd-refresh", "extra"])[0] is None
    assert resolve_helper_command(["fwupd-update"])[0] is None
    assert resolve_helper_command(["fwupd-update", dev_id, "extra"])[0] is None
    assert resolve_helper_command(["fwupd-update", "-y"])[0] is None
    assert resolve_helper_command(["fwupd-update", "--allow-reinstall"])[0] is None
    assert resolve_helper_command(["fwupd-update", "bad;id"])[0] is None
    assert resolve_helper_command(["fwupd-update", f"{dev_id}\n"])[0] is None

    # Valid non-40-hex device IDs (e.g. alphanumeric with . _ -) are accepted
    ok_cmd, _, ok_err = resolve_helper_command(["fwupd-update", "abc_123.dev-0"])
    assert ok_err == "" and ok_cmd == ["fwupdmgr", "update", "-y", "abc_123.dev-0"]

    # map_command_to_helper_args
    assert map_command_to_helper_args(["fwupdmgr", "refresh", "--force"]) == ["fwupd-refresh"]
    assert map_command_to_helper_args(["fwupdmgr", "update", "-y", dev_id]) == ["fwupd-update", dev_id]
    assert map_command_to_helper_args(["fwupdmgr", "update", "-y", "--allow-reinstall"]) is None
    assert map_command_to_helper_args(["fwupdmgr", "update", "-y"]) is None


def test_fwupd_check_updates_parses_json():
    payload = json.dumps(
        {
            "Devices": [
                {
                    "DeviceId": "abc123",
                    "Name": "ThinkPad BIOS",
                    "Version": "1.10",
                    "Releases": [
                        {
                            "Version": "1.12",
                            "Summary": "Security fix",
                            "Urgency": "high",
                        }
                    ],
                }
            ]
        }
    )
    with patch("ulum.adapters.fwupd.command_exists", return_value=True), \
         patch(
             "ulum.adapters.fwupd.run_cmd",
             return_value=subprocess.CompletedProcess(["fwupdmgr"], 0, payload, ""),
         ):
        upds = FwupdAdapter().check_updates()
    assert len(upds) == 1
    assert upds[0].available_version == "1.12"
    assert upds[0].urgency == "Critical"
    assert upds[0].application.source == SourceType.FWUPD
    assert upds[0].application.remove_supported is False
    assert "reboot" in (upds[0].details or "").lower()


def test_fwupd_urgency_mapping_and_error_handling():
    payload = json.dumps(
        {
            "Devices": [
                {
                    "DeviceId": "d1",
                    "Name": "UEFI",
                    "Version": "1.0",
                    "Releases": [{"Version": "1.1", "Urgency": "critical", "Size": 4096}],
                },
                {
                    "DeviceId": "d2",
                    "Name": "Dock",
                    "Version": "2.0",
                    "Releases": [{"Version": "2.1", "Urgency": "medium"}],
                },
                {
                    "DeviceId": "d3",
                    "Name": "SSD",
                    "Version": "3.0",
                    "Releases": [{"Version": "3.1", "Urgency": "low"}],
                },
                {
                    "DeviceId": "d4",
                    "Name": "TPM",
                    "Version": "4.0",
                    "Releases": [{"Version": "4.1", "Urgency": "bogus"}],
                },
            ]
        }
    )
    with patch("ulum.adapters.fwupd.command_exists", return_value=True), \
         patch(
             "ulum.adapters.fwupd.run_cmd",
             return_value=subprocess.CompletedProcess(["fwupdmgr"], 0, payload, ""),
         ):
        upds = FwupdAdapter().check_updates()
    by_id = {u.application.package_id: u for u in upds}
    assert by_id["d1"].urgency == "Critical" and by_id["d1"].download_size_bytes == 4096
    assert by_id["d2"].urgency == "Feature"
    assert by_id["d3"].urgency == "Optional"
    assert by_id["d4"].urgency == "Unknown"

    # fwupdmgr exits 2 when no updates are available
    with patch("ulum.adapters.fwupd.command_exists", return_value=True), \
         patch(
             "ulum.adapters.fwupd.run_cmd",
             return_value=subprocess.CompletedProcess(["fwupdmgr"], 2, "", "No updates available"),
         ):
        assert FwupdAdapter().check_updates() == []

    # Real non-zero exit raises RuntimeError
    with patch("ulum.adapters.fwupd.command_exists", return_value=True), \
         patch(
             "ulum.adapters.fwupd.run_cmd",
             return_value=subprocess.CompletedProcess(["fwupdmgr"], 1, "", "daemon error"),
         ):
        with pytest.raises(RuntimeError):
            FwupdAdapter().check_updates()

    # Invalid JSON returns empty list safely
    with patch("ulum.adapters.fwupd.command_exists", return_value=True), \
         patch(
             "ulum.adapters.fwupd.run_cmd",
             return_value=subprocess.CompletedProcess(["fwupdmgr"], 0, "{not-json", ""),
         ):
        assert FwupdAdapter().check_updates() == []


def test_fwupd_get_devices_and_list_installed():
    payload = json.dumps(
        {
            "Devices": [
                {"DeviceId": "dev01", "Name": "System Firmware", "Version": "1.20"},
                {"Name": "Missing ID Device", "Version": "0.1"},
            ]
        }
    )
    with patch("ulum.adapters.fwupd.command_exists", return_value=True), \
         patch(
             "ulum.adapters.fwupd.run_cmd",
             return_value=subprocess.CompletedProcess(["fwupdmgr"], 0, payload, ""),
         ):
        adapter = FwupdAdapter()
        devices = adapter.get_devices()
        apps = adapter.list_installed()
    assert len(devices) == 1 and devices[0]["DeviceId"] == "dev01"
    assert len(apps) == 1
    assert apps[0].source == SourceType.FWUPD
    assert apps[0].package_id == "dev01"
    assert apps[0].display_name == "System Firmware"
    assert apps[0].installed_version == "1.20"
    assert apps[0].remove_supported is False


def test_fwupd_execute_update_blocks_on_low_or_unknown_battery():
    with patch(
        "ulum.adapters.fwupd.check_power_state",
        return_value={"on_ac": False, "battery_percent": 20, "source": "sysfs"},
    ):
        res = FwupdAdapter().execute_update()
    assert res.success is False and "30%" in (res.error_summary or "")
    with patch(
        "ulum.adapters.fwupd.check_power_state",
        return_value={"on_ac": None, "battery_percent": None, "source": "unknown"},
    ):
        res2 = FwupdAdapter().execute_update()
    assert res2.success is False


def test_fwupd_power_guard_edge_cases():
    # AC online: always allowed with no warning
    assert FwupdAdapter.check_power_guard({"on_ac": True, "battery_percent": 10}) == (True, "")
    assert FwupdAdapter.check_power_guard({"on_ac": True, "battery_percent": None}) == (True, "")

    # Unplugged at 30%: allowed with warning
    ok30, msg30 = FwupdAdapter.check_power_guard({"on_ac": False, "battery_percent": 30})
    assert ok30 is True and "unplugged" in msg30.lower()

    # Unknown AC at 30%: allowed with warning
    ok_unk, msg_unk = FwupdAdapter.check_power_guard({"on_ac": None, "battery_percent": 30})
    assert ok_unk is True and "30%" in msg_unk

    # Unplugged at 29%: blocked
    ok29, msg29 = FwupdAdapter.check_power_guard({"on_ac": False, "battery_percent": 29})
    assert ok29 is False and "30%" in msg29

    # Unknown AC at 29% or None battery: blocked
    assert FwupdAdapter.check_power_guard({"on_ac": None, "battery_percent": 29})[0] is False
    assert FwupdAdapter.check_power_guard({"on_ac": False, "battery_percent": None})[0] is False
    assert FwupdAdapter.check_power_guard({"on_ac": None, "battery_percent": None})[0] is False
    assert FwupdAdapter.check_power_guard({"on_ac": False, "battery_percent": True})[0] is False


def test_fwupd_execute_update_paths_and_validation():
    dev_id = "0123456789abcdef" * 2 + "01234567"
    seen_lines = []

    # Unplugged >= 30% warns and executes via require_root=True
    with patch("ulum.adapters.fwupd.command_exists", return_value=True), \
         patch(
             "ulum.adapters.fwupd.check_power_state",
             return_value={"on_ac": False, "battery_percent": 45, "source": "sysfs"},
         ), \
         patch(
             "ulum.adapters.fwupd.run_cmd_stream",
             return_value=subprocess.CompletedProcess(["fwupdmgr"], 0, "Updated\n", ""),
         ) as m_stream:
        res = FwupdAdapter().execute_update([dev_id], on_line=seen_lines.append)
    assert res.success is True
    m_stream.assert_called_once()
    call_args, call_kwargs = m_stream.call_args
    assert call_args[0] == ["fwupdmgr", "update", "-y", dev_id]
    assert call_kwargs["require_root"] is True
    assert any("unplugged" in line.lower() for line in seen_lines)
    assert "reboot" in res.stdout.lower()

    # Invalid/flag target is rejected before running subprocess
    with patch("ulum.adapters.fwupd.command_exists", return_value=True), \
         patch(
             "ulum.adapters.fwupd.check_power_state",
             return_value={"on_ac": True, "battery_percent": 100, "source": "sysfs"},
         ), \
         patch("ulum.adapters.fwupd.run_cmd") as m_run:
        bad = FwupdAdapter().execute_update(["--allow-reinstall"])
    assert bad.success is False
    m_run.assert_not_called()


def test_orchestrator_registers_fwupd_and_excludes_unattended(tmp_path):
    conn = init_db(tmp_path / "test.db")
    repo = Repository(conn)
    cfg = UlumConfig(enabled_adapters=["apt", "fwupd"])
    orc = Orchestrator(repo, cfg)
    assert "fwupd" in orc.adapters
    assert orc.adapters["fwupd"].name == "fwupd"

    dev_id = "0123456789abcdef" * 2 + "01234567"
    with patch.object(orc.adapters["apt"], "is_available", return_value=False), \
         patch.object(orc.adapters["fwupd"], "is_available", return_value=True), \
         patch.object(orc.adapters["fwupd"], "execute_update") as m_exec:
        # Bulk unattended run must never invoke fwupd
        bulk_res = orc.execute_updates(unattended=True)
        assert bulk_res == []
        m_exec.assert_not_called()

        # Explicit target in unattended mode must also be refused
        tgt_res = orc.execute_updates(targets=[f"fwupd:{dev_id}"], unattended=True)
        assert len(tgt_res) == 1
        assert tgt_res[0][0] == "fwupd"
        assert tgt_res[0][1].success is False
        assert "unattended" in (tgt_res[0][1].error_summary or "").lower()
        m_exec.assert_not_called()

    # Interactive fwupd update records reboot_required=True in history metadata
    from ulum.core.models import ExecutionResult

    with patch.object(orc.adapters["fwupd"], "is_available", return_value=True), \
         patch.object(
             orc.adapters["fwupd"],
             "execute_update",
             return_value=ExecutionResult(success=True, exit_code=0, stdout="ok"),
         ):
        ok_res = orc.execute_updates(targets=[f"fwupd:{dev_id}"], unattended=False)
    assert len(ok_res) == 1 and ok_res[0][1].success is True
    hist = repo.get_update_history()
    assert len(hist) == 1
    meta = json.loads(hist[0]["metadata_json"])
    assert meta.get("reboot_required") is True
