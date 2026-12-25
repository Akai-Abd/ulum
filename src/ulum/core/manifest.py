"""Portable system manifest builder, recursive redaction, diffing, and formatting."""
from __future__ import annotations

import copy
import csv
import getpass
import io
import json
import math
import os
import pwd
import re
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple

from ulum import __version__
from ulum.core.config import get_user_home
from ulum.core.models import ApplicationRecord, SourceType
from ulum.core.system import get_system_info
from ulum.utils.process import command_exists, run_cmd

if TYPE_CHECKING:
    from ulum.core.orchestrator import Orchestrator

SCHEMA_VERSION = 1

_TOML_BARE_KEY_RE = re.compile(r"\A[A-Za-z0-9_-]+\Z")
_SECRET_EXACT_KEYS = frozenset({"webhook_url", "api_key", "secret", "password", "token"})
_SECRET_KEY_SUFFIXES = ("_token", "_secret", "_password", "_api_key", "_webhook_url")

_CSV_COLUMNS = [
    "record_type",
    "timestamp",
    "action",
    "source",
    "package_id",
    "scope",
    "remote",
    "previous_version",
    "new_version",
    "status",
    "exit_code",
    "detail",
]


def _detect_username() -> str:
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user:
        return sudo_user
    pkexec_uid = os.environ.get("PKEXEC_UID")
    if pkexec_uid and pkexec_uid.isdigit():
        try:
            return pwd.getpwuid(int(pkexec_uid)).pw_name
        except KeyError:
            pass
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except (KeyError, OSError):
        pass
    try:
        return getpass.getuser()
    except Exception:
        return ""


def _detect_hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return ""


def _list_apt_manual() -> List[str]:
    if not command_exists("apt-mark"):
        return []
    try:
        res = run_cmd(["apt-mark", "showmanual"], timeout=15)
    except Exception:
        return []
    if getattr(res, "returncode", 1) != 0:
        return []
    pkgs = {line.strip() for line in (getattr(res, "stdout", "") or "").splitlines() if line.strip()}
    return sorted(pkgs)


