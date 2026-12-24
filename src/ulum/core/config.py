import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import List


def get_user_home() -> Path:
    """Resolve the invoking desktop user's home directory even under pkexec or sudo."""
    pkexec_uid = os.environ.get("PKEXEC_UID")
    real_user = os.environ.get("SUDO_USER")
    if pkexec_uid:
        try:
            import pwd
            return Path(pwd.getpwuid(int(pkexec_uid)).pw_dir)
        except Exception:
            pass
    elif real_user:
        try:
            import pwd
            return Path(pwd.getpwnam(real_user).pw_dir)
        except Exception:
            pass
    return Path.home()


def get_config_dir() -> Path:
    if os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_USER"):
        base = get_user_home() / ".config"
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg else get_user_home() / ".config"
    return base / "ulum"

@dataclass
class UlumConfig:
    enabled_adapters: List[str] = field(default_factory=lambda: ["apt", "flatpak", "snap", "appimage"])
    excluded_packages: List[str] = field(default_factory=list)
    ignored_leftovers: List[str] = field(default_factory=list)
    require_confirmation: bool = True
    log_level: str = "INFO"
    update_channel: str = "stable"


def normalize_qualified_id(identifier: str) -> str:
    """Normalize a package identifier to '<source>:<package_id>', defaulting to 'apt:'."""
    cleaned = identifier.strip()
    if not cleaned:
        raise ValueError("Package identifier cannot be empty.")
    if ":" in cleaned:
        src, pkg = cleaned.split(":", 1)
        src = src.strip().lower()
        pkg = pkg.strip()
        if not src or not pkg:
            raise ValueError(f"Invalid qualified package identifier: '{identifier}'")
        return f"{src}:{pkg}"
    return f"apt:{cleaned}"

def load_config(config_path: Path | None = None) -> UlumConfig:
    path = config_path or (get_config_dir() / "config.toml")
    if not path.exists():
        return UlumConfig()

    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
        raw_channel = str(data.get("update_channel", "stable")).strip().lower()
        channel = raw_channel if raw_channel in ("stable", "nightly") else "stable"
        return UlumConfig(
            enabled_adapters=data.get("enabled_adapters", ["apt", "flatpak", "snap", "appimage"]),
            excluded_packages=data.get("excluded_packages", []),
            ignored_leftovers=data.get("ignored_leftovers", []),
            require_confirmation=data.get("require_confirmation", True),
            log_level=str(data.get("log_level", "INFO")).upper(),
            update_channel=channel,
        )
    except Exception:
        return UlumConfig()

def save_config(config: UlumConfig, config_path: Path | None = None) -> None:
    path = config_path or (get_config_dir() / "config.toml")
    path.parent.mkdir(parents=True, exist_ok=True)
    adapters_str = ", ".join(json.dumps(str(a)) for a in config.enabled_adapters)
    excluded_str = ", ".join(json.dumps(str(p)) for p in config.excluded_packages)
    ignored_str = ", ".join(json.dumps(str(p)) for p in config.ignored_leftovers)
    safe_channel = config.update_channel if config.update_channel in ("stable", "nightly") else "stable"
    content = f"""# ULUM Configuration
enabled_adapters = [{adapters_str}]
excluded_packages = [{excluded_str}]
ignored_leftovers = [{ignored_str}]
require_confirmation = {str(config.require_confirmation).lower()}
log_level = {json.dumps(str(config.log_level))}
update_channel = {json.dumps(safe_channel)}
"""
    tmp_path = path.with_suffix(".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)
