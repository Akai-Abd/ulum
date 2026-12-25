"""Opt-in, strictly unprivileged user-space developer toolchain adapters."""
from __future__ import annotations

import json
import re
from typing import Dict, List, Optional, Sequence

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
from ulum.utils.logging import logger
from ulum.utils.process import command_exists, run_cmd, run_cmd_stream

_STD_PKG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_NPM_PKG_RE = re.compile(r"\A(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_CARGO_PKG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]*\Z")
_UV_TOOL_LINE_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s+v?([0-9][^\s]*)(?:\s.*)?$")
_CARGO_LIST_LINE_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9_-]*)\s+v?([0-9][^\s:()]*)(?:\s+\([^)]*\))?:\s*$"
)

_CARGO_MISSING_UPDATER_NOTICE = (
    "cargo-install-update (from cargo-update) is not installed; Cargo crates are listed read-only. "
    "Install cargo-update to enable update checks and upgrades."
)


def parse_pipx_list_json(stdout: str) -> List[ApplicationRecord]:
    """Parse 'pipx list --json' output into user-scoped ApplicationRecord entries."""
    if not stdout or not stdout.strip():
        return []
    data = json.loads(stdout)
    venvs = data.get("venvs", {}) if isinstance(data, dict) else {}
    if not isinstance(venvs, dict):
        return []

    apps: List[ApplicationRecord] = []
    for venv_name, entry in venvs.items():
        if not isinstance(entry, dict):
            continue
        metadata = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
        main_pkg = metadata.get("main_package") if isinstance(metadata.get("main_package"), dict) else {}
        pkg_id = str(venv_name or main_pkg.get("package") or "").strip()
        if not pkg_id or ".." in pkg_id or not _STD_PKG_RE.fullmatch(pkg_id):
            continue
        display_name = str(main_pkg.get("package") or pkg_id)
        version = str(main_pkg.get("package_version") or "unknown")
        apps.append(
            ApplicationRecord(
                source=SourceType.PIPX,
                source_scope=ScopeType.USER,
                package_id=pkg_id,
                display_name=display_name,
                installed_version=version,
                install_location="pipx",
                update_supported=True,
                remove_supported=True,
            )
        )
    return apps


def parse_uv_tool_list(stdout: str) -> List[ApplicationRecord]:
    """Parse 'uv tool list' output into user-scoped ApplicationRecord entries."""
    if not stdout:
        return []
    apps: List[ApplicationRecord] = []
    seen: set[str] = set()
    for raw_line in stdout.splitlines():
        if not raw_line or raw_line[0].isspace() or raw_line.startswith("-"):
            continue
        match = _UV_TOOL_LINE_RE.match(raw_line.strip())
        if not match:
            continue
        pkg_id, version = match.groups()
        if pkg_id in seen or ".." in pkg_id:
            continue
        seen.add(pkg_id)
        apps.append(
            ApplicationRecord(
                source=SourceType.UV,
                source_scope=ScopeType.USER,
                package_id=pkg_id,
                display_name=pkg_id,
                installed_version=version,
                install_location="uv",
                update_supported=True,
                remove_supported=True,
            )
        )
    return apps


def parse_npm_list_json(stdout: str) -> List[ApplicationRecord]:
    """Parse 'npm list -g --depth=0 --json' output into user-scoped ApplicationRecord entries."""
    if not stdout or not stdout.strip():
        return []
    data = json.loads(stdout)
    deps = data.get("dependencies", {}) if isinstance(data, dict) else {}
    if not isinstance(deps, dict):
        return []

    apps: List[ApplicationRecord] = []
    for pkg_id, info in deps.items():
        if not isinstance(info, dict):
            continue
        clean_id = str(pkg_id).strip()
        if not clean_id or ".." in clean_id or not _NPM_PKG_RE.fullmatch(clean_id):
            continue
        version = str(info.get("version") or "unknown")
        apps.append(
            ApplicationRecord(
                source=SourceType.NPM,
                source_scope=ScopeType.USER,
                package_id=clean_id,
                display_name=clean_id,
                installed_version=version,
                install_location="npm-global",
                update_supported=True,
                remove_supported=True,
            )
        )
    return apps


