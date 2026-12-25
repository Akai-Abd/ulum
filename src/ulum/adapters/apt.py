import re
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
    UrgencyLevel,
)
from ulum.utils.fs import parse_byte_size
from ulum.utils.process import command_exists, run_cmd, run_cmd_stream

_RDEPENDS_HARD_FLAGS = (
    "--installed",
    "--no-recommends",
    "--no-suggests",
    "--no-conflicts",
    "--no-breaks",
    "--no-replaces",
    "--no-enhances",
)

def parse_apt_upgradable_line(line: str) -> Optional[dict]:
    """Parse a single line from 'apt list --upgradable' for version and security origin pocket."""
    line = line.strip()
    if not line or line.startswith("Listing") or "[" not in line:
        return None
    try:
        parts = line.split()
        if len(parts) < 4:
            return None
        pkg_and_origin = parts[0]
        avail_ver = parts[1]
        arch = parts[2]

        if "/" not in pkg_and_origin:
            return None
        pkg_id, origin = pkg_and_origin.split("/", 1)

        origins = origin.split(",")
        is_security = any(
            orig.strip().lower().endswith("-security") or orig.strip().lower() == "security"
            for orig in origins
        )
        urgency = "Security" if is_security else "Unknown"

        cur_ver = "unknown"
        if "from:" in line:
            from_part = line.split("from:", 1)[1]
            cur_ver = from_part.rstrip("]").strip()

        return {
            "package_id": pkg_id,
            "origin": origin,
            "available_version": avail_ver,
            "arch": arch,
            "current_version": cur_ver,
            "urgency": urgency,
        }
    except Exception:
        return None

_DEFERRED_HEADERS = {
    "The following upgrades have been deferred due to phasing:": (
        "phased",
        "Deferred due to Ubuntu phasing",
    ),
    "The following packages have been kept back:": (
        "kept_back",
        "Held back by dependency changes",
    ),
}


def parse_apt_deferred_updates(stdout: str) -> List[Dict[str, str]]:
    """Parse APT phasing and kept-back package blocks from 'apt-get -s dist-upgrade'."""
    if not stdout:
        return []

    results: List[Dict[str, str]] = []
    seen: set[str] = set()
    current_status: Optional[str] = None
    current_note: str = ""

    for raw_line in stdout.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            current_status = None
            current_note = ""
            continue

        if stripped in _DEFERRED_HEADERS:
            current_status, current_note = _DEFERRED_HEADERS[stripped]
            continue

        if current_status is not None:
            if raw_line[0].isspace():
                for token in stripped.split():
                    pkg_id = token.rstrip(",").strip()
                    if pkg_id and pkg_id not in seen:
                        seen.add(pkg_id)
                        results.append(
                            {
                                "package_id": pkg_id,
                                "status": current_status,
                                "note": current_note,
                            }
                        )
            else:
                current_status = None
                current_note = ""

    return results


def _is_security_version(version) -> bool:
    """Return True if a python3-apt Version originates from a security pocket."""
    for origin in getattr(version, "origins", None) or ():
        archive = str(getattr(origin, "archive", "") or "").strip()
        label = str(getattr(origin, "label", "") or "").strip()
        if archive.endswith("-security") or "security" in archive.lower() or "security" in label.lower():
            return True
    return False


def _extract_phasing_note(candidate) -> str:
    """Read Phased-Update-Percentage from a python3-apt candidate record when present."""
    fallback = "Deferred due to Ubuntu phasing"
    try:
        record = getattr(candidate, "record", None)
        if record is not None and hasattr(record, "get"):
            raw_pct = record.get("Phased-Update-Percentage")
            if raw_pct is not None:
                pct_str = str(raw_pct).strip().rstrip("%")
                if pct_str.isdigit():
                    return f"phased {pct_str}%"
    except Exception:
        pass
    return fallback


