from pathlib import Path
from typing import Dict, List, Optional, Sequence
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
)
from ulum.utils.process import command_exists, run_cmd, run_cmd_stream


def is_snap_base(package_id: str) -> bool:
    """Return True if a Snap package ID is a base/core runtime snap."""
    return package_id in ("snapd", "bare") or package_id.startswith("core")


class SnapAdapter(BaseAdapter):
    @property
    def name(self) -> str:
        return "snap"

    def is_available(self) -> bool:
        return command_exists("snap")

    def list_installed(self) -> List[ApplicationRecord]:
        if not self.is_available():
            return []
        res = run_cmd(["snap", "list"], env={"LC_ALL": "C.UTF-8"})
        if res.returncode != 0:
            return []

        apps: List[ApplicationRecord] = []
        lines = res.stdout.splitlines()
        if len(lines) <= 1:
            return []

        for line in lines[1:]:
            parts = line.split()
            if len(parts) >= 2:
                name, version = parts[0], parts[1]
                apps.append(
                    ApplicationRecord(
                        source=SourceType.SNAP,
                        source_scope=ScopeType.SYSTEM,
                        package_id=name,
                        display_name=name,
                        installed_version=version,
                        install_location=f"/snap/{name}",
                    )
                )
        return apps

    def check_updates(
        self,
        refresh: bool = False,
        installed_apps: Optional[Dict[str, ApplicationRecord]] = None,
    ) -> List[UpdateRecord]:
        if not self.is_available():
            return []
        res = run_cmd(["snap", "refresh", "--list"], env={"LC_ALL": "C.UTF-8"})
        if res.returncode != 0:
            raise RuntimeError((res.stderr or "").strip() or f"snap refresh --list failed (exit {res.returncode})")

        lines = res.stdout.splitlines()
        if len(lines) <= 1:
            return []

        installed = installed_apps if installed_apps is not None else {app.package_id: app for app in self.list_installed()}
        updates: List[UpdateRecord] = []
        for line in lines[1:]:
            parts = line.split()
            if len(parts) >= 2:
                name, new_ver = parts[0], parts[1]
                if name in installed:
                    updates.append(UpdateRecord(application=installed[name], available_version=new_ver))
        return updates

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        cmd = ["snap", "refresh"]
        if targets:
            cmd.extend(targets)
        return cmd

    def execute_update(
        self,
        targets: Optional[Sequence[str]] = None,
        on_line=None,
        cancel_event=None,
    ) -> ExecutionResult:
        cmd = self.build_update_command(targets)
        env = {"LC_ALL": "C.UTF-8"}
        if on_line is not None or cancel_event is not None:
            res = run_cmd_stream(cmd, require_root=True, timeout=1800, env=env, on_line=on_line, cancel_event=cancel_event)
        else:
            res = run_cmd(cmd, require_root=True, timeout=1800, env=env)
        err_summary = (
            (res.stderr or "").strip() or (res.stdout or "").strip() or f"snap refresh failed (exit {res.returncode})"
            if res.returncode != 0
            else None
        )
        return ExecutionResult(
            success=(res.returncode == 0),
            exit_code=res.returncode,
            stdout=res.stdout,
            stderr=res.stderr,
            error_summary=err_summary,
        )

    def build_removal_plan(self, target: ApplicationRecord, complete: bool = False) -> RemovalPlan:
        cmd = ["snap", "remove"]
        if complete:
            cmd.append("--purge")
        cmd.append(target.package_id)

        cleanup_items: List[CleanupCandidate] = []
        if complete:
            snap_user_dir = get_user_home() / "snap" / target.package_id
            if snap_user_dir.exists():
                cleanup_items.append(
                    CleanupCandidate(
                        path=snap_user_dir,
                        candidate_type="data",
                        evidence=f"User snap directory matches snap package '{target.package_id}'",
                        confidence=ConfidenceLevel.VERIFIED,
                    )
                )

        preserved_items = (
            ["None — snap snapshot revisions are purged with --purge"]
            if complete
            else ["Snap snapshot revisions (use complete removal to purge)"]
        )
        safety_warnings: List[str] = []
        if is_snap_base(target.package_id):
            safety_warnings.append(
                f"Warning: '{target.package_id}' is a base/core Snap package. Removing it may break other installed snaps."
            )

        return RemovalPlan(
            application=target,
            complete=complete,
            native_command=cmd,
            packages_to_remove=[target.package_id],
            dependencies_to_remove=[],
            cleanup_items=cleanup_items,
            preserved_items=preserved_items,
            is_safe=True,
            safety_warnings=safety_warnings,
        )

    def execute_native_removal(self, plan: RemovalPlan) -> ExecutionResult:
        res = run_cmd(plan.native_command, require_root=True, env={"LC_ALL": "C.UTF-8"})
        err_summary = (
            (res.stderr or "").strip() or (res.stdout or "").strip() or f"snap remove failed (exit {res.returncode})"
            if res.returncode != 0
            else None
        )
        return ExecutionResult(
            success=(res.returncode == 0),
            exit_code=res.returncode,
            stdout=res.stdout,
            stderr=res.stderr,
            removed_items=(plan.packages_to_remove if res.returncode == 0 else []),
            error_summary=err_summary,
        )

    def get_dependencies(self, package_id: str) -> Dict[str, List[str]]:
        deps = []
        res = run_cmd(["snap", "info", package_id])
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if line.strip().startswith("base:"):
                    deps.append(line.split("base:", 1)[1].strip())
        return {"base": deps}

    def get_active_revision(self, package_id: str) -> Optional[str]:
        """Return the currently active numeric revision for a Snap package, or None."""
        if not self.is_available() or not package_id:
            return None
        try:
            res = run_cmd(["snap", "list", package_id], env={"LC_ALL": "C.UTF-8"}, timeout=15)
        except Exception:
            return None
        if getattr(res, "returncode", 1) != 0:
            return None
        lines = (getattr(res, "stdout", "") or "").splitlines()
        if len(lines) <= 1:
            return None
        first_data: Optional[List[str]] = None
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 3:
                continue
            if first_data is None:
                first_data = parts
            if parts[0] == package_id:
                return parts[2] if parts[2].isdigit() else None
        if first_data is not None:
            return first_data[2] if first_data[2].isdigit() else None
        return None

    def revert_package(self, package_id: str) -> ExecutionResult:
        """Revert a Snap package to its previously installed revision."""
        if not package_id or package_id.startswith("-"):
            msg = f"Invalid snap package ID: {package_id!r}"
            return ExecutionResult(success=False, exit_code=2, stderr=msg, error_summary=msg)
        res = run_cmd(
            ["snap", "revert", package_id],
            require_root=True,
            timeout=600,
            env={"LC_ALL": "C.UTF-8"},
        )
        err_summary = (
            (res.stderr or "").strip() or (res.stdout or "").strip() or f"snap revert failed (exit {res.returncode})"
            if res.returncode != 0
            else None
        )
        return ExecutionResult(
            success=(res.returncode == 0),
            exit_code=res.returncode,
            stdout=res.stdout,
            stderr=res.stderr,
            error_summary=err_summary,
        )

    def verify_state(self, package_id: str) -> bool:
        res = run_cmd(["snap", "list", package_id])
        return res.returncode == 0

    def get_changelog(self, package_id: str) -> str:
        """Fetch Snap metadata/release notes via 'snap info <pkg>'."""
        if not self.is_available():
            return "Snap is not available on this system."
        res = run_cmd(["snap", "info", package_id], env={"LC_ALL": "C.UTF-8"}, timeout=25)
        if getattr(res, "returncode", 1) == 0 and (res.stdout or "").strip():
            return res.stdout.strip()
        err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
        return err or f"No info available for Snap '{package_id}'."