def _list_flatpak_remotes() -> Dict[Tuple[str, str], str]:
    if not command_exists("flatpak"):
        return {}
    try:
        res = run_cmd(
            ["flatpak", "list", "--columns=application:f,installation:f,origin:f"],
            timeout=15,
            env={"LC_ALL": "C.UTF-8"},
        )
    except Exception:
        return {}
    if getattr(res, "returncode", 1) != 0:
        return {}

    remotes: Dict[Tuple[str, str], str] = {}
    for line in (getattr(res, "stdout", "") or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        app_id = parts[0].strip()
        scope = parts[1].strip().lower()
        origin = parts[2].strip()
        if app_id and scope and origin:
            remotes[(app_id, scope)] = origin
    return remotes


def _lookup_configured_appimage_source(app: ApplicationRecord, sources: Dict[str, str]) -> Optional[str]:
    if not sources:
        return None
    candidates = [app.qualified_id, app.package_id]
    if app.install_location:
        fname = Path(app.install_location).name
        candidates.extend([f"appimage:{fname}", f"appimage:{fname.lower()}", fname, fname.lower()])
    for key in candidates:
        val = sources.get(key)
        if val:
            return val
    lowered = {k.lower(): v for k, v in sources.items()}
    for key in candidates:
        val = lowered.get(key.lower())
        if val:
            return val
    return None


def _collect_history(orc: "Orchestrator") -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    try:
        updates = orc.repo.get_update_history(limit=200)
    except Exception:
        updates = []
    for row in updates:
        entries.append(
            {
                "timestamp": row.get("finished_at") or row.get("started_at") or "",
                "action": "update",
                "source": row.get("source") or "",
                "package_id": row.get("package_id") or "",
                "previous_version": row.get("previous_version") or "",
                "new_version": row.get("new_version") or "",
                "status": row.get("status") or "",
                "exit_code": int(row.get("exit_code", 0) or 0),
                "error_summary": row.get("error_summary") or "",
            }
        )

    try:
        removals = orc.repo.get_removal_history(limit=200)
    except Exception:
        removals = []
    for row in removals:
        entries.append(
            {
                "timestamp": row.get("finished_at") or row.get("started_at") or "",
                "action": "remove",
                "source": row.get("source") or "",
                "package_id": row.get("package_id") or "",
                "previous_version": "",
                "new_version": "",
                "status": row.get("status") or "",
                "exit_code": int(row.get("exit_code", 0) or 0),
                "error_summary": row.get("error_summary") or "",
            }
        )

    entries.sort(key=lambda item: item["timestamp"], reverse=True)
    return entries


def build_manifest(
    orc: "Orchestrator",
    include_doctor: bool = False,
    include_history: bool = False,
) -> Dict[str, Any]:
    """Capture portable system configuration, package inventory, and optional audit data."""
    sys_info = get_system_info()
    installed = orc.repo.get_applications()
    flatpak_remotes = _list_flatpak_remotes()

    flatpak_items: List[Dict[str, str]] = []
    snap_items: List[str] = []
    appimage_items: List[Dict[str, Any]] = []
    dnf_items: List[str] = []
    pacman_items: List[str] = []
    devtools_items: Dict[str, List[str]] = {}

    for app in installed:
        if app.source == SourceType.FLATPAK:
            scope = app.source_scope.value
            base_id = app.package_id.split("/", 1)[0]
            remote = flatpak_remotes.get((app.package_id, scope)) or flatpak_remotes.get((base_id, scope)) or ""
            flatpak_items.append(
                {
                    "package_id": app.package_id,
                    "scope": scope,
                    "remote": remote,
                }
            )
        elif app.source == SourceType.SNAP:
            snap_items.append(app.package_id)
        elif app.source == SourceType.DNF:
            dnf_items.append(app.package_id)
        elif app.source == SourceType.PACMAN:
            pacman_items.append(app.package_id)
        elif app.source in (SourceType.PIPX, SourceType.UV, SourceType.NPM, SourceType.CARGO):
            devtools_items.setdefault(app.source.value, []).append(app.package_id)
        elif app.source == SourceType.APPIMAGE:
            item: Dict[str, Any] = {
                "package_id": app.package_id,
                "display_name": app.display_name,
                "version": app.installed_version,
                "install_location": app.install_location,
            }
            configured_src = _lookup_configured_appimage_source(app, orc.config.appimage_sources)
            if configured_src:
                item["source"] = configured_src
            appimage_items.append(item)

    flatpak_items.sort(key=lambda item: (item["scope"], item["package_id"]))
    snap_items.sort()
    dnf_items.sort()
    pacman_items.sort()
    for tool_pkgs in devtools_items.values():
        tool_pkgs.sort()
    appimage_items.sort(key=lambda item: item["package_id"])

    auto = orc.config.automation
    manifest: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "ulum_version": __version__,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "os": {
            "distro_id": sys_info.distro_id,
            "distro_name": sys_info.distro_name,
            "distro_version": sys_info.distro_version,
            "kernel": sys_info.kernel,
            "arch": sys_info.arch,
        },
        "host": {
            "username": _detect_username(),
            "home_dir": str(get_user_home()),
            "hostname": _detect_hostname(),
        },
        "enabled_adapters": list(orc.config.enabled_adapters),
        "excluded_packages": list(orc.config.excluded_packages),
        "ignored_leftovers": list(orc.config.ignored_leftovers),
        "appimage_sources": dict(orc.config.appimage_sources),
        "automation": {
            "cadence": auto.cadence,
            "quiet_hours": auto.quiet_hours,
            "prestage_downloads": bool(auto.prestage_downloads),
            "webhook_url": auto.webhook_url,
        },
        "packages": {
            "apt_manual": _list_apt_manual(),
            "flatpak": flatpak_items,
            "snap": snap_items,
            "appimage": appimage_items,
            **({"dnf": dnf_items} if dnf_items else {}),
            **({"pacman": pacman_items} if pacman_items else {}),
            **({"devtools": devtools_items} if devtools_items else {}),
        },
    }

    if include_doctor:
        try:
            from ulum.doctor.health import SystemDoctor

            manifest["doctor"] = SystemDoctor.run_all_checks(check_online=False).to_dict()
        except Exception as exc:
            manifest["doctor"] = {
                "overall_status": "error",
                "error": str(exc),
            }

    if include_history:
        manifest["history"] = _collect_history(orc)

    return manifest


