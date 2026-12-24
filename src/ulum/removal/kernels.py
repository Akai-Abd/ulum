import os
import platform
import re
import shutil
from typing import Any, Dict, List, Optional, Set
from ulum.cli.display import format_bytes
from ulum.core.models import ExecutionResult
from ulum.utils.logging import logger
from ulum.utils.process import command_exists, run_cmd, run_cmd_stream


class KernelCleaner:
    """Detects and safely removes obsolete Linux kernels while protecting running and fallback kernels."""

    @staticmethod
    def get_running_kernel() -> str:
        try:
            rel = os.uname().release
            return rel if rel else "unknown"
        except Exception:
            return platform.release() or "unknown"

    @classmethod
    def detect_snapshot_tool(cls) -> Optional[str]:
        """Detects available snapshot tools on the system."""
        if shutil.which("timeshift"):
            return "timeshift"
        if shutil.which("snapper"):
            return "snapper"
        if shutil.which("btrfs"):
            return "btrfs"
        return None

    @classmethod
    def create_snapshot(
        cls,
        tool: Optional[str] = None,
        comment: str = "ULUM pre-operation snapshot",
        on_line=None,
        cancel_event=None,
    ) -> ExecutionResult:
        """Create a pre-operation system snapshot using Timeshift or Snapper."""
        chosen = (tool or cls.detect_snapshot_tool() or "").strip().lower()
        safe_comment = re.sub(r"[^A-Za-z0-9 ._:/()+-]", " ", str(comment)).strip()[:120]
        if not safe_comment or safe_comment.startswith("-"):
            safe_comment = "ULUM pre-operation snapshot"

        if chosen == "timeshift":
            cmd = ["timeshift", "--create", "--comments", safe_comment, "--tags", "O"]
        elif chosen == "snapper":
            cmd = ["snapper", "create", "--description", safe_comment]
        elif chosen == "btrfs":
            msg = "Automatic Btrfs snapshots require a configured subvolume. Install Timeshift or Snapper."
            return ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)
        else:
            msg = "No supported snapshot tool (Timeshift or Snapper) detected."
            return ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)

        if on_line:
            on_line(f"[SNAPSHOT] Creating {chosen} snapshot: {safe_comment}")
        env = {"LC_ALL": "C.UTF-8"}
        if on_line is not None or cancel_event is not None:
            res = run_cmd_stream(cmd, require_root=True, env=env, on_line=on_line, cancel_event=cancel_event)
        else:
            res = run_cmd(cmd, require_root=True, env=env, timeout=600)

        out = res.stdout or ""
        err = res.stderr or ""
        err_summary = (
            (err.strip() or out.strip() or f"{chosen} snapshot failed (exit {res.returncode})")
            if res.returncode != 0
            else None
        )
        return ExecutionResult(
            success=(res.returncode == 0),
            exit_code=res.returncode,
            stdout=out,
            stderr=err,
            removed_items=[],
            error_summary=err_summary,
        )

    @classmethod
    def check_dkms_modules(cls) -> List[str]:
        """Checks for active DKMS kernel modules."""
        if not command_exists("dkms"):
            return []
        try:
            res = run_cmd(["dkms", "status"])
            if res.returncode == 0 and res.stdout:
                return [line.strip() for line in res.stdout.splitlines() if line.strip()]
        except Exception:
            pass
        return []

    @classmethod
    def list_kernel_packages(cls) -> List[Dict[str, Any]]:
        """Queries dpkg for installed and lingering kernel packages."""
        if not command_exists("dpkg-query"):
            return []

        cmd = [
            "dpkg-query",
            "-W",
            "-f=${Package}\t${Version}\t${Status}\t${Installed-Size}\n",
            "linux-image-[0-9]*",
            "linux-headers-[0-9]*",
            "linux-modules-[0-9]*",
            "linux-modules-extra-[0-9]*",
        ]
        res = run_cmd(cmd)
        if res.returncode != 0 and not res.stdout:
            return []

        packages = []
        for line in res.stdout.splitlines():
            parts = line.strip().split("\t")
            if len(parts) >= 3:
                pkg = parts[0].strip()
                ver = parts[1].strip()
                status = parts[2].strip()
                size_kb = int(parts[3].strip()) if len(parts) >= 4 and parts[3].strip().isdigit() else 0
                packages.append({
                    "package": pkg,
                    "version": ver,
                    "status": status,
                    "size_bytes": size_kb * 1024,
                })
        return packages

    @classmethod
    def _extract_release(cls, pkg_name: str) -> Optional[str]:
        """Extracts the kernel release (e.g. 6.8.0-149-generic or 6.8.0-149) from package name."""
        # linux-image-6.8.0-149-generic -> 6.8.0-149-generic
        # linux-headers-6.8.0-149 -> 6.8.0-149
        m = re.search(r"linux-(?:image|headers|modules|modules-extra)-([\d.]+-[\w-]+)", pkg_name)
        if m:
            return m.group(1)
        m2 = re.search(r"linux-(?:image|headers|modules|modules-extra)-([\d.]+)", pkg_name)
        if m2:
            return m2.group(1)
        return None

    @classmethod
    def plan_cleanup(cls) -> Dict[str, Any]:
        """Builds a kernel cleanup plan preserving the active and latest fallback kernel."""
        running = cls.get_running_kernel()
        if not running or running == "unknown":
            return {
                "running_kernel": "unknown",
                "kept_kernels": [],
                "removable_kernels": [],
                "packages_to_remove": [],
                "residual_packages": [],
                "estimated_freed_bytes": 0,
                "formatted_freed": "0 B",
                "is_safe": False,
                "safety_error": "Cannot detect running kernel release. Aborting cleanup.",
            }

        raw_pkgs = cls.list_kernel_packages()

        # Group installed image packages by release
        installed_images: Set[str] = set()
        installed_releases: Dict[str, List[Dict[str, Any]]] = {}
        residual_pkgs: List[Dict[str, Any]] = []

        for p in raw_pkgs:
            status = p["status"]
            rel = cls._extract_release(p["package"])
            if not rel:
                continue

            if "install ok installed" in status:
                installed_releases.setdefault(rel, []).append(p)
                if p["package"].startswith("linux-image-"):
                    installed_images.add(rel)
            elif "config-files" in status:
                residual_pkgs.append(p)

        # Sort installed releases (version sorting using simple tuple of ints)
        def release_key(rel_str: str):
            nums = [int(n) for n in re.findall(r"\d+", rel_str)]
            return nums

        sorted_releases = sorted(installed_releases.keys(), key=release_key)

        # Active kernel must NEVER be removed
        kept_releases: Set[str] = set()
        running_base = running.rsplit("-", 1)[0] if "-" in running else running
        for r in sorted_releases:
            if r == running or f"{r}-generic" == running or running.startswith(f"{r}-") or r == running_base:
                kept_releases.add(r)

        kept_releases.add(running)

        # Also keep the newest installed non-running kernel image as fallback (enforcing 2-kernel minimum)
        candidate_fallbacks = [
            r for r in sorted(installed_images, key=release_key)
            if r not in kept_releases
        ]
        if not candidate_fallbacks:
            candidate_fallbacks = [r for r in sorted_releases if r not in kept_releases]
        if candidate_fallbacks:
            latest_fallback = candidate_fallbacks[-1]
            kept_releases.add(latest_fallback)
            fallback_base = latest_fallback.rsplit("-", 1)[0] if "-" in latest_fallback else latest_fallback
            if fallback_base in installed_releases:
                kept_releases.add(fallback_base)

        packages_to_remove: List[str] = []
        removable_releases: List[str] = []
        total_freed_bytes = 0

        for r in sorted_releases:
            if r not in kept_releases:
                removable_releases.append(r)
                for p in installed_releases[r]:
                    packages_to_remove.append(p["package"])
                    total_freed_bytes += p.get("size_bytes", 0)

        # Include lingering residual config files
        for p in residual_pkgs:
            packages_to_remove.append(p["package"])
            total_freed_bytes += p.get("size_bytes", 0)

        # If dpkg sizes were 0, approximate ~400MB per full kernel removed
        if total_freed_bytes == 0 and removable_releases:
            total_freed_bytes = len(removable_releases) * 450 * 1024 * 1024

        # Check DKMS modules using exact release boundaries to avoid e.g. 6.8.0-15 matching 6.8.0-151-generic
        dkms_modules = cls.check_dkms_modules()
        dkms_warnings = []
        for mod in dkms_modules:
            for rem in removable_releases:
                if re.search(rf"(?<![\w.-]){re.escape(rem)}(?![\w-])", mod):
                    dkms_warnings.append(f"DKMS module '{mod}' references removable kernel {rem}")

        # Check snapshot tool
        snapshot_tool = cls.detect_snapshot_tool()

        # 2-kernel minimum guard: if total installed kernel count would drop below 2
        total_images = len(installed_images) if installed_images else len(installed_releases)
        kept_images = {r for r in kept_releases if not installed_images or r in installed_images}
        leaves_fewer_than_two = total_images > 1 and len(kept_images) < 2

        is_safe = (
            running not in removable_releases
            and not leaves_fewer_than_two
        )
        safety_error = None
        if running in removable_releases:
            safety_error = f"Refusing to remove running kernel {running}."
        elif leaves_fewer_than_two:
            safety_error = "Safety guard rejected plan: cannot guarantee 2 surviving kernels."

        result = {
            "running_kernel": running,
            "kept_kernels": sorted(list(kept_releases), key=release_key),
            "removable_kernels": removable_releases,
            "packages_to_remove": packages_to_remove,
            "residual_packages": [p["package"] for p in residual_pkgs],
            "estimated_freed_bytes": total_freed_bytes,
            "formatted_freed": format_bytes(total_freed_bytes),
            "snapshot_tool": snapshot_tool,
            "snapshot_recommended": snapshot_tool is not None,
            "dkms_warnings": dkms_warnings,
            "is_safe": is_safe,
        }
        if safety_error:
            result["safety_error"] = safety_error
        return result

    @classmethod
    def execute_cleanup(
        cls,
        plan: Dict[str, Any],
        dry_run: bool = False,
        on_line=None,
        cancel_event=None,
    ) -> ExecutionResult:
        """Executes purge of unneeded kernel packages."""
        if not plan.get("is_safe", True) and not dry_run:
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr=plan.get("safety_error", "Plan rejected by safety guard: cannot guarantee 2 surviving kernels."),
                error_summary="Aborted: safety guard rejected kernel plan",
            )

        pkgs = plan.get("packages_to_remove", [])
        if not pkgs:
            return ExecutionResult(success=True, exit_code=0, stdout="No obsolete kernels to remove.")

        running = plan.get("running_kernel") or cls.get_running_kernel()
        # Double check safety guard
        for p in pkgs:
            pkg_rel = cls._extract_release(p)
            matches_running = (
                (pkg_rel == running or f"{pkg_rel}-generic" == running or running.startswith(f"{pkg_rel}-"))
                if pkg_rel
                else (running in p)
            )
            if matches_running:
                return ExecutionResult(
                    success=False,
                    exit_code=1,
                    stderr=f"Refusing to remove package matching running kernel: {p}",
                    error_summary="Aborted: running kernel detected in removal list",
                )

        if dry_run:
            return ExecutionResult(
                success=True,
                exit_code=0,
                stdout=f"Dry-run: would purge {len(pkgs)} kernel packages: {' '.join(pkgs)}",
                removed_items=pkgs,
            )

        cmd = ["apt-get", "purge", "-y"] + pkgs
        logger.info("Purging %d obsolete kernel packages...", len(pkgs))
        env = {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"}
        if on_line is not None or cancel_event is not None:
            res = run_cmd_stream(cmd, require_root=True, env=env, on_line=on_line, cancel_event=cancel_event)
        else:
            res = run_cmd(cmd, require_root=True, env=env)

        err_summary = None
        if res.returncode != 0:
            err_summary = (
                f"CRITICAL WARNING: Kernel purge failed halfway (exit code {res.returncode})! "
                "Do NOT reboot until fixed. Run 'sudo apt-get install -f' or reinstall kernel."
            )
            logger.error(err_summary)

        return ExecutionResult(
            success=(res.returncode == 0),
            exit_code=res.returncode,
            stdout=res.stdout,
            stderr=res.stderr,
            removed_items=pkgs if res.returncode == 0 else [],
            error_summary=err_summary or (res.stderr if res.returncode != 0 else None),
        )
