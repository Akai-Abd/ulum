"""Unit tests for v0.9.0 preflight checks (network, power, running apps)."""

from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

from ulum.core.preflight import (
    check_metered_connection,
    check_power_state,
    evaluate_preflight,
    find_running_apps,
)


def test_check_metered_connection_nmcli_yes_and_missing():
    with patch("ulum.core.preflight.command_exists", return_value=True), \
         patch(
             "ulum.core.preflight.run_cmd",
             return_value=subprocess.CompletedProcess(["nmcli"], 0, "yes\n", ""),
         ):
        res = check_metered_connection()
        assert res["metered"] is True
        assert res["source"] == "nmcli"
    with patch("ulum.core.preflight.command_exists", return_value=False):
        res = check_metered_connection()
        assert res["metered"] is False and res["source"] == "unknown"


def test_check_metered_connection_nmcli_variants_and_errors():
    # Guessed yes counts as metered
    with patch("ulum.core.preflight.command_exists", return_value=True), \
         patch(
             "ulum.core.preflight.run_cmd",
             return_value=subprocess.CompletedProcess(["nmcli"], 0, "no\nyes (guessed)\n", ""),
         ):
        res = check_metered_connection()
        assert res["metered"] is True
        assert res["source"] == "nmcli"

    # Explicit no counts as unmetered
    with patch("ulum.core.preflight.command_exists", return_value=True), \
         patch(
             "ulum.core.preflight.run_cmd",
             return_value=subprocess.CompletedProcess(["nmcli"], 0, "GENERAL.METERED:no (guessed)\n", ""),
         ):
        res = check_metered_connection()
        assert res["metered"] is False
        assert res["source"] == "nmcli"

    # All unknown lines -> fall back to unknown if no gdbus
    with patch("ulum.core.preflight.command_exists", side_effect=lambda cmd: cmd == "nmcli"), \
         patch(
             "ulum.core.preflight.run_cmd",
             return_value=subprocess.CompletedProcess(["nmcli"], 0, "unknown\n", ""),
         ):
        res = check_metered_connection()
        assert res["metered"] is False
        assert res["source"] == "unknown"

    # nmcli timeout/OSError falls back gracefully
    with patch("ulum.core.preflight.command_exists", side_effect=lambda cmd: cmd == "nmcli"), \
         patch(
             "ulum.core.preflight.run_cmd",
             side_effect=subprocess.TimeoutExpired(["nmcli"], 5),
         ):
        res = check_metered_connection()
        assert res["metered"] is False
        assert res["source"] == "unknown"


def test_check_metered_connection_dbus_fallback():
    def _exists(cmd: str) -> bool:
        return cmd == "gdbus"

    with patch("ulum.core.preflight.command_exists", side_effect=_exists), \
         patch(
             "ulum.core.preflight.run_cmd",
             return_value=subprocess.CompletedProcess(["gdbus"], 0, "(<uint32 3>,)\n", ""),
         ):
        res = check_metered_connection()
        assert res["metered"] is True
        assert res["source"] == "dbus"

    with patch("ulum.core.preflight.command_exists", side_effect=_exists), \
         patch(
             "ulum.core.preflight.run_cmd",
             return_value=subprocess.CompletedProcess(["gdbus"], 0, "(<uint32 2>,)\n", ""),
         ):
        res = check_metered_connection()
        assert res["metered"] is False
        assert res["source"] == "dbus"


def test_check_power_state_reads_sysfs_battery_and_ac(tmp_path: Path):
    ac = tmp_path / "AC"
    ac.mkdir()
    (ac / "type").write_text("Mains\n", encoding="utf-8")
    (ac / "online").write_text("0\n", encoding="utf-8")
    bat = tmp_path / "BAT0"
    bat.mkdir()
    (bat / "type").write_text("Battery\n", encoding="utf-8")
    (bat / "capacity").write_text("22\n", encoding="utf-8")

    state = check_power_state(power_supply_dir=tmp_path)
    assert state["on_ac"] is False
    assert state["battery_percent"] == 22
    assert state["source"] == "sysfs"


def test_check_power_state_multi_battery_takes_minimum_and_any_ac_online(tmp_path: Path):
    ac1 = tmp_path / "AC1"
    ac1.mkdir()
    (ac1 / "type").write_text("Mains\n", encoding="utf-8")
    (ac1 / "online").write_text("0\n", encoding="utf-8")
    ac2 = tmp_path / "AC2"
    ac2.mkdir()
    (ac2 / "type").write_text("Mains\n", encoding="utf-8")
    (ac2 / "online").write_text("1\n", encoding="utf-8")

    bat0 = tmp_path / "BAT0"
    bat0.mkdir()
    (bat0 / "type").write_text("Battery\n", encoding="utf-8")
    (bat0 / "capacity").write_text("65\n", encoding="utf-8")
    bat1 = tmp_path / "BAT1"
    bat1.mkdir()
    (bat1 / "type").write_text("Battery\n", encoding="utf-8")
    (bat1 / "capacity").write_text("18\n", encoding="utf-8")

    bat_bad = tmp_path / "BAT2"
    bat_bad.mkdir()
    (bat_bad / "type").write_text("Battery\n", encoding="utf-8")
    (bat_bad / "capacity").write_text("N/A\n", encoding="utf-8")

    state = check_power_state(power_supply_dir=tmp_path)
    assert state["on_ac"] is True
    assert state["battery_percent"] == 18
    assert state["source"] == "sysfs"


