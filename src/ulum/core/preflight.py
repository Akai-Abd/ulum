"""Unprivileged pre-flight safety probes for network, power, and running apps."""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
from typing import Any, Optional, Sequence

from ulum.utils.process import command_exists, run_cmd

DEFAULT_POWER_SUPPLY_DIR = Path("/sys/class/power_supply")
DEFAULT_PROC_DIR = Path("/proc")

METERED_WARN_BYTES = 50 * 1024 * 1024  # 50 MB
LARGE_DOWNLOAD_BYTES = 1024 * 1024 * 1024  # 1 GB
BATTERY_CRITICAL_PERCENT = 15
BATTERY_KERNEL_CRITICAL_PERCENT = 30
LINUX_COMM_MAX_LEN = 15

_YES_RE = re.compile(r"\byes\b", re.IGNORECASE)
_NO_RE = re.compile(r"\bno\b", re.IGNORECASE)
_UINT32_RE = re.compile(r"<uint32\s+(\d+)>")
_UPOWER_POWER_SUPPLY_RE = re.compile(r"^\s*power\s+supply:\s*(yes|no)\b", re.IGNORECASE)
_UPOWER_ONLINE_RE = re.compile(r"^\s*online:\s*(yes|no)\b", re.IGNORECASE)
_UPOWER_PERCENT_RE = re.compile(r"^\s*percentage:\s*(\d+)%", re.IGNORECASE)


def _format_size(num_bytes: int) -> str:
    if num_bytes >= LARGE_DOWNLOAD_BYTES:
        return f"{num_bytes / LARGE_DOWNLOAD_BYTES:.2f} GB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def check_metered_connection() -> dict[str, Any]:
    """Probe whether the active network connection is metered."""
    last_detail = "unavailable"

    if command_exists("nmcli"):
        try:
            result = run_cmd(
                ["nmcli", "-t", "-f", "GENERAL.METERED", "dev", "show"],
                timeout=5,
                env={"LC_ALL": "C"},
            )
            if result.returncode == 0:
                lines = [ln.strip() for ln in result.stdout.splitlines() if ln.strip()]
                if lines:
                    detail = "; ".join(lines)
                    if any(_YES_RE.search(ln) for ln in lines):
                        return {"metered": True, "source": "nmcli", "detail": detail}
                    if any(_NO_RE.search(ln) for ln in lines):
                        return {"metered": False, "source": "nmcli", "detail": detail}
                    last_detail = detail
            else:
                last_detail = f"nmcli exit {result.returncode}"
        except (OSError, subprocess.SubprocessError) as exc:
            last_detail = f"nmcli error: {exc}"

    if command_exists("gdbus"):
        try:
            result = run_cmd(
                [
                    "gdbus",
                    "call",
                    "--system",
                    "--dest",
                    "org.freedesktop.NetworkManager",
                    "--object-path",
                    "/org/freedesktop/NetworkManager",
                    "--method",
                    "org.freedesktop.DBus.Properties.Get",
                    "org.freedesktop.NetworkManager",
                    "Metered",
                ],
                timeout=5,
            )
            if result.returncode == 0:
                match = _UINT32_RE.search(result.stdout)
                if match:
                    code = int(match.group(1))
                    if code in (1, 3):
                        return {"metered": True, "source": "dbus", "detail": f"metered={code}"}
                    if code in (2, 4):
                        return {"metered": False, "source": "dbus", "detail": f"metered={code}"}
                    last_detail = f"metered={code}"
            else:
                last_detail = f"gdbus exit {result.returncode}"
        except (OSError, subprocess.SubprocessError) as exc:
            last_detail = f"gdbus error: {exc}"

    return {"metered": False, "source": "unknown", "detail": last_detail}


