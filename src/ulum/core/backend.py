"""Distribution backend protocol and default Debian/Ubuntu/Mint implementation."""
from __future__ import annotations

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


def detect_backend(distro_id: Optional[str] = None) -> DistroBackend:
    """Resolve the DistroBackend for a distro ID, falling back to DebianAptBackend."""
    if distro_id is None:
        from ulum.core.system import parse_os_release

        distro_id = parse_os_release().get("ID", "")

    norm_id = str(distro_id).strip().lower()
    if norm_id in _DEBIAN_DISTRO_IDS:
        return DebianAptBackend()

    logger.debug(
        "Unknown distro ID %r; falling back to DebianAptBackend.",
        norm_id,
    )
    return DebianAptBackend()