def test_check_power_state_handles_missing_dir(tmp_path: Path):
    state = check_power_state(power_supply_dir=tmp_path / "missing")
    assert state["on_ac"] is None
    assert state["battery_percent"] is None
    assert state["source"] == "unknown"


def test_check_power_state_handles_oserror_on_entry(tmp_path: Path):
    bat = tmp_path / "BAT0"
    bat.mkdir()
    (bat / "type").write_text("Battery\n", encoding="utf-8")
    (bat / "capacity").write_text("50\n", encoding="utf-8")

    original_read_text = Path.read_text

    def _flaky_read(self: Path, *args, **kwargs):
        if self.name == "capacity":
            raise OSError("device removed")
        return original_read_text(self, *args, **kwargs)

    with patch.object(Path, "read_text", _flaky_read):
        state = check_power_state(power_supply_dir=tmp_path)
    assert state["on_ac"] is None
    assert state["battery_percent"] is None


def test_check_power_state_upower_fallback_only_for_default_path():
    upower_output = (
        "Device: /org/freedesktop/UPower/devices/line_power_AC\n"
        "  line-power\n"
        "    online:              no\n"
        "Device: /org/freedesktop/UPower/devices/battery_BAT0\n"
        "  battery\n"
        "    percentage:          41%\n"
        "Device: /org/freedesktop/UPower/devices/battery_BAT1\n"
        "  battery\n"
        "    percentage:          19%\n"
    )
    with patch("ulum.core.preflight.Path.exists", return_value=False), \
         patch("ulum.core.preflight.command_exists", return_value=True), \
         patch(
             "ulum.core.preflight.run_cmd",
             return_value=subprocess.CompletedProcess(["upower"], 0, upower_output, ""),
         ):
        state = check_power_state()
    assert state["on_ac"] is False
    assert state["battery_percent"] == 19
    assert state["source"] == "upower"


def test_find_running_apps_matches_snap_and_desktop_comm_and_ignores_errors(tmp_path: Path):
    p1 = tmp_path / "1234"
    p1.mkdir()
    (p1 / "comm").write_text("firefox\n", encoding="utf-8")
    (p1 / "cmdline").write_bytes(b"/snap/firefox/123/usr/lib/firefox/firefox\x00")
    p2 = tmp_path / "notapid"
    p2.mkdir()

    found = find_running_apps(["snap:firefox", "apt:curl"], proc_dir=tmp_path)
    assert len(found) == 1
    assert found[0]["qualified_id"] == "snap:firefox"
    assert found[0]["pid"] == 1234
    assert found[0]["comm"] == "firefox"


def test_find_running_apps_edge_cases(tmp_path: Path):
    # Snap detected via cmdline even when comm is MainThread
    p_snap = tmp_path / "101"
    p_snap.mkdir()
    (p_snap / "comm").write_text("MainThread\n", encoding="utf-8")
    (p_snap / "cmdline").write_bytes(b"/snap/code/170/usr/share/code/code\x00--no-sandbox\x00")

    # Duplicate PID for same snap should be deduplicated (keep lowest PID)
    p_snap2 = tmp_path / "102"
    p_snap2.mkdir()
    (p_snap2 / "comm").write_text("code\n", encoding="utf-8")
    (p_snap2 / "cmdline").write_bytes(b"/snap/code/170/usr/share/code/code\x00")

    # Flatpak matched by last segment after dot
    p_fp = tmp_path / "200"
    p_fp.mkdir()
    (p_fp / "comm").write_text("spotify\n", encoding="utf-8")
    (p_fp / "cmdline").write_bytes(b"/app/extra/share/spotify/spotify\x00")

    # Truncated 15-char Linux comm match
    p_trunc = tmp_path / "300"
    p_trunc.mkdir()
    (p_trunc / "comm").write_text("chromium-browse\n", encoding="utf-8")
    (p_trunc / "cmdline").write_bytes(b"/usr/bin/chromium-browser\x00")

    # Package starting with lib* or < 3 chars must be ignored
    p_lib = tmp_path / "400"
    p_lib.mkdir()
    (p_lib / "comm").write_text("libssl3\n", encoding="utf-8")
    p_short = tmp_path / "401"
    p_short.mkdir()
    (p_short / "comm").write_text("go\n", encoding="utf-8")

    # Apt package with :arch suffix
    p_arch = tmp_path / "500"
    p_arch.mkdir()
    (p_arch / "comm").write_text("thunderbird\n", encoding="utf-8")

    # Simulate OSError reading cmdline on a valid comm entry
    original_read_bytes = Path.read_bytes

    def _flaky_bytes(self: Path):
        if self.parent.name == "500" and self.name == "cmdline":
            raise PermissionError("denied")
        return original_read_bytes(self)

    with patch.object(Path, "read_bytes", _flaky_bytes):
        found = find_running_apps(
            [
                "snap:code",
                "flatpak:com.spotify.Client",
                "apt:chromium-browser",
                "apt:libssl3",
                "apt:go",
                "apt:thunderbird:amd64",
                "flatpak:org.mozilla.firefox",
            ],
            proc_dir=tmp_path,
        )

    by_id = {item["qualified_id"]: item for item in found}
    assert set(by_id.keys()) == {"snap:code", "apt:chromium-browser", "apt:thunderbird:amd64"}
    assert by_id["snap:code"]["pid"] == 101
    assert by_id["apt:chromium-browser"]["pid"] == 300
    assert by_id["apt:thunderbird:amd64"]["pid"] == 500


