import shlex
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set
from ulum.adapters.base import BaseAdapter
from ulum.core.config import get_user_home
from ulum.core.models import CleanupCandidate, ConfidenceLevel
from ulum.db.repository import Repository
from ulum.removal.planner import get_dir_size
from ulum.removal.safety import SafetyValidator
from ulum.utils.logging import logger

GENERIC_SYSTEM_DIRS = frozenset(
    d.lower()
    for d in {
        # Desktop / XDG / system
        "dconf", "gtk-2.0", "gtk-3.0", "gtk-4.0", "glib-2.0", "pulse", "pipewire",
        "wireplumber", "systemd", "autostart", "session", "ibus", "fcitx5",
        "fontconfig", "mimeapps.list", "user-dirs.dirs", "menus", "xdg-desktop-portal",
        "cinnamon", "cinnamon-session", "gnome-session", "mate", "xfce4",
        "thumbnails", "pip", "mesa_shader_cache", "evolution", "sounds",
        "nemo", "nautilus", "trash", "gstreamer-1.0", "upower",
        "goa-1.0", "tracker3", "gvfs", "enchant", "vulkan", "nvidia", "opencl",
        # Developer, browser, security, container, and common app dirs
        "git", "Code", "ssh", "gnupg", "keyrings", "mozilla", "google-chrome",
        "BraveSoftware", "JetBrains", "docker", "obs-studio", "discord",
        "VirtualBox", "go-build", "npm", "cargo", "rustup",
    }
)

_IGNORED_EXEC_BASENAMES = frozenset({"env", "sh", "bash", "dash", "xdg-open"})


