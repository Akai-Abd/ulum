import os
import platform
from pathlib import Path
from typing import Any, Dict
from ulum.core.backend import DebianAptBackend, detect_backend
from ulum.core.models import SystemInfo
from ulum.utils.process import command_exists

SUPPORTED_DISTROS = {
    "linuxmint": ["22*"],
    "ubuntu": ["24.04*", "24.10*", "25.04*", "25.10*", "26.04*"],
    "debian": ["12*", "13*"],
    "pop": ["*"],
    "elementary": ["*"],
    "zorin": ["*"],
    "kali": ["*"],
    "neon": ["*"],
    "raspbian": ["*"],
    "fedora": ["41*", "42*", "43*", "44*"],
    "arch": ["*"],
    "endeavouros": ["*"],
    "manjaro": ["*"],
    "cachyos": ["*"],
}

DISTRO_TIERS = {
    "linuxmint": "tier1",
    "ubuntu": "tier1",
    "debian": "tier2",
    "pop": "tier2",
    "elementary": "tier2",
    "zorin": "tier2",
    "kali": "tier2",
    "neon": "tier2",
    "raspbian": "tier2",
    "fedora": "tier2",
    "arch": "tier2",
    "endeavouros": "tier2",
    "manjaro": "tier2",
    "cachyos": "tier2",
}


def _matches_version_family(version: str, family: str) -> bool:
    if family == "*":
        return True
    prefix = family.rstrip("*")
    return version == prefix or version.startswith(f"{prefix}.")

def parse_os_release(path: Path = Path("/etc/os-release")) -> Dict[str, str]:
    data: Dict[str, str] = {}
    if not path.exists():
        return data

    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip("\"'")
            data[k] = v
    return data

def get_system_info(os_release_path: Path = Path("/etc/os-release")) -> SystemInfo:
    info = parse_os_release(os_release_path)
    distro_id = info.get("ID", platform.system().lower())
    distro_name = info.get("NAME", platform.system())
    distro_version = info.get("VERSION_ID", platform.release())

    supported_versions = SUPPORTED_DISTROS.get(distro_id, [])
    is_supported = any(_matches_version_family(distro_version, v) for v in supported_versions)

    return SystemInfo(
        distro_id=distro_id,
        distro_name=distro_name,
        distro_version=distro_version,
        arch=platform.machine(),
        kernel=platform.release(),
        is_supported=is_supported,
    )

def detect_package_managers() -> Dict[str, bool]:
    return {
        "apt": command_exists("apt-get") and command_exists("dpkg-query"),
        "dnf": command_exists("dnf5") or command_exists("dnf"),
        "pacman": command_exists("pacman"),
        "flatpak": command_exists("flatpak"),
        "snap": command_exists("snap"),
        "appimage": True,
        "fwupd": command_exists("fwupdmgr"),
    }


def get_reboot_status(
    reboot_flag_path: Path = Path("/var/run/reboot-required"),
    reboot_pkgs_path: Path = Path("/var/run/reboot-required.pkgs"),
) -> Dict[str, Any]:
    """Detect pending reboot requirement and triggering packages."""
    if (
        reboot_flag_path == Path("/var/run/reboot-required")
        and reboot_pkgs_path == Path("/var/run/reboot-required.pkgs")
    ):
        return detect_backend().get_reboot_status()
    return DebianAptBackend(
        reboot_flag_path=reboot_flag_path,
        reboot_pkgs_path=reboot_pkgs_path,
    ).get_reboot_status()


