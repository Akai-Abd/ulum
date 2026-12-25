import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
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
from ulum.utils.fs import parse_byte_size
from ulum.utils.process import command_exists, is_root, run_cmd, run_cmd_stream

_COMMIT_SHA_RE = re.compile(r"\A[0-9a-f]{40,64}\Z")


def _parse_flatpak_ref(ref: str) -> Tuple[str, str, str]:
    """Split a Flatpak ref ('id', 'id//branch', or 'id/arch/branch') into (app_id, arch, branch)."""
    if "//" in ref:
        app_id, branch = ref.split("//", 1)
        return app_id, "", branch
    if "/" in ref:
        parts = ref.split("/")
        return parts[0], (parts[1] if len(parts) > 1 else ""), (parts[2] if len(parts) > 2 else "")
    return ref, "", ""


def is_flatpak_runtime(target: ApplicationRecord) -> bool:
    """Return True if a Flatpak ApplicationRecord represents a runtime or extension."""
    app_base_id = target.package_id.split("/", 1)[0]
    return (
        (target.install_location is not None and "/runtime/" in target.install_location)
        or app_base_id.endswith((".Platform", ".Locale", ".Debug", ".Sources"))
        or ".Platform." in app_base_id
        or app_base_id.startswith("org.gtk.Gtk3theme.")
    )


