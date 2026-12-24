import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from ulum import __version__
from ulum.core.config import get_user_home
from ulum.core.models import ExecutionResult
from ulum.utils.logging import logger
from ulum.utils.process import run_cmd, run_cmd_stream

MAX_ROLLBACK_ARCHIVES = 3

GITHUB_REPO = "Akai-Abd/ulum"
API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
NIGHTLY_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/tags/nightly"
ALLOWED_CHANNELS = frozenset({"stable", "nightly"})
ALLOWED_DOWNLOAD_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024  # 100 MB


def parse_version_tuple(v: str) -> Tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", v)]
    return tuple(nums) if nums else (0, 0, 0)


def _is_allowed_https_url(
    url: str,
    allowed_hosts: frozenset[str] = ALLOWED_DOWNLOAD_HOSTS,
) -> bool:
    """Return True only for well-formed HTTPS URLs targeting an allow-listed host."""
    if not isinstance(url, str) or not url:
        return False
    if "\\" in url or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return False
    try:
        parsed = urllib.parse.urlparse(url)
        port = parsed.port
    except Exception:
        return False
    if parsed.scheme != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if port not in (None, 443):
        return False
    host = (parsed.hostname or "").lower()
    return host in allowed_hosts


class _PinnedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP redirects that downgrade scheme or leave allowed hosts."""

    def __init__(self, allowed_hosts: frozenset[str] = ALLOWED_DOWNLOAD_HOSTS):
        super().__init__()
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_allowed_https_url(newurl, self.allowed_hosts):
            raise urllib.error.URLError(
                f"Blocked redirect to untrusted URL: {newurl}"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_pinned_url(
    req: urllib.request.Request,
    timeout: int,
    allowed_hosts: frozenset[str] = ALLOWED_DOWNLOAD_HOSTS,
):
    opener = urllib.request.build_opener(_PinnedRedirectHandler(allowed_hosts))
    return opener.open(req, timeout=timeout)


def _sha256_file(path: Path) -> str:
    """Compute lowercase SHA256 digest of a regular file without following symlinks."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"Refusing to hash non-regular file: {path}")
    except Exception:
        os.close(fd)
        raise
    hasher = hashlib.sha256()
    with os.fdopen(fd, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest().lower()


class SelfUpdater:
    """Checks for new ULUM application releases on GitHub and handles automated upgrades."""

    @classmethod
    def check_latest_release(
        cls,
        current_version: Optional[str] = None,
        timeout: int = 5,
        channel: str = "stable",
    ) -> Dict[str, Any]:
        """Queries GitHub API to determine if a newer ULUM release exists on the selected channel."""
        cur_version = current_version or __version__
        selected_channel = channel.strip().lower() if isinstance(channel, str) else "stable"
        if selected_channel not in ALLOWED_CHANNELS:
            selected_channel = "stable"
        target_url = NIGHTLY_API_URL if selected_channel == "nightly" else API_URL
        req = urllib.request.Request(
            target_url,
            headers={
                "User-Agent": f"ULUM/{cur_version}",
                "Accept": "application/vnd.github.v3+json",
            },
        )
        try:
            with _open_pinned_url(
                req,
                timeout=timeout,
                allowed_hosts=frozenset({"api.github.com"}),
            ) as response:
                if response.status != 200:
                    return {
                        "success": False,
                        "error": f"GitHub returned HTTP status {response.status}",
                        "current_version": cur_version,
                        "channel": selected_channel,
                    }
                data = json.loads(response.read().decode("utf-8"))

            tag_name = data.get("tag_name", "").strip()

            # Find .deb download URL and checksum in release assets
            deb_url = None
            deb_name = None
            sha256_val = None

            for asset in data.get("assets", []):
                name = asset.get("name", "")
                if name.endswith(".deb"):
                    deb_url = asset.get("browser_download_url")
                    deb_name = name

            if selected_channel == "nightly":
                # Extract version string from rolling nightly deb filename (e.g. ulum_0.8.0+nightly.abc1234_all.deb)
                m_deb = re.search(r"ulum_([^_]+)_all\.deb", deb_name or "")
                latest_version = m_deb.group(1) if m_deb else (tag_name.lstrip("v") or "nightly")
                cur_norm = cur_version.strip()
                update_available = bool(deb_url) and (latest_version != cur_norm)
            else:
                latest_version = tag_name.lstrip("v")
                current_tuple = parse_version_tuple(cur_version)
                latest_tuple = parse_version_tuple(latest_version)
                update_available = latest_tuple > current_tuple

            body = data.get("body", "") or ""
            sha_match = re.search(
                r"\bSHA-?256\b[^a-fA-F0-9\r\n]*([a-fA-F0-9]{64})\b",
                body,
                re.IGNORECASE,
            )
            if sha_match:
                sha256_val = sha_match.group(1).lower()

            return {
                "success": True,
                "channel": selected_channel,
                "current_version": cur_version,
                "latest_version": latest_version,
                "tag_name": tag_name,
                "update_available": update_available,
                "release_name": data.get("name", tag_name),
                "release_notes": body,
                "release_url": data.get("html_url", f"https://github.com/{GITHUB_REPO}/releases"),
                "download_url": deb_url,
                "deb_filename": deb_name,
                "sha256": sha256_val,
                "published_at": data.get("published_at", ""),
            }
        except urllib.error.URLError as e:
            logger.warning("Could not check ULUM updates (offline or network error): %s", e)
            return {
                "success": False,
                "channel": selected_channel,
                "error": f"Network unreachable: {e.reason if hasattr(e, 'reason') else e}",
                "current_version": cur_version,
                "update_available": False,
            }
        except Exception as e:
            logger.error("Error checking ULUM updates: %s", e)
            return {
                "success": False,
                "channel": selected_channel,
                "error": str(e),
                "current_version": cur_version,
                "update_available": False,
            }

    @classmethod
    def get_rollback_dir(cls) -> Path:
        return get_user_home() / ".local" / "share" / "ulum" / "rollback"

    @classmethod
    def list_rollback_packages(cls, rollback_dir: Optional[Path] = None) -> List[Path]:
        target_dir = rollback_dir or cls.get_rollback_dir()
        if not target_dir.exists():
            return []
        debs = [p for p in target_dir.glob("ulum_*.deb") if p.is_file() and not p.is_symlink()]
        return sorted(debs, key=lambda p: p.stat().st_mtime, reverse=True)

    @classmethod
    def archive_current_package(
        cls,
        rollback_dir: Optional[Path] = None,
        current_version: Optional[str] = None,
    ) -> Optional[Path]:
        """Archive the currently installed ULUM .deb via dpkg-repack for verified rollback."""
        if not shutil.which("dpkg-repack"):
            logger.info("dpkg-repack not installed; skipping rollback archive.")
            return None

        status_res = run_cmd(["dpkg-query", "-W", "-f=${Status}", "ulum"])
        if status_res.returncode != 0 or "install ok installed" not in (status_res.stdout or ""):
            return None

        target_dir = rollback_dir or cls.get_rollback_dir()
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.warning(
                "Rollback directory '%s' is not writable (%s). Run 'sudo chown -R $USER:$USER \"%s\"' to enable rollback archives.",
                target_dir,
                e,
                target_dir,
            )
            return None
        if not os.access(target_dir, os.W_OK):
            logger.warning(
                "Rollback directory '%s' is not writable (often owned by root from older releases). Run 'sudo chown -R $USER:$USER \"%s\"' to enable rollback archives.",
                target_dir,
                target_dir,
            )
            return None
        ver = current_version or __version__
        dest = target_dir / f"ulum_{ver}_all.deb"

        tmp_dir = tempfile.mkdtemp(prefix="ulum_repack_")
        try:
            # Run dpkg-repack with cwd=tmp_dir so output .deb lands cleanly inside tmp_dir
            import subprocess
            repack_proc = subprocess.run(
                ["dpkg-repack", "ulum"],
                cwd=tmp_dir,
                text=True,
                capture_output=True,
                timeout=60,
            )
            if repack_proc.returncode != 0:
                logger.warning("dpkg-repack failed (exit %d): %s", repack_proc.returncode, (repack_proc.stderr or "").strip())
                return None

            produced = sorted(Path(tmp_dir).glob("*.deb"))
            if not produced:
                return None
            shutil.move(str(produced[0]), str(dest))
            logger.info("Archived rollback package: %s", dest)

            # Prune old rollback archives keeping the newest MAX_ROLLBACK_ARCHIVES
            for old_deb in cls.list_rollback_packages(target_dir)[MAX_ROLLBACK_ARCHIVES:]:
                old_deb.unlink(missing_ok=True)
            return dest
        except Exception as e:
            logger.warning("Failed archiving current ULUM package for rollback: %s", e)
            return None
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @classmethod
    def rollback_to_package(
        cls,
        deb_path: Path,
        rollback_dir: Optional[Path] = None,
        on_line: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[Any] = None,
    ) -> ExecutionResult:
        """Safely downgrade/reinstall ULUM from an archived rollback .deb inside rollback_dir."""
        base_dir = (rollback_dir or cls.get_rollback_dir()).resolve()
        candidate = Path(deb_path)
        if candidate.is_symlink():
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr="Refusing to install a symlinked rollback package.",
                error_summary="Invalid rollback package",
            )
        resolved = candidate.resolve()
        if base_dir not in resolved.parents or not resolved.is_file() or not resolved.name.endswith(".deb"):
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr=f"Rollback package must be a valid .deb inside {base_dir}.",
                error_summary="Invalid rollback package path",
            )

        cmd = ["apt-get", "install", "--reinstall", "--allow-downgrades", "-y", str(resolved)]
        env = {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"}
        if on_line or cancel_event:
            res = run_cmd_stream(cmd, require_root=True, timeout=600, env=env, on_line=on_line, cancel_event=cancel_event)
        else:
            res = run_cmd(cmd, require_root=True, timeout=600, env=env)

        err_msg = (
            (res.stderr or "").strip() or (res.stdout or "").strip() or f"apt-get rollback failed (exit {res.returncode})"
            if res.returncode != 0
            else None
        )
        return ExecutionResult(
            success=(res.returncode == 0),
            exit_code=res.returncode,
            stdout=res.stdout,
            stderr=res.stderr,
            error_summary=err_msg,
        )

    @classmethod
    def apply_update(
        cls,
        download_url: str,
        expected_sha256: Optional[str] = None,
        require_sha256: bool = True,
        on_line: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[Any] = None,
    ) -> ExecutionResult:
        """Downloads the new .deb release, verifies SHA256, and installs it safely."""
        if not _is_allowed_https_url(download_url):
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr="Invalid or untrusted download URL. Only GitHub HTTPS release assets are allowed.",
                error_summary="Untrusted download URL",
            )

        expected_sha = expected_sha256.lower().strip() if isinstance(expected_sha256, str) else ""
        if require_sha256 and not expected_sha:
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr="SHA256 checksum is mandatory. Refusing to install unverified package.",
                error_summary="Unverified package: SHA256 missing",
            )

        temp_dir = tempfile.mkdtemp(prefix="ulum_update_")
        target_deb = Path(temp_dir) / "ulum_latest.deb"

        logger.info("Downloading ULUM update from %s...", download_url)
        try:
            req = urllib.request.Request(download_url, headers={"User-Agent": f"ULUM/{__version__}"})
            hasher = hashlib.sha256()
            total_bytes = 0
            with _open_pinned_url(req, timeout=30) as resp, open(target_deb, "wb") as out_file:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > MAX_DOWNLOAD_BYTES:
                        return ExecutionResult(
                            success=False,
                            exit_code=1,
                            stderr="Downloaded package exceeds maximum allowed size (100 MB).",
                            error_summary="Package download too large",
                        )
                    hasher.update(chunk)
                    out_file.write(chunk)

            if not target_deb.exists() or target_deb.stat().st_size < 1000:
                return ExecutionResult(
                    success=False,
                    exit_code=1,
                    stderr="Downloaded package is empty or corrupt.",
                    error_summary="Package download failed",
                )

            # Mandatory SHA256 verification
            actual_sha = hasher.hexdigest().lower()
            if expected_sha:
                if actual_sha != expected_sha:
                    target_deb.unlink(missing_ok=True)
                    err_msg = (
                        f"SHA256 checksum mismatch! Expected: {expected_sha}, "
                        f"Got: {actual_sha}. Refusing installation."
                    )
                    logger.critical(err_msg)
                    return ExecutionResult(
                        success=False,
                        exit_code=1,
                        stderr=err_msg,
                        error_summary="Checksum mismatch: package refused",
                    )
                logger.info("SHA256 checksum verified successfully: %s", actual_sha)

            # Archive current installed .deb for real rollback when dpkg-repack is available
            rollback_dir = cls.get_rollback_dir()
            archived_deb = cls.archive_current_package(rollback_dir=rollback_dir)
            if archived_deb and on_line:
                on_line(f"Archived rollback package: {archived_deb.name}")
            elif not archived_deb and on_line:
                on_line(f"Warning: skipped rollback archive (check write permissions on {rollback_dir} or install dpkg-repack).")

            # Re-verify target_deb before privileged install in case archiving ran in between
            if expected_sha:
                try:
                    post_archive_sha = _sha256_file(target_deb)
                except OSError as e:
                    target_deb.unlink(missing_ok=True)
                    err_msg = f"Failed to re-verify downloaded package before install: {e}"
                    logger.critical(err_msg)
                    return ExecutionResult(
                        success=False,
                        exit_code=1,
                        stderr=err_msg,
                        error_summary="Package integrity re-check failed",
                    )
                if post_archive_sha != expected_sha:
                    target_deb.unlink(missing_ok=True)
                    err_msg = (
                        f"Post-archive SHA256 checksum mismatch! Expected: {expected_sha}, "
                        f"Got: {post_archive_sha}. Refusing installation."
                    )
                    logger.critical(err_msg)
                    return ExecutionResult(
                        success=False,
                        exit_code=1,
                        stderr=err_msg,
                        error_summary="Checksum mismatch: package refused",
                    )

            logger.info("Installing new package: %s", target_deb)
            install_cmd = ["apt-get", "install", "--reinstall", "-y", str(target_deb)]
            install_env = {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"}
            if on_line or cancel_event:
                res = run_cmd_stream(
                    install_cmd,
                    require_root=True,
                    env=install_env,
                    on_line=on_line,
                    cancel_event=cancel_event,
                )
            else:
                res = run_cmd(install_cmd, require_root=True, env=install_env)

            if res.returncode == 0:
                smoke = run_cmd(["ulum", "version"])
                if smoke.returncode != 0:
                    return ExecutionResult(
                        success=False,
                        exit_code=1,
                        stderr="New version failed launch smoke test! Rollback recommended.",
                        error_summary="Launch smoke test failed",
                    )

            err_msg = (res.stderr or "").strip() or (res.stdout or "").strip() or f"apt-get exited with code {res.returncode}"
            return ExecutionResult(
                success=(res.returncode == 0),
                exit_code=res.returncode,
                stdout=res.stdout,
                stderr=res.stderr,
                error_summary=err_msg if res.returncode != 0 else None,
            )
        except Exception as e:
            logger.error("Failed executing self update: %s", e)
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr=str(e),
                error_summary=f"Update failed: {e}",
            )
        finally:
            try:
                if target_deb.exists():
                    target_deb.unlink()
                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:
                pass
