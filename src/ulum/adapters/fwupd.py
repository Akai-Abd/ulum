"""fwupd firmware adapter enforcing strict AC/battery power safety."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ulum.adapters.base import BaseAdapter
from ulum.core.models import (
    ApplicationRecord,
    ExecutionResult,
    RemovalPlan,
    ScopeType,
    SourceType,
    UpdateRecord,
    UrgencyLevel,
)
from ulum.core.preflight import check_power_state
from ulum.utils.helper import _FWUPD_DEVICE_ID_RE
from ulum.utils.logging import logger
from ulum.utils.process import command_exists, run_cmd, run_cmd_stream

MIN_BATTERY_PERCENT = 30
_FWUPD_EXIT_NOTHING_TO_DO = 2


def _map_urgency(raw_urgency: Optional[str]) -> str:
    low = str(raw_urgency or "").strip().lower()
    if low in ("critical", "high"):
        return UrgencyLevel.CRITICAL.value
    if low == "medium":
        return UrgencyLevel.FEATURE.value
    if low == "low":
        return UrgencyLevel.OPTIONAL.value
    return UrgencyLevel.UNKNOWN.value


def _is_valid_device_id(device_id: str) -> bool:
    return bool(device_id and not device_id.startswith("-") and _FWUPD_DEVICE_ID_RE.fullmatch(device_id))


class FwupdAdapter(BaseAdapter):
    def __init__(self) -> None:
        self.last_notice: Optional[str] = None

    @property
    def name(self) -> str:
        return "fwupd"

    def is_available(self) -> bool:
        return command_exists("fwupdmgr")

    @staticmethod
    def check_power_guard(power_state: dict) -> Tuple[bool, str]:
        """Fail closed unless AC power is connected or battery is known and >= 30%."""
        on_ac = power_state.get("on_ac")
        battery_percent = power_state.get("battery_percent")
        has_int_battery = isinstance(battery_percent, int) and not isinstance(battery_percent, bool)

        if on_ac is True:
            return True, ""

        if has_int_battery and battery_percent >= MIN_BATTERY_PERCENT:
            if on_ac is False:
                return (
                    True,
                    f"Warning: device is unplugged (battery at {battery_percent}%). "
                    "Connect AC power before installing firmware if possible.",
                )
            return (
                True,
                f"Warning: AC power state unknown (battery at {battery_percent}%). "
                "Connect AC power before installing firmware if possible.",
            )

        if has_int_battery:
            return (
                False,
                f"Firmware update blocked for safety: battery is at {battery_percent}% "
                f"(minimum {MIN_BATTERY_PERCENT}% or AC power required).",
            )

        return (
            False,
            "Firmware update blocked for safety: AC power is disconnected or power state is unknown "
            f"(minimum {MIN_BATTERY_PERCENT}% battery or AC power required).",
        )

    def get_devices(self) -> List[Dict[str, Any]]:
        """Query installed firmware devices via fwupdmgr get-devices --json."""
        if not self.is_available():
            return []
        res = run_cmd(["fwupdmgr", "get-devices", "--json"], env={"LC_ALL": "C.UTF-8"}, timeout=30)
        if res.returncode != 0 or not res.stdout:
            return []
        try:
            data = json.loads(res.stdout)
        except ValueError as exc:
            logger.debug("Failed parsing fwupdmgr get-devices JSON: %s", exc)
            return []
        raw_devices = data.get("Devices") if isinstance(data, dict) else None
        if not isinstance(raw_devices, list):
            return []
        return [
            d for d in raw_devices
            if isinstance(d, dict) and isinstance(d.get("DeviceId"), str) and d["DeviceId"].strip()
        ]

    def list_installed(self) -> List[ApplicationRecord]:
        apps: List[ApplicationRecord] = []
        for dev in self.get_devices():
            device_id = dev["DeviceId"].strip()
            display_name = str(dev.get("Name") or device_id).strip()
            version = str(dev.get("Version") or "unknown").strip()
            apps.append(
                ApplicationRecord(
                    source=SourceType.FWUPD,
                    source_scope=ScopeType.SYSTEM,
                    package_id=device_id,
                    display_name=display_name,
                    installed_version=version,
                    update_supported=True,
                    remove_supported=False,
                )
            )
        return apps

    def check_updates(self, refresh: bool = False, allow_root_refresh: bool = True) -> List[UpdateRecord]:
        self.last_notice = None
        if not self.is_available():
            return []
        if refresh:
            if not allow_root_refresh:
                self.last_notice = "Skipped fwupd refresh in unattended mode (no non-interactive root)."
            else:
                try:
                    ref_res = run_cmd(
                        ["fwupdmgr", "refresh", "--force"],
                        require_root=True,
                        timeout=60,
                        env={"LC_ALL": "C.UTF-8"},
                    )
                    if ref_res.returncode != 0:
                        detail = (ref_res.stderr or ref_res.stdout or "").strip()
                        self.last_notice = f"fwupdmgr refresh exited {ref_res.returncode}: {detail}"
                        logger.warning(
                            "fwupdmgr refresh exited %d: %s",
                            ref_res.returncode,
                            detail,
                        )
                except Exception as exc:
                    self.last_notice = f"fwupdmgr refresh failed: {exc}"
                    logger.warning("fwupdmgr refresh failed: %s", exc)

        res = run_cmd(["fwupdmgr", "get-updates", "--json"], env={"LC_ALL": "C.UTF-8"}, timeout=30)
        if res.returncode == _FWUPD_EXIT_NOTHING_TO_DO:
            return []
        if res.returncode != 0:
            raise RuntimeError(
                (res.stderr or "").strip()
                or (res.stdout or "").strip()
                or f"fwupdmgr get-updates failed (exit {res.returncode})"
            )

        try:
            data = json.loads(res.stdout or "{}")
        except ValueError as exc:
            logger.debug("Failed parsing fwupdmgr get-updates JSON: %s", exc)
            return []

        devices = data.get("Devices") if isinstance(data, dict) else None
        if not isinstance(devices, list):
            return []

        updates: List[UpdateRecord] = []
        for dev in devices:
            if not isinstance(dev, dict):
                continue
            device_id = str(dev.get("DeviceId") or "").strip()
            releases = dev.get("Releases")
            if not device_id or not isinstance(releases, list) or not releases:
                continue
            release = releases[0] if isinstance(releases[0], dict) else None
            if not release:
                continue
            available_version = str(release.get("Version") or "").strip()
            if not available_version:
                continue

            display_name = str(dev.get("Name") or device_id).strip()
            current_version = str(dev.get("Version") or "unknown").strip()
            summary = str(release.get("Summary") or "").strip()
            details = f"{summary} (Reboot required)" if summary else "Reboot required to apply firmware update"
            raw_size = release.get("Size")
            size_bytes = raw_size if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size > 0 else None

            app = ApplicationRecord(
                source=SourceType.FWUPD,
                source_scope=ScopeType.SYSTEM,
                package_id=device_id,
                display_name=display_name,
                installed_version=current_version,
                update_supported=True,
                remove_supported=False,
            )
            updates.append(
                UpdateRecord(
                    application=app,
                    available_version=available_version,
                    details=details,
                    urgency=_map_urgency(release.get("Urgency")),
                    download_size_bytes=size_bytes,
                )
            )
        return updates

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        if targets:
            if len(targets) == 1:
                return ["fwupdmgr", "update", "-y", targets[0]]
            return ["fwupdmgr", "update", "-y"] + list(targets)
        return ["fwupdmgr", "update", "-y"]

    def execute_update(
        self,
        targets: Optional[Sequence[str]] = None,
        on_line=None,
        cancel_event=None,
    ) -> ExecutionResult:
        allowed, guard_msg = self.check_power_guard(check_power_state())
        if not allowed:
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr=guard_msg,
                error_summary=guard_msg,
            )

        if guard_msg:
            logger.warning(guard_msg)
            if on_line is not None:
                on_line(guard_msg)

        if not self.is_available():
            msg = "fwupdmgr is not installed on this system."
            return ExecutionResult(success=False, exit_code=127, stderr=msg, error_summary=msg)

        if targets is not None:
            device_ids = list(targets)
            for dev_id in device_ids:
                if not _is_valid_device_id(dev_id):
                    msg = f"Invalid fwupd device ID: {dev_id!r}"
                    return ExecutionResult(success=False, exit_code=2, stderr=msg, error_summary=msg)
        else:
            try:
                pending = self.check_updates(refresh=False)
            except Exception as exc:
                msg = str(exc)
                return ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)
            device_ids = [u.application.package_id for u in pending]

        if not device_ids:
            return ExecutionResult(success=True, exit_code=0, stdout="No firmware updates available.")

        stdout_parts: List[str] = []
        stderr_parts: List[str] = []
        env = {"LC_ALL": "C.UTF-8"}

        for dev_id in device_ids:
            if not _is_valid_device_id(dev_id):
                msg = f"Invalid fwupd device ID: {dev_id!r}"
                return ExecutionResult(success=False, exit_code=2, stderr=msg, error_summary=msg)
            cmd = ["fwupdmgr", "update", "-y", dev_id]
            if on_line is not None or cancel_event is not None:
                res = run_cmd_stream(
                    cmd,
                    require_root=True,
                    timeout=600,
                    env=env,
                    on_line=on_line,
                    cancel_event=cancel_event,
                )
            else:
                res = run_cmd(cmd, require_root=True, timeout=600, env=env)
            if res.stdout:
                stdout_parts.append(res.stdout)
            if res.stderr:
                stderr_parts.append(res.stderr)
            if res.returncode != 0:
                err_summary = (
                    (res.stderr or "").strip()
                    or (res.stdout or "").strip()
                    or f"fwupdmgr update failed for {dev_id} (exit {res.returncode})"
                )
                return ExecutionResult(
                    success=False,
                    exit_code=res.returncode,
                    stdout="\n".join(stdout_parts),
                    stderr="\n".join(stderr_parts),
                    error_summary=err_summary,
                )

        reboot_note = "Reboot required to apply firmware update(s)."
        if on_line is not None:
            on_line(reboot_note)
        stdout_parts.append(reboot_note)
        return ExecutionResult(
            success=True,
            exit_code=0,
            stdout="\n".join(stdout_parts),
            stderr="\n".join(stderr_parts),
        )

    def build_removal_plan(self, target: ApplicationRecord, complete: bool = False) -> RemovalPlan:
        return RemovalPlan(
            application=target,
            complete=False,
            native_command=[],
            packages_to_remove=[],
            dependencies_to_remove=[],
            cleanup_items=[],
            preserved_items=["System firmware cannot be removed"],
            is_safe=False,
            safety_warnings=["Firmware devices cannot be uninstalled."],
        )

    def execute_native_removal(self, plan: RemovalPlan) -> ExecutionResult:
        msg = "Firmware devices cannot be removed."
        return ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)

    def get_dependencies(self, package_id: str) -> Dict[str, List[str]]:
        return {"depends": [], "rdepends": []}

    def verify_state(self, package_id: str) -> bool:
        return any(dev.get("DeviceId") == package_id for dev in self.get_devices())
