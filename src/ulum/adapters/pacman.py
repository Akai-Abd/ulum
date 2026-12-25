"""Arch Linux Pacman package manager adapter with safe checkupdates and read-only AUR detection."""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Set

from ulum.adapters.base import BaseAdapter
from ulum.core.config import get_user_home
from ulum.core.models import (
    ApplicationRecord,
    CleanupCandidate,
    ConfidenceLevel,
    ExecutionResult,
    RemovalPlan,
    ScopeType,
    SourceType,
    UpdateRecord,
    UrgencyLevel,
)
from ulum.utils.logging import logger
from ulum.utils.process import command_exists, run_cmd, run_cmd_stream

_PACMAN_PKG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9@._+-]*\Z")


def _is_valid_pacman_pkg_id(package_id: str) -> bool:
    return bool(
        package_id
        and ".pkg.tar" not in package_id.lower()
        and _PACMAN_PKG_RE.fullmatch(package_id)
    )
_CHECKUPDATES_LINE_RE = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9@._+-]*)\s+(\S+)\s+->\s+(\S+)$"
)

_MISSING_CHECKUPDATES_NOTICE = (
    "checkupdates (from pacman-contrib) is not installed; skipping remote update check "
    "to avoid unsafe partial upgrades (pacman -Sy). Install pacman-contrib to enable safe update checks."
)


def parse_pacman_q(
    stdout: str,
    foreign_packages: Optional[Set[str]] = None,
) -> List[ApplicationRecord]:
    """Parse 'pacman -Q' output, tagging foreign/AUR packages (from 'pacman -Qm') read-only."""
    if not stdout:
        return []

    foreign = foreign_packages or set()
    apps: List[ApplicationRecord] = []
    seen: Set[str] = set()

    for raw_line in stdout.splitlines():
        parts = raw_line.strip().split()
        if len(parts) < 2:
            continue
        pkg_name, version = parts[0], parts[1]
        if not _PACMAN_PKG_RE.match(pkg_name) or pkg_name in seen:
            continue
        seen.add(pkg_name)

        is_aur = pkg_name in foreign
        apps.append(
            ApplicationRecord(
                source=SourceType.PACMAN,
                source_scope=ScopeType.SYSTEM,
                package_id=pkg_name,
                display_name=pkg_name,
                installed_version=version,
                install_location="AUR" if is_aur else "/usr",
                update_supported=not is_aur,
                remove_supported=True,
            )
        )

    return apps


def parse_checkupdates(stdout: str) -> List[Dict[str, str]]:
    """Parse 'checkupdates' output ('<pkg> <oldver> -> <newver>') into update dicts."""
    if not stdout:
        return []

    updates: List[Dict[str, str]] = []
    seen: Set[str] = set()

    for raw_line in stdout.splitlines():
        match = _CHECKUPDATES_LINE_RE.match(raw_line.strip())
        if not match:
            continue
        pkg_name, installed_version, available_version = match.groups()
        if pkg_name in seen:
            continue
        seen.add(pkg_name)
        updates.append(
            {
                "package_id": pkg_name,
                "installed_version": installed_version,
                "available_version": available_version,
            }
        )

    return updates


def _parse_pacman_qi_deps(stdout: str) -> Dict[str, List[str]]:
    fields: Dict[str, str] = {}
    current_key: Optional[str] = None

    for raw_line in (stdout or "").splitlines():
        if not raw_line.strip():
            continue
        if raw_line[0].isspace() and current_key is not None:
            fields[current_key] = f"{fields[current_key]} {raw_line.strip()}"
            continue
        if ":" not in raw_line:
            current_key = None
            continue
        key, val = raw_line.split(":", 1)
        norm_key = key.strip().lower()
        fields[norm_key] = val.strip()
        current_key = norm_key

    def _split_field(name: str) -> List[str]:
        raw = fields.get(name, "").strip()
        if not raw or raw.lower() == "none":
            return []
        return [tok for tok in raw.split() if tok and tok.lower() != "none"]

    return {
        "depends": _split_field("depends on"),
        "rdepends": _split_field("required by"),
    }


