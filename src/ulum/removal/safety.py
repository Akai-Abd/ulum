import os
from pathlib import Path
from typing import List, Tuple
from ulum.core.config import get_user_home

SYSTEM_BLACKLIST = {
    Path("/"),
    Path("/bin"),
    Path("/boot"),
    Path("/dev"),
    Path("/etc"),
    Path("/lib"),
    Path("/lib64"),
    Path("/opt"),
    Path("/proc"),
    Path("/root"),
    Path("/run"),
    Path("/sbin"),
    Path("/sys"),
    Path("/usr"),
    Path("/var"),
}

def get_allowed_cleanup_bases() -> List[Path]:
    home = get_user_home().resolve()
    candidates = [
        home / ".config",
        home / ".cache",
        home / ".local" / "share",
        home / ".local" / "state",
        home / ".var" / "app",
        home / "snap",
    ]
    if not (os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_USER")):
        for env_key in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
            val = os.environ.get(env_key)
            if val:
                p = Path(val).expanduser()
                if p.is_absolute():
                    candidates.append(p)
    resolved: List[Path] = []
    seen = set()
    for base in candidates:
        res = base.resolve()
        if res not in seen and res != home and res != Path("/"):
            seen.add(res)
            resolved.append(res)
    return resolved

def get_protected_user_paths() -> List[Path]:
    home = get_user_home().resolve()
    return [
        home,
        (home / "Desktop").resolve(),
        (home / "Documents").resolve(),
        (home / "Downloads").resolve(),
        (home / "Music").resolve(),
        (home / "Pictures").resolve(),
        (home / "Videos").resolve(),
        (home / ".bashrc").resolve(),
        (home / ".profile").resolve(),
        (home / ".bash_profile").resolve(),
    ]

class SafetyValidator:
    @staticmethod
    def validate_cleanup_path(path: Path | str) -> Tuple[bool, str]:
        try:
            target = Path(path).expanduser()
            resolved = target.resolve()
        except Exception as e:
            return False, f"Cannot resolve path '{path}': {e}"

        # Check system blacklist (fail closed on any error)
        try:
            for sys_dir in SYSTEM_BLACKLIST:
                sys_res = sys_dir.resolve()
                if resolved == sys_res or (sys_res != Path("/") and sys_res in resolved.parents):
                    return False, f"Path '{target}' is a critical system directory or parent."
        except Exception as e:
            return False, f"Cannot validate path '{target}' against system blacklist: {e}"

        # Check protected user directories (fail closed on any error)
        try:
            for user_dir in get_protected_user_paths():
                if resolved == user_dir.resolve():
                    return False, f"Path '{target}' is a protected user directory."
        except Exception as e:
            return False, f"Cannot validate path '{target}' against protected user directories: {e}"

        # Check containment within allowed cleanup bases
        try:
            allowed_bases = get_allowed_cleanup_bases()
        except Exception as e:
            return False, f"Cannot determine allowed cleanup bases: {e}"

        is_contained = False
        for base in allowed_bases:
            if resolved == base:
                return False, f"Cannot delete base directory '{base}'."
            if base in resolved.parents:
                is_contained = True
                break

        if not is_contained:
            return False, f"Path '{target}' is outside permitted cleanup locations (~/.config, ~/.cache, ~/.local/share, ~/.var/app, ~/snap)."

        # Check symlink boundary escapes (fail closed on any error)
        try:
            if target.is_symlink():
                if not any(base in resolved.parents or resolved == base for base in allowed_bases):
                    return False, f"Symlink '{target}' points outside allowed cleanup boundaries (targets {resolved})."
        except Exception as e:
            return False, f"Failed checking symlink target: {e}"

        return True, ""
