"""Distribution backend protocol and distro-specific implementations."""
from __future__ import annotations

import platform
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

from ulum.utils.logging import logger
from ulum.utils.process import command_exists, run_cmd

_DEFAULT_REBOOT_FLAG = Path("/var/run/reboot-required")
_DEFAULT_REBOOT_PKGS = Path("/var/run/reboot-required.pkgs")

_DEBIAN_LOCK_FILES: tuple[Path, ...] = (
    Path("/var/lib/dpkg/lock-frontend"),
    Path("/var/lib/dpkg/lock"),
    Path("/var/lib/apt/lists/lock"),
    Path("/var/cache/apt/archives/lock"),
)

_DEBIAN_DISTRO_IDS = frozenset({
    "debian",
    "ubuntu",
    "linuxmint",
    "pop",
    "elementary",
    "zorin",
    "kali",
    "neon",
    "raspbian",
})

_FEDORA_LOCK_FILES: tuple[Path, ...] = (
    Path("/var/lib/rpm/.rpm.lock"),
    Path("/var/cache/dnf/metadata_lock.pid"),
    Path("/run/dnf/dnf.pid"),
)

_FEDORA_DISTRO_IDS = frozenset({
    "fedora",
})

_ARCH_LOCK_FILES: tuple[Path, ...] = (
    Path("/var/lib/pacman/db.lck"),
)

_ARCH_DISTRO_IDS = frozenset({
    "arch",
    "endeavouros",
    "manjaro",
    "cachyos",
})

_DEFAULT_MODULES_DIR = Path("/usr/lib/modules")
_DEFAULT_PACMAN_CONF = Path("/etc/pacman.conf")

_VERSIONLOCK_SKIP_PREFIXES = (
    "#",
    "updating and loading repositories",
    "repositories loaded",
    "last metadata expiration check",
    "loaded plugins",
)
_VERSIONLOCK_PACKAGE_NAME_RE = re.compile(r"^package\s+name:\s*(\S+)", re.IGNORECASE)
_VERSIONLOCK_FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*\s*=")

_NEEDS_RESTARTING_PKG_RE = re.compile(r"^\*\s+(\S+)")
_NEEDS_RESTARTING_CONFIRM_PHRASES = (
    "reboot is required",
    "have been updated",
    "core libraries or services",
)


@runtime_checkable
class DistroBackend(Protocol):
    """Protocol abstracting host-distro-specific checks and paths."""

    name: str
    primary_source: str

    def get_reboot_status(self) -> Dict[str, Any]:
        """Return {'required': bool, 'packages': list[str]} for pending reboot state."""
        ...

    def get_native_holds(self) -> List[str]:
        """Return sorted list of natively held/pinned package names (read-only)."""
        ...

    def get_lock_files(self) -> List[Path]:
        """Return native package manager lock file paths to inspect."""
        ...

    def supports_kernel_cleanup(self) -> bool:
        """Return True if kernel cleanup tooling is supported on this distro."""
        ...

    def supports_repo_doctor(self) -> bool:
        """Return True if repository doctor diagnostics are supported on this distro."""
        ...


class DebianAptBackend:
    """Backend for Debian, Ubuntu, Linux Mint, and APT-based derivatives."""

    name: str = "debian"
    primary_source: str = "apt"

    def __init__(
        self,
        reboot_flag_path: Path = _DEFAULT_REBOOT_FLAG,
        reboot_pkgs_path: Path = _DEFAULT_REBOOT_PKGS,
    ) -> None:
        self._reboot_flag_path = reboot_flag_path
        self._reboot_pkgs_path = reboot_pkgs_path

    def get_reboot_status(self) -> Dict[str, Any]:
        """Detect pending reboot requirement and triggering packages on Debian/Ubuntu/Mint."""
        required = False
        packages: List[str] = []
        try:
            required = self._reboot_flag_path.exists()
        except OSError:
            return {"required": False, "packages": []}

        if required:
            try:
                if self._reboot_pkgs_path.exists():
                    seen = set()
                    for line in self._reboot_pkgs_path.read_text(
                        encoding="utf-8", errors="ignore"
                    ).splitlines():
                        pkg = line.strip()
                        if pkg and pkg not in seen:
                            seen.add(pkg)
                            packages.append(pkg)
            except OSError:
                pass

        return {"required": required, "packages": packages}

    def get_native_holds(self) -> List[str]:
        """Return packages natively held via apt-mark showhold (read-only)."""
        if not command_exists("apt-mark"):
            return []
        try:
            res = run_cmd(["apt-mark", "showhold"], env={"LC_ALL": "C.UTF-8"}, timeout=10)
            if res.returncode == 0 and res.stdout:
                return sorted({line.strip() for line in res.stdout.splitlines() if line.strip()})
        except Exception as exc:
            logger.debug("Failed reading apt-mark holds: %s", exc)
        return []

    def get_lock_files(self) -> List[Path]:
        """Return APT and dpkg lock file paths."""
        return list(_DEBIAN_LOCK_FILES)

    def supports_kernel_cleanup(self) -> bool:
        return True

    def supports_repo_doctor(self) -> bool:
        return True