def _parse_upower_output(output: str) -> tuple[Optional[bool], Optional[int]]:
    mains_online: list[bool] = []
    battery_percents: list[int] = []
    section: Optional[str] = None
    skip_device = False
    device_power_supply: Optional[bool] = None
    device_battery_percents: list[int] = []

    def _flush_device() -> None:
        if device_battery_percents and device_power_supply is not False:
            battery_percents.extend(device_battery_percents)

    for raw_line in output.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("Device:"):
            _flush_device()
            section = None
            skip_device = "DisplayDevice" in stripped
            device_power_supply = None
            device_battery_percents = []
            continue
        if skip_device:
            continue

        ps_match = _UPOWER_POWER_SUPPLY_RE.match(raw_line)
        if ps_match:
            device_power_supply = ps_match.group(1).lower() == "yes"
            continue

        if stripped == "line-power":
            section = "line-power"
            continue
        if stripped == "battery":
            section = "battery"
            continue

        if section == "line-power":
            match = _UPOWER_ONLINE_RE.match(raw_line)
            if match:
                mains_online.append(match.group(1).lower() == "yes")
        elif section == "battery":
            match = _UPOWER_PERCENT_RE.match(raw_line)
            if match:
                pct = int(match.group(1))
                if 0 <= pct <= 100:
                    device_battery_percents.append(pct)

    _flush_device()

    on_ac: Optional[bool] = None
    if mains_online:
        on_ac = any(mains_online)
    battery_percent = min(battery_percents) if battery_percents else None
    return on_ac, battery_percent


def check_power_state(power_supply_dir: Path = DEFAULT_POWER_SUPPLY_DIR) -> dict[str, Any]:
    """Read AC and battery percentage from sysfs, falling back to upower if default path is empty."""
    mains_online: list[bool] = []
    battery_percents: list[int] = []

    try:
        entries = list(power_supply_dir.iterdir()) if power_supply_dir.exists() else []
    except OSError:
        entries = []

    for entry in entries:
        try:
            supply_type = (entry / "type").read_text(encoding="utf-8").strip().lower()
        except (OSError, UnicodeDecodeError):
            continue

        if supply_type == "mains":
            try:
                online = (entry / "online").read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError):
                continue
            if online == "1":
                mains_online.append(True)
            elif online == "0":
                mains_online.append(False)
        elif supply_type == "battery":
            try:
                scope = (entry / "scope").read_text(encoding="utf-8").strip().lower()
            except (OSError, UnicodeDecodeError):
                scope = ""
            if scope == "device":
                continue
            try:
                raw_capacity = (entry / "capacity").read_text(encoding="utf-8").strip()
                capacity = int(raw_capacity)
            except (OSError, UnicodeDecodeError, ValueError):
                continue
            if 0 <= capacity <= 100:
                battery_percents.append(capacity)

    if mains_online or battery_percents:
        on_ac: Optional[bool] = any(mains_online) if mains_online else None
        battery_percent = min(battery_percents) if battery_percents else None
        return {"on_ac": on_ac, "battery_percent": battery_percent, "source": "sysfs"}

    if power_supply_dir == DEFAULT_POWER_SUPPLY_DIR and command_exists("upower"):
        try:
            result = run_cmd(["upower", "-d"], timeout=5, env={"LC_ALL": "C"})
            if result.returncode == 0:
                on_ac, battery_percent = _parse_upower_output(result.stdout)
                if on_ac is not None or battery_percent is not None:
                    return {
                        "on_ac": on_ac,
                        "battery_percent": battery_percent,
                        "source": "upower",
                    }
        except (OSError, subprocess.SubprocessError):
            pass

    return {"on_ac": None, "battery_percent": None, "source": "unknown"}


def _build_target_spec(qualified_id: str) -> Optional[tuple[str, str, set[str], bool]]:
    if not qualified_id:
        return None
    if ":" in qualified_id:
        source, rest = qualified_id.split(":", 1)
        source = source.lower()
    else:
        source, rest = "", qualified_id

    base_name = rest.split(":", 1)[0].strip().lower()
    if len(base_name) < 3 or base_name.startswith("lib"):
        return None

    comm_candidates = {base_name}
    if "." in base_name:
        last_segment = base_name.rsplit(".", 1)[-1].strip()
        if len(last_segment) >= 3 and not last_segment.startswith("lib"):
            comm_candidates.add(last_segment)

    return (qualified_id, base_name, comm_candidates, source == "snap")


def _comm_matches(comm_lower: str, candidates: set[str]) -> bool:
    if not comm_lower:
        return False
    return any(
        comm_lower == cand
        or (len(cand) > LINUX_COMM_MAX_LEN and comm_lower == cand[:LINUX_COMM_MAX_LEN])
        for cand in candidates
    )