class AptAdapter(BaseAdapter):
    def __init__(self, use_python_apt: bool = False):
        self._last_download_size: Optional[int] = None
        self.use_python_apt = bool(use_python_apt)
        self.last_notice: Optional[str] = None

    def _open_python_apt_cache(self):
        try:
            import apt
            return apt.Cache()
        except Exception as exc:
            from ulum.utils.logging import logger
            logger.debug("python3-apt unavailable or failed to open cache; falling back to CLI: %s", exc)
            return None

    def _list_installed_python_apt(self) -> Optional[List[ApplicationRecord]]:
        cache = self._open_python_apt_cache()
        if cache is None:
            return None
        try:
            apps: List[ApplicationRecord] = []
            for pkg in cache:
                if not getattr(pkg, "is_installed", False):
                    continue
                installed = getattr(pkg, "installed", None)
                version = getattr(installed, "version", None) if installed is not None else None
                pkg_name = str(getattr(pkg, "name", "") or "").strip()
                if not pkg_name or not version:
                    continue
                arch_attr = getattr(pkg, "architecture", None)
                try:
                    pkg_arch = arch_attr() if callable(arch_attr) else arch_attr
                except Exception:
                    pkg_arch = None
                apps.append(
                    ApplicationRecord(
                        source=SourceType.APT,
                        source_scope=ScopeType.SYSTEM,
                        package_id=pkg_name,
                        display_name=pkg_name,
                        installed_version=str(version),
                        install_location="/usr",
                        arch=str(pkg_arch) if pkg_arch else None,
                    )
                )
            return apps
        except Exception as exc:
            from ulum.utils.logging import logger
            logger.debug("python3-apt list_installed failed; falling back to CLI: %s", exc)
            return None
        finally:
            close_fn = getattr(cache, "close", None)
            if callable(close_fn):
                close_fn()

    def _check_updates_python_apt(
        self,
        installed_apps: Optional[Dict[str, ApplicationRecord]] = None,
    ) -> Optional[List[UpdateRecord]]:
        cache = self._open_python_apt_cache()
        if cache is None:
            return None
        try:
            simulated_upgrade = False
            upgrade_fn = getattr(cache, "upgrade", None)
            if callable(upgrade_fn):
                try:
                    upgrade_fn(dist_upgrade=True)
                    simulated_upgrade = True
                except TypeError:
                    try:
                        upgrade_fn(True)
                        simulated_upgrade = True
                    except Exception:
                        simulated_upgrade = False
                except Exception as exc:
                    from ulum.utils.logging import logger
                    logger.debug("python3-apt upgrade(dist_upgrade=True) simulation skipped: %s", exc)
                    simulated_upgrade = False

            updates: List[UpdateRecord] = []
            total_dl_bytes = 0
            installed_map = installed_apps or {}
            for pkg in cache:
                if not (getattr(pkg, "is_installed", False) and getattr(pkg, "is_upgradable", False)):
                    continue
                pkg_name = str(getattr(pkg, "name", "") or "").strip()
                candidate = getattr(pkg, "candidate", None)
                if not pkg_name or candidate is None:
                    continue
                installed = getattr(pkg, "installed", None)
                cur_ver = str(getattr(installed, "version", None) or "unknown")
                avail_ver = str(getattr(candidate, "version", None) or "unknown")
                urgency = UrgencyLevel.SECURITY.value if _is_security_version(candidate) else UrgencyLevel.UNKNOWN.value
                raw_size = getattr(candidate, "size", None)
                dl_bytes = raw_size if isinstance(raw_size, int) and raw_size >= 0 else 0
                # apt_pkg.DepCache.phasing_applied() returns False when deferred due to phasing.
                is_phased = getattr(pkg, "phasing_applied", True) is False
                is_kept_back = (
                    not is_phased
                    and simulated_upgrade
                    and not (getattr(pkg, "marked_upgrade", False) or getattr(pkg, "marked_install", False))
                )
                if is_phased:
                    update_status = "phased"
                    deferral_note = _extract_phasing_note(candidate)
                elif is_kept_back:
                    update_status = "kept_back"
                    deferral_note = "Held back by dependency changes"
                else:
                    update_status = "available"
                    deferral_note = None
                    # Match apt-get -s dist-upgrade 'Need to get', which excludes deferred updates.
                    total_dl_bytes += dl_bytes
                fullname = str(getattr(pkg, "fullname", "") or "").strip()
                arch_attr = getattr(pkg, "architecture", None)
                try:
                    pkg_arch = arch_attr() if callable(arch_attr) else arch_attr
                except Exception:
                    pkg_arch = None
                app = (
                    installed_map.get(pkg_name)
                    or (installed_map.get(fullname) if fullname else None)
                    or ApplicationRecord(
                        source=SourceType.APT,
                        source_scope=ScopeType.SYSTEM,
                        package_id=pkg_name,
                        display_name=pkg_name,
                        installed_version=cur_ver,
                        install_location="/usr",
                        arch=str(pkg_arch) if pkg_arch else None,
                    )
                )
                updates.append(
                    UpdateRecord(
                        application=app,
                        available_version=avail_ver,
                        urgency=urgency,
                        download_size_bytes=dl_bytes or None,
                        update_status=update_status,
                        deferral_note=deferral_note,
                    )
                )
            self._last_download_size = total_dl_bytes
            return updates
        except Exception as exc:
            from ulum.utils.logging import logger
            logger.debug("python3-apt check_updates failed; falling back to CLI: %s", exc)
            return None
        finally:
            close_fn = getattr(cache, "close", None)
            if callable(close_fn):
                close_fn()

    @property
    def name(self) -> str:
        return "apt"

    def is_available(self) -> bool:
        return command_exists("apt-get") and command_exists("dpkg-query")

    def list_installed(self) -> List[ApplicationRecord]:
        if not self.is_available():
            return []
        if self.use_python_apt:
            pyapt_apps = self._list_installed_python_apt()
            if pyapt_apps is not None:
                return pyapt_apps
        res = run_cmd(
            ["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\t${Status}\n"],
            env={"LC_ALL": "C.UTF-8"},
        )
        if res.returncode != 0:
            return []

        apps: List[ApplicationRecord] = []
        for line in res.stdout.splitlines():
            parts = line.strip().split("\t")
            if len(parts) >= 3 and parts[2] == "install ok installed":
                pkg_name, version = parts[0], parts[1]
                apps.append(
                    ApplicationRecord(
                        source=SourceType.APT,
                        source_scope=ScopeType.SYSTEM,
                        package_id=pkg_name,
                        display_name=pkg_name,
                        installed_version=version,
                        install_location="/usr",
                    )
                )
        return apps

    @staticmethod
    def lookup_phasing_notes(package_ids: Sequence[str]) -> Dict[str, str]:
        """Batch-query apt-cache policy for multiple packages' phasing percentages."""
        fallback = "Deferred due to Ubuntu phasing"
        notes: Dict[str, str] = {pkg: fallback for pkg in package_ids}
        unique = list(dict.fromkeys(p for p in package_ids if p))
        if not unique:
            return notes
        try:
            res = run_cmd(
                ["apt-cache", "policy", *unique],
                env={"LC_ALL": "C.UTF-8"},
                timeout=15,
            )
            if getattr(res, "returncode", 1) == 0 and getattr(res, "stdout", None):
                current_pkg: Optional[str] = None
                for raw_line in res.stdout.splitlines():
                    if raw_line and not raw_line[0].isspace() and raw_line.rstrip().endswith(":"):
                        current_pkg = raw_line.strip().rstrip(":")
                        continue
                    if current_pkg:
                        match = re.search(r"phased\s+(\d+%)", raw_line, re.IGNORECASE)
                        if match:
                            notes[current_pkg] = f"phased {match.group(1)}"
        except Exception:
            pass
        return notes

    @staticmethod
    def lookup_phasing_note(package_id: str) -> str:
        """Query apt-cache policy for a package's phasing percentage, with safe fallback."""
        return AptAdapter.lookup_phasing_notes([package_id]).get(
            package_id, "Deferred due to Ubuntu phasing"
        )

    def check_updates(
        self,
        refresh: bool = False,
        installed_apps: Optional[Dict[str, ApplicationRecord]] = None,
        allow_root_refresh: bool = True,
    ) -> List[UpdateRecord]:
        self.last_notice = None
        if not self.is_available():
            return []
        c_env = {"LC_ALL": "C.UTF-8"}
        if refresh:
            if not allow_root_refresh:
                self.last_notice = "Skipped apt-get update in unattended mode (no non-interactive root)."
            else:
                ref_res = run_cmd(["apt-get", "update"], require_root=True, env=c_env)
                if ref_res.returncode != 0:
                    from ulum.utils.logging import logger
                    detail = (ref_res.stderr or "").strip() or f"exit {ref_res.returncode}"
                    self.last_notice = f"apt-get update returned exit {ref_res.returncode}: {detail}"
                    logger.warning("apt-get update returned exit %d: %s", ref_res.returncode, detail)

        if self.use_python_apt:
            pyapt_updates = self._check_updates_python_apt(installed_apps=installed_apps)
            if pyapt_updates is not None:
                return pyapt_updates

        # Parse upgradable origins for security tagging and candidate versions
        security_map: Dict[str, str] = {}
        candidate_versions: Dict[str, str] = {}
        current_versions: Dict[str, str] = {}
        upgradable_res = run_cmd(["apt", "list", "--upgradable"], env=c_env)
        if upgradable_res.returncode == 0:
            for line in upgradable_res.stdout.splitlines():
                parsed = parse_apt_upgradable_line(line)
                if parsed:
                    pkg_base = parsed["package_id"]
                    urg = parsed["urgency"]
                    if security_map.get(pkg_base) != "Security":
                        security_map[pkg_base] = urg
                    candidate_versions[pkg_base] = parsed["available_version"]
                    current_versions[pkg_base] = parsed["current_version"]
                    if parsed.get("arch"):
                        qualified = f"{pkg_base}:{parsed['arch']}"
                        security_map[qualified] = urg
                        candidate_versions[qualified] = parsed["available_version"]
                        current_versions[qualified] = parsed["current_version"]

        res = run_cmd(["apt-get", "-s", "dist-upgrade"], env=c_env)
        if res.returncode != 0:
            raise RuntimeError((res.stderr or "").strip() or f"apt-get -s dist-upgrade failed (exit {res.returncode})")

        # Capture download size from the same simulation output to avoid running apt-get -s twice
        size_match = re.search(r"Need to get\s+[\d.,]+\s*[kKMGT]?B", res.stdout, re.IGNORECASE)
        self._last_download_size = parse_byte_size(size_match.group(0)) if size_match else 0

        # Inst package [current_version] (new_version arch)
        pattern = re.compile(r"^Inst\s+([^\s]+)(?:\s+\[([^\]]+)\])?\s+\((?:([^,\s]+))")
        matches = []
        for line in res.stdout.splitlines():
            m = pattern.match(line.strip())
            if m:
                matches.append(m)

        deferred_raw = parse_apt_deferred_updates(res.stdout)

        if not matches and not deferred_raw:
            return []

        if installed_apps is not None:
            installed_map = installed_apps
        else:
            installed_map = {app.package_id: app for app in self.list_installed()}

        updates: List[UpdateRecord] = []
        actionable_ids: set[str] = set()
        for m in matches:
            pkg_id = m.group(1)
            actionable_ids.add(pkg_id)
            cur_ver = m.group(2) or (installed_map[pkg_id].installed_version if pkg_id in installed_map else "unknown")
            new_ver = m.group(3) or "unknown"
            urgency = security_map.get(pkg_id) or security_map.get(pkg_id.split(":", 1)[0], "Unknown")
            app = installed_map.get(
                pkg_id,
                ApplicationRecord(
                    source=SourceType.APT,
                    source_scope=ScopeType.SYSTEM,
                    package_id=pkg_id,
                    display_name=pkg_id,
                    installed_version=cur_ver,
                ),
            )
            updates.append(UpdateRecord(application=app, available_version=new_ver, urgency=urgency))

        phased_ids = [
            item["package_id"]
            for item in deferred_raw
            if item["package_id"] not in actionable_ids and item["status"] == "phased"
        ]
        phasing_notes = self.lookup_phasing_notes(phased_ids) if phased_ids else {}

        for item in deferred_raw:
            pkg_id = item["package_id"]
            if pkg_id in actionable_ids:
                continue
            status = item["status"]
            note = phasing_notes.get(pkg_id, item["note"]) if status == "phased" else item["note"]
            base_pkg = pkg_id.split(":", 1)[0]
            cur_ver = current_versions.get(pkg_id) or current_versions.get(base_pkg) or "unknown"
            avail_ver = candidate_versions.get(pkg_id) or candidate_versions.get(base_pkg) or ""
            urgency = security_map.get(pkg_id) or security_map.get(base_pkg, "Unknown")
            app = installed_map.get(
                pkg_id,
                ApplicationRecord(
                    source=SourceType.APT,
                    source_scope=ScopeType.SYSTEM,
                    package_id=pkg_id,
                    display_name=pkg_id,
                    installed_version=cur_ver,
                ),
            )
            updates.append(
                UpdateRecord(
                    application=app,
                    available_version=avail_ver,
                    urgency=urgency,
                    update_status=status,
                    deferral_note=note,
                )
            )
        return updates

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        dpkg_opts = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]
        if targets:
            # Allow new dependencies (e.g. kernel images pulled in by security meta-packages)
            return ["apt-get", "install", "-y"] + dpkg_opts + list(targets)
        return ["apt-get", "dist-upgrade", "-y"] + dpkg_opts

    def _get_native_arch(self) -> Optional[str]:
        try:
            res = run_cmd(["dpkg", "--print-architecture"], env={"LC_ALL": "C.UTF-8"}, timeout=10)
        except Exception as exc:
            from ulum.utils.logging import logger
            logger.debug("dpkg --print-architecture failed: %s", exc)
            return None
        if getattr(res, "returncode", 1) != 0:
            return None
        arch = (getattr(res, "stdout", "") or "").strip()
        if not arch or any(ch.isspace() for ch in arch) or ":" in arch:
            return None
        return arch

    def get_auto_installed_packages(self, targets: Sequence[str]) -> List[str]:
        """Return target package names that are currently marked auto-installed."""
        if not targets:
            return []
        try:
            res = run_cmd(["apt-mark", "showauto"], env={"LC_ALL": "C.UTF-8"}, timeout=15)
        except Exception as exc:
            from ulum.utils.logging import logger
            logger.debug("apt-mark showauto failed: %s", exc)
            return []
        if getattr(res, "returncode", 1) != 0:
            return []
        auto_set = {line.strip() for line in (res.stdout or "").splitlines() if line.strip()}
        if not auto_set:
            return []
        native_arch = self._get_native_arch()
        matched: List[str] = []
        for target in targets:
            if not target or target in matched:
                continue
            is_auto = target in auto_set
            if not is_auto and native_arch:
                if ":" in target:
                    base, arch = target.split(":", 1)
                    is_auto = arch == native_arch and base in auto_set
                else:
                    is_auto = f"{target}:{native_arch}" in auto_set
            if is_auto:
                matched.append(target)
        return matched

    def execute_update(
        self,
        targets: Optional[Sequence[str]] = None,
        on_line=None,
        cancel_event=None,
    ) -> ExecutionResult:
        use_stream = on_line is not None or cancel_event is not None
        if targets is None:
            ref_env = {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"}
            if use_stream:
                if on_line:
                    on_line("[APT] Refreshing package lists (apt-get update)...")
                ref_res = run_cmd_stream(
                    ["apt-get", "update"],
                    require_root=True,
                    env=ref_env,
                    on_line=on_line,
                    cancel_event=cancel_event,
                )
            else:
                ref_res = run_cmd(["apt-get", "update"], require_root=True, env=ref_env)
            if cancel_event is not None and cancel_event.is_set():
                return ExecutionResult(success=False, exit_code=130, stdout=ref_res.stdout, stderr="Operation cancelled by user.", error_summary="Operation cancelled by user.")
            if ref_res.returncode != 0:
                from ulum.utils.logging import logger
                detail = (ref_res.stderr or "").strip() or (ref_res.stdout or "").strip() or f"exit {ref_res.returncode}"
                err_msg = f"Failed to refresh APT package lists (apt-get update exited {ref_res.returncode}): {detail}"
                logger.warning("%s", err_msg)
                if on_line:
                    on_line(f"[APT] {err_msg}")
                return ExecutionResult(
                    success=False,
                    exit_code=ref_res.returncode,
                    stdout=ref_res.stdout or "",
                    stderr=ref_res.stderr or err_msg,
                    error_summary=err_msg,
                )
        auto_pkgs = self.get_auto_installed_packages(targets) if targets else []
        cmd = self.build_update_command(targets)
        env = {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"}
        if use_stream:
            res = run_cmd_stream(cmd, require_root=True, timeout=1800, env=env, on_line=on_line, cancel_event=cancel_event)
        else:
            res = run_cmd(cmd, require_root=True, timeout=1800, env=env)
        if res.returncode == 0 and auto_pkgs:
            try:
                auto_res = run_cmd(["apt-mark", "auto", *auto_pkgs], require_root=True, env={"LC_ALL": "C.UTF-8"})
                if getattr(auto_res, "returncode", 1) != 0:
                    from ulum.utils.logging import logger
                    detail = (getattr(auto_res, "stderr", "") or "").strip() or (getattr(auto_res, "stdout", "") or "").strip()
                    logger.warning(
                        "Failed restoring apt-mark auto for %s (exit %s): %s",
                        ", ".join(auto_pkgs),
                        getattr(auto_res, "returncode", "unknown"),
                        detail,
                    )
            except Exception as exc:
                from ulum.utils.logging import logger
                logger.warning("Failed restoring apt-mark auto for %s: %s", ", ".join(auto_pkgs), exc)
        err_summary = (
            (res.stderr or "").strip() or (res.stdout or "").strip() or f"apt-get failed (exit {res.returncode})"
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

    def _parse_rdepends_output(self, stdout: str, package_id: str) -> List[str]:
        self_names = {package_id, package_id.split(":", 1)[0]}
        rdeps: List[str] = []
        for raw_line in stdout.splitlines():
            # apt-cache rdepends indents multi-arch/virtual alternative names with 4+ spaces
            if not raw_line.strip() or raw_line.startswith("    "):
                continue
            item = raw_line.strip().lstrip("|").strip()
            if not item or item in self_names or item.startswith("<") or item.endswith(":"):
                continue
            rdeps.append(item)
        return list(dict.fromkeys(rdeps))

    @staticmethod
    def parse_apt_removal_simulation(stdout: str, target_pkg: str) -> tuple[List[str], List[str], int]:
        """Parse 'apt-get -s purge/remove' output into (packages_to_remove, orphaned_deps, freed_bytes)."""
        removed: List[str] = []
        orphans: List[str] = []
        freed_bytes = 0

        if not stdout:
            return [target_pkg], [], 0

        # 1. Extract packages from 'Purg pkg' / 'Remv pkg' lines (authoritative dry-run actions)
        for line in stdout.splitlines():
            stripped = line.strip()
            m_act = re.match(r"^(?:Purg|Remv)\s+([^\s\[]+)", stripped)
            if m_act:
                pkg = m_act.group(1).strip().rstrip("*")
                if pkg and pkg not in removed:
                    removed.append(pkg)

        # 2. Extract 'The following packages will be REMOVED:' block as fallback if no Purg/Remv lines
        in_removed_block = False
        in_orphan_block = False
        for line in stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith("The following packages were automatically installed and are no longer required:"):
                in_orphan_block = True
                in_removed_block = False
                continue
            if stripped.startswith("The following packages will be REMOVED:"):
                in_removed_block = True
                in_orphan_block = False
                continue
            if in_orphan_block:
                if not stripped or stripped.startswith("Use 'apt") or stripped.endswith(":"):
                    in_orphan_block = False
                else:
                    for tok in stripped.split():
                        pkg = tok.rstrip("*")
                        if pkg and pkg not in orphans:
                            orphans.append(pkg)
                continue
            if in_removed_block:
                if not stripped or re.match(r"^\d+\s+upgraded", stripped) or stripped.endswith(":"):
                    in_removed_block = False
                elif not removed:
                    for tok in stripped.split():
                        pkg = tok.rstrip("*")
                        if pkg and pkg not in removed:
                            removed.append(pkg)

        if target_pkg not in removed:
            removed.insert(0, target_pkg)
        elif removed[0] != target_pkg:
            removed.remove(target_pkg)
            removed.insert(0, target_pkg)

        # 3. Extract freed disk space line
        m_freed = re.search(
            r"After this operation,\s*([\d.,]+\s*[kKMGT]?B)\s+disk space will be freed",
            stdout,
            re.IGNORECASE,
        )
        if m_freed:
            freed_bytes = parse_byte_size(m_freed.group(1))

        # Exclude packages already being directly purged from orphan list
        removed_set = set(removed)
        orphans = [p for p in orphans if p not in removed_set]
        return removed, orphans, freed_bytes

    def build_removal_plan(self, target: ApplicationRecord, complete: bool = False) -> RemovalPlan:
        verb = "purge" if complete else "remove"
        native_cmd = ["apt-get", verb, "-y", target.package_id]
        packages_to_remove = [target.package_id]
        dependencies_to_remove: List[str] = []
        freed_package_bytes = 0
        safety_warnings: List[str] = []
        has_critical_rdeps = False

        # Check hard installed reverse dependencies only (ignore Suggests/Recommends/Enhances)
        rdep_res = run_cmd(["apt-cache", "rdepends", *_RDEPENDS_HARD_FLAGS, target.package_id])
        if rdep_res.returncode == 0:
            rdeps = self._parse_rdepends_output(rdep_res.stdout, target.package_id)
            if rdeps:
                has_critical_rdeps = True
                safety_warnings.append(
                    f"Warning: {len(rdeps)} installed package(s) depend on {target.package_id}: {', '.join(rdeps[:5])}"
                )

        # Dry-run simulation to preview exact packages removed, orphaned deps, and freed disk size
        try:
            sim_res = run_cmd(
                ["apt-get", "-s", verb, target.package_id],
                env={"LC_ALL": "C.UTF-8"},
                timeout=20,
            )
            if (
                getattr(sim_res, "returncode", 1) == 0
                and isinstance(getattr(sim_res, "stdout", None), str)
                and sim_res.stdout.strip()
            ):
                packages_to_remove, dependencies_to_remove, freed_package_bytes = (
                    self.parse_apt_removal_simulation(sim_res.stdout, target.package_id)
                )
        except Exception:
            pass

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
            packages_to_remove=packages_to_remove,
            dependencies_to_remove=dependencies_to_remove,
            cleanup_items=cleanup_items,
            preserved_items=["Personal documents in ~", "/etc/systemd/*"],
            estimated_freed_bytes=freed_package_bytes,
            freed_package_bytes=freed_package_bytes,
            safety_warnings=safety_warnings,
            is_safe=(not has_critical_rdeps and len(safety_warnings) == 0),
        )

    def execute_native_removal(self, plan: RemovalPlan) -> ExecutionResult:
        env = {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"}
        res = run_cmd(plan.native_command, require_root=True, env=env)
        stdout = res.stdout or ""
        stderr = res.stderr or ""
        removed_items = list(plan.packages_to_remove) if res.returncode == 0 else []

        if res.returncode == 0 and getattr(plan, "autoremove_orphans", False):
            auto_res = run_cmd(["apt-get", "autoremove", "-y"], require_root=True, env=env)
            if auto_res.stdout:
                stdout = f"{stdout}\n--- Autoremove Orphans ---\n{auto_res.stdout}".strip()
            if auto_res.stderr:
                stderr = f"{stderr}\n{auto_res.stderr}".strip()
            if auto_res.returncode == 0 and plan.dependencies_to_remove:
                removed_items.extend(plan.dependencies_to_remove)

        err_summary = (
            stderr.strip() or stdout.strip() or f"APT removal failed (exit {res.returncode})"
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
        rdeps: List[str] = []
        res_dep = run_cmd(["apt-cache", "depends", package_id])
        if res_dep.returncode == 0:
            for line in res_dep.stdout.splitlines():
                line = line.strip()
                if line.startswith("Depends:"):
                    deps.append(line.split("Depends:", 1)[1].strip())

        res_rdep = run_cmd(["apt-cache", "rdepends", *_RDEPENDS_HARD_FLAGS, package_id])
        if res_rdep.returncode == 0:
            rdeps = self._parse_rdepends_output(res_rdep.stdout, package_id)

        return {"depends": deps, "rdepends": rdeps}

    def verify_state(self, package_id: str) -> bool:
        res = run_cmd(["dpkg-query", "-W", "-f=${Status}", package_id])
        return res.returncode == 0 and "install ok installed" in res.stdout

    def get_download_size(self, use_cached: bool = False) -> int:
        """Estimates total download size in bytes for pending upgrades."""
        if use_cached and self._last_download_size is not None:
            return self._last_download_size
        if not self.is_available():
            return 0
        res = run_cmd(["apt-get", "-s", "dist-upgrade"], env={"LC_ALL": "C.UTF-8"})
        ret = getattr(res, "returncode", getattr(res, "exit_code", 0))
        if ret != 0 or not getattr(res, "stdout", None):
            return 0
        m = re.search(r"Need to get\s+[\d.,]+\s*[kKMGT]?B", res.stdout, re.IGNORECASE)
        size = parse_byte_size(m.group(0)) if m else 0
        self._last_download_size = size
        return size

    def get_changelog(self, package_id: str) -> str:
        """Fetch Debian/Ubuntu package changelog text via apt-get changelog."""
        if not self.is_available():
            return "APT is not available on this system."
        res = run_cmd(["apt-get", "changelog", package_id], env={"LC_ALL": "C.UTF-8"}, timeout=25)
        if getattr(res, "returncode", 1) == 0 and (res.stdout or "").strip():
            return res.stdout.strip()
        err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
        return err or f"No changelog available for '{package_id}'."