class FedoraDnfBackend:
    """Backend for Fedora hosts using DNF5 (preferred on 41+) or DNF4."""

    name: str = "fedora"
    primary_source: str = "dnf"

    def get_reboot_status(self) -> Dict[str, Any]:
        """Detect pending reboot requirement via needs-restarting -r."""
        if command_exists("needs-restarting"):
            cmd = ["needs-restarting", "-r"]
        elif command_exists("dnf5"):
            cmd = ["dnf5", "needs-restarting", "-r"]
        else:
            return {"required": False, "packages": []}

        try:
            res = run_cmd(cmd, env={"LC_ALL": "C.UTF-8"}, timeout=15)
        except Exception as exc:
            logger.debug("Failed checking Fedora reboot status via %s: %s", cmd[0], exc)
            return {"required": False, "packages": []}

        if res.returncode == 0:
            return {"required": False, "packages": []}
        if res.returncode != 1:
            logger.debug("Unexpected exit %d from %s", res.returncode, " ".join(cmd))
            return {"required": False, "packages": []}

        stdout = res.stdout or ""
        packages: List[str] = []
        seen = set()
        for line in stdout.splitlines():
            match = _NEEDS_RESTARTING_PKG_RE.match(line.strip())
            if match:
                pkg = match.group(1)
                if pkg not in seen:
                    seen.add(pkg)
                    packages.append(pkg)

        lower_out = stdout.lower()
        confirmed = bool(packages) or any(
            phrase in lower_out for phrase in _NEEDS_RESTARTING_CONFIRM_PHRASES
        )
        if not confirmed:
            logger.debug(
                "%s exited 1 without reboot confirmation output; ignoring as error.",
                " ".join(cmd),
            )
            return {"required": False, "packages": []}
        return {"required": True, "packages": packages}

    def get_native_holds(self) -> List[str]:
        """Return packages pinned via dnf/dnf5 versionlock (read-only)."""
        binary = "dnf5" if command_exists("dnf5") else ("dnf" if command_exists("dnf") else None)
        if binary is None:
            return []
        try:
            res = run_cmd([binary, "versionlock", "list"], env={"LC_ALL": "C.UTF-8"}, timeout=10)
            if res.returncode != 0 or not res.stdout:
                return []
            holds = set()
            for raw_line in res.stdout.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                lower = line.lower()
                if any(lower.startswith(prefix) for prefix in _VERSIONLOCK_SKIP_PREFIXES):
                    continue
                pkg_match = _VERSIONLOCK_PACKAGE_NAME_RE.match(line)
                if pkg_match:
                    holds.add(pkg_match.group(1))
                    continue
                if _VERSIONLOCK_FIELD_RE.match(line):
                    continue
                holds.add(line)
            return sorted(holds)
        except Exception as exc:
            logger.debug("Failed reading %s versionlock holds: %s", binary, exc)
        return []

    def get_lock_files(self) -> List[Path]:
        """Return RPM and DNF lock file paths."""
        return list(_FEDORA_LOCK_FILES)

    def supports_kernel_cleanup(self) -> bool:
        return False

    def supports_repo_doctor(self) -> bool:
        return False


class ArchPacmanBackend:
    """Backend for Arch Linux, EndeavourOS, Manjaro, and CachyOS hosts using Pacman."""

    name: str = "arch"
    primary_source: str = "pacman"

    def __init__(
        self,
        modules_dir: Path = _DEFAULT_MODULES_DIR,
        pacman_conf_path: Path = _DEFAULT_PACMAN_CONF,
    ) -> None:
        self._modules_dir = modules_dir
        self._pacman_conf_path = pacman_conf_path

    def get_reboot_status(self) -> Dict[str, Any]:
        """Detect pending reboot by checking whether running kernel modules still exist."""
        running = platform.release().strip()
        if not running or "/" in running or running in (".", ".."):
            return {"required": False, "packages": []}

        try:
            if not self._modules_dir.exists() or not self._modules_dir.is_dir():
                return {"required": False, "packages": []}
            if (self._modules_dir / running).exists():
                return {"required": False, "packages": []}
            sibling_dirs = [entry for entry in self._modules_dir.iterdir() if entry.is_dir()]
        except OSError:
            return {"required": False, "packages": []}

        if not sibling_dirs:
            return {"required": False, "packages": []}

        packages = set()
        for kdir in sibling_dirs:
            pkgbase_file = kdir / "pkgbase"
            try:
                if pkgbase_file.is_file():
                    pkg = pkgbase_file.read_text(encoding="utf-8", errors="ignore").strip()
                    if pkg:
                        packages.add(pkg)
            except OSError:
                continue

        return {
            "required": True,
            "packages": sorted(packages) if packages else ["linux"],
        }

    def get_native_holds(self) -> List[str]:
        """Return packages pinned via IgnorePkg in pacman.conf (read-only)."""
        try:
            if not self._pacman_conf_path.exists():
                return []
            content = self._pacman_conf_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return []

        holds = set()
        for raw_line in content.splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip().lower() != "ignorepkg":
                continue
            for pkg in value.split():
                if pkg:
                    holds.add(pkg)
        return sorted(holds)

    def get_lock_files(self) -> List[Path]:
        """Return Pacman database lock file path."""
        return list(_ARCH_LOCK_FILES)

    def supports_kernel_cleanup(self) -> bool:
        return False

    def supports_repo_doctor(self) -> bool:
        return False


def detect_backend(distro_id: Optional[str] = None) -> DistroBackend:
    """Resolve the DistroBackend for a distro ID, falling back to DebianAptBackend."""
    if distro_id is None:
        from ulum.core.system import parse_os_release

        distro_id = parse_os_release().get("ID", "")

    norm_id = str(distro_id).strip().lower()
    if norm_id in _FEDORA_DISTRO_IDS:
        return FedoraDnfBackend()
    if norm_id in _ARCH_DISTRO_IDS:
        return ArchPacmanBackend()
    if norm_id in _DEBIAN_DISTRO_IDS:
        return DebianAptBackend()

    logger.debug(
        "Unknown distro ID %r; falling back to DebianAptBackend.",
        norm_id,
    )
    return DebianAptBackend()
