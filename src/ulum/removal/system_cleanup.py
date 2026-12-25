"""Safe system and runtime cleanup: APT orphans/cache, rc configs, unused Flatpak runtimes, Snap revisions/cache, journald, and crash reports."""
import os
import re
import stat
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from ulum.cli.display import format_bytes
from ulum.core.models import ExecutionResult
from ulum.utils.helper import _CRASH_EXTENSIONS, is_kernel_package
from ulum.utils.logging import logger
from ulum.utils.process import command_exists, run_cmd, run_cmd_stream

_APT_REMV_RE = re.compile(r"^Remv\s+([^\s]+)")
_SNAP_REV_RE = re.compile(r"^\d+$")
_JOURNAL_USAGE_RE = re.compile(r"take up\s+([\d.,]+)\s*([KMGT])?(?:i?B)?\b", re.IGNORECASE)
_UNIT_MULTIPLIERS = {
    "": 1,
    "K": 1024,
    "M": 1024**2,
    "G": 1024**3,
    "T": 1024**4,
}


class SystemCleaner:
    """Plans and executes safe orphan and cache cleanups across APT, Flatpak, and Snap."""

    @classmethod
    def get_apt_autoremove_plan(cls) -> List[str]:
        if not command_exists("apt-get"):
            return []
        try:
            res = run_cmd(["apt-get", "-s", "autoremove"], env={"LC_ALL": "C.UTF-8"}, timeout=30)
            if res.returncode != 0:
                return []
            pkgs: List[str] = []
            for line in res.stdout.splitlines():
                m = _APT_REMV_RE.match(line.strip())
                if m:
                    pkgs.append(m.group(1))
            return sorted(set(pkgs))
        except Exception as e:
            logger.debug("Failed planning apt autoremove: %s", e)
            return []

    @classmethod
    def get_apt_cache_size(cls, cache_dir: Path = Path("/var/cache/apt/archives")) -> int:
        if not cache_dir.exists():
            return 0
        total = 0
        try:
            for entry in cache_dir.iterdir():
                if entry.is_file() and not entry.is_symlink() and entry.name.endswith(".deb"):
                    try:
                        total += entry.stat().st_size
                    except OSError:
                        continue
        except (OSError, PermissionError):
            return 0
        return total

    @classmethod
    def get_dpkg_rc_packages(cls) -> List[str]:
        """Return sorted non-kernel packages in dpkg 'config-files' (rc) state."""
        if not command_exists("dpkg-query"):
            return []
        try:
            res = run_cmd(
                ["dpkg-query", "-W", "-f=${Package}\t${Status}\n"],
                env={"LC_ALL": "C.UTF-8"},
                timeout=30,
            )
            if res.returncode != 0:
                return []
            rc_pkgs: List[str] = []
            for line in res.stdout.splitlines():
                parts = line.split("\t", 1)
                if len(parts) < 2:
                    continue
                pkg, status = parts[0].strip(), parts[1].strip()
                if pkg and "config-files" in status and not is_kernel_package(pkg):
                    rc_pkgs.append(pkg)
            return sorted(set(rc_pkgs))
        except Exception as e:
            logger.debug("Failed listing dpkg rc packages: %s", e)
            return []

    @classmethod
    def get_snap_cache_size(cls, cache_dir: Path = Path("/var/lib/snapd/cache")) -> int:
        """Return total byte size of non-symlink regular files directly inside snapd cache."""
        if cache_dir.is_symlink() or not cache_dir.exists():
            return 0
        total = 0
        try:
            with os.scandir(cache_dir) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        st = entry.stat(follow_symlinks=False)
                        if stat.S_ISREG(st.st_mode):
                            total += st.st_size
                    except OSError:
                        continue
        except (OSError, PermissionError):
            return 0
        return total

    @classmethod
    def get_journal_disk_usage(cls) -> int:
        """Parse 'journalctl --disk-usage' output into bytes, returning 0 on error."""
        if not command_exists("journalctl"):
            return 0
        try:
            res = run_cmd(["journalctl", "--disk-usage"], env={"LC_ALL": "C.UTF-8"}, timeout=15)
            if res.returncode != 0:
                return 0
            match = _JOURNAL_USAGE_RE.search(res.stdout or "")
            if not match:
                return 0
            num_str = match.group(1).replace(",", "")
            unit = (match.group(2) or "").upper()
            return int(float(num_str) * _UNIT_MULTIPLIERS.get(unit, 1))
        except Exception as e:
            logger.debug("Failed checking journal disk usage: %s", e)
            return 0

    @classmethod
    def get_crash_reports(cls, crash_dir: Path = Path("/var/crash")) -> List[Path]:
        """Return regular .crash/.upload/.uploaded files directly inside crash_dir (ignoring symlinks and subdirs)."""
        if crash_dir.is_symlink() or not crash_dir.exists():
            return []
        reports: List[Path] = []
        try:
            with os.scandir(crash_dir) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if Path(entry.name).suffix.lower() not in _CRASH_EXTENSIONS:
                            continue
                        st = entry.stat(follow_symlinks=False)
                        if stat.S_ISREG(st.st_mode):
                            reports.append(crash_dir / entry.name)
                    except OSError:
                        continue
        except (OSError, PermissionError):
            return []
        return sorted(reports)

    @classmethod
    def get_unused_flatpaks(cls) -> List[Dict[str, str]]:
        if not command_exists("flatpak"):
            return []
        import os
        import subprocess
        unused: List[Dict[str, str]] = []
        env = os.environ.copy()
        env["LC_ALL"] = "C.UTF-8"
        for scope_flag, scope_name in (("--system", "system"), ("--user", "user")):
            try:
                # Dry-run by feeding 'n' to interactive uninstall --unused
                proc = subprocess.run(
                    ["flatpak", "uninstall", scope_flag, "--unused"],
                    input="n\n",
                    text=True,
                    capture_output=True,
                    timeout=20,
                    env=env,
                )
                out = proc.stdout or ""
                if "Nothing unused to uninstall" in out:
                    continue
                for line in out.splitlines():
                    stripped = line.strip()
                    m = re.match(r"^\d+\.\s+([^\s]+)\s+([^\s]+)", stripped)
                    if m:
                        unused.append({"ref": f"{m.group(1)}//{m.group(2)}", "scope": scope_name})
            except Exception as e:
                logger.debug("Failed checking unused %s flatpaks: %s", scope_name, e)
        return unused

    @classmethod
    def get_disabled_snap_revisions(cls) -> List[Tuple[str, str]]:
        if not command_exists("snap"):
            return []
        try:
            res = run_cmd(["snap", "list", "--all"], env={"LC_ALL": "C.UTF-8"}, timeout=20)
            if res.returncode != 0:
                return []
            disabled: List[Tuple[str, str]] = []
            for line in res.stdout.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 6 and "disabled" in parts[5].split(","):
                    name, rev = parts[0], parts[2]
                    if _SNAP_REV_RE.match(rev):
                        disabled.append((name, rev))
            return disabled
        except Exception as e:
            logger.debug("Failed listing disabled snap revisions: %s", e)
            return []

    @classmethod
    def plan_cleanup(
        cls,
        include_orphans: bool = True,
        include_cache: bool = True,
    ) -> Dict[str, Any]:
        apt_orphans = cls.get_apt_autoremove_plan() if include_orphans else []
        flatpak_unused = cls.get_unused_flatpaks() if include_orphans else []
        snap_disabled = cls.get_disabled_snap_revisions() if include_orphans else []
        apt_cache_bytes = cls.get_apt_cache_size() if include_cache else 0

        has_actions = bool(apt_orphans or flatpak_unused or snap_disabled or apt_cache_bytes > 0)
        return {
            "apt_orphans": apt_orphans,
            "flatpak_unused": flatpak_unused,
            "snap_disabled": [{"name": n, "revision": r} for n, r in snap_disabled],
            "apt_cache_bytes": apt_cache_bytes,
            "apt_cache_formatted": format_bytes(apt_cache_bytes),
            "has_actions": has_actions,
        }

    @classmethod
    def execute_cleanup(
        cls,
        plan: Dict[str, Any],
        on_line: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[Any] = None,
    ) -> ExecutionResult:
        """Execute planned orphan and cache cleanup actions using allow-listed commands."""
        use_stream = on_line is not None or cancel_event is not None
        env_apt = {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"}
        env_c = {"LC_ALL": "C.UTF-8"}
        removed: List[str] = []
        outputs: List[str] = []
        errors: List[str] = []

        def _run(cmd: List[str], require_root: bool, env: dict):
            if use_stream:
                return run_cmd_stream(
                    cmd, require_root=require_root, timeout=600, env=env, on_line=on_line, cancel_event=cancel_event
                )
            return run_cmd(cmd, require_root=require_root, timeout=600, env=env)

        def _cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        if plan.get("apt_orphans") and not _cancelled():
            if on_line:
                on_line(f"[APT] Removing {len(plan['apt_orphans'])} orphaned package(s)...")
            res = _run(["apt-get", "autoremove", "-y"], True, env_apt)
            outputs.append(res.stdout or "")
            if res.returncode == 0:
                removed.append(f"apt-autoremove ({len(plan['apt_orphans'])} pkgs)")
            else:
                errors.append((res.stderr or res.stdout or f"apt-get autoremove failed ({res.returncode})").strip())

        if plan.get("apt_cache_bytes", 0) > 0 and not _cancelled():
            if on_line:
                on_line("[APT] Cleaning obsolete cached packages (autoclean)...")
            res = _run(["apt-get", "autoclean"], True, env_apt)
            outputs.append(res.stdout or "")
            if res.returncode == 0:
                removed.append("apt-autoclean")
            else:
                errors.append((res.stderr or res.stdout or f"apt-get autoclean failed ({res.returncode})").strip())

        fp_unused = plan.get("flatpak_unused") or []
        if fp_unused and not _cancelled():
            scopes = {u.get("scope", "system") for u in fp_unused}
            if "system" in scopes:
                if on_line:
                    on_line("[FLATPAK] Removing unused system runtimes...")
                res = _run(["flatpak", "uninstall", "-y", "--noninteractive", "--system", "--unused"], True, env_c)
                outputs.append(res.stdout or "")
                if res.returncode == 0:
                    removed.append("flatpak-unused (system)")
                else:
                    errors.append((res.stderr or res.stdout or f"flatpak system unused failed ({res.returncode})").strip())
            if "user" in scopes and not _cancelled():
                if on_line:
                    on_line("[FLATPAK] Removing unused user runtimes...")
                from ulum.adapters.flatpak import FlatpakAdapter
                res = FlatpakAdapter()._run_user_flatpak(
                    ["flatpak", "uninstall", "-y", "--noninteractive", "--user", "--unused"],
                    timeout=600,
                    on_line=(on_line if use_stream else None),
                    cancel_event=(cancel_event if use_stream else None),
                )
                outputs.append(res.stdout or "")
                if res.returncode == 0:
                    removed.append("flatpak-unused (user)")
                else:
                    errors.append((res.stderr or res.stdout or f"flatpak user unused failed ({res.returncode})").strip())

        for snap_item in plan.get("snap_disabled") or []:
            if _cancelled():
                break
            name = str(snap_item.get("name", ""))
            rev = str(snap_item.get("revision", ""))
            if not name or not _SNAP_REV_RE.match(rev):
                continue
            if on_line:
                on_line(f"[SNAP] Removing disabled revision {name} (rev {rev})...")
            res = _run(["snap", "remove", name, f"--revision={rev}"], True, env_c)
            outputs.append(res.stdout or "")
            if res.returncode == 0:
                removed.append(f"snap:{name}@{rev}")
            else:
                errors.append((res.stderr or res.stdout or f"snap remove {name} rev {rev} failed ({res.returncode})").strip())

        if _cancelled():
            return ExecutionResult(
                success=False,
                exit_code=130,
                stdout="\n".join(outputs),
                stderr="Operation cancelled by user.",
                removed_items=removed,
                error_summary="Operation cancelled by user.",
            )

        return ExecutionResult(
            success=(len(errors) == 0),
            exit_code=(0 if not errors else 1),
            stdout="\n".join(outputs),
            stderr="\n".join(errors),
            removed_items=removed,
            error_summary="; ".join(errors) if errors else None,
        )
