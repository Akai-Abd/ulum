import os
import re
import shlex
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from ulum.adapters.base import BaseAdapter
from ulum.core.config import get_user_home, load_config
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
from ulum.utils.logging import logger


def _parse_desktop_exec(line: str) -> Optional[Path]:
    """Extracts the executable Path from a .desktop Exec= line, handling spaces and quotes."""
    raw = line.split("Exec=", 1)[1].strip()
    if not raw:
        return None
    try:
        tokens = shlex.split(raw)
        exe = tokens[0] if tokens else ""
    except ValueError:
        exe = raw.split()[0].strip("\"'")
    return Path(exe).expanduser() if exe else None

def _escape_desktop_exec(path: Path) -> str:
    """Escape a path for an XDG Desktop Entry Exec= quoted argument and field-code '%'."""
    return (
        str(path)
        .replace("\r", "")
        .replace("\n", "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("`", "\\`")
        .replace("%", "%%")
    )


def _lookup_appimage_source(app: ApplicationRecord, sources: Dict[str, str]) -> Optional[str]:
    """Resolve an AppImage update source from config, falling back to embedded .upd_info."""
    candidates = [app.qualified_id, app.package_id]
    if app.install_location:
        fname = Path(app.install_location).name
        candidates.extend([f"appimage:{fname}", f"appimage:{fname.lower()}", fname, fname.lower()])

    for key in candidates:
        spec = sources.get(key)
        if spec:
            return spec

    lowered = {k.lower(): v for k, v in sources.items()}
    for key in candidates:
        spec = lowered.get(key.lower())
        if spec:
            return spec

    if app.install_location:
        from ulum.adapters.appimage_update import read_upd_info
        return read_upd_info(Path(app.install_location))
    return None


class AppImageAdapter(BaseAdapter):
    def __init__(self) -> None:
        self._pending_updates: Dict[str, Any] = {}

    @property
    def name(self) -> str:
        return "appimage"

    def is_available(self) -> bool:
        return True

    def _get_search_dirs(self) -> List[Path]:
        home = get_user_home()
        return [
            home / "Applications",
            home / ".local" / "bin",
            home / "bin",
        ]

    def list_installed(self) -> List[ApplicationRecord]:
        apps: List[ApplicationRecord] = []
        seen_paths = set()

        # 1. Search directories for .AppImage files
        for sdir in self._get_search_dirs():
            if sdir.exists():
                try:
                    entries = list(sdir.iterdir())
                except (OSError, PermissionError):
                    continue
                for f in entries:
                    if f.is_file() and f.name.lower().endswith(".appimage"):
                        seen_paths.add(f.resolve())
                        pkg_id = f.stem.lower()
                        # Extract simple version if present, e.g. AppName-1.2.3.AppImage
                        ver_match = re.search(r"[-_](\d+\.\d+[\w.-]*)", f.stem)
                        version = ver_match.group(1) if ver_match else "standalone"
                        display = re.sub(r"[-_]\d+\.\d+.*", "", f.stem).replace("-", " ").title()

                        apps.append(
                            ApplicationRecord(
                                source=SourceType.APPIMAGE,
                                source_scope=ScopeType.USER,
                                package_id=pkg_id,
                                display_name=display or pkg_id,
                                installed_version=version,
                                install_location=str(f.resolve()),
                            )
                        )

        # 2. Check ~/.local/share/applications/*.desktop for AppImage execs
        desktop_dir = self.get_desktop_dir()
        if desktop_dir.exists():
            for dfile in desktop_dir.glob("*.desktop"):
                try:
                    content = dfile.read_text(encoding="utf-8", errors="ignore")
                    for line in content.splitlines():
                        if line.startswith("Exec="):
                            p = _parse_desktop_exec(line)
                            if p and p.exists() and p.name.lower().endswith(".appimage") and p.resolve() not in seen_paths:
                                seen_paths.add(p.resolve())
                                pkg_id = p.stem.lower()
                                apps.append(
                                    ApplicationRecord(
                                        source=SourceType.APPIMAGE,
                                        source_scope=ScopeType.USER,
                                        package_id=pkg_id,
                                        display_name=dfile.stem.replace("-", " ").title(),
                                        installed_version="standalone",
                                        install_location=str(p.resolve()),
                                    )
                                )
                except Exception:
                    pass

        return apps

    def check_updates(self, refresh: bool = False) -> List[UpdateRecord]:
        apps = self.list_installed()
        self._pending_updates.clear()
        if not apps:
            return []

        from ulum.adapters.appimage_update import resolve_appimage_update

        sources = load_config().appimage_sources
        updates: List[UpdateRecord] = []
        for app in apps:
            spec = _lookup_appimage_source(app, sources)
            if not spec:
                continue
            resolved = resolve_appimage_update(app, spec)
            if resolved is not None:
                self._pending_updates[app.package_id.lower()] = resolved
                updates.append(resolved.record)
        return updates

    def build_update_command(self, targets: Optional[Sequence[str]] = None) -> List[str]:
        return []

    def execute_update(self, targets: Optional[Sequence[str]] = None) -> ExecutionResult:
        if targets is not None and len(targets) == 0:
            return ExecutionResult(
                success=True,
                exit_code=0,
                stdout="No AppImage updates requested.",
            )

        if not self._pending_updates:
            self.check_updates()

        if not self._pending_updates:
            return ExecutionResult(
                success=True,
                exit_code=0,
                stdout="AppImages manage internal self-updates or manual binary replacement.",
            )

        if targets is not None:
            wanted = {
                t.strip().lower().removeprefix("appimage:")
                for t in targets
                if isinstance(t, str) and t.strip()
            }
            selected_keys = [k for k in self._pending_updates if k in wanted]
        else:
            selected_keys = list(self._pending_updates.keys())

        if not selected_keys:
            return ExecutionResult(
                success=True,
                exit_code=0,
                stdout="No matching AppImage updates available.",
            )

        from ulum.adapters.appimage_update import atomic_replace_appimage

        stdout_lines: List[str] = []
        stderr_lines: List[str] = []
        errors: List[str] = []
        for key in selected_keys:
            resolved = self._pending_updates[key]
            app = resolved.record.application
            if not app.install_location:
                msg = f"Missing install location for AppImage {app.package_id}"
                stderr_lines.append(msg)
                errors.append(msg)
                continue
            res = atomic_replace_appimage(
                Path(app.install_location),
                resolved.download_url,
                expected_sha256=resolved.sha256,
                new_filename=resolved.asset_name,
            )
            if res.stdout:
                stdout_lines.append(res.stdout)
            if res.stderr:
                stderr_lines.append(res.stderr)
            if res.success:
                self._pending_updates.pop(key, None)
            else:
                errors.append(res.error_summary or f"Failed updating {app.package_id}")

        return ExecutionResult(
            success=(len(errors) == 0),
            exit_code=0 if not errors else 1,
            stdout="\n".join(stdout_lines),
            stderr="\n".join(stderr_lines),
            error_summary="; ".join(errors) if errors else None,
        )

    def build_removal_plan(self, target: ApplicationRecord, complete: bool = False) -> RemovalPlan:
        loc = target.install_location or ""
        if not loc:
            for sdir in self._get_search_dirs():
                if sdir.exists():
                    try:
                        for cand in sdir.iterdir():
                            if cand.is_file() and cand.name.lower().endswith(".appimage"):
                                if cand.stem.lower() == target.package_id.lower():
                                    loc = str(cand.resolve())
                                    break
                    except (OSError, PermissionError):
                        continue
                if loc:
                    break

        app_target = target
        if loc and target.install_location != loc:
            from dataclasses import replace
            app_target = replace(target, install_location=loc)

        native_cmd = ["rm", "-f", loc] if loc else ["true"]
        cleanup_items: List[CleanupCandidate] = []

        if complete:
            # Check for corresponding desktop launcher and config
            desktop_dir = self.get_desktop_dir()
            candidates = [
                desktop_dir / f"{target.package_id}.desktop",
                desktop_dir / f"appimage-{target.package_id}.desktop",
                desktop_dir / f"appimagekit-{target.package_id}.desktop",
                get_user_home() / ".config" / target.package_id,
            ]
            for cpath in candidates:
                if cpath.exists():
                    cleanup_items.append(
                        CleanupCandidate(
                            path=cpath,
                            candidate_type="desktop_entry" if cpath.suffix == ".desktop" else "config",
                            evidence=f"Associated with AppImage {target.package_id}",
                            confidence=ConfidenceLevel.VERIFIED,
                            estimated_size_bytes=0,
                        )
                    )

        return RemovalPlan(
            application=app_target,
            complete=complete,
            native_command=native_cmd,
            packages_to_remove=[target.package_id],
            dependencies_to_remove=[],
            cleanup_items=cleanup_items,
            preserved_items=["User documents"],
            is_safe=True,
        )

    def execute_native_removal(self, plan: RemovalPlan) -> ExecutionResult:
        loc = plan.application.install_location
        if not loc and len(plan.native_command) >= 3 and plan.native_command[0] == "rm" and plan.native_command[2] != "true":
            loc = plan.native_command[2]
        if loc and os.path.exists(loc):
            try:
                os.remove(loc)
                return ExecutionResult(
                    success=True,
                    exit_code=0,
                    stdout=f"Removed AppImage binary: {loc}",
                    removed_items=[loc],
                )
            except Exception as e:
                return ExecutionResult(
                    success=False,
                    exit_code=1,
                    stderr=str(e),
                    error_summary=f"Failed removing {loc}: {e}",
                )
        return ExecutionResult(success=True, exit_code=0, stdout="AppImage binary was already deleted.")

    def get_dependencies(self, package_id: str) -> Dict[str, List[str]]:
        return {"bundled": ["All runtimes and shared libraries are bundled internally in AppImage"]}

    def verify_state(self, package_id: str) -> bool:
        for app in self.list_installed():
            if app.package_id.lower() == package_id.lower():
                return True
        return False

    @classmethod
    def get_desktop_dir(cls) -> Path:
        return get_user_home() / ".local" / "share" / "applications"

    @classmethod
    def integrate_appimage(cls, appimage_path: Path) -> Tuple[bool, str, Optional[Path]]:
        """Makes AppImage executable, creates an XDG .desktop launcher, and registers with desktop menu."""
        p = Path(appimage_path).expanduser().resolve()
        if not p.is_file():
            return False, f"File not found: {p}", None

        # Ensure executable permissions without granting unintended world-execute
        try:
            current_mode = p.stat().st_mode
            new_mode = current_mode | stat.S_IXUSR
            if current_mode & stat.S_IRGRP:
                new_mode |= stat.S_IXGRP
            if current_mode & stat.S_IROTH:
                new_mode |= stat.S_IXOTH
            p.chmod(new_mode)
        except Exception as e:
            return False, f"Could not set execute permission on {p.name}: {e}", None

        desktop_dir = cls.get_desktop_dir()
        desktop_dir.mkdir(parents=True, exist_ok=True)

        app_id = p.stem.lower()
        desktop_file = desktop_dir / f"appimage-{app_id}.desktop"

        # Backup existing launcher if collision occurs
        backup_path = None
        if desktop_file.exists():
            backup_file = desktop_dir / f"{desktop_file.name}.backup"
            try:
                shutil.copy2(desktop_file, backup_file)
                backup_path = backup_file
                logger.info("Backed up existing desktop entry to %s", backup_file)
            except Exception as e:
                logger.warning("Could not back up existing desktop entry: %s", e)

        display_name = re.sub(r"[-_]\d+\.\d+.*", "", p.stem).replace("-", " ").title() or app_id
        safe_display = re.sub(r"[\r\n]+", " ", display_name).strip() or app_id
        safe_version = re.sub(r"[\r\n]+", " ", p.stem).strip()
        # Escape path for XDG Desktop Entry Exec= quoted argument and field-code '%'
        escaped_exec = _escape_desktop_exec(p)

        # Write clean standard .desktop file
        content = f"""[Desktop Entry]
Type=Application
Name={safe_display}
Exec="{escaped_exec}" %U
Icon=application-x-executable
Terminal=false
Categories=Utility;Application;
Comment=Integrated by ULUM
X-AppImage-Version={safe_version}
"""
        try:
            desktop_file.write_text(content, encoding="utf-8")
        except Exception as e:
            return False, f"Failed writing desktop file: {e}", None

        # Update desktop database if utility exists
        if shutil.which("update-desktop-database"):
            try:
                subprocess.run(
                    ["update-desktop-database", str(desktop_dir)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            except Exception:
                pass

        return True, f"Successfully integrated '{display_name}' into desktop menu.", desktop_file

    @classmethod
    def unintegrate_appimage(cls, identifier: str) -> Tuple[bool, str]:
        """Removes a generated .desktop launcher and restores backup if present."""
        clean_id = (
            identifier.removeprefix("appimage:")
            .removesuffix(".desktop")
            .removeprefix("appimage-")
        )
        if not clean_id or "/" in clean_id or "\\" in clean_id or clean_id in (".", "..") or ".." in Path(clean_id).parts:
            return False, f"Invalid AppImage identifier: '{identifier}'"
        desktop_dir = cls.get_desktop_dir().resolve()
        desktop_file = (desktop_dir / f"appimage-{clean_id}.desktop").resolve()

        if desktop_dir not in desktop_file.parents:
            return False, f"Invalid AppImage identifier: '{identifier}'"

        if not desktop_file.exists():
            direct_match = (desktop_dir / f"{clean_id}.desktop").resolve()
            if desktop_dir in direct_match.parents and direct_match.exists():
                desktop_file = direct_match
            else:
                return False, f"Desktop launcher for '{identifier}' not found in {desktop_dir}"

        try:
            desktop_file.unlink()
            backup = desktop_dir / f"{desktop_file.name}.backup"
            if backup.exists():
                shutil.move(backup, desktop_file)
                msg = f"Removed '{desktop_file.name}' and restored previous desktop configuration."
            else:
                msg = f"Successfully unintegrated '{desktop_file.name}' from desktop menu."

            if shutil.which("update-desktop-database"):
                try:
                    subprocess.run(
                        ["update-desktop-database", str(desktop_dir)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
                except Exception:
                    pass
            return True, msg
        except Exception as e:
            return False, f"Failed unintegrating {identifier}: {e}"

    @classmethod
    def find_unintegrated_appimages(cls) -> List[Path]:
        """Finds standalone AppImages in common directories that lack a desktop launcher."""
        home = get_user_home()
        search_dirs = [
            home / "Downloads",
            home / "Applications",
            home / ".local" / "bin",
            home / "bin",
        ]
        desktop_dir = cls.get_desktop_dir()
        existing_execs = set()

        if desktop_dir.exists():
            for d in desktop_dir.glob("*.desktop"):
                try:
                    for line in d.read_text(encoding="utf-8", errors="ignore").splitlines():
                        if line.startswith("Exec="):
                            p = _parse_desktop_exec(line)
                            if p:
                                existing_execs.add(str(p.resolve()))
                except Exception:
                    pass

        unintegrated: List[Path] = []
        for sdir in search_dirs:
            if sdir.exists():
                try:
                    for cand in sdir.iterdir():
                        if cand.is_file() and cand.name.lower().endswith(".appimage"):
                            resolved = cand.resolve()
                            if str(resolved) not in existing_execs:
                                unintegrated.append(resolved)
                except Exception:
                    pass
        return sorted(list(set(unintegrated)))

    @classmethod
    def integrate_all_unintegrated(cls) -> List[Dict[str, Any]]:
        """Scans and integrates all unintegrated AppImages."""
        cands = cls.find_unintegrated_appimages()
        results = []
        for cand in cands:
            ok, msg, dfile = cls.integrate_appimage(cand)
            results.append({
                "path": str(cand),
                "name": cand.name,
                "success": ok,
                "message": msg,
                "desktop_file": str(dfile) if dfile else None,
            })
        return results