class PacmanAdapter(BaseAdapter):
    """Adapter for Arch Linux family using pacman and safe checkupdates (never pacman -Sy)."""

    def __init__(self) -> None:
        self.last_notice: Optional[str] = None

    @property
    def name(self) -> str:
        return "pacman"

    def is_available(self) -> bool:
        return command_exists("pacman")

    def _query_foreign_packages(self) -> Set[str]:
        try:
            res = run_cmd(["pacman", "-Qm"], env={"LC_ALL": "C.UTF-8"}, timeout=30)
            # pacman -Qm exits 1 when no foreign/AUR packages are installed.
            if res.returncode != 0 or not res.stdout:
                return set()
            foreign: Set[str] = set()
            for line in res.stdout.splitlines():
                parts = line.strip().split()
                if parts and _PACMAN_PKG_RE.match(parts[0]):
                    foreign.add(parts[0])
            return foreign
        except Exception as exc:
            logger.debug("Failed querying foreign packages via pacman -Qm: %s", exc)
            return set()

    def list_installed(self) -> List[ApplicationRecord]:
        if not self.is_available():
            return []

        foreign = self._query_foreign_packages()
        res = run_cmd(["pacman", "-Q"], env={"LC_ALL": "C.UTF-8"}, timeout=30)
        if res.returncode != 0:
            return []
        return parse_pacman_q(res.stdout or "", foreign_packages=foreign)

    def check_updates(
        self,
        refresh: bool = False,
        installed_apps: Optional[Dict[str, ApplicationRecord]] = None,
    ) -> List[UpdateRecord]:
        self.last_notice = None
        if not self.is_available():
            return []

        if not command_exists("checkupdates"):
            self.last_notice = _MISSING_CHECKUPDATES_NOTICE
            logger.warning(self.last_notice)
            return []

        # checkupdates syncs an isolated temporary database without mutating /var/lib/pacman/sync.
        del refresh
        res = run_cmd(["checkupdates"], env={"LC_ALL": "C.UTF-8"}, timeout=120)
        if res.returncode == 2:
            return []
        if res.returncode != 0:
            detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"exit {res.returncode}"
            raise RuntimeError(f"checkupdates failed (exit {res.returncode}): {detail}")

        parsed_updates = parse_checkupdates(res.stdout or "")
        if not parsed_updates:
            return []

        if installed_apps is not None:
            installed_map = installed_apps
        else:
            installed_map = {app.package_id: app for app in self.list_installed()}

        updates: List[UpdateRecord] = []
        for entry in parsed_updates:
            pkg_id = entry["package_id"]
            app = installed_map.get(pkg_id)
            if app is None:
                app = ApplicationRecord(
                    source=SourceType.PACMAN,
                    source_scope=ScopeType.SYSTEM,
                    package_id=pkg_id,
                    display_name=pkg_id,
                    installed_version=entry["installed_version"],
                    install_location="/usr",
                )
            details = "AUR (read-only)" if not app.update_supported else "repo: pacman"
            updates.append(
                UpdateRecord(
                    application=app,
                    available_version=entry["available_version"],
                    details=details,
                    urgency=UrgencyLevel.UNKNOWN.value,
                )
            )
        return updates

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        if targets:
            self.last_notice = (
                "Arch Pacman requires full system upgrades (-Syu) to avoid partial upgrades; "
                "targeted subset and ULUM-only exclusions cannot be applied (use IgnorePkg in /etc/pacman.conf)."
            )
            logger.warning(
                "%s Requested subset: %s",
                self.last_notice,
                list(targets),
            )
        return ["pacman", "-Syu", "--noconfirm"]

    def execute_update(
        self,
        targets: Optional[Sequence[str]] = None,
        on_line=None,
        cancel_event=None,
    ) -> ExecutionResult:
        cmd = self.build_update_command(targets)
        env = {"LC_ALL": "C.UTF-8"}
        use_stream = on_line is not None or cancel_event is not None

        if use_stream:
            res = run_cmd_stream(
                cmd,
                require_root=True,
                timeout=1800,
                env=env,
                on_line=on_line,
                cancel_event=cancel_event,
            )
        else:
            res = run_cmd(cmd, require_root=True, timeout=1800, env=env)

        if cancel_event is not None and cancel_event.is_set():
            return ExecutionResult(
                success=False,
                exit_code=130,
                stdout=res.stdout or "",
                stderr="Operation cancelled by user.",
                error_summary="Operation cancelled by user.",
            )

        err_summary = (
            (res.stderr or "").strip() or (res.stdout or "").strip() or f"Pacman upgrade failed (exit {res.returncode})"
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

    def get_dependencies(self, package_id: str) -> Dict[str, List[str]]:
        if not self.is_available() or not _is_valid_pacman_pkg_id(package_id):
            return {"depends": [], "rdepends": []}
        res = run_cmd(["pacman", "-Qi", package_id], env={"LC_ALL": "C.UTF-8"}, timeout=15)
        if res.returncode != 0 or not res.stdout:
            return {"depends": [], "rdepends": []}
        return _parse_pacman_qi_deps(res.stdout)

    def build_removal_plan(self, target: ApplicationRecord, complete: bool = False) -> RemovalPlan:
        if not _is_valid_pacman_pkg_id(target.package_id):
            raise ValueError(f"Invalid Pacman package ID: {target.package_id!r}")
        native_cmd = ["pacman", "-Rns", "--noconfirm", target.package_id]
        safety_warnings: List[str] = []

        rdeps = self.get_dependencies(target.package_id)["rdepends"]
        if rdeps:
            safety_warnings.append(
                f"Warning: {len(rdeps)} installed package(s) require {target.package_id}: {', '.join(rdeps[:5])}"
            )

        cleanup_items: List[CleanupCandidate] = []
        if complete:
            home = get_user_home()
            user_candidates = [
                (home / ".config" / target.package_id, "config"),
                (home / ".cache" / target.package_id, "cache"),
                (home / ".local" / "share" / target.package_id, "data"),
                (home / ".local" / "state" / target.package_id, "state"),
            ]
            for path, ctype in user_candidates:
                if path.exists():
                    cleanup_items.append(
                        CleanupCandidate(
                            path=path,
                            candidate_type=ctype,
                            evidence=f"Directory matches package name '{target.package_id}'",
                            confidence=ConfidenceLevel.VERIFIED,
                        )
                    )

        return RemovalPlan(
            application=target,
            complete=complete,
            native_command=native_cmd,
            packages_to_remove=[target.package_id],
            dependencies_to_remove=[],
            cleanup_items=cleanup_items,
            preserved_items=["Personal documents in ~", "/etc/systemd/*"],
            estimated_freed_bytes=0,
            freed_package_bytes=0,
            safety_warnings=safety_warnings,
            is_safe=(len(safety_warnings) == 0),
        )

    def execute_native_removal(self, plan: RemovalPlan) -> ExecutionResult:
        res = run_cmd(plan.native_command, require_root=True, env={"LC_ALL": "C.UTF-8"})
        stdout = res.stdout or ""
        stderr = res.stderr or ""
        removed_items = list(plan.packages_to_remove) if res.returncode == 0 else []
        err_summary = (
            stderr.strip() or stdout.strip() or f"Pacman removal failed (exit {res.returncode})"
            if res.returncode != 0
            else None
        )
        return ExecutionResult(
            success=(res.returncode == 0),
            exit_code=res.returncode,
            stdout=stdout,
            stderr=stderr,
            removed_items=removed_items,
            error_summary=err_summary,
        )

    def verify_state(self, package_id: str) -> bool:
        if not self.is_available() or not _is_valid_pacman_pkg_id(package_id):
            return False
        res = run_cmd(["pacman", "-Q", package_id], env={"LC_ALL": "C.UTF-8"}, timeout=10)
        return res.returncode == 0
