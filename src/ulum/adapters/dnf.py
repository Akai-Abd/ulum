"""Fedora DNF5 / DNF package manager adapter."""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Set, Tuple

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

_KNOWN_RPM_ARCHES = frozenset({
    "x86_64",
    "i686",
    "i386",
    "i586",
    "aarch64",
    "armv7hl",
    "noarch",
    "ppc64le",
    "s390x",
    "riscv64",
    "src",
})

_DNF_UPDATE_PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_DNF_EVR_RE = re.compile(r"^(?:\d+:)?[A-Za-z0-9._+~^-]+$")
_DNF_REPO_RE = re.compile(r"^[@A-Za-z0-9._:-]+$")
_RPM_NEVRA_SPLIT_RE = re.compile(r"^(.+)-(?:\d+:)?[^-]+-[^-]+$")
_SKIP_CHECK_UPDATE_PREFIXES = (
    "last metadata expiration check",
    "updating and loading repositories",
    "repositories loaded",
    "loaded plugins",
    "no matches",
    "security:",
    "error:",
    "warning:",
)
_SKIP_CHECK_UPDATE_HEADERS = frozenset({
    ("name", "version", "repository"),
    ("package", "version", "repository"),
})
_SKIP_ADVISORY_PREFIXES = (
    "last metadata expiration check",
    "updating and loading repositories",
    "repositories loaded",
    "loaded plugins",
    "updateinfo list done",
    "advisories",
    "name ",
    "id ",
)


def _split_pkg_arch(pkg_token: str) -> Tuple[str, Optional[str]]:
    if "." in pkg_token:
        base, suffix = pkg_token.rsplit(".", 1)
        if base and suffix in _KNOWN_RPM_ARCHES:
            return base, suffix
    return pkg_token, None


def _extract_rpm_name_and_arch(nevra: str) -> Tuple[Optional[str], Optional[str]]:
    token = nevra.strip()
    if not token:
        return None, None
    arch: Optional[str] = None
    if "." in token:
        stem, maybe_arch = token.rsplit(".", 1)
        if maybe_arch in _KNOWN_RPM_ARCHES:
            token = stem
            arch = maybe_arch
    match = _RPM_NEVRA_SPLIT_RE.match(token)
    if match:
        return match.group(1), arch
    return token, arch


def parse_dnf_check_update(stdout: str) -> List[Dict[str, str]]:
    """Parse 'dnf5 check-update' or 'dnf check-update' output into update dicts."""
    if not stdout:
        return []

    updates: List[Dict[str, str]] = []
    seen: Set[str] = set()

    for raw_line in stdout.splitlines():
        if not raw_line.strip():
            continue
        # Indented lines are obsoleted packages or repository progress output.
        if raw_line[0].isspace():
            continue

        stripped = raw_line.strip()
        lower = stripped.lower()

        if lower.startswith("obsoleting packages"):
            break
        if any(lower.startswith(prefix) for prefix in _SKIP_CHECK_UPDATE_PREFIXES):
            continue
        if "|" in stripped or stripped.endswith(":"):
            continue

        parts = stripped.split()
        if len(parts) != 3:
            continue
        if (parts[0].lower(), parts[1].lower(), parts[2].lower()) in _SKIP_CHECK_UPDATE_HEADERS:
            continue

        pkg_token, version, repo = parts
        if (
            not _DNF_UPDATE_PKG_RE.match(pkg_token)
            or not _DNF_EVR_RE.match(version)
            or not _DNF_REPO_RE.match(repo)
        ):
            continue
        if pkg_token in seen:
            continue
        seen.add(pkg_token)

        base_name, _ = _split_pkg_arch(pkg_token)
        updates.append(
            {
                "package_id": pkg_token,
                "base_name": base_name,
                "available_version": version,
                "repo": repo,
            }
        )

    return updates


