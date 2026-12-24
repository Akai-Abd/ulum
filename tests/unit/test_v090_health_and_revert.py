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