def test_find_running_apps_flatpak_last_segment_case_insensitive(tmp_path: Path):
    p_fp = tmp_path / "250"
    p_fp.mkdir()
    (p_fp / "comm").write_text("Client\n", encoding="utf-8")
    (p_fp / "cmdline").write_bytes(b"/app/bin/client\x00")

    found = find_running_apps(["flatpak:com.spotify.Client"], proc_dir=tmp_path)
    assert found == [{"qualified_id": "flatpak:com.spotify.Client", "pid": 250, "comm": "Client"}]


def test_find_running_apps_missing_proc_dir(tmp_path: Path):
    assert find_running_apps(["snap:firefox"], proc_dir=tmp_path / "nonexistent") == []


def test_evaluate_preflight_sets_critical_warning_on_low_battery_or_running_snap():
    with patch(
        "ulum.core.preflight.check_metered_connection",
        return_value={"metered": True, "source": "nmcli", "detail": "yes"},
    ), patch(
        "ulum.core.preflight.check_power_state",
        return_value={"on_ac": False, "battery_percent": 12, "source": "sysfs"},
    ), patch(
        "ulum.core.preflight.find_running_apps",
        return_value=[{"qualified_id": "snap:firefox", "pid": 99, "comm": "firefox"}],
    ):
        report = evaluate_preflight(
            ["snap:firefox"],
            total_download_bytes=600 * 1024 * 1024,
            includes_kernel=True,
        )
    assert report["has_critical_warning"] is True
    assert len(report["warnings"]) >= 3


@pytest.mark.parametrize(
    ("download_bytes", "expect_warning", "expect_critical"),
    [
        (40 * 1024 * 1024, False, False),
        (50 * 1024 * 1024, False, False),
        (600 * 1024 * 1024, True, False),
        (1024 * 1024 * 1024, True, False),
        (1024 * 1024 * 1024 + 1, True, True),
        (0, True, True),
    ],
)
def test_evaluate_preflight_metered_thresholds(download_bytes, expect_warning, expect_critical):
    with patch(
        "ulum.core.preflight.check_metered_connection",
        return_value={"metered": True, "source": "nmcli", "detail": "yes"},
    ), patch(
        "ulum.core.preflight.check_power_state",
        return_value={"on_ac": True, "battery_percent": 90, "source": "sysfs"},
    ), patch(
        "ulum.core.preflight.find_running_apps",
        return_value=[],
    ):
        report = evaluate_preflight(["apt:curl"], total_download_bytes=download_bytes)
    assert bool(report["warnings"]) is expect_warning
    assert report["has_critical_warning"] is expect_critical


def test_evaluate_preflight_unknown_network_large_download_fallback():
    with patch(
        "ulum.core.preflight.check_metered_connection",
        return_value={"metered": False, "source": "unknown", "detail": "unavailable"},
    ), patch(
        "ulum.core.preflight.check_power_state",
        return_value={"on_ac": True, "battery_percent": 100, "source": "sysfs"},
    ), patch(
        "ulum.core.preflight.find_running_apps",
        return_value=[],
    ):
        small = evaluate_preflight(["apt:curl"], total_download_bytes=600 * 1024 * 1024)
        assert small["warnings"] == []
        assert small["has_critical_warning"] is False

        large = evaluate_preflight(["apt:curl"], total_download_bytes=1024 * 1024 * 1024 + 10)
        assert len(large["warnings"]) == 1
        assert large["has_critical_warning"] is True