def _is_secret_key(key: str) -> bool:
    low = key.lower()
    return low in _SECRET_EXACT_KEYS or low.endswith(_SECRET_KEY_SUFFIXES)


def _collect_secret_values(value: Any, secrets: set[str]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and _is_secret_key(k) and isinstance(v, str) and v.strip():
                secrets.add(v.strip())
            else:
                _collect_secret_values(v, secrets)
    elif isinstance(value, list):
        for item in value:
            _collect_secret_values(item, secrets)


_ENUM_VALUE_PATHS = frozenset({
    ("os", "distro_id"),
    ("os", "arch"),
    ("automation", "cadence"),
    ("enabled_adapters", "*"),
    ("packages", "flatpak", "*", "scope"),
    ("history", "*", "action"),
    ("history", "*", "source"),
    ("history", "*", "status"),
    ("doctor", "overall_status"),
    ("doctor", "checks", "*", "name"),
    ("doctor", "checks", "*", "status"),
})
_PRESERVE_IDENTIFIER_PATHS = frozenset({
    ("packages", "apt_manual", "*"),
    ("packages", "dnf", "*"),
    ("packages", "pacman", "*"),
    ("packages", "devtools", "*", "*"),
    ("packages", "snap", "*"),
    ("packages", "flatpak", "*", "package_id"),
    ("packages", "flatpak", "*", "remote"),
    ("excluded_packages", "*"),
})
_NO_IDENTITY_SUB_PATHS = _ENUM_VALUE_PATHS | _PRESERVE_IDENTIFIER_PATHS
_FREE_FORM_KEY_MAP_PATHS = frozenset({
    ("appimage_sources",),
})


def _matches_enum_path(path: Tuple[str, ...]) -> bool:
    for pattern in _NO_IDENTITY_SUB_PATHS:
        if len(pattern) != len(path):
            continue
        if all(pat == "*" or pat == seg for pat, seg in zip(pattern, path)):
            return True
    return False


def _build_redactor(
    username: str,
    home_dir: str,
    hostname: str,
    secret_values: set[str],
):
    sensitive_rules: List[Tuple[re.Pattern[str], str]] = []

    for secret in sorted(secret_values, key=len, reverse=True):
        sensitive_rules.append((re.compile(re.escape(secret)), "<redacted>"))

    # Redact inline URL credentials (e.g. https://user:token@host/path)
    sensitive_rules.append(
        (re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), r"\1<redacted>@")
    )

    home_clean = home_dir.rstrip("/") if home_dir else ""
    if home_clean and home_clean != "/":
        sensitive_rules.append(
            (re.compile(re.escape(home_clean) + r"(?=/|$|[^A-Za-z0-9._-])"), "~")
        )

    identity_rules: List[Tuple[re.Pattern[str], str]] = []
    if hostname and hostname != "<hostname>" and len(hostname) >= 3:
        identity_rules.append(
            (re.compile(r"(?<![A-Za-z0-9])" + re.escape(hostname) + r"(?![A-Za-z0-9])"), "<hostname>")
        )

    if username and username != "<user>" and len(username) >= 4:
        identity_rules.append(
            (re.compile(r"(?<![A-Za-z0-9])" + re.escape(username) + r"(?![A-Za-z0-9])"), "<user>")
        )

    def _apply(text: str, rules: List[Tuple[re.Pattern[str], str]]) -> str:
        result = text
        for pattern, repl in rules:
            result = pattern.sub(repl, result)
        return result

    def sanitize_sensitive(text: str) -> str:
        return _apply(text, sensitive_rules)

    def sanitize_all(text: str) -> str:
        return _apply(_apply(text, sensitive_rules), identity_rules)

    return sanitize_all, sanitize_sensitive


