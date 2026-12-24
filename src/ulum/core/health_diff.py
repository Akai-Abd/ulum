"""Post-update systemd failed-unit baseline capture and regression diffing."""

from __future__ import annotations

from typing import Any

from ulum.removal.kernels import KernelCleaner
from ulum.utils.logging import logger
from ulum.utils.process import command_exists, run_cmd


def _parse_failed_units(stdout: str) -> list[str]:
    """Extract deduplicated, sorted systemd unit names from ``systemctl --failed`` output."""
    units: set[str] = set()
    for raw_line in stdout.splitlines():
        line = raw_line.strip().lstrip("●").strip()
        if not line:
            continue
        token = line.split(maxsplit=1)[0]
        if "." in token and not token.startswith(".") and not token.endswith("."):
            units.add(token)
    return sorted(units)


def capture_system_baseline() -> dict[str, Any]:
    """Capture current failed systemd units and booted kernel version, failing open on errors."""
    failed_units: list[str] = []
    if command_exists("systemctl"):
        try:
            result = run_cmd(
                ["systemctl", "--failed", "--plain", "--no-legend", "--no-pager"],
                timeout=5,
                env={"LC_ALL": "C.UTF-8"},
            )
            if result.returncode == 0:
                failed_units = _parse_failed_units(result.stdout or "")
            else:
                logger.debug(
                    "systemctl --failed returned %d: %s",
                    result.returncode,
                    (result.stderr or "").strip(),
                )
        except Exception as exc:
            logger.debug("Unable to capture systemd failed units: %s", exc)

    return {
        "failed_units": failed_units,
        "running_kernel": KernelCleaner.get_running_kernel(),
    }


def compute_health_diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compare pre- and post-update baselines for newly failed units and kernel changes."""
    before_data = before or {}
    after_data = after or {}

    before_failed = {str(unit) for unit in (before_data.get("failed_units") or []) if unit}
    after_failed = {str(unit) for unit in (after_data.get("failed_units") or []) if unit}

    new_failed_units = sorted(after_failed - before_failed)
    resolved_units = sorted(before_failed - after_failed)

    before_kernel = str(before_data.get("running_kernel") or "").strip()
    after_kernel = str(after_data.get("running_kernel") or "").strip()
    kernel_changed = bool(before_kernel and after_kernel and before_kernel != after_kernel)

    return {
        "new_failed_units": new_failed_units,
        "resolved_units": resolved_units,
        "kernel_changed": kernel_changed,
        "has_regression": bool(new_failed_units),
    }