def _get_desktop_dirs(home: Path) -> List[Path]:
    return [
        home / ".local" / "share" / "applications",
        home / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
        Path("/usr/share/applications"),
        Path("/usr/local/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
        Path("/var/lib/snapd/desktop/applications"),
    ]


def _extract_exec_basename(exec_value: str) -> Optional[str]:
    try:
        tokens = shlex.split(exec_value)
    except ValueError:
        tokens = exec_value.split()

    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if idx == 0 and Path(tok).name == "env":
            idx += 1
            continue
        if "=" in tok and not tok.startswith("/") and tok.split("=", 1)[0].replace("_", "").isalnum():
            idx += 1
            continue
        if tok.startswith("%"):
            idx += 1
            continue
        name = Path(tok).name.lower()
        if len(name) < 2 or name in _IGNORED_EXEC_BASENAMES:
            return None
        return name
    return None


def _collect_desktop_app_tokens(home: Path) -> Set[str]:
    tokens: Set[str] = set()
    for desktop_dir in _get_desktop_dirs(home):
        if not desktop_dir.exists():
            continue
        try:
            desktop_files = list(desktop_dir.glob("*.desktop"))
        except (OSError, PermissionError):
            continue
        for desktop_file in desktop_files:
            try:
                content = desktop_file.read_text(encoding="utf-8", errors="ignore")
            except (OSError, PermissionError):
                continue
            in_desktop_entry = False
            for raw_line in content.splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    in_desktop_entry = line == "[Desktop Entry]"
                    continue
                if not in_desktop_entry or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if key == "StartupWMClass" and len(value) >= 2:
                    tokens.add(value.lower())
                elif key == "Exec" and value:
                    exe = _extract_exec_basename(value)
                    if exe:
                        tokens.add(exe)
    return tokens


def _matches_known_name(name_lower: str, known_ids: Set[str]) -> bool:
    return name_lower in known_ids or any(
        (len(name_lower) >= 3 and (pkg.startswith(f"{name_lower}-") or pkg.startswith(f"{name_lower}_")))
        or (len(pkg) >= 3 and (name_lower.startswith(f"{pkg}-") or name_lower.startswith(f"{pkg}_")))
        for pkg in known_ids
    )

class LeftoverScanner:
    def __init__(
        self,
        repo: Repository,
        adapters: Optional[Dict[str, BaseAdapter]] = None,
        ignored_paths: Optional[Sequence[str]] = None,
    ):
        self.repo = repo
        self.adapters = adapters
        self._ignored_paths: Set[str] = {str(Path(p).expanduser()) for p in (ignored_paths or [])}

    def scan_leftovers(self) -> List[CleanupCandidate]:
        installed = self.repo.get_applications()
        installed_pkg_ids: Set[str] = set()
        for app in installed:
            pkg_lower = app.package_id.lower()
            installed_pkg_ids.add(pkg_lower)
            if "//" in pkg_lower:
                installed_pkg_ids.add(pkg_lower.split("//", 1)[0])
        if not installed_pkg_ids:
            logger.warning("Application inventory is empty. Run 'ulum scan' before scanning for leftovers.")
            return []

        candidates: List[CleanupCandidate] = []
        home = get_user_home()

        def _is_ignored(path: Path) -> bool:
            return str(path) in self._ignored_paths or str(path.resolve()) in self._ignored_paths

        # Helper to batch-fetch live installed IDs once per adapter (fail-safe on error)
        def _fetch_live_ids(adapter_name: str) -> Optional[Set[str]]:
            adp = self.adapters.get(adapter_name) if self.adapters else None
            if not adp or not adp.is_available():
                return set()
            try:
                live_ids: Set[str] = set()
                for app in adp.list_installed():
                    pkg_lower = app.package_id.lower()
                    live_ids.add(pkg_lower)
                    if "//" in pkg_lower:
                        live_ids.add(pkg_lower.split("//", 1)[0])
                return live_ids
            except Exception as e:
                logger.warning("Skipping %s leftover scan because live verification failed: %s", adapter_name, e)
                return None

        # 1. Check ~/.var/app (Flatpak data)
        flatpak_data = home / ".var" / "app"
        if flatpak_data.exists():
            try:
                flatpak_entries = [e for e in flatpak_data.iterdir() if e.is_dir() and e.name.lower() not in installed_pkg_ids]
            except (OSError, PermissionError):
                flatpak_entries = []
            if flatpak_entries:
                live_flatpaks = _fetch_live_ids("flatpak")
                if live_flatpaks is not None:
                    for entry in flatpak_entries:
                        if entry.name.lower() in live_flatpaks or _is_ignored(entry):
                            continue
                        is_valid, _ = SafetyValidator.validate_cleanup_path(entry)
                        if is_valid:
                            candidates.append(
                                CleanupCandidate(
                                    path=entry,
                                    candidate_type="flatpak_data",
                                    evidence=f"Flatpak application ID '{entry.name}' is no longer installed",
                                    confidence=ConfidenceLevel.VERIFIED,
                                    estimated_size_bytes=get_dir_size(entry),
                                )
                            )

        # 2. Check ~/snap (Snap user data)
        snap_data = home / "snap"
        if snap_data.exists():
            try:
                snap_entries = [e for e in snap_data.iterdir() if e.is_dir() and e.name.lower() not in installed_pkg_ids]
            except (OSError, PermissionError):
                snap_entries = []
            if snap_entries:
                live_snaps = _fetch_live_ids("snap")
                if live_snaps is not None:
                    for entry in snap_entries:
                        if entry.name.lower() in live_snaps or _is_ignored(entry):
                            continue
                        is_valid, _ = SafetyValidator.validate_cleanup_path(entry)
                        if is_valid:
                            candidates.append(
                                CleanupCandidate(
                                    path=entry,
                                    candidate_type="snap_data",
                                    evidence=f"Snap package '{entry.name}' is no longer installed",
                                    confidence=ConfidenceLevel.VERIFIED,
                                    estimated_size_bytes=get_dir_size(entry),
                                )
                            )

        # 3. Check ~/.config, ~/.cache, and ~/.local/state
        known_probable_ids = installed_pkg_ids | _collect_desktop_app_tokens(home)
        for base, ctype in [
            (home / ".config", "config"),
            (home / ".cache", "cache"),
            (home / ".local" / "state", "state"),
        ]:
            if base.exists():
                try:
                    entries = list(base.iterdir())
                except (OSError, PermissionError):
                    continue
                for entry in entries:
                    if entry.is_dir() and not entry.name.startswith("."):
                        if _is_ignored(entry):
                            continue
                        name_lower = entry.name.lower()
                        if name_lower in GENERIC_SYSTEM_DIRS:
                            continue
                        if _matches_known_name(name_lower, known_probable_ids):
                            continue
                        is_valid, _ = SafetyValidator.validate_cleanup_path(entry)
                        if is_valid:
                            candidates.append(
                                CleanupCandidate(
                                    path=entry,
                                    candidate_type=ctype,
                                    evidence=f"Directory '{entry.name}' not associated with any active package",
                                    confidence=ConfidenceLevel.PROBABLE,
                                    estimated_size_bytes=get_dir_size(entry),
                                )
                            )

        return candidates