def redact_manifest(
    manifest: Dict[str, Any],
    username: str,
    home_dir: str,
    hostname: str,
) -> Dict[str, Any]:
    """Return a deep-copied manifest with user, home path, host, and secrets recursively redacted."""
    cloned = copy.deepcopy(manifest)
    secret_values: set[str] = set()
    _collect_secret_values(cloned, secret_values)
    sanitize_all, sanitize_sensitive = _build_redactor(username, home_dir, hostname, secret_values)

    def _walk(node: Any, path: Tuple[str, ...]) -> Any:
        if isinstance(node, dict):
            sanitize_keys = path in _FREE_FORM_KEY_MAP_PATHS
            out: Dict[Any, Any] = {}
            for k, v in node.items():
                key_str = str(k)
                new_key = sanitize_all(k) if (sanitize_keys and isinstance(k, str)) else k
                if isinstance(k, str) and _is_secret_key(k):
                    out[new_key] = None
                else:
                    out[new_key] = _walk(v, path + (key_str,))
            return out
        if isinstance(node, list):
            return [_walk(item, path + ("*",)) for item in node]
        if isinstance(node, tuple):
            return [_walk(item, path + ("*",)) for item in node]
        if isinstance(node, str):
            if _matches_enum_path(path):
                return sanitize_sensitive(node)
            return sanitize_all(node)
        return node

    redacted = _walk(cloned, ())
    host = redacted.get("host")
    if isinstance(host, dict):
        if username:
            host["username"] = "<user>"
        if home_dir:
            host["home_dir"] = "~"
        if hostname:
            host["hostname"] = "<hostname>"
    return redacted


def diff_manifest(
    manifest: Dict[str, Any],
    installed: Sequence[ApplicationRecord],
) -> Dict[str, Any]:
    """Compare manifest packages against installed ApplicationRecords and return missing items only."""
    packages = manifest.get("packages") or {}

    apt_installed: set[str] = set()
    dnf_installed: set[str] = set()
    pacman_installed: set[str] = set()
    devtools_installed: Dict[str, set[str]] = {}
    flatpak_by_scope: set[Tuple[str, str]] = set()
    flatpak_any_id: set[str] = set()
    snap_installed: set[str] = set()
    appimage_installed: set[str] = set()

    for app in installed:
        if app.source == SourceType.APT:
            apt_installed.add(app.package_id)
        elif app.source == SourceType.DNF:
            dnf_installed.add(app.package_id)
        elif app.source == SourceType.PACMAN:
            pacman_installed.add(app.package_id)
        elif app.source in (SourceType.PIPX, SourceType.UV, SourceType.NPM, SourceType.CARGO):
            devtools_installed.setdefault(app.source.value, set()).add(app.package_id)
        elif app.source == SourceType.FLATPAK:
            scope = app.source_scope.value
            base_id = app.package_id.split("/", 1)[0]
            flatpak_by_scope.add((app.package_id, scope))
            flatpak_by_scope.add((base_id, scope))
            flatpak_any_id.add(app.package_id)
            flatpak_any_id.add(base_id)
        elif app.source == SourceType.SNAP:
            snap_installed.add(app.package_id)
        elif app.source == SourceType.APPIMAGE:
            appimage_installed.add(app.package_id.lower())

    missing_apt: List[str] = []
    seen_apt: set[str] = set()
    for pkg in packages.get("apt_manual") or []:
        if isinstance(pkg, str) and pkg and pkg not in apt_installed and pkg not in seen_apt:
            seen_apt.add(pkg)
            missing_apt.append(pkg)

    missing_flatpak: List[Dict[str, str]] = []
    seen_flatpak: set[Tuple[str, str]] = set()
    for entry in packages.get("flatpak") or []:
        if isinstance(entry, str):
            pkg_id, scope, remote = entry, "", ""
        elif isinstance(entry, dict):
            pkg_id = str(entry.get("package_id") or "").strip()
            scope = str(entry.get("scope") or "").strip().lower()
            remote = str(entry.get("remote") or "").strip()
        else:
            continue
        if not pkg_id:
            continue
        base_id = pkg_id.split("/", 1)[0]
        already_installed = (
            (pkg_id, scope) in flatpak_by_scope
            or (base_id, scope) in flatpak_by_scope
            or (not scope and (pkg_id in flatpak_any_id or base_id in flatpak_any_id))
        )
        key = (pkg_id, scope)
        if not already_installed and key not in seen_flatpak:
            seen_flatpak.add(key)
            missing_flatpak.append({"package_id": pkg_id, "scope": scope, "remote": remote})

    missing_snap: List[str] = []
    seen_snap: set[str] = set()
    for pkg in packages.get("snap") or []:
        if isinstance(pkg, str) and pkg and pkg not in snap_installed and pkg not in seen_snap:
            seen_snap.add(pkg)
            missing_snap.append(pkg)

    missing_appimage: List[Dict[str, Any]] = []
    seen_appimage: set[str] = set()
    for entry in packages.get("appimage") or []:
        if not isinstance(entry, dict):
            continue
        pkg_id = str(entry.get("package_id") or "").strip()
        if not pkg_id:
            continue
        low = pkg_id.lower()
        if low not in appimage_installed and low not in seen_appimage:
            seen_appimage.add(low)
            missing_appimage.append(copy.deepcopy(entry))

    missing_dnf = [
        pkg for pkg in (packages.get("dnf") or [])
        if isinstance(pkg, str) and pkg and pkg not in dnf_installed
    ]
    missing_pacman = [
        pkg for pkg in (packages.get("pacman") or [])
        if isinstance(pkg, str) and pkg and pkg not in pacman_installed
    ]
    missing_devtools: Dict[str, List[str]] = {}
    raw_devtools = packages.get("devtools")
    if isinstance(raw_devtools, dict):
        for tool_name, tool_pkgs in raw_devtools.items():
            if not isinstance(tool_name, str) or not isinstance(tool_pkgs, list):
                continue
            cur = devtools_installed.get(tool_name, set())
            missing = [p for p in tool_pkgs if isinstance(p, str) and p and p not in cur]
            if missing:
                missing_devtools[tool_name] = missing

    diff_result: Dict[str, Any] = {
        "apt": missing_apt,
        "flatpak": missing_flatpak,
        "snap": missing_snap,
        "appimage": missing_appimage,
        "excluded_packages": list(manifest.get("excluded_packages") or []),
    }
    if missing_dnf:
        diff_result["dnf"] = missing_dnf
    if missing_pacman:
        diff_result["pacman"] = missing_pacman
    if missing_devtools:
        diff_result["devtools"] = missing_devtools
    return diff_result