def find_running_apps(
    targets: Sequence[str],
    proc_dir: Path = DEFAULT_PROC_DIR,
) -> list[dict[str, Any]]:
    """Find running processes matching target package IDs via /proc."""
    specs = []
    seen_targets: set[str] = set()
    for target in targets:
        if target in seen_targets:
            continue
        spec = _build_target_spec(target)
        if spec is not None:
            specs.append(spec)
            seen_targets.add(target)

    if not specs:
        return []

    try:
        pid_entries = sorted(
            (entry for entry in proc_dir.iterdir() if entry.name.isdigit()),
            key=lambda entry: int(entry.name),
        )
    except OSError:
        return []

    found: list[dict[str, Any]] = []
    matched_ids: set[str] = set()

    for entry in pid_entries:
        if len(matched_ids) == len(specs):
            break

        comm = ""
        cmdline_lower = ""
        read_any = False

        try:
            comm = (entry / "comm").read_text(encoding="utf-8").strip()
            read_any = True
        except (FileNotFoundError, PermissionError, OSError, UnicodeDecodeError):
            pass

        try:
            raw_cmdline = (entry / "cmdline").read_bytes()
            cmdline_lower = raw_cmdline.replace(b"\x00", b" ").decode("utf-8", errors="ignore").lower()
            read_any = True
        except (FileNotFoundError, PermissionError, OSError, UnicodeDecodeError):
            pass

        if not read_any:
            continue

        comm_lower = comm.lower()
        pid = int(entry.name)

        for qualified_id, base_name, comm_candidates, is_snap in specs:
            if qualified_id in matched_ids:
                continue
            snap_match = is_snap and f"/snap/{base_name}/" in cmdline_lower
            if snap_match or _comm_matches(comm_lower, comm_candidates):
                found.append({"qualified_id": qualified_id, "pid": pid, "comm": comm})
                matched_ids.add(qualified_id)

    return found


def evaluate_preflight(
    targets: Sequence[str],
    total_download_bytes: int,
    includes_kernel: bool = False,
) -> dict[str, Any]:
    """Evaluate network, power, and running-app safety warnings for an update plan."""
    metered = check_metered_connection()
    power = check_power_state()
    running_apps = find_running_apps(targets)

    warnings: list[str] = []
    has_critical_warning = False

    if metered.get("metered") is True:
        if total_download_bytes > LARGE_DOWNLOAD_BYTES:
            warnings.append(
                f"Metered connection detected with large download ({_format_size(total_download_bytes)})."
            )
            has_critical_warning = True
        elif total_download_bytes <= 0:
            warnings.append("Metered connection detected and total download size is unknown.")
            has_critical_warning = True
        elif total_download_bytes > METERED_WARN_BYTES:
            warnings.append(
                f"Metered connection detected ({_format_size(total_download_bytes)} download)."
            )
    elif metered.get("source") == "unknown" and total_download_bytes > LARGE_DOWNLOAD_BYTES:
        warnings.append(
            f"Large download ({_format_size(total_download_bytes)}); network metered status could not be determined."
        )
        has_critical_warning = True

    on_ac = power.get("on_ac")
    battery_percent = power.get("battery_percent")
    if on_ac is False and battery_percent is not None:
        if battery_percent < BATTERY_CRITICAL_PERCENT:
            warnings.append(f"Critically low battery ({battery_percent}%) on battery power.")
            has_critical_warning = True
        elif battery_percent < BATTERY_KERNEL_CRITICAL_PERCENT:
            if includes_kernel:
                warnings.append(
                    f"Low battery ({battery_percent}%) on battery power during kernel update."
                )
                has_critical_warning = True
            else:
                warnings.append(f"Low battery ({battery_percent}%) on battery power.")

    for app in running_apps:
        qid = app["qualified_id"]
        pid = app["pid"]
        if qid.startswith("snap:"):
            warnings.append(
                f"Running snap target {qid} (PID {pid}) may fail to refresh or close unexpectedly."
            )
            has_critical_warning = True
        else:
            warnings.append(f"Target app {qid} is currently running (PID {pid}).")

    return {
        "metered": metered,
        "power": power,
        "running_apps": running_apps,
        "warnings": warnings,
        "has_critical_warning": has_critical_warning,
    }
