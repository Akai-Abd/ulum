import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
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
from ulum.utils.process import command_exists, is_root, run_cmd

class FlatpakAdapter(BaseAdapter):
    @property
    def name(self) -> str:
        return "flatpak"

    def is_available(self) -> bool:
        return command_exists("flatpak")

    def _flatpak_env(self) -> Dict[str, str]:
        env: Dict[str, str] = {"LC_ALL": "C.UTF-8"}
        if is_root() and get_user_home() != Path.home():
            env["FLATPAK_USER_DIR"] = str(get_user_home() / ".local" / "share" / "flatpak")
        return env

    def _run_user_flatpak(self, cmd: List[str], timeout: int = 300):
        user_home = get_user_home()
        if is_root() and user_home != Path.home():
            username: Optional[str] = None
            pk_uid = os.environ.get("PKEXEC_UID")
            sudo_user = os.environ.get("SUDO_USER")
            try:
                import pwd
                if pk_uid:
                    username = pwd.getpwuid(int(pk_uid)).pw_name
                elif sudo_user:
                    username = sudo_user
            except Exception:
                username = sudo_user
            if username and command_exists("runuser"):
                return run_cmd(
                    ["runuser", "-u", username, "--"] + cmd,
                    timeout=timeout,
                    env={"HOME": str(user_home), "LC_ALL": "C.UTF-8"},
                )
        return run_cmd(cmd, timeout=timeout, env=self._flatpak_env())

    def _disambiguate_ref(self, target: str, installed: List[ApplicationRecord]) -> str:
        if "//" in target:
            return target
        branch_count = sum(1 for a in installed if a.package_id.split("//")[0] == target)
        return f"{target}//stable" if branch_count > 1 else target

    def list_installed(self) -> List[ApplicationRecord]:
        if not self.is_available():
            return []
        res = run_cmd(
            ["flatpak", "list", "--columns=application:f,name:f,version:f,branch:f,installation:f,active:f"],
            env=self._flatpak_env(),
        )
        if res.returncode != 0:
            return []

        apps: List[ApplicationRecord] = []
        for line in res.stdout.splitlines():
            parts = line.split("\t")
            if not parts or not parts[0].strip():
                continue
            app_id = parts[0].strip()
            name = parts[1].strip() if len(parts) > 1 and parts[1].strip() else app_id
            version = parts[2].strip() if len(parts) > 2 else ""

            # Support 4-column test mocks ('app\tname\tver\tscope') and 5-6 column real flatpak list
            if len(parts) == 4 and parts[3].strip().lower() in ("system", "user"):
                branch = ""
                scope_str = parts[3].strip().lower()
                active = ""
            else:
                branch = parts[3].strip() if len(parts) > 3 else ""
                scope_str = parts[4].strip().lower() if len(parts) > 4 else "system"
                active = parts[5].strip() if len(parts) > 5 else ""

            if not version:
                version = f"{branch} ({active[:8]})" if active else (branch or "latest")

            scope = ScopeType.USER if "user" in scope_str else ScopeType.SYSTEM
            # shortcut: package_id tags non-stable branches with //branch, upgrade to full ref if multiple architectures co-install
            pkg_id = f"{app_id}//{branch}" if branch and branch != "stable" else app_id

            base_dir = Path("/var/lib/flatpak") if scope == ScopeType.SYSTEM else get_user_home() / ".local/share/flatpak"
            loc = base_dir / "app" / app_id
            if not loc.exists() and (base_dir / "runtime" / app_id).exists():
                loc = base_dir / "runtime" / app_id

            apps.append(
                ApplicationRecord(
                    source=SourceType.FLATPAK,
                    source_scope=scope,
                    package_id=pkg_id,
                    display_name=name,
                    installed_version=version,
                    install_location=str(loc),
                )
            )
        return apps

    def check_updates(self, refresh: bool = False) -> List[UpdateRecord]:
        if not self.is_available():
            return []
        installed_apps = self.list_installed()
        has_user = any(app.source_scope == ScopeType.USER for app in installed_apps)
        has_system = any(app.source_scope == ScopeType.SYSTEM for app in installed_apps) or not has_user

        if refresh:
            if has_system:
                run_cmd(["flatpak", "update", "--appstream", "--system"], env=self._flatpak_env())
            if has_user:
                self._run_user_flatpak(["flatpak", "update", "--appstream", "--user"])

        installed_map = {(app.source_scope, app.package_id): app for app in installed_apps}
        scopes: List[Tuple[ScopeType, str]] = []
        if has_system:
            scopes.append((ScopeType.SYSTEM, "--system"))
        if has_user:
            scopes.append((ScopeType.USER, "--user"))

        updates: List[UpdateRecord] = []
        for scope, scope_flag in scopes:
            remote_cmd = ["flatpak", "remote-ls", scope_flag, "--updates", "--columns=application:f,branch:f,version:f,commit:f"]
            if scope == ScopeType.USER:
                res = self._run_user_flatpak(remote_cmd)
            else:
                res = run_cmd(remote_cmd, env=self._flatpak_env())
            if res.returncode != 0:
                raise RuntimeError(
                    (res.stderr or "").strip() or f"flatpak remote-ls {scope_flag} --updates failed (exit {res.returncode})"
                )

            for line in res.stdout.splitlines():
                parts = line.split("\t")
                if not parts or not parts[0].strip():
                    continue
                app_id = parts[0].strip()
                branch = parts[1].strip() if len(parts) > 1 else ""
                raw_ver = parts[2].strip() if len(parts) > 2 else ""
                commit = parts[3].strip() if len(parts) > 3 else ""

                if raw_ver:
                    new_version = raw_ver
                elif commit:
                    new_version = f"{branch} ({commit[:8]})" if branch else commit[:8]
                else:
                    new_version = branch or "latest"

                target_key = f"{app_id}//{branch}" if branch and branch != "stable" else app_id
                app = installed_map.get((scope, target_key))
                if not app and branch in ("", "stable"):
                    app = installed_map.get((scope, app_id))
                if app:
                    updates.append(UpdateRecord(application=app, available_version=new_version))
        return updates

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        cmd = ["flatpak", "update", "-y", "--noninteractive"]
        if targets:
            cmd.extend(targets)
        return cmd

    def execute_update(self, targets: Optional[Sequence[str]] = None) -> ExecutionResult:
        installed_apps = self.list_installed()
        has_user = any(app.source_scope == ScopeType.USER for app in installed_apps)
        has_system = any(app.source_scope == ScopeType.SYSTEM for app in installed_apps) or not has_user

        results = []
        if targets:
            sys_targets: List[str] = []
            user_targets: List[str] = []
            for t in targets:
                ref = self._disambiguate_ref(t, installed_apps)
                matching_scopes = {
                    a.source_scope for a in installed_apps if a.package_id in (t, ref)
                }
                if ScopeType.USER in matching_scopes:
                    user_targets.append(ref)
                if ScopeType.SYSTEM in matching_scopes or not matching_scopes:
                    sys_targets.append(ref)
            if sys_targets:
                results.append(
                    run_cmd(
                        ["flatpak", "update", "-y", "--noninteractive", "--system"] + sys_targets,
                        timeout=1800,
                        env=self._flatpak_env(),
                    )
                )
            if user_targets:
                results.append(
                    self._run_user_flatpak(
                        ["flatpak", "update", "-y", "--noninteractive", "--user"] + user_targets,
                        timeout=1800,
                    )
                )
        elif is_root():
            if has_system:
                results.append(
                    run_cmd(
                        ["flatpak", "update", "-y", "--noninteractive", "--system"],
                        timeout=1800,
                        env=self._flatpak_env(),
                    )
                )
            if has_user:
                results.append(
                    self._run_user_flatpak(
                        ["flatpak", "update", "-y", "--noninteractive", "--user"],
                        timeout=1800,
                    )
                )
        else:
            results.append(run_cmd(self.build_update_command(), timeout=1800, env=self._flatpak_env()))

        if not results:
            return ExecutionResult(success=True, exit_code=0)

        all_ok = all(r.returncode == 0 for r in results)
        exit_code = 0 if all_ok else next((r.returncode for r in results if r.returncode != 0), 1)
        stdout = "\n".join(r.stdout for r in results if r.stdout)
        stderr = "\n".join(r.stderr for r in results if r.stderr)
        err_summary = (
            stderr.strip() or stdout.strip() or f"flatpak update failed (exit {exit_code})"
            if not all_ok
            else None
        )
        return ExecutionResult(
            success=all_ok,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            error_summary=err_summary,
        )

    def build_removal_plan(self, target: ApplicationRecord, complete: bool = False) -> RemovalPlan:
        scope_flag = "--user" if target.source_scope == ScopeType.USER else "--system"
        native_cmd = ["flatpak", "uninstall", "-y", scope_flag]
        if complete:
            native_cmd.append("--delete-data")
        native_cmd.append(target.package_id)

        cleanup_items: List[CleanupCandidate] = []
        if complete:
            app_base_id = target.package_id.split("//")[0]
            var_app_dir = get_user_home() / ".var" / "app" / app_base_id
            if var_app_dir.exists():
                cleanup_items.append(
                    CleanupCandidate(
                        path=var_app_dir,
                        candidate_type="data",
                        evidence=f"Flatpak sandbox data directory matches application ID '{app_base_id}'",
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
            preserved_items=["Unused runtimes (run 'flatpak uninstall --unused' separately)"],
            is_safe=True,
        )

    def execute_native_removal(self, plan: RemovalPlan) -> ExecutionResult:
        if plan.application.source_scope == ScopeType.USER:
            res = self._run_user_flatpak(plan.native_command)
        else:
            res = run_cmd(plan.native_command, require_root=True, env=self._flatpak_env())
        err_summary = (
            (res.stderr or "").strip() or (res.stdout or "").strip() or f"flatpak uninstall failed (exit {res.returncode})"
            if res.returncode != 0
            else None
        )
        return ExecutionResult(
            success=(res.returncode == 0),
            exit_code=res.returncode,
            stdout=res.stdout,
            stderr=res.stderr,
            removed_items=plan.packages_to_remove,
            error_summary=err_summary,
        )

    def get_dependencies(self, package_id: str) -> Dict[str, List[str]]:
        deps = []
        installed = self.list_installed()
        ref = self._disambiguate_ref(package_id, installed)
        matching = [a for a in installed if a.package_id in (package_id, ref)]
        if matching and all(a.source_scope == ScopeType.USER for a in matching):
            res = self._run_user_flatpak(["flatpak", "info", "--user", "--show-runtime", ref])
        else:
            res = run_cmd(["flatpak", "info", "--show-runtime", ref], env=self._flatpak_env())
        if res.returncode == 0 and res.stdout.strip():
            deps.append(res.stdout.strip())
        return {"runtime": deps}

    def verify_state(self, package_id: str) -> bool:
        installed = self.list_installed()
        ref = self._disambiguate_ref(package_id, installed)
        matching = [a for a in installed if a.package_id in (package_id, ref)]
        if matching and all(a.source_scope == ScopeType.USER for a in matching):
            res = self._run_user_flatpak(["flatpak", "info", "--user", ref])
            return res.returncode == 0
        res = run_cmd(["flatpak", "info", ref], env=self._flatpak_env())
        if res.returncode == 0:
            return True
        if is_root() and get_user_home() != Path.home():
            return self._run_user_flatpak(["flatpak", "info", "--user", ref]).returncode == 0
        return False

    def get_download_size(self) -> int:
        """Estimates total download size in bytes for pending updates."""
        if not self.is_available():
            return 0
        installed_apps = self.list_installed()
        has_user = any(app.source_scope == ScopeType.USER for app in installed_apps)
        has_system = any(app.source_scope == ScopeType.SYSTEM for app in installed_apps) or not has_user
        scope_flags = (["--system"] if has_system else []) + (["--user"] if has_user else [])

        total_bytes = 0
        multipliers = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
        for flag in scope_flags:
            dl_cmd = ["flatpak", "remote-ls", flag, "--updates", "--columns=download-size"]
            if flag == "--user":
                res = self._run_user_flatpak(dl_cmd)
            else:
                res = run_cmd(dl_cmd, env=self._flatpak_env())
            ret = getattr(res, "returncode", getattr(res, "exit_code", 0))
            if ret != 0 or not getattr(res, "stdout", None):
                continue
            for line in res.stdout.splitlines():
                line = line.strip()
                m = re.search(r"([\d.,]+)\s*([kKMGT]?B)", line, re.IGNORECASE)
                if m:
                    num_str = m.group(1).replace(",", "")
                    unit = m.group(2).upper()
                    try:
                        total_bytes += int(float(num_str) * multipliers.get(unit, 1))
                    except ValueError:
                        pass
        return total_bytes