def _toml_key(key: str) -> str:
    return key if _TOML_BARE_KEY_RE.match(key) else json.dumps(key, ensure_ascii=False)


def _toml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_scalar(item) for item in value if item is not None) + "]"
    if isinstance(value, dict):
        parts = [f"{_toml_key(str(k))} = {_toml_scalar(v)}" for k, v in value.items() if v is not None]
        return "{ " + ", ".join(parts) + " }"
    return json.dumps(str(value), ensure_ascii=False)


def _is_table_array(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(item, dict) for item in value)


def _emit_toml_table(table: Dict[str, Any], prefix: Tuple[str, ...], lines: List[str]) -> None:
    scalars: List[Tuple[str, Any]] = []
    subtables: List[Tuple[str, Dict[str, Any]]] = []
    table_arrays: List[Tuple[str, List[Dict[str, Any]]]] = []

    for raw_key, val in table.items():
        if val is None:
            continue
        key = str(raw_key)
        if isinstance(val, dict):
            subtables.append((key, val))
        elif _is_table_array(val):
            table_arrays.append((key, val))
        else:
            scalars.append((key, val))

    if prefix:
        if lines:
            lines.append("")
        lines.append("[" + ".".join(_toml_key(part) for part in prefix) + "]")

    for key, val in scalars:
        lines.append(f"{_toml_key(key)} = {_toml_scalar(val)}")

    for key, sub in subtables:
        _emit_toml_table(sub, prefix + (key,), lines)

    for key, items in table_arrays:
        item_prefix = prefix + (key,)
        header = "[[" + ".".join(_toml_key(part) for part in item_prefix) + "]]"
        for item in items:
            if lines:
                lines.append("")
            lines.append(header)
            _emit_toml_array_item(item, item_prefix, lines)