class FlatpakAdapter(BaseAdapter):
    def __init__(self):
        self._last_download_size: Optional[int] = None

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

    def _run_user_flatpak(self, cmd: List[str], timeout: int = 300, on_line=None, cancel_event=None):
        user_home = get_user_home()
        use_stream = on_line is not None or cancel_event is not None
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
                full = ["runuser", "-u", username, "--"] + cmd
                env = {"HOME": str(user_home), "LC_ALL": "C.UTF-8"}
                if use_stream:
                    return run_cmd_stream(full, timeout=timeout, env=env, on_line=on_line, cancel_event=cancel_event)
                return run_cmd(full, timeout=timeout, env=env)
        if use_stream:
            return run_cmd_stream(cmd, timeout=timeout, env=self._flatpak_env(), on_line=on_line, cancel_event=cancel_event)
        return run_cmd(cmd, timeout=timeout, env=self._flatpak_env())

    def _disambiguate_ref(self, target: str, installed: List[ApplicationRecord]) -> str:
        if "/" in target:
            return target
        branch_count = sum(1 for a in installed if a.package_id.split("/", 1)[0] == target)
        return f"{target}//stable" if branch_count > 1 else target

    def list_installed(self) -> List[ApplicationRecord]:
        if not self.is_available():
            return []
        res = run_cmd(
            ["flatpak", "list", "--columns=application:f,name:f,version:f,branch:f,installation:f,active:f,arch:f"],
            env=self._flatpak_env(),
        )
        if res.returncode != 0:
            return []

        raw_rows: List[Tuple[str, str, str, str, ScopeType, str]] = []
        arches_by_key: Dict[Tuple[ScopeType, str, str], set[str]] = {}
        for line in res.stdout.splitlines():
            parts = line.split("\t")
            if not parts or not parts[0].strip():
                continue
            app_id = parts[0].strip()
            name = parts[1].strip() if len(parts) > 1 and parts[1].strip() else app_id
            version = parts[2].strip() if len(parts) > 2 else ""

            # Support 4-column test mocks ('app\tname\tver\tscope') and 5-7 column real flatpak list
            if len(parts) == 4 and parts[3].strip().lower() in ("system", "user"):
                branch = ""
                scope_str = parts[3].strip().lower()
                active = ""
                arch = ""
            else:
                branch = parts[3].strip() if len(parts) > 3 else ""
                scope_str = parts[4].strip().lower() if len(parts) > 4 else "system"
                active = parts[5].strip() if len(parts) > 5 else ""
                arch = parts[6].strip() if len(parts) > 6 else ""

            if not version:
                version = f"{branch} ({active[:8]})" if active else (branch or "latest")

            scope = ScopeType.USER if "user" in scope_str else ScopeType.SYSTEM
            raw_rows.append((app_id, name, version, branch, scope, arch))
            if arch:
                arches_by_key.setdefault((scope, app_id, branch or "stable"), set()).add(arch)

        apps: List[ApplicationRecord] = []
        for app_id, name, version, branch, scope, arch in raw_rows:
            norm_branch = branch or "stable"
            is_multi_arch = len(arches_by_key.get((scope, app_id, norm_branch), set())) > 1
            if is_multi_arch and arch:
                pkg_id = f"{app_id}/{arch}/{norm_branch}"
            elif branch and branch != "stable":
                pkg_id = f"{app_id}//{branch}"
            else:
                pkg_id = app_id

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
                    arch=arch or None,
                    branch=branch or None,
                )
            )
        return apps

    def check_updates(
        self,
        refresh: bool = False,
        installed_apps: Optional[List[ApplicationRecord]] = None,
    ) -> List[UpdateRecord]:
        if not self.is_available():
            return []
        if installed_apps is None:
            installed_apps = self.list_installed()
        has_user = any(app.source_scope == ScopeType.USER for app in installed_apps)
        has_system = any(app.source_scope == ScopeType.SYSTEM for app in installed_apps) or not has_user

        if refresh:
            if has_system:
                run_cmd(["flatpak", "update", "--appstream", "--system"], env=self._flatpak_env())
            if has_user:
                self._run_user_flatpak(["flatpak", "update", "--appstream", "--user"])

        installed_map = {(app.source_scope, app.package_id): app for app in installed_apps}
        canonical_map: Dict[Tuple[ScopeType, str, str, str], ApplicationRecord] = {}
        arches_seen: Dict[Tuple[ScopeType, str, str], set[str]] = {}
        for app in installed_apps:
            base_id, parsed_arch, parsed_branch = _parse_flatpak_ref(app.package_id)
            eff_arch = app.arch or parsed_arch
            eff_branch = app.branch or parsed_branch or "stable"
            if eff_arch:
                canonical_map[(app.source_scope, base_id, eff_branch, eff_arch)] = app
                arches_seen.setdefault((app.source_scope, base_id, eff_branch), set()).add(eff_arch)
        multi_arch_keys = {k for k, arches in arches_seen.items() if len(arches) > 1}
        scopes: List[Tuple[ScopeType, str]] = []
        if has_system:
            scopes.append((ScopeType.SYSTEM, "--system"))
        if has_user:
            scopes.append((ScopeType.USER, "--user"))

        updates: List[UpdateRecord] = []
        total_dl_bytes = 0
        for scope, scope_flag in scopes:
            remote_cmd = [
                "flatpak",
                "remote-ls",
                scope_flag,
                "--updates",
                "--columns=application:f,branch:f,version:f,commit:f,download-size:f,arch:f",
            ]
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
                raw_size = parts[4].strip() if len(parts) > 4 else ""
                arch = parts[5].strip() if len(parts) > 5 else ""
                dl_bytes = parse_byte_size(raw_size) if raw_size else 0
                total_dl_bytes += dl_bytes

                if raw_ver:
                    new_version = raw_ver
                elif commit:
                    new_version = f"{branch} ({commit[:8]})" if branch else commit[:8]
                else:
                    new_version = branch or "latest"

                norm_branch = branch or "stable"
                app: Optional[ApplicationRecord] = None
                if arch:
                    app = installed_map.get((scope, f"{app_id}/{arch}/{norm_branch}"))
                    if not app:
                        app = canonical_map.get((scope, app_id, norm_branch, arch))
                if not app and not arch and (scope, app_id, norm_branch) in multi_arch_keys:
                    # Do not guess an architecture when multiple arches are co-installed and arch is absent.
                    continue
                if not app:
                    target_key = f"{app_id}//{branch}" if branch and branch != "stable" else app_id
                    candidate = installed_map.get((scope, target_key))
                    if candidate is None and branch in ("", "stable"):
                        candidate = installed_map.get((scope, app_id))
                    if candidate is not None and arch:
                        _, cand_parsed_arch, _ = _parse_flatpak_ref(candidate.package_id)
                        cand_arch = candidate.arch or cand_parsed_arch
                        if cand_arch and cand_arch != arch:
                            candidate = None
                    app = candidate
                if app:
                    updates.append(
                        UpdateRecord(
                            application=app,
                            available_version=new_version,
                            download_size_bytes=dl_bytes or None,
                        )
                    )
        self._last_download_size = total_dl_bytes
        return updates

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        cmd = ["flatpak", "update", "-y", "--noninteractive"]
        if targets:
            cmd.extend(targets)
        return cmd

    def execute_update(
        self,
        targets: Optional[Sequence[str]] = None,
        on_line=None,
        cancel_event=None,
        scope: Optional[str] = None,
    ) -> ExecutionResult:
        if scope is not None:
            norm_scope = scope.strip().lower()
            if norm_scope not in (ScopeType.SYSTEM.value, ScopeType.USER.value):
                raise ValueError(f"Invalid flatpak scope: {scope!r}. Expected 'system' or 'user'.")
        else:
            norm_scope = None

        installed_apps = self.list_installed()
        scoped_apps = (
            [app for app in installed_apps if app.source_scope.value == norm_scope]
            if norm_scope is not None
            else installed_apps
        )
        has_user = any(app.source_scope == ScopeType.USER for app in installed_apps)
        has_system = any(app.source_scope == ScopeType.SYSTEM for app in installed_apps) or not has_user
        use_stream = on_line is not None or cancel_event is not None

        def _exec_sys(cmd):
            if use_stream:
                return run_cmd_stream(cmd, timeout=1800, env=self._flatpak_env(), on_line=on_line, cancel_event=cancel_event)
            return run_cmd(cmd, timeout=1800, env=self._flatpak_env())

        def _exec_user(cmd):
            if use_stream:
                return self._run_user_flatpak(cmd, timeout=1800, on_line=on_line, cancel_event=cancel_event)
            return self._run_user_flatpak(cmd, timeout=1800)

        results = []
        if targets:
            sys_targets: List[str] = []
            user_targets: List[str] = []
            for t in targets:
                ref = self._disambiguate_ref(t, scoped_apps)
                if norm_scope == ScopeType.USER.value:
                    user_targets.append(ref)
                    continue
                if norm_scope == ScopeType.SYSTEM.value:
                    sys_targets.append(ref)
                    continue
                matching_scopes = {
                    a.source_scope for a in installed_apps if a.package_id in (t, ref)
                }
                if ScopeType.USER in matching_scopes:
                    user_targets.append(ref)
                if ScopeType.SYSTEM in matching_scopes or not matching_scopes:
                    sys_targets.append(ref)
            if sys_targets:
                results.append(_exec_sys(["flatpak", "update", "-y", "--noninteractive", "--system"] + sys_targets))
            if user_targets and not (cancel_event is not None and cancel_event.is_set()):
                results.append(_exec_user(["flatpak", "update", "-y", "--noninteractive", "--user"] + user_targets))
        elif norm_scope == ScopeType.USER.value:
            results.append(_exec_user(["flatpak", "update", "-y", "--noninteractive", "--user"]))
        elif norm_scope == ScopeType.SYSTEM.value:
            results.append(_exec_sys(["flatpak", "update", "-y", "--noninteractive", "--system"]))
        elif is_root():
            if has_system:
                results.append(_exec_sys(["flatpak", "update", "-y", "--noninteractive", "--system"]))
            if has_user and not (cancel_event is not None and cancel_event.is_set()):
                results.append(_exec_user(["flatpak", "update", "-y", "--noninteractive", "--user"]))
        else:
            results.append(_exec_sys(self.build_update_command()))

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

    def get_runtime_owners(self) -> Dict[str, List[str]]:
        """Map Flatpak runtime refs (e.g. 'org.gnome.Platform//46') to sorted app IDs using them."""
        if not self.is_available():
            return {}
        owners_sets: Dict[str, set[str]] = {}
        cols = "--columns=application:f,runtime:f"

        if is_root() and get_user_home() != Path.home():
            queries = [
                (lambda: run_cmd(["flatpak", "list", "--app", "--system", cols], env=self._flatpak_env(), timeout=15)),
                (lambda: self._run_user_flatpak(["flatpak", "list", "--app", "--user", cols], timeout=15)),
            ]
        else:
            queries = [
                (lambda: run_cmd(["flatpak", "list", "--app", cols], env=self._flatpak_env(), timeout=15)),
            ]

        for query in queries:
            try:
                res = query()
                if getattr(res, "returncode", 1) != 0 or not isinstance(getattr(res, "stdout", None), str):
                    continue
                for line in res.stdout.splitlines():
                    parts = line.split("\t")
                    if len(parts) < 2:
                        continue
                    app_id = parts[0].strip()
                    rt_ref = parts[1].strip()
                    if not app_id or not rt_ref:
                        continue
                    rt_parts = rt_ref.split("/")
                    if len(rt_parts) == 3 and rt_parts[0] and rt_parts[2]:
                        norm_rt = f"{rt_parts[0]}//{rt_parts[2]}"
                    else:
                        norm_rt = rt_ref
                    owners_sets.setdefault(norm_rt, set()).add(app_id)
            except Exception:
                continue

        return {rt: sorted(apps) for rt, apps in sorted(owners_sets.items())}

    def _find_runtime_dependents(self, runtime_base_id: str) -> List[str]:
        """Return installed Flatpak app IDs that reference the given runtime ID."""
        try:
            res = run_cmd(
                ["flatpak", "list", "--app", "--columns=application,runtime"],
                env=self._flatpak_env(),
                timeout=15,
            )
            if getattr(res, "returncode", 1) != 0 or not isinstance(getattr(res, "stdout", None), str):
                return []
            dependents: List[str] = []
            for line in res.stdout.splitlines():
                parts = line.split("\t")
                if len(parts) < 2:
                    continue
                app_id = parts[0].strip()
                rt_ref = parts[1].strip()
                if rt_ref and (rt_ref.split("/", 1)[0] == runtime_base_id or runtime_base_id in rt_ref):
                    if app_id and app_id not in dependents:
                        dependents.append(app_id)
            return dependents
        except Exception:
            return []

    def build_removal_plan(self, target: ApplicationRecord, complete: bool = False) -> RemovalPlan:
        installed = self.list_installed()
        scope_installed = [a for a in installed if a.source_scope == target.source_scope]
        ref = self._disambiguate_ref(target.package_id, scope_installed)
        scope_flag = "--user" if target.source_scope == ScopeType.USER else "--system"
        # Do not pass --delete-data: under pkexec, stripped session D-Bus/DISPLAY causes
        # flatpak to abort with "Cannot autolaunch D-Bus without X11 $DISPLAY" (and root
        # would target /root/.var/app). RemovalExecutor cleans ~/.var/app/<app_id> directly.
        native_cmd = ["flatpak", "uninstall", "-y", "--noninteractive", scope_flag, ref]

        cleanup_items: List[CleanupCandidate] = []
        preserved_items = ["Unused runtimes (run 'flatpak uninstall --unused' separately)"]
        safety_warnings: List[str] = []
        permission_reset_id: Optional[str] = None
        app_base_id = target.package_id.split("/", 1)[0]
        is_runtime = is_flatpak_runtime(target)
        if is_runtime:
            dependents = self._find_runtime_dependents(app_base_id)
            if dependents:
                sample = ", ".join(dependents[:5])
                more = f" (+{len(dependents) - 5} more)" if len(dependents) > 5 else ""
                safety_warnings.append(
                    f"Warning: '{ref}' is a Flatpak runtime/extension currently used by: {sample}{more}."
                )
            else:
                safety_warnings.append(
                    f"Warning: '{ref}' is a Flatpak runtime/extension. Removing it may affect apps that depend on it."
                )
        if complete:
            app_base_id = target.package_id.split("/", 1)[0]
            def _norm_ref(pid: str) -> str:
                return pid if "/" in pid else f"{pid}//stable"

            target_norm = _norm_ref(target.package_id)
            matching_base = [a for a in installed if a.package_id.split("/", 1)[0] == app_base_id]
            has_other_install = bool(matching_base) and any(
                not (a.source_scope == target.source_scope and _norm_ref(a.package_id) == target_norm)
                for a in matching_base
            )
            if not is_runtime and matching_base and not has_other_install:
                permission_reset_id = app_base_id

            var_app_dir = get_user_home() / ".var" / "app" / app_base_id
            if var_app_dir.exists():
                if not matching_base:
                    preserved_items.append(
                        f"{var_app_dir} (could not verify whether another branch or scope of '{app_base_id}' is installed)"
                    )
                    safety_warnings.append(
                        f"Preserved Flatpak data directory '{var_app_dir}' because ULUM could not verify installed branches/scopes for '{app_base_id}'."
                    )
                elif has_other_install:
                    preserved_items.append(
                        f"{var_app_dir} (shared with another installed branch or scope of '{app_base_id}')"
                    )
                    safety_warnings.append(
                        f"Preserved shared Flatpak data directory '{var_app_dir}' because another branch or scope of '{app_base_id}' is still installed."
                    )
                else:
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
            packages_to_remove=[ref],
            dependencies_to_remove=[],
            cleanup_items=cleanup_items,
            preserved_items=preserved_items,
            permission_reset_id=permission_reset_id,
            is_safe=True,
            safety_warnings=safety_warnings,
        )

    def execute_native_removal(self, plan: RemovalPlan) -> ExecutionResult:
        if plan.application.source_scope == ScopeType.USER:
            res = self._run_user_flatpak(plan.native_command)
        else:
            res = run_cmd(plan.native_command, require_root=True, env=self._flatpak_env())

        stdout = res.stdout or ""
        stderr = res.stderr or ""
        removed_items = list(plan.packages_to_remove) if res.returncode == 0 else []

        # Reset desktop-user Flatpak permission-store entries during Complete Uninstall
        perm_id = getattr(plan, "permission_reset_id", None)
        if res.returncode == 0 and plan.complete and perm_id:
            try:
                perm_res = self._run_user_flatpak(["flatpak", "permission-reset", perm_id])
                if getattr(perm_res, "returncode", 1) == 0:
                    note = f"Reset Flatpak permissions for {perm_id}"
                    stdout = f"{stdout}\n{note}".strip()
                    removed_items.append(f"flatpak-permissions:{perm_id}")
                else:
                    perm_err = (getattr(perm_res, "stderr", "") or getattr(perm_res, "stdout", "") or "").strip()
                    stderr = f"{stderr}\nWarning: flatpak permission-reset {perm_id} failed: {perm_err}".strip()
            except Exception as e:
                stderr = f"{stderr}\nWarning: flatpak permission-reset {perm_id} error: {e}".strip()

        err_summary = (
            stderr.strip() or stdout.strip() or f"flatpak uninstall failed (exit {res.returncode})"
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

    @staticmethod
    def _is_valid_flatpak_ref(package_id: object) -> bool:
        if not isinstance(package_id, str):
            return False
        if not package_id or package_id != package_id.strip():
            return False
        if (
            package_id.startswith("-")
            or ".." in package_id
            or any(ch.isspace() for ch in package_id)
            or "\x00" in package_id
        ):
            return False
        return True

    @staticmethod
    def _parse_permissions_ini(text: str) -> Dict[str, Any]:
        sections: Dict[str, Dict[str, str]] = {}
        current_section: Optional[str] = None
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or line.startswith(";"):
                continue
            if line.startswith("[") and line.endswith("]"):
                sec_name = line[1:-1].strip()
                if sec_name:
                    current_section = sec_name
                    sections.setdefault(current_section, {})
                continue
            if "=" in line and current_section is not None:
                key, value = line.split("=", 1)
                key = key.strip()
                if key:
                    sections[current_section][key] = value.strip()

        broad: List[str] = []

        def _add_broad(label: str) -> None:
            if label not in broad:
                broad.append(label)

        context = sections.get("Context", {})
        # Map lowercase Context keys to handle minor formatting variations safely
        ctx_lower = {k.lower(): v for k, v in context.items()}

        def _tokens(val: str) -> List[str]:
            return [tok.strip() for tok in val.split(";") if tok.strip()]

        for tok in _tokens(ctx_lower.get("shared", "") or ctx_lower.get("share", "")):
            if not tok.startswith("!") and tok.lower() == "network":
                _add_broad("network")

        for tok in _tokens(ctx_lower.get("sockets", "") or ctx_lower.get("socket", "")):
            if not tok.startswith("!") and tok.lower() == "x11":
                _add_broad("socket=x11")

        for tok in _tokens(ctx_lower.get("devices", "") or ctx_lower.get("device", "")):
            if not tok.startswith("!") and tok.lower() == "all":
                _add_broad("devices=all")

        for tok in _tokens(ctx_lower.get("filesystems", "") or ctx_lower.get("filesystem", "")):
            if tok.startswith("!"):
                continue
            base = tok.split(":", 1)[0].strip().lower()
            if base == "home":
                _add_broad("home")
            elif base == "host":
                _add_broad("host")

        return {"broad": broad, "sections": sections}

    def get_permissions(self, package_id: str, scope: str = "system") -> Dict[str, Any]:
        """Inspect Flatpak sandbox permissions via 'flatpak info --show-permissions'."""
        empty: Dict[str, Any] = {"broad": [], "sections": {}}
        if not self.is_available() or not self._is_valid_flatpak_ref(package_id):
            return empty
        is_user = (scope or "").lower() == "user"
        scope_flag = "--user" if is_user else "--system"
        cmd = ["flatpak", "info", scope_flag, "--show-permissions", package_id]
        try:
            res = (
                self._run_user_flatpak(cmd, timeout=15)
                if is_user
                else run_cmd(cmd, env=self._flatpak_env(), timeout=15)
            )
        except Exception:
            return empty
        if getattr(res, "returncode", 1) != 0:
            return empty
        stdout = getattr(res, "stdout", None)
        if not isinstance(stdout, str) or not stdout.strip():
            return empty
        return self._parse_permissions_ini(stdout)

    def get_active_commit(self, package_id: str, scope: str = "system") -> Optional[str]:
        """Return the active OSTree commit hash for a Flatpak ref, or None."""
        if not self.is_available() or not package_id:
            return None
        is_user = (scope or "").lower() == "user"
        scope_flag = "--user" if is_user else "--system"
        cmd = ["flatpak", "info", "--show-commit", scope_flag, package_id]
        try:
            res = (
                self._run_user_flatpak(cmd, timeout=15)
                if is_user
                else run_cmd(cmd, env=self._flatpak_env(), timeout=15)
            )
        except Exception:
            return None
        if getattr(res, "returncode", 1) != 0:
            return None
        commit = (getattr(res, "stdout", "") or "").strip()
        return commit if _COMMIT_SHA_RE.fullmatch(commit) else None

    def revert_to_commit(self, package_id: str, commit: str, scope: str = "system") -> ExecutionResult:
        """Roll a Flatpak ref back to a validated lowercase hex OSTree commit."""
        if (
            not package_id
            or package_id.startswith("-")
            or ".." in package_id
            or "\x00" in package_id
            or "\n" in package_id
            or "\r" in package_id
        ):
            msg = f"Invalid Flatpak ref: {package_id!r}"
            return ExecutionResult(success=False, exit_code=2, stderr=msg, error_summary=msg)
        if not isinstance(commit, str) or not _COMMIT_SHA_RE.fullmatch(commit):
            msg = f"Invalid Flatpak commit SHA: {commit!r}"
            return ExecutionResult(success=False, exit_code=2, stderr=msg, error_summary=msg)
        is_user = (scope or "").lower() == "user"
        scope_flag = "--user" if is_user else "--system"
        cmd = ["flatpak", "update", "-y", "--noninteractive", scope_flag, f"--commit={commit}", package_id]
        res = (
            self._run_user_flatpak(cmd, timeout=1800)
            if is_user
            else run_cmd(cmd, require_root=True, timeout=1800, env=self._flatpak_env())
        )
        err_summary = (
            (res.stderr or "").strip() or (res.stdout or "").strip() or f"flatpak update --commit failed (exit {res.returncode})"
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

    def get_download_size(self, use_cached: bool = False) -> int:
        """Estimates total download size in bytes for pending updates."""
        if use_cached and self._last_download_size is not None:
            return self._last_download_size
        if not self.is_available():
            return 0
        installed_apps = self.list_installed()
        has_user = any(app.source_scope == ScopeType.USER for app in installed_apps)
        has_system = any(app.source_scope == ScopeType.SYSTEM for app in installed_apps) or not has_user
        scope_flags = (["--system"] if has_system else []) + (["--user"] if has_user else [])

        total_bytes = 0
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
                total_bytes += parse_byte_size(line.strip())
        self._last_download_size = total_bytes
        return total_bytes

    def get_changelog(self, package_id: str, scope: Optional[str] = None) -> str:
        """Fetch Flatpak commit log/release notes via 'flatpak remote-info --log'."""
        if not self.is_available():
            return "Flatpak is not available on this system."
        installed = self.list_installed()
        ref = self._disambiguate_ref(package_id, installed)
        matching = [a for a in installed if a.package_id in (package_id, ref)]
        is_user = (
            (scope or "").lower() == ScopeType.USER.value
            or (bool(matching) and all(a.source_scope == ScopeType.USER for a in matching))
        )
        scope_flag = "--user" if is_user else "--system"

        # Detect origin remote first (defaults to flathub if unavailable)
        origin = "flathub"
        origin_cmd = ["flatpak", "info", scope_flag, "--show-origin", ref]
        origin_res = self._run_user_flatpak(origin_cmd) if is_user else run_cmd(origin_cmd, env=self._flatpak_env())
        if getattr(origin_res, "returncode", 1) == 0 and (getattr(origin_res, "stdout", "") or "").strip():
            origin = origin_res.stdout.strip().splitlines()[0].strip()

        cmd = ["flatpak", "remote-info", scope_flag, "--log", origin, ref]
        res = self._run_user_flatpak(cmd, timeout=25) if is_user else run_cmd(cmd, env=self._flatpak_env(), timeout=25)
        if getattr(res, "returncode", 1) == 0 and (res.stdout or "").strip():
            return res.stdout.strip()
        err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
        return err or f"No changelog/log available for Flatpak '{ref}'."
