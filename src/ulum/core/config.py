import json
import logging
import os
import tempfile
import threading
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set

logger = logging.getLogger("ulum")
_CORRUPT_CONFIG_PATHS: Set[Path] = set()
_CORRUPT_PATHS_LOCK = threading.Lock()


class ConfigCorruptError(RuntimeError):
    """Raised when refusing to overwrite a corrupt configuration file."""


def _resolve_config_key(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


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

_BASE_DEFAULT_ADAPTERS = ("flatpak", "snap", "appimage", "fwupd")


def _default_enabled_adapters() -> List[str]:
    adapters: List[str] = []
    try:
        from ulum.core.backend import detect_backend

        primary = detect_backend().primary_source
        if primary:
            adapters.append(primary)
    except Exception as exc:
        logger.debug("Failed to detect primary backend adapter: %s", exc)
        adapters.append("apt")
    for base in _BASE_DEFAULT_ADAPTERS:
        if base not in adapters:
            adapters.append(base)
    return adapters


VALID_AUTOMATION_CADENCES = ("hourly", "daily", "weekly")


@dataclass
class AutomationConfig:
    cadence: str = "daily"
    quiet_hours: Optional[str] = None
    prestage_downloads: bool = False
    webhook_url: Optional[str] = None


@dataclass
class UlumConfig:
    enabled_adapters: List[str] = field(default_factory=_default_enabled_adapters)
    excluded_packages: List[str] = field(default_factory=list)
    ignored_leftovers: List[str] = field(default_factory=list)
    require_confirmation: bool = True
    log_level: str = "INFO"
    update_channel: str = "stable"
    appimage_sources: Dict[str, str] = field(default_factory=dict)
    automation: AutomationConfig = field(default_factory=AutomationConfig)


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
    key = _resolve_config_key(path)
    if not path.exists():
        with _CORRUPT_PATHS_LOCK:
            _CORRUPT_CONFIG_PATHS.discard(key)
        return UlumConfig()

    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
        raw_channel = str(data.get("update_channel", "stable")).strip().lower()
        channel = raw_channel if raw_channel in ("stable", "nightly") else "stable"
        raw_sources = data.get("appimage_sources", {})
        if not isinstance(raw_sources, dict):
            raise ValueError("appimage_sources must be a TOML table.")
        appimage_sources = {
            k.strip(): v.strip()
            for k, v in raw_sources.items()
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
        }
        raw_auto = data.get("automation", {})
        if not isinstance(raw_auto, dict):
            raise ValueError("automation must be a TOML table.")
        raw_cadence = str(raw_auto.get("cadence", "daily")).strip().lower()
        cadence = raw_cadence if raw_cadence in VALID_AUTOMATION_CADENCES else "daily"
        raw_quiet = raw_auto.get("quiet_hours")
        quiet_hours = raw_quiet.strip() if isinstance(raw_quiet, str) and raw_quiet.strip() else None
        raw_prestage = raw_auto.get("prestage_downloads", False)
        prestage_downloads = raw_prestage if isinstance(raw_prestage, bool) else False
        raw_webhook = raw_auto.get("webhook_url")
        webhook_url = raw_webhook.strip() if isinstance(raw_webhook, str) and raw_webhook.strip() else None
        automation = AutomationConfig(
            cadence=cadence,
            quiet_hours=quiet_hours,
            prestage_downloads=prestage_downloads,
            webhook_url=webhook_url,
        )
        def _str_list(key_name: str, default_val: List[str]) -> List[str]:
            raw = data.get(key_name, None)
            if raw is None:
                return default_val
            if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
                raise ValueError(f"{key_name} must be a list of strings.")
            return [item for item in raw]

        cfg = UlumConfig(
            enabled_adapters=_str_list("enabled_adapters", _default_enabled_adapters()),
            excluded_packages=_str_list("excluded_packages", []),
            ignored_leftovers=_str_list("ignored_leftovers", []),
            require_confirmation=bool(data.get("require_confirmation", True)),
            log_level=str(data.get("log_level", "INFO")).upper(),
            update_channel=channel,
            appimage_sources=appimage_sources,
            automation=automation,
        )
        if webhook_url:
            try:
                mode = path.stat().st_mode
                if mode & 0o044:
                    logger.warning(
                        "Config file '%s' is readable by group/others while containing webhook_url; consider chmod 600.",
                        path,
                    )
            except OSError:
                pass
        with _CORRUPT_PATHS_LOCK:
            _CORRUPT_CONFIG_PATHS.discard(key)
        return cfg
    except (tomllib.TOMLDecodeError, ValueError, TypeError, AttributeError) as e:
        logger.warning(
            "Failed to parse config file '%s': %s. Using defaults and refusing to overwrite until fixed or removed.",
            path,
            e,
        )
        with _CORRUPT_PATHS_LOCK:
            _CORRUPT_CONFIG_PATHS.add(key)
        return UlumConfig()
    except OSError as e:
        logger.warning("Failed to read config file '%s': %s. Using defaults.", path, e)
        return UlumConfig()

def save_config(config: UlumConfig, config_path: Path | None = None) -> None:
    path = config_path or (get_config_dir() / "config.toml")
    key = _resolve_config_key(path)
    if path.exists():
        with _CORRUPT_PATHS_LOCK:
            is_known_corrupt = key in _CORRUPT_CONFIG_PATHS
        if is_known_corrupt:
            raise ConfigCorruptError(
                f"Refusing to overwrite corrupt config file '{path}'. Fix or remove it before saving."
            )
        try:
            with open(path, "rb") as f:
                tomllib.load(f)
        except FileNotFoundError:
            with _CORRUPT_PATHS_LOCK:
                _CORRUPT_CONFIG_PATHS.discard(key)
        except tomllib.TOMLDecodeError as e:
            logger.warning(
                "Refusing to overwrite corrupt config file '%s': %s",
                path,
                e,
            )
            with _CORRUPT_PATHS_LOCK:
                _CORRUPT_CONFIG_PATHS.add(key)
            raise ConfigCorruptError(
                f"Refusing to overwrite corrupt config file '{path}'. Fix or remove it before saving."
            ) from e
    else:
        with _CORRUPT_PATHS_LOCK:
            _CORRUPT_CONFIG_PATHS.discard(key)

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
    clean_sources = sorted(
        (k.strip(), v.strip())
        for k, v in config.appimage_sources.items()
        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
    )
    if clean_sources:
        source_lines = "\n".join(f"{json.dumps(k)} = {json.dumps(v)}" for k, v in clean_sources)
        content += f"\n[appimage_sources]\n{source_lines}\n"
    auto = config.automation if isinstance(config.automation, AutomationConfig) else AutomationConfig()
    safe_cadence = auto.cadence.strip().lower() if isinstance(auto.cadence, str) else "daily"
    if safe_cadence not in VALID_AUTOMATION_CADENCES:
        safe_cadence = "daily"
    clean_quiet = auto.quiet_hours.strip() if isinstance(auto.quiet_hours, str) and auto.quiet_hours.strip() else None
    clean_webhook = auto.webhook_url.strip() if isinstance(auto.webhook_url, str) and auto.webhook_url.strip() else None
    safe_prestage = bool(auto.prestage_downloads)
    if safe_cadence != "daily" or safe_prestage or clean_quiet is not None or clean_webhook is not None:
        auto_lines = [
            f"cadence = {json.dumps(safe_cadence)}",
            f"prestage_downloads = {str(safe_prestage).lower()}",
        ]
        if clean_quiet is not None:
            auto_lines.append(f"quiet_hours = {json.dumps(clean_quiet)}")
        if clean_webhook is not None:
            auto_lines.append(f"webhook_url = {json.dumps(clean_webhook)}")
        content += "\n[automation]\n" + "\n".join(auto_lines) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
        with _CORRUPT_PATHS_LOCK:
            _CORRUPT_CONFIG_PATHS.discard(key)
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