def _emit_toml_array_item(item: Dict[str, Any], prefix: Tuple[str, ...], lines: List[str]) -> None:
    subtables: List[Tuple[str, Dict[str, Any]]] = []
    table_arrays: List[Tuple[str, List[Dict[str, Any]]]] = []

    for raw_key, val in item.items():
        if val is None:
            continue
        key = str(raw_key)
        if isinstance(val, dict):
            subtables.append((key, val))
        elif _is_table_array(val):
            table_arrays.append((key, val))
        else:
            lines.append(f"{_toml_key(key)} = {_toml_scalar(val)}")

    for key, sub in subtables:
        _emit_toml_table(sub, prefix + (key,), lines)

    for key, items in table_arrays:
        item_prefix = prefix + (key,)
        header = "[[" + ".".join(_toml_key(part) for part in item_prefix) + "]]"
        for nested in items:
            lines.append("")
            lines.append(header)
            _emit_toml_array_item(nested, item_prefix, lines)


def _format_toml(manifest: Dict[str, Any]) -> str:
    lines: List[str] = []
    _emit_toml_table(manifest, (), lines)
    return "\n".join(lines) + "\n"


def _md_cell(value: Any) -> str:
    return str(value if value is not None else "").replace("\r", " ").replace("\n", " ").replace("|", "\\|")