def parse_npm_outdated_json(stdout: str) -> List[UpdateRecord]:
    """Parse 'npm outdated -g --json' output; raise RuntimeError on npm error JSON payloads."""
    if not stdout or not stdout.strip():
        return []
    data = json.loads(stdout)
    if not isinstance(data, dict):
        return []

    err_obj = data.get("error")
    if (
        isinstance(err_obj, dict)
        and ("summary" in err_obj or "code" in err_obj)
        and "latest" not in err_obj
        and "wanted" not in err_obj
    ):
        detail = str(err_obj.get("summary") or err_obj.get("code") or "npm outdated failed")
        raise RuntimeError(f"npm outdated failed: {detail}")

    updates: List[UpdateRecord] = []
    for pkg_id, info in data.items():
        if not isinstance(info, dict):
            continue
        clean_id = str(pkg_id).strip()
        if not clean_id or ".." in clean_id or not _NPM_PKG_RE.fullmatch(clean_id):
            continue
        current = str(info.get("current") or "unknown")
        latest = str(info.get("latest") or info.get("wanted") or "").strip()
        if not latest or latest == current:
            continue
        app = ApplicationRecord(
            source=SourceType.NPM,
            source_scope=ScopeType.USER,
            package_id=clean_id,
            display_name=clean_id,
            installed_version=current,
            install_location=str(info.get("location") or "npm-global"),
            update_supported=True,
            remove_supported=True,
        )
        updates.append(
            UpdateRecord(
                application=app,
                available_version=latest,
                details="npm global",
                urgency=UrgencyLevel.UNKNOWN.value,
            )
        )
    return updates


def parse_cargo_install_list(stdout: str, *, update_supported: bool) -> List[ApplicationRecord]:
    """Parse 'cargo install --list' output into user-scoped ApplicationRecord entries."""
    if not stdout:
        return []
    apps: List[ApplicationRecord] = []
    seen: set[str] = set()
    for raw_line in stdout.splitlines():
        if not raw_line or raw_line[0].isspace():
            continue
        match = _CARGO_LIST_LINE_RE.match(raw_line)
        if not match:
            continue
        crate, version = match.groups()
        if crate in seen or ".." in crate:
            continue
        seen.add(crate)
        apps.append(
            ApplicationRecord(
                source=SourceType.CARGO,
                source_scope=ScopeType.USER,
                package_id=crate,
                display_name=crate,
                installed_version=version,
                install_location="cargo",
                update_supported=update_supported,
                remove_supported=True,
            )
        )
    return apps


def parse_cargo_install_update_list(stdout: str) -> List[UpdateRecord]:
    """Parse 'cargo install-update --list' output for crates needing an update."""
    if not stdout:
        return []
    updates: List[UpdateRecord] = []
    for raw_line in stdout.splitlines():
        parts = raw_line.strip().split()
        if len(parts) < 4 or parts[0].lower() == "package":
            continue
        crate, installed_raw, latest_raw, needs_update = parts[0], parts[1], parts[2], parts[3]
        if needs_update.lower() != "yes":
            continue
        if ".." in crate or not _CARGO_PKG_RE.fullmatch(crate):
            continue
        app = ApplicationRecord(
            source=SourceType.CARGO,
            source_scope=ScopeType.USER,
            package_id=crate,
            display_name=crate,
            installed_version=installed_raw.lstrip("v"),
            install_location="cargo",
            update_supported=True,
            remove_supported=True,
        )
        updates.append(
            UpdateRecord(
                application=app,
                available_version=latest_raw.lstrip("v"),
                details="cargo install-update",
                urgency=UrgencyLevel.UNKNOWN.value,
            )
        )
    return updates