def test_evaluate_preflight_battery_22_with_and_without_kernel():
    with patch(
        "ulum.core.preflight.check_metered_connection",
        return_value={"metered": False, "source": "nmcli", "detail": "no"},
    ), patch(
        "ulum.core.preflight.check_power_state",
        return_value={"on_ac": False, "battery_percent": 22, "source": "sysfs"},
    ), patch(
        "ulum.core.preflight.find_running_apps",
        return_value=[],
    ):
        non_kernel = evaluate_preflight(["apt:curl"], total_download_bytes=1024, includes_kernel=False)
        assert len(non_kernel["warnings"]) == 1
        assert non_kernel["has_critical_warning"] is False

        kernel = evaluate_preflight(["apt:linux-image-generic"], total_download_bytes=1024, includes_kernel=True)
        assert len(kernel["warnings"]) == 1
        assert kernel["has_critical_warning"] is True


def test_evaluate_preflight_running_apt_and_flatpak_are_informational():
    with patch(
        "ulum.core.preflight.check_metered_connection",
        return_value={"metered": False, "source": "nmcli", "detail": "no"},
    ), patch(
        "ulum.core.preflight.check_power_state",
        return_value={"on_ac": True, "battery_percent": 80, "source": "sysfs"},
    ), patch(
        "ulum.core.preflight.find_running_apps",
        return_value=[
            {"qualified_id": "apt:firefox", "pid": 10, "comm": "firefox"},
            {"qualified_id": "flatpak:org.gimp.GIMP", "pid": 20, "comm": "gimp"},
        ],
    ):
        report = evaluate_preflight(["apt:firefox", "flatpak:org.gimp.GIMP"], total_download_bytes=1024)
    assert len(report["warnings"]) == 2
    assert report["has_critical_warning"] is False


def test_check_power_state_skips_sysfs_device_scope_batteries(tmp_path: Path):
    ac = tmp_path / "AC"
    ac.mkdir()
    (ac / "type").write_text("Mains\n", encoding="utf-8")
    (ac / "online").write_text("0\n", encoding="utf-8")

    mouse = tmp_path / "hidpp_battery_0"
    mouse.mkdir()
    (mouse / "type").write_text("Battery\n", encoding="utf-8")
    (mouse / "scope").write_text("Device\n", encoding="utf-8")
    (mouse / "capacity").write_text("5\n", encoding="utf-8")

    sys_bat = tmp_path / "BAT0"
    sys_bat.mkdir()
    (sys_bat / "type").write_text("Battery\n", encoding="utf-8")
    (sys_bat / "scope").write_text("System\n", encoding="utf-8")
    (sys_bat / "capacity").write_text("72\n", encoding="utf-8")

    legacy_bat = tmp_path / "BAT1"
    legacy_bat.mkdir()
    (legacy_bat / "type").write_text("Battery\n", encoding="utf-8")
    (legacy_bat / "capacity").write_text("60\n", encoding="utf-8")

    state = check_power_state(power_supply_dir=tmp_path)
    assert state["on_ac"] is False
    assert state["battery_percent"] == 60
    assert state["source"] == "sysfs"


def test_check_power_state_upower_skips_non_power_supply_batteries():
    upower_output = (
        "Device: /org/freedesktop/UPower/devices/line_power_AC\n"
        "  power supply:         yes\n"
        "  line-power\n"
        "    online:              no\n"
        "Device: /org/freedesktop/UPower/devices/mouse_hidpp_battery_0\n"
        "  power supply:         no\n"
        "  battery\n"
        "    percentage:          10%\n"
        "Device: /org/freedesktop/UPower/devices/battery_BAT0\n"
        "  power supply:         yes\n"
        "  battery\n"
        "    percentage:          68%\n"
    )
    with patch("ulum.core.preflight.Path.exists", return_value=False), \
         patch("ulum.core.preflight.command_exists", return_value=True), \
         patch(
             "ulum.core.preflight.run_cmd",
             return_value=subprocess.CompletedProcess(["upower"], 0, upower_output, ""),
         ) as mock_run:
        state = check_power_state()

    assert state["on_ac"] is False
    assert state["battery_percent"] == 68
    assert state["source"] == "upower"
    assert mock_run.call_args.kwargs.get("env") == {"LC_ALL": "C"}


def test_check_metered_connection_pins_lc_all_c_for_nmcli():
    with patch("ulum.core.preflight.command_exists", return_value=True), \
         patch(
             "ulum.core.preflight.run_cmd",
             return_value=subprocess.CompletedProcess(["nmcli"], 0, "yes\n", ""),
         ) as mock_run:
        res = check_metered_connection()

    assert res["metered"] is True
    assert mock_run.call_args.kwargs.get("env") == {"LC_ALL": "C"}