def _format_markdown(manifest: Dict[str, Any]) -> str:
    os_info = manifest.get("os") or {}
    host = manifest.get("host") or {}
    auto = manifest.get("automation") or {}
    packages = manifest.get("packages") or {}

    lines = [
        "# ULUM System Manifest",
        "",
        f"- **Schema Version:** {manifest.get('schema_version', SCHEMA_VERSION)}",
        f"- **ULUM Version:** {manifest.get('ulum_version', '')}",
        f"- **Generated At:** {manifest.get('generated_at', '')}",
        f"- **OS:** {os_info.get('distro_name', '')} {os_info.get('distro_version', '')} ({os_info.get('arch', '')}, Linux {os_info.get('kernel', '')})",
        f"- **Host:** {host.get('username', '')}@{host.get('hostname', '')} ({host.get('home_dir', '')})",
        f"- **Enabled Adapters:** {', '.join(manifest.get('enabled_adapters') or [])}",
        f"- **Excluded Packages:** {', '.join(manifest.get('excluded_packages') or []) or 'None'}",
        f"- **Ignored Leftovers:** {', '.join(manifest.get('ignored_leftovers') or []) or 'None'}",
        "",
        "## Automation",
        "",
        f"- **Cadence:** {auto.get('cadence', 'daily')}",
        f"- **Quiet Hours:** {auto.get('quiet_hours') or 'None'}",
        f"- **Pre-stage Downloads:** {bool(auto.get('prestage_downloads', False))}",
    ]
    if auto.get("webhook_url"):
        lines.append(f"- **Webhook URL:** {auto['webhook_url']}")

    lines.extend(["", "## Packages", ""])

    apt_manual = packages.get("apt_manual") or []
    lines.append(f"### APT Manual ({len(apt_manual)})")
    lines.append("")
    if apt_manual:
        lines.extend(f"- `{pkg}`" for pkg in apt_manual)
    else:
        lines.append("- None")

    flatpaks = packages.get("flatpak") or []
    lines.extend(["", f"### Flatpak ({len(flatpaks)})", ""])
    if flatpaks:
        lines.append("| Package ID | Scope | Remote |")
        lines.append("| :--- | :--- | :--- |")
        for item in flatpaks:
            lines.append(
                f"| {_md_cell(item.get('package_id'))} | {_md_cell(item.get('scope'))} | {_md_cell(item.get('remote'))} |"
            )
    else:
        lines.append("- None")

    snaps = packages.get("snap") or []
    lines.extend(["", f"### Snap ({len(snaps)})", ""])
    if snaps:
        lines.extend(f"- `{pkg}`" for pkg in snaps)
    else:
        lines.append("- None")

    appimages = packages.get("appimage") or []
    lines.extend(["", f"### AppImage ({len(appimages)})", ""])
    if appimages:
        lines.append("| Name | Package ID | Version | Location |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for item in appimages:
            lines.append(
                f"| {_md_cell(item.get('display_name'))} | {_md_cell(item.get('package_id'))} "
                f"| {_md_cell(item.get('version'))} | {_md_cell(item.get('install_location'))} |"
            )
    else:
        lines.append("- None")

    if "doctor" in manifest:
        doctor = manifest.get("doctor") or {}
        lines.extend(
            [
                "",
                "## Doctor Summary",
                "",
                f"- **Overall Status:** {doctor.get('overall_status', 'unknown')}",
            ]
        )
        if doctor.get("error"):
            lines.append(f"- **Error:** {doctor['error']}")

    if "history" in manifest:
        history = manifest.get("history") or []
        lines.extend(["", "## History", ""])
        if history:
            lines.append("| Timestamp | Action | Source | Package | Previous | New | Status | Exit | Error |")
            lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
            for row in history:
                lines.append(
                    f"| {_md_cell(row.get('timestamp'))} | {_md_cell(row.get('action'))} "
                    f"| {_md_cell(row.get('source'))} | {_md_cell(row.get('package_id'))} "
                    f"| {_md_cell(row.get('previous_version'))} | {_md_cell(row.get('new_version'))} "
                    f"| {_md_cell(row.get('status'))} | {_md_cell(row.get('exit_code'))} "
                    f"| {_md_cell(row.get('error_summary'))} |"
                )
        else:
            lines.append("- No history entries recorded.")

    return "\n".join(lines) + "\n"


def _format_csv(manifest: Dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()

    packages = manifest.get("packages") or {}
    for pkg in packages.get("apt_manual") or []:
        writer.writerow(
            {
                "record_type": "package",
                "action": "installed",
                "source": "apt",
                "package_id": pkg,
                "scope": "system",
                "status": "installed",
            }
        )
    for item in packages.get("flatpak") or []:
        writer.writerow(
            {
                "record_type": "package",
                "action": "installed",
                "source": "flatpak",
                "package_id": item.get("package_id", ""),
                "scope": item.get("scope", ""),
                "remote": item.get("remote", ""),
                "status": "installed",
            }
        )
    for pkg in packages.get("snap") or []:
        writer.writerow(
            {
                "record_type": "package",
                "action": "installed",
                "source": "snap",
                "package_id": pkg,
                "scope": "system",
                "status": "installed",
            }
        )
    for item in packages.get("appimage") or []:
        writer.writerow(
            {
                "record_type": "package",
                "action": "installed",
                "source": "appimage",
                "package_id": item.get("package_id", ""),
                "scope": "user",
                "new_version": item.get("version", ""),
                "status": "installed",
                "detail": item.get("install_location") or item.get("source") or "",
            }
        )

    for row in manifest.get("history") or []:
        writer.writerow(
            {
                "record_type": "history",
                "timestamp": row.get("timestamp", ""),
                "action": row.get("action", ""),
                "source": row.get("source", ""),
                "package_id": row.get("package_id", ""),
                "previous_version": row.get("previous_version", ""),
                "new_version": row.get("new_version", ""),
                "status": row.get("status", ""),
                "exit_code": row.get("exit_code", 0),
                "detail": row.get("error_summary", ""),
            }
        )

    return buf.getvalue()


def format_manifest(manifest: Dict[str, Any], fmt: str) -> str:
    """Serialize a manifest dictionary as JSON, TOML, Markdown, or CSV."""
    normalized = fmt.strip().lower()
    if normalized == "json":
        return json.dumps(manifest, indent=2) + "\n"
    if normalized == "toml":
        return _format_toml(manifest)
    if normalized == "md":
        return _format_markdown(manifest)
    if normalized == "csv":
        return _format_csv(manifest)
    raise ValueError(f"Unsupported manifest format: {fmt!r}. Expected one of: json, toml, md, csv.")