class _UserDevToolAdapter(BaseAdapter):
    """Shared unprivileged helpers for user-space developer toolchain adapters."""

    _pkg_id_re: re.Pattern[str] = _STD_PKG_RE
    _uninstall_args: Sequence[str] = ()

    def _is_valid_pkg_id(self, package_id: str) -> bool:
        return bool(package_id and ".." not in package_id and self._pkg_id_re.fullmatch(package_id))

    def _validate_pkg_id(self, package_id: str) -> str:
        if not self._is_valid_pkg_id(package_id):
            raise ValueError(f"Invalid {self.name} package ID: {package_id!r}")
        return package_id

    def _validate_targets(self, targets: Sequence[str]) -> List[str]:
        return [self._validate_pkg_id(pkg) for pkg in targets]

    def _run_user_cmd(
        self,
        cmd: Sequence[str],
        *,
        on_line=None,
        cancel_event=None,
        timeout: int = 600,
        failure_label: str = "command",
    ) -> ExecutionResult:
        use_stream = on_line is not None or cancel_event is not None
        if use_stream:
            res = run_cmd_stream(
                cmd,
                require_root=False,
                timeout=timeout,
                on_line=on_line,
                cancel_event=cancel_event,
            )
        else:
            res = run_cmd(cmd, require_root=False, timeout=timeout)

        if cancel_event is not None and cancel_event.is_set():
            return ExecutionResult(
                success=False,
                exit_code=130,
                stdout=res.stdout or "",
                stderr="Operation cancelled by user.",
                error_summary="Operation cancelled by user.",
            )

        err_summary = (
            (res.stderr or "").strip()
            or (res.stdout or "").strip()
            or f"{self.name} {failure_label} failed (exit {res.returncode})"
            if res.returncode != 0
            else None
        )
        return ExecutionResult(
            success=(res.returncode == 0),
            exit_code=res.returncode,
            stdout=res.stdout or "",
            stderr=res.stderr or "",
            error_summary=err_summary,
        )

    def is_available(self) -> bool:
        return command_exists(self.name)

    def execute_update(
        self,
        targets: Optional[Sequence[str]] = None,
        on_line=None,
        cancel_event=None,
    ) -> ExecutionResult:
        cmd = self.build_update_command(targets)
        if not cmd:
            msg = f"Updates are not available for '{self.name}'."
            return ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)
        return self._run_user_cmd(
            cmd,
            on_line=on_line,
            cancel_event=cancel_event,
            failure_label="update",
        )

    def build_removal_plan(self, target: ApplicationRecord, complete: bool = False) -> RemovalPlan:
        pkg_id = self._validate_pkg_id(target.package_id)
        native_cmd = [*self._uninstall_args, pkg_id]
        return RemovalPlan(
            application=target,
            complete=complete,
            native_command=native_cmd,
            packages_to_remove=[pkg_id],
            dependencies_to_remove=[],
            cleanup_items=[],
            preserved_items=["User configuration and project files"],
            is_safe=True,
        )

    def execute_native_removal(self, plan: RemovalPlan) -> ExecutionResult:
        expected_len = len(self._uninstall_args) + 1
        if (
            not plan.native_command
            or len(plan.native_command) != expected_len
            or tuple(plan.native_command[:-1]) != tuple(self._uninstall_args)
            or not self._is_valid_pkg_id(plan.native_command[-1])
        ):
            msg = f"Invalid removal command for '{self.name}'."
            return ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)
        res = self._run_user_cmd(plan.native_command, failure_label="removal")
        if res.success:
            res.removed_items = list(plan.packages_to_remove)
        return res

    def get_dependencies(self, package_id: str) -> Dict[str, List[str]]:
        del package_id
        return {"depends": [], "rdepends": []}

    def verify_state(self, package_id: str) -> bool:
        if not self.is_available() or not self._is_valid_pkg_id(package_id):
            return False
        return any(app.package_id == package_id for app in self.list_installed())


class PipxAdapter(_UserDevToolAdapter):
    """Unprivileged user-space adapter for pipx-installed Python CLI tools."""

    _pkg_id_re = _STD_PKG_RE
    _uninstall_args = ("pipx", "uninstall")
    supports_outdated_check = False

    @property
    def name(self) -> str:
        return "pipx"

    def list_installed(self) -> List[ApplicationRecord]:
        if not self.is_available():
            return []
        res = run_cmd(["pipx", "list", "--json"], require_root=False, timeout=30)
        if res.returncode != 0 or not res.stdout:
            return []
        try:
            return parse_pipx_list_json(res.stdout)
        except json.JSONDecodeError as exc:
            logger.warning("Failed parsing pipx list JSON: %s", exc)
            return []

    def check_updates(self, refresh: bool = False) -> List[UpdateRecord]:
        del refresh
        # pipx lacks a universal read-only JSON outdated command across supported versions.
        return []

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        if targets:
            return ["pipx", "upgrade", *self._validate_targets(targets)]
        return ["pipx", "upgrade-all"]