def parse_dnf_security_advisories(stdout: str) -> Set[str]:
    """Parse DNF5 'advisory list --updates --security' or DNF4 'updateinfo list --security'."""
    if not stdout:
        return set()

    security_pkgs: Set[str] = set()
    for raw_line in stdout.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if any(lower.startswith(prefix) for prefix in _SKIP_ADVISORY_PREFIXES):
            continue

        parts = stripped.split()
        nevra: Optional[str] = None
        if len(parts) >= 4 and parts[1].lower() == "security":
            # DNF5 format: <advisory-id> security <severity> <nevra> <issued...>
            nevra = parts[3]
        elif len(parts) >= 3 and "sec" in parts[1].lower():
            # DNF4 format: <advisory-id> <severity>/Sec. <nevra>
            nevra = parts[2]

        if not nevra:
            continue
        name, arch = _extract_rpm_name_and_arch(nevra)
        if name:
            security_pkgs.add(name)
            if arch:
                security_pkgs.add(f"{name}.{arch}")

    return security_pkgs


class DnfAdapter(BaseAdapter):
    """Adapter supporting Fedora DNF5 (preferred on Fedora 41+) with DNF4 fallback."""

    def __init__(self, binary: Optional[str] = None) -> None:
        self._explicit_binary = binary

    @property
    def name(self) -> str:
        return "dnf"

    def _get_binary(self) -> Optional[str]:
        if self._explicit_binary:
            return self._explicit_binary
        if command_exists("dnf5"):
            return "dnf5"
        if command_exists("dnf"):
            return "dnf"
        return None

    def is_available(self) -> bool:
        return self._get_binary() is not None

    def list_installed(self) -> List[ApplicationRecord]:
        if not self.is_available():
            return []

        c_env = {"LC_ALL": "C.UTF-8"}
        if command_exists("rpm"):
            res = run_cmd(
                ["rpm", "-qa", "--qf", "%{NAME}\t%{EVR}\t%{ARCH}\n"],
                env=c_env,
                timeout=30,
            )
            if res.returncode != 0:
                return []

            apps: List[ApplicationRecord] = []
            for line in (res.stdout or "").splitlines():
                parts = line.strip().split("\t")
                if len(parts) < 3:
                    continue
                pkg_name, version, arch = parts[0].strip(), parts[1].strip(), parts[2].strip()
                if not pkg_name or pkg_name == "gpg-pubkey" or arch == "(none)":
                    continue
                package_id = f"{pkg_name}.{arch}" if arch else pkg_name
                apps.append(
                    ApplicationRecord(
                        source=SourceType.DNF,
                        source_scope=ScopeType.SYSTEM,
                        package_id=package_id,
                        display_name=pkg_name,
                        installed_version=version,
                        install_location="/usr",
                    )
                )
            return apps

        binary = self._get_binary()
        if not binary:
            return []
        list_cmd = [binary, "list", "--installed"] if binary == "dnf5" else [binary, "list", "installed"]
        res = run_cmd(list_cmd, env=c_env, timeout=30)
        if res.returncode != 0:
            return []

        apps = []
        for raw_line in (res.stdout or "").splitlines():
            stripped = raw_line.strip()
            lower = stripped.lower()
            if (
                not stripped
                or lower.startswith("installed packages")
                or any(lower.startswith(p) for p in _SKIP_CHECK_UPDATE_PREFIXES)
            ):
                continue
            parts = stripped.split()
            if len(parts) < 2 or not _DNF_UPDATE_PKG_RE.match(parts[0]):
                continue
            base_name, _ = _split_pkg_arch(parts[0])
            apps.append(
                ApplicationRecord(
                    source=SourceType.DNF,
                    source_scope=ScopeType.SYSTEM,
                    package_id=parts[0],
                    display_name=base_name,
                    installed_version=parts[1],
                    install_location="/usr",
                )
            )
        return apps

    def _get_security_packages(self, binary: str) -> Set[str]:
        cmd = (
            [binary, "advisory", "list", "--updates", "--security"]
            if binary == "dnf5"
            else [binary, "updateinfo", "list", "--security", "--available"]
        )
        try:
            res = run_cmd(cmd, env={"LC_ALL": "C.UTF-8"}, timeout=30)
            if res.returncode == 0 and res.stdout:
                return parse_dnf_security_advisories(res.stdout)
        except Exception as exc:
            logger.debug("Failed querying DNF security advisories via %s: %s", binary, exc)
        return set()

    def check_updates(
        self,
        refresh: bool = False,
        installed_apps: Optional[Dict[str, ApplicationRecord]] = None,
    ) -> List[UpdateRecord]:
        binary = self._get_binary()
        if not binary:
            return []

        cmd = [binary, "check-update"]
        if refresh:
            cmd.append("--refresh")

        res = run_cmd(cmd, env={"LC_ALL": "C.UTF-8"}, timeout=120)
        if res.returncode == 0:
            return []
        if res.returncode != 100:
            detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"exit {res.returncode}"
            raise RuntimeError(f"{binary} check-update failed (exit {res.returncode}): {detail}")

        parsed_updates = parse_dnf_check_update(res.stdout or "")
        if not parsed_updates:
            return []

        security_pkgs = self._get_security_packages(binary)
        if installed_apps is not None:
            installed_map = installed_apps
        else:
            installed_map = {app.package_id: app for app in self.list_installed()}

        updates: List[UpdateRecord] = []
        for entry in parsed_updates:
            pkg_id = entry["package_id"]
            base_name = entry["base_name"]
            app = installed_map.get(pkg_id) or installed_map.get(base_name)
            if app is None:
                app = ApplicationRecord(
                    source=SourceType.DNF,
                    source_scope=ScopeType.SYSTEM,
                    package_id=pkg_id,
                    display_name=base_name,
                    installed_version="unknown",
                    install_location="/usr",
                )
            is_sec = pkg_id in security_pkgs or base_name in security_pkgs
            urgency = UrgencyLevel.SECURITY.value if is_sec else UrgencyLevel.UNKNOWN.value
            updates.append(
                UpdateRecord(
                    application=app,
                    available_version=entry["available_version"],
                    details=f"repo: {entry['repo']}",
                    urgency=urgency,
                )
            )
        return updates

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        binary = self._get_binary() or "dnf"
        if targets:
            return [binary, "upgrade", "-y"] + list(targets)
        return [binary, "upgrade", "-y"]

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
            (res.stderr or "").strip() or (res.stdout or "").strip() or f"DNF upgrade failed (exit {res.returncode})"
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

    @staticmethod
    def _parse_rpm_provides(stdout: str, max_caps: int = 64) -> List[str]:
        caps: List[str] = []
        seen: Set[str] = set()
        for raw_line in stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            cap = line.split("=", 1)[0].strip()
            if not cap or cap.startswith(("config(", "/")) or cap in seen:
                continue
            seen.add(cap)
            caps.append(cap)
            if len(caps) >= max_caps:
                break
        return caps

    @staticmethod
    def _parse_whatrequires(stdout: str, package_id: str) -> List[str]:
        base_name, _ = _split_pkg_arch(package_id)
        self_prefix = f"{base_name}-"
        rdeps: List[str] = []
        seen: Set[str] = set()
        for raw_line in stdout.splitlines():
            item = raw_line.strip()
            if not item:
                continue
            lower = item.lower()
            if (
                lower.startswith("no package requires")
                or any(lower.startswith(prefix) for prefix in _SKIP_CHECK_UPDATE_PREFIXES)
                or "|" in item
                or item.endswith(":")
            ):
                continue
            if item in (package_id, base_name):
                continue
            if item.startswith(self_prefix) and len(item) > len(self_prefix) and item[len(self_prefix)].isdigit():
                continue
            if item not in seen:
                seen.add(item)
                rdeps.append(item)
        return rdeps

    def _query_reverse_dependencies(self, package_id: str) -> List[str]:
        base_name, _ = _split_pkg_arch(package_id)
        c_env = {"LC_ALL": "C.UTF-8"}
        binary = self._get_binary()

        if binary:
            try:
                res = run_cmd(
                    [binary, "repoquery", "--installed", "--whatrequires", "--", base_name],
                    env=c_env,
                    timeout=20,
                )
                if res.returncode == 0:
                    return self._parse_whatrequires(res.stdout or "", package_id)
            except Exception as exc:
                logger.debug("repoquery --whatrequires failed for %s: %s", base_name, exc)

        if not command_exists("rpm"):
            return []

        caps: List[str] = [base_name]
        try:
            prov_res = run_cmd(["rpm", "-q", "--provides", "--", package_id], env=c_env, timeout=15)
            if prov_res.returncode == 0 and prov_res.stdout:
                for cap in self._parse_rpm_provides(prov_res.stdout):
                    if cap not in caps:
                        caps.append(cap)
        except Exception as exc:
            logger.debug("rpm -q --provides failed for %s: %s", package_id, exc)

        try:
            rdep_res = run_cmd(["rpm", "-q", "--whatrequires", "--", *caps], env=c_env, timeout=15)
            # rpm exits non-zero if any single queried capability has no dependents,
            # while still printing valid dependents for the other capabilities on stdout.
            if rdep_res.stdout:
                return self._parse_whatrequires(rdep_res.stdout, package_id)
        except Exception as exc:
            logger.debug("rpm -q --whatrequires failed for %s: %s", base_name, exc)
        return []

    def build_removal_plan(self, target: ApplicationRecord, complete: bool = False) -> RemovalPlan:
        binary = self._get_binary() or "dnf"
        native_cmd = [binary, "remove", "-y", target.package_id]
        safety_warnings: List[str] = []
        has_critical_rdeps = False

        rdeps = self._query_reverse_dependencies(target.package_id)
        if rdeps:
            has_critical_rdeps = True
            safety_warnings.append(
                f"Warning: {len(rdeps)} installed package(s) require {target.package_id}: {', '.join(rdeps[:5])}"
            )

        cleanup_items: List[CleanupCandidate] = []
        if complete:
            base_name, _ = _split_pkg_arch(target.package_id)
            if (
                not base_name
                or base_name.startswith(("-", "."))
                or "/" in base_name
                or "\\" in base_name
                or ".." in base_name
                or "\x00" in base_name
            ):
                raise ValueError(f"Invalid DNF package ID for complete cleanup: {target.package_id!r}")
            home = get_user_home()
            user_candidates = [
                (home / ".config" / base_name, "config"),
                (home / ".cache" / base_name, "cache"),
                (home / ".local" / "share" / base_name, "data"),
                (home / ".local" / "state" / base_name, "state"),
            ]
            for path, ctype in user_candidates:
                if path.exists():
                    cleanup_items.append(
                        CleanupCandidate(
                            path=path,
                            candidate_type=ctype,
                            evidence=f"Directory matches package name '{base_name}'",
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
            is_safe=(not has_critical_rdeps and len(safety_warnings) == 0),
        )

    def execute_native_removal(self, plan: RemovalPlan) -> ExecutionResult:
        res = run_cmd(plan.native_command, require_root=True, env={"LC_ALL": "C.UTF-8"})
        stdout = res.stdout or ""
        stderr = res.stderr or ""
        removed_items = list(plan.packages_to_remove) if res.returncode == 0 else []
        err_summary = (
            stderr.strip() or stdout.strip() or f"DNF removal failed (exit {res.returncode})"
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
        deps: List[str] = []
        if command_exists("rpm"):
            res_dep = run_cmd(
                ["rpm", "-q", "--requires", "--", package_id],
                env={"LC_ALL": "C.UTF-8"},
                timeout=15,
            )
            if res_dep.returncode == 0 and res_dep.stdout:
                deps = [line.strip() for line in res_dep.stdout.splitlines() if line.strip()]
        rdeps = self._query_reverse_dependencies(package_id)
        return {"depends": deps, "rdepends": rdeps}

    def verify_state(self, package_id: str) -> bool:
        c_env = {"LC_ALL": "C.UTF-8"}
        if command_exists("rpm"):
            res = run_cmd(["rpm", "-q", "--", package_id], env=c_env, timeout=10)
            return res.returncode == 0
        binary = self._get_binary()
        if not binary:
            return False
        cmd = (
            [binary, "list", "--installed", "--", package_id]
            if binary == "dnf5"
            else [binary, "list", "installed", "--", package_id]
        )
        res = run_cmd(cmd, env=c_env, timeout=15)
        return res.returncode == 0

    def get_changelog(self, package_id: str) -> str:
        """Fetch RPM changelog text for an installed package."""
        if not command_exists("rpm"):
            return "RPM is not available on this system."
        res = run_cmd(
            ["rpm", "-q", "--changelog", "--", package_id],
            env={"LC_ALL": "C.UTF-8"},
            timeout=20,
        )
        if res.returncode == 0 and (res.stdout or "").strip():
            return res.stdout.strip()
        err = (res.stderr or res.stdout or "").strip()
        return err or f"No changelog available for '{package_id}'."