class UvToolAdapter(_UserDevToolAdapter):
    """Unprivileged user-space adapter for 'uv tool' CLI packages."""

    _pkg_id_re = _STD_PKG_RE
    _uninstall_args = ("uv", "tool", "uninstall")
    supports_outdated_check = False

    @property
    def name(self) -> str:
        return "uv"

    def list_installed(self) -> List[ApplicationRecord]:
        if not self.is_available():
            return []
        res = run_cmd(["uv", "tool", "list"], require_root=False, timeout=30)
        if res.returncode != 0 or not res.stdout:
            return []
        return parse_uv_tool_list(res.stdout)

    def check_updates(self, refresh: bool = False) -> List[UpdateRecord]:
        del refresh
        # uv does not expose a non-mutating tool outdated check.
        return []

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        if targets:
            return ["uv", "tool", "upgrade", *self._validate_targets(targets)]
        return ["uv", "tool", "upgrade", "--all"]


class NpmGlobalAdapter(_UserDevToolAdapter):
    """Unprivileged user-space adapter for globally installed npm packages."""

    _pkg_id_re = _NPM_PKG_RE
    _uninstall_args = ("npm", "uninstall", "-g")

    @property
    def name(self) -> str:
        return "npm"

    def list_installed(self) -> List[ApplicationRecord]:
        if not self.is_available():
            return []
        res = run_cmd(["npm", "list", "-g", "--depth=0", "--json"], require_root=False, timeout=30)
        if res.returncode != 0 or not res.stdout:
            return []
        try:
            return parse_npm_list_json(res.stdout)
        except json.JSONDecodeError as exc:
            logger.warning("Failed parsing npm list JSON: %s", exc)
            return []

    def check_updates(self, refresh: bool = False) -> List[UpdateRecord]:
        del refresh
        if not self.is_available():
            return []
        res = run_cmd(["npm", "outdated", "-g", "--json"], require_root=False, timeout=60)
        # npm outdated exits 1 when one or more outdated packages are found.
        if res.returncode not in (0, 1):
            detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"exit {res.returncode}"
            raise RuntimeError(f"npm outdated failed (exit {res.returncode}): {detail}")
        if not (res.stdout or "").strip():
            return []
        try:
            return parse_npm_outdated_json(res.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Failed parsing npm outdated JSON: {exc}") from exc

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        if targets:
            return ["npm", "update", "-g", *self._validate_targets(targets)]
        return ["npm", "update", "-g"]


class CargoAdapter(_UserDevToolAdapter):
    """Unprivileged user-space adapter for cargo-installed Rust binaries."""

    _pkg_id_re = _CARGO_PKG_RE
    _uninstall_args = ("cargo", "uninstall")

    def __init__(self) -> None:
        self.last_notice: Optional[str] = None

    @property
    def name(self) -> str:
        return "cargo"

    def _has_install_update(self) -> bool:
        return command_exists("cargo-install-update")

    def list_installed(self) -> List[ApplicationRecord]:
        if not self.is_available():
            return []
        res = run_cmd(["cargo", "install", "--list"], require_root=False, timeout=30)
        if res.returncode != 0 or not res.stdout:
            return []
        return parse_cargo_install_list(res.stdout, update_supported=self._has_install_update())

    def check_updates(self, refresh: bool = False) -> List[UpdateRecord]:
        del refresh
        self.last_notice = None
        if not self.is_available():
            return []
        if not self._has_install_update():
            self.last_notice = _CARGO_MISSING_UPDATER_NOTICE
            logger.warning(self.last_notice)
            return []
        res = run_cmd(["cargo", "install-update", "--list"], require_root=False, timeout=120)
        if res.returncode != 0:
            detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"exit {res.returncode}"
            raise RuntimeError(f"cargo install-update --list failed (exit {res.returncode}): {detail}")
        return parse_cargo_install_update_list(res.stdout or "")

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        if not self._has_install_update():
            self.last_notice = _CARGO_MISSING_UPDATER_NOTICE
            return []
        self.last_notice = None
        if targets:
            return ["cargo", "install-update", *self._validate_targets(targets)]
        return ["cargo", "install-update", "-a"]

    def execute_update(
        self,
        targets: Optional[Sequence[str]] = None,
        on_line=None,
        cancel_event=None,
    ) -> ExecutionResult:
        if not self._has_install_update():
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr=_CARGO_MISSING_UPDATER_NOTICE,
                error_summary=_CARGO_MISSING_UPDATER_NOTICE,
            )
        return super().execute_update(targets, on_line=on_line, cancel_event=cancel_event)
