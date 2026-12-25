"""Pure-Python ELF64 .upd_info parser, GitHub update checks, and atomic swap for AppImages."""

from __future__ import annotations

from dataclasses import dataclass
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from ulum import __version__
from ulum.core.models import ApplicationRecord, ExecutionResult, UpdateRecord
from ulum.utils.logging import logger
from ulum.utils.self_update import (
    ALLOWED_DOWNLOAD_HOSTS,
    _is_allowed_https_url,
    _open_pinned_url,
    compare_versions,
)

MAX_APPIMAGE_BYTES = 250 * 1024 * 1024  # 250 MB
_GITHUB_API_HOSTS = frozenset({"api.github.com"})
_MAX_RELEASE_JSON_BYTES = 4 * 1024 * 1024
_API_TIMEOUT_SECONDS = 15
_DOWNLOAD_TIMEOUT_SECONDS = 60
_CHUNK_SIZE = 65536
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_VERSION_IN_NAME_RE = re.compile(r"[-_](\d+\.\d+[\w.-]*)")
_LEADING_V_RE = re.compile(r"^[vV](?=\d)")

_ELF_MAGIC = b"\x7fELF"
_ELFCLASS64 = 2
_ELFDATA2LSB = 1
_ELFDATA2MSB = 2
_ELF64_EHDR_SIZE = 64
_ELF64_SHDR_SIZE = 64
_SHT_NOBITS = 8
_SHN_UNDEF = 0
_MAX_SHSTRTAB_BYTES = 4 * 1024 * 1024
_MAX_UPD_INFO_BYTES = 64 * 1024
_UPD_INFO_SECTION = b".upd_info"
_GH_SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_GH_TAG_RE = re.compile(r"^[A-Za-z0-9._+/-]+$")


def _read_c_string(buf: bytes, offset: int) -> Optional[bytes]:
    if offset < 0 or offset >= len(buf):
        return None
    end = buf.find(b"\x00", offset)
    if end == -1:
        return None
    return buf[offset:end]


def _read_exact_at(fh, offset: int, size: int, file_size: int) -> Optional[bytes]:
    if offset < 0 or size < 0 or offset > file_size or size > file_size - offset:
        return None
    fh.seek(offset)
    data = fh.read(size)
    if len(data) != size:
        return None
    return data


def read_upd_info(appimage_path: Path) -> Optional[str]:
    """Read the embedded ELF64 `.upd_info` section string from an AppImage.

    Returns ``None`` cleanly for missing, non-ELF, ELF32, truncated, or corrupt files.
    """
    path = Path(appimage_path)
    try:
        with open(path, "rb") as fh:
            file_size = os.fstat(fh.fileno()).st_size
            if file_size < _ELF64_EHDR_SIZE:
                return None

            ehdr = fh.read(_ELF64_EHDR_SIZE)
            if len(ehdr) != _ELF64_EHDR_SIZE:
                return None
            if ehdr[:4] != _ELF_MAGIC or ehdr[4] != _ELFCLASS64:
                return None

            if ehdr[5] == _ELFDATA2LSB:
                endian = "<"
            elif ehdr[5] == _ELFDATA2MSB:
                endian = ">"
            else:
                return None

            (e_shoff,) = struct.unpack_from(f"{endian}Q", ehdr, 40)
            e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(f"{endian}HHH", ehdr, 58)

            if (
                e_shoff == 0
                or e_shentsize < _ELF64_SHDR_SIZE
                or e_shnum == 0
                or e_shstrndx == _SHN_UNDEF
                or e_shstrndx >= e_shnum
                or e_shoff > file_size
                or e_shnum * e_shentsize > file_size - e_shoff
            ):
                return None

            shdr_struct = struct.Struct(f"{endian}IIQQQQIIQQ")

            shstr_hdr_raw = _read_exact_at(
                fh,
                e_shoff + e_shstrndx * e_shentsize,
                _ELF64_SHDR_SIZE,
                file_size,
            )
            if shstr_hdr_raw is None:
                return None
            _, shstr_type, _, _, shstr_off, shstr_size, _, _, _, _ = shdr_struct.unpack(shstr_hdr_raw)
            if (
                shstr_type == _SHT_NOBITS
                or shstr_size == 0
                or shstr_size > _MAX_SHSTRTAB_BYTES
            ):
                return None

            shstrtab = _read_exact_at(fh, shstr_off, shstr_size, file_size)
            if shstrtab is None:
                return None

            for idx in range(e_shnum):
                raw_hdr = _read_exact_at(
                    fh,
                    e_shoff + idx * e_shentsize,
                    _ELF64_SHDR_SIZE,
                    file_size,
                )
                if raw_hdr is None:
                    return None
                sh_name, sh_type, _, _, sh_offset, sh_size, _, _, _, _ = shdr_struct.unpack(raw_hdr)
                name = _read_c_string(shstrtab, sh_name)
                if name != _UPD_INFO_SECTION:
                    continue

                if (
                    sh_type == _SHT_NOBITS
                    or sh_size == 0
                    or sh_size > _MAX_UPD_INFO_BYTES
                ):
                    return None

                payload = _read_exact_at(fh, sh_offset, sh_size, file_size)
                if payload is None:
                    return None

                text = payload.split(b"\x00", 1)[0].decode("utf-8").strip()
                return text or None

            return None
    except (OSError, struct.error, UnicodeDecodeError, ValueError, OverflowError):
        return None


def _is_valid_gh_slug(value: str) -> bool:
    return bool(value) and value not in (".", "..") and bool(_GH_SLUG_RE.match(value))


def _is_valid_gh_tag(value: str) -> bool:
    """Validate a GitHub release tag.

    Permits single interior `/` segments for namespaced tags (e.g. ``release/v1.0.0``),
    and rejects ``..``, ``\\``, ``?``, ``#``, whitespace, control characters,
    leading/trailing ``/``, and ``//``.
    """
    if not value or value in (".", ".."):
        return False
    if ".." in value or value.startswith("/") or value.endswith("/") or "//" in value:
        return False
    return bool(_GH_TAG_RE.match(value))


def parse_upd_info(raw: str) -> Optional[dict]:
    """Parse an AppImage update-info string into a structured dict.

    Supports:
      - ``gh-releases-zsync|<owner>|<repo>|<tag>|<pattern>``
      - ``zsync|<https-url>``
    """
    if not isinstance(raw, str):
        return None

    cleaned = raw.split("\x00", 1)[0].strip()
    if not cleaned or "\r" in cleaned or "\n" in cleaned:
        return None

    if cleaned.startswith("gh-releases-zsync|"):
        parts = cleaned.split("|")
        if len(parts) != 5:
            return None
        _, owner, repo, tag, pattern = (p.strip() for p in parts)
        if not _is_valid_gh_slug(owner) or not _is_valid_gh_slug(repo):
            return None
        if not _is_valid_gh_tag(tag) or not pattern:
            return None
        if "/" in pattern or "\\" in pattern or ".." in pattern:
            return None
        return {
            "kind": "gh-releases-zsync",
            "owner": owner,
            "repo": repo,
            "tag": tag,
            "pattern": pattern,
        }

    if cleaned.startswith("zsync|"):
        _, url = cleaned.split("|", 1)
        url = url.strip()
        if not url:
            return None
        parsed = urlparse(url)
        if parsed.scheme.lower() != "https" or not parsed.netloc:
            return None
        return {"kind": "zsync", "url": url}

    return None


@dataclass(frozen=True)
class ResolvedAppImageUpdate:
    """Resolved update metadata needed to atomically replace an AppImage."""

    record: UpdateRecord
    download_url: str
    asset_name: str
    sha256: Optional[str] = None
    checksum_verified: bool = False


def _is_valid_asset_pattern(pattern: str) -> bool:
    return bool(pattern) and "/" not in pattern and "\\" not in pattern and ".." not in pattern


def _parse_source_spec(source_spec: str) -> Optional[dict]:
    """Parse either an embedded ``.upd_info`` spec or a manual ``github:owner/repo[|pattern]`` spec."""
    parsed = parse_upd_info(source_spec)
    if parsed is not None:
        return parsed

    if not isinstance(source_spec, str):
        return None
    cleaned = source_spec.strip()
    if not cleaned.startswith("github:") or "\r" in cleaned or "\n" in cleaned:
        return None

    remainder = cleaned[len("github:") :].strip()
    if "|" in remainder:
        slug, pattern = (p.strip() for p in remainder.split("|", 1))
    else:
        slug, pattern = remainder, "*.AppImage"

    if not _is_valid_asset_pattern(pattern):
        return None
    parts = slug.split("/")
    if len(parts) != 2:
        return None
    owner, repo = (p.strip() for p in parts)
    if not _is_valid_gh_slug(owner) or not _is_valid_gh_slug(repo):
        return None
    return {
        "kind": "github",
        "owner": owner,
        "repo": repo,
        "tag": "latest",
        "pattern": pattern,
    }


def _match_appimage_asset(assets: list, pattern: str) -> Optional[dict]:
    match_pattern = pattern[:-6] if pattern.lower().endswith(".zsync") else pattern
    match_lower = match_pattern.lower()
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        url = asset.get("browser_download_url")
        if not isinstance(name, str) or not isinstance(url, str):
            continue
        name_lower = name.lower()
        if not name_lower.endswith(".appimage"):
            continue
        if fnmatch.fnmatchcase(name_lower, match_lower):
            return asset
    return None


def _extract_sha256(
    asset: dict,
    release_body: str,
    *,
    allow_generic_fallback: bool = True,
) -> Optional[str]:
    digest = asset.get("digest")
    if isinstance(digest, str) and digest.lower().startswith("sha256:"):
        candidate = digest.split(":", 1)[1].strip()
        if _SHA256_HEX_RE.match(candidate):
            return candidate.lower()

    if not release_body:
        return None

    asset_name = asset.get("name")
    if isinstance(asset_name, str) and asset_name:
        line_match = re.search(
            rf"\b([a-fA-F0-9]{{64}})\s+\*?{re.escape(asset_name)}\b",
            release_body,
        )
        if line_match:
            return line_match.group(1).lower()

    if not allow_generic_fallback:
        return None

    generic_match = re.search(
        r"\bSHA-?256\b[^a-fA-F0-9\r\n]*([a-fA-F0-9]{64})\b",
        release_body,
        re.IGNORECASE,
    )
    if generic_match:
        return generic_match.group(1).lower()
    return None


def _extract_version(tag_name: str, asset_name: str) -> str:
    tag = (tag_name or "").strip()
    if "/" in tag:
        tag = tag.rsplit("/", 1)[-1].strip()
    tag = _LEADING_V_RE.sub("", tag)
    if any(ch.isdigit() for ch in tag):
        return tag
    match = _VERSION_IN_NAME_RE.search(Path(asset_name).stem)
    return match.group(1) if match else ""


def _fetch_github_release(owner: str, repo: str, tag: str) -> Optional[dict]:
    if tag == "latest":
        url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    else:
        encoded_tag = urllib.parse.quote(tag, safe="")
        url = f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{encoded_tag}"

    if not _is_allowed_https_url(url, _GITHUB_API_HOSTS):
        logger.warning("Refusing GitHub API request to untrusted URL: %s", url)
        return None

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"ULUM/{__version__}",
            "Accept": "application/vnd.github.v3+json",
        },
    )
    with _open_pinned_url(req, timeout=_API_TIMEOUT_SECONDS, allowed_hosts=_GITHUB_API_HOSTS) as resp:
        if getattr(resp, "status", 200) != 200:
            logger.warning("GitHub API returned HTTP %s for %s/%s", resp.status, owner, repo)
            return None
        raw = resp.read(_MAX_RELEASE_JSON_BYTES + 1)
        if len(raw) > _MAX_RELEASE_JSON_BYTES:
            logger.warning("GitHub release metadata exceeded size limit for %s/%s", owner, repo)
            return None
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None


def resolve_appimage_update(
    app: ApplicationRecord,
    source_spec: str,
) -> Optional[ResolvedAppImageUpdate]:
    """Check ``source_spec`` for a newer AppImage release and return download metadata."""
    parsed = _parse_source_spec(source_spec)
    if parsed is None:
        logger.warning("Unsupported or invalid AppImage source spec for %s", app.package_id)
        return None

    if parsed["kind"] == "zsync":
        if not shutil.which("zsync2"):
            logger.warning(
                "AppImage delta update via zsync is unsupported for %s: "
                "zsync2 is not installed. Install zsync2 or configure a GitHub source in [appimage_sources].",
                app.package_id,
            )
            return None
        logger.info(
            "Direct zsync delta checking for %s is not yet implemented; skipping.",
            app.package_id,
        )
        return None

    try:
        release = _fetch_github_release(parsed["owner"], parsed["repo"], parsed["tag"])
    except (urllib.error.URLError, OSError, ValueError) as exc:
        logger.warning("Failed checking AppImage update for %s: %s", app.package_id, exc)
        return None

    if not release:
        return None

    assets = release.get("assets")
    if not isinstance(assets, list):
        return None

    asset = _match_appimage_asset(assets, parsed["pattern"])
    if asset is None:
        return None

    download_url = asset.get("browser_download_url", "")
    asset_name = asset.get("name", "")
    if not _is_allowed_https_url(download_url, ALLOWED_DOWNLOAD_HOSTS):
        logger.warning(
            "Blocked AppImage asset URL on untrusted host for %s: %s",
            app.package_id,
            download_url,
        )
        return None

    latest_version = _extract_version(str(release.get("tag_name") or ""), asset_name)
    if not latest_version:
        return None

    if compare_versions(latest_version, app.installed_version) <= 0:
        return None

    non_zsync_assets = [
        a for a in assets
        if isinstance(a, dict)
        and isinstance(a.get("name"), str)
        and not a["name"].lower().endswith(".zsync")
    ]
    sha256 = _extract_sha256(
        asset,
        str(release.get("body") or ""),
        allow_generic_fallback=(len(non_zsync_assets) == 1),
    )
    size_val = asset.get("size")
    download_size = size_val if isinstance(size_val, int) and size_val >= 0 else None

    details_text = f"GitHub release {parsed['owner']}/{parsed['repo']} ({asset_name})"
    if not sha256:
        details_text += " [unverified checksum]"
    record = UpdateRecord(
        application=app,
        available_version=latest_version,
        details=details_text,
        urgency="Unknown",
        download_size_bytes=download_size,
    )
    return ResolvedAppImageUpdate(
        record=record,
        download_url=download_url,
        asset_name=asset_name,
        sha256=sha256,
        checksum_verified=bool(sha256),
    )


def check_appimage_update(
    app: ApplicationRecord,
    source_spec: str,
) -> Optional[UpdateRecord]:
    """Return an ``UpdateRecord`` if ``source_spec`` advertises a newer release for ``app``."""
    resolved = resolve_appimage_update(app, source_spec)
    return resolved.record if resolved is not None else None


def _is_safe_appimage_filename(name: str) -> bool:
    if not isinstance(name, str) or not name:
        return False
    if any(ch in name for ch in ("/", "\\", "\r", "\n", "\x00")):
        return False
    if name in (".", "..") or Path(name).name != name:
        return False
    return name.lower().endswith(".appimage")


def _split_exec_suffix(raw: str) -> str:
    raw = raw.strip()
    if not raw:
        return ""
    if raw[0] == '"':
        idx = 1
        while idx < len(raw):
            if raw[idx] == "\\" and idx + 1 < len(raw):
                idx += 2
                continue
            if raw[idx] == '"':
                return raw[idx + 1 :]
            idx += 1
        return ""
    if raw[0] == "'":
        end = raw.find("'", 1)
        return raw[end + 1 :] if end != -1 else ""
    parts = raw.split(None, 1)
    return f" {parts[1]}" if len(parts) > 1 else ""


def _update_desktop_launchers(old_path: Path, new_path: Path) -> list[Path]:
    from ulum.adapters.appimage import (
        AppImageAdapter,
        _escape_desktop_exec,
        _parse_desktop_exec,
    )

    failed: list[Path] = []
    desktop_dir = AppImageAdapter.get_desktop_dir()
    if not desktop_dir.is_dir():
        return failed

    old_resolved = old_path.resolve()
    escaped_new = _escape_desktop_exec(new_path)
    safe_version = re.sub(r"[\r\n]+", " ", new_path.stem).strip()
    modified = 0

    for dfile in desktop_dir.glob("*.desktop"):
        if dfile.is_symlink() or not dfile.is_file():
            continue
        try:
            content = dfile.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        lines = content.splitlines(keepends=True)
        matched = False
        new_lines: list[str] = []
        for line in lines:
            ending = "\n" if line.endswith("\n") else ""
            stripped = line[:-1] if ending else line
            if stripped.startswith("Exec="):
                parsed = _parse_desktop_exec(stripped)
                if parsed is not None:
                    try:
                        if parsed.resolve() == old_resolved:
                            suffix = _split_exec_suffix(stripped.split("Exec=", 1)[1])
                            new_lines.append(f'Exec="{escaped_new}"{suffix}{ending}')
                            matched = True
                            continue
                    except OSError:
                        pass
            new_lines.append(line)

        if not matched:
            continue

        final_lines: list[str] = []
        for line in new_lines:
            ending = "\n" if line.endswith("\n") else ""
            stripped = line[:-1] if ending else line
            if stripped.startswith("X-AppImage-Version="):
                final_lines.append(f"X-AppImage-Version={safe_version}{ending}")
            else:
                final_lines.append(line)

        tmp_desktop: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=desktop_dir,
                prefix=f".{dfile.name}.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_desktop = Path(fh.name)
                fh.write("".join(final_lines))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_desktop, dfile)
            tmp_desktop = None
            modified += 1
        except OSError as exc:
            logger.warning("Failed updating desktop launcher %s: %s", dfile, exc)
            failed.append(dfile)
        finally:
            if tmp_desktop is not None:
                tmp_desktop.unlink(missing_ok=True)

    if modified and shutil.which("update-desktop-database"):
        try:
            subprocess.run(
                ["update-desktop-database", str(desktop_dir)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except OSError:
            pass

    return failed


def atomic_replace_appimage(
    target_path: Path,
    download_url: str,
    expected_sha256: Optional[str] = None,
    new_filename: Optional[str] = None,
    require_sha256: bool = False,
) -> ExecutionResult:
    """Download, verify, and atomically swap an AppImage with 1-generation ``.bak`` rollback."""
    if not _is_allowed_https_url(download_url, ALLOWED_DOWNLOAD_HOSTS):
        return ExecutionResult(
            success=False,
            exit_code=1,
            stderr="Untrusted or non-HTTPS download URL. Only allowed GitHub HTTPS hosts are permitted.",
            error_summary="Untrusted download URL",
        )

    expected_sha = ""
    if expected_sha256 is not None:
        expected_sha = str(expected_sha256).strip().lower()
        if expected_sha and not _SHA256_HEX_RE.match(expected_sha):
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr="Invalid expected SHA256 digest format.",
                error_summary="Invalid SHA256 digest",
            )
    if require_sha256 and not expected_sha:
        return ExecutionResult(
            success=False,
            exit_code=1,
            stderr="SHA256 checksum is required for AppImage replacement; refusing unverified binary.",
            error_summary="Unverified AppImage: SHA256 missing",
        )

    target = Path(target_path)
    if target.is_symlink() or not target.is_file():
        return ExecutionResult(
            success=False,
            exit_code=1,
            stderr=f"Target AppImage must be an existing regular file (not a symlink): {target}",
            error_summary="Invalid target AppImage path",
        )

    parent_dir = target.parent.resolve()
    if new_filename is not None:
        if not _is_safe_appimage_filename(new_filename):
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr=f"Invalid destination AppImage filename: {new_filename!r}",
                error_summary="Invalid AppImage filename",
            )
        dest_path = parent_dir / new_filename
        if parent_dir not in dest_path.parents or dest_path.is_symlink():
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr=f"Unsafe destination AppImage path: {dest_path}",
                error_summary="Invalid destination path",
            )
    else:
        dest_path = parent_dir / target.name

    backup_path = parent_dir / f"{target.name}.bak"
    if backup_path.is_symlink():
        return ExecutionResult(
            success=False,
            exit_code=1,
            stderr=f"Refusing to overwrite symlinked backup file: {backup_path}",
            error_summary="Unsafe backup path",
        )

    tmp_path: Optional[Path] = None
    try:
        req = urllib.request.Request(download_url, headers={"User-Agent": f"ULUM/{__version__}"})
        hasher = hashlib.sha256()
        total_bytes = 0
        magic_buf = bytearray()

        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=parent_dir,
            prefix=f".{dest_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_fh:
            tmp_path = Path(tmp_fh.name)
            with _open_pinned_url(
                req,
                timeout=_DOWNLOAD_TIMEOUT_SECONDS,
                allowed_hosts=ALLOWED_DOWNLOAD_HOSTS,
            ) as resp:
                while True:
                    chunk = resp.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > MAX_APPIMAGE_BYTES:
                        return ExecutionResult(
                            success=False,
                            exit_code=1,
                            stderr=f"Downloaded AppImage exceeds maximum allowed size ({MAX_APPIMAGE_BYTES // (1024 * 1024)} MB).",
                            error_summary="AppImage download too large",
                        )
                    if len(magic_buf) < len(_ELF_MAGIC):
                        need = len(_ELF_MAGIC) - len(magic_buf)
                        magic_buf.extend(chunk[:need])
                        if len(magic_buf) == len(_ELF_MAGIC) and bytes(magic_buf) != _ELF_MAGIC:
                            return ExecutionResult(
                                success=False,
                                exit_code=1,
                                stderr="Downloaded payload is not a valid ELF binary.",
                                error_summary="Invalid ELF AppImage payload",
                            )
                    hasher.update(chunk)
                    tmp_fh.write(chunk)
            tmp_fh.flush()
            os.fsync(tmp_fh.fileno())

        if bytes(magic_buf) != _ELF_MAGIC:
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr="Downloaded payload is empty or not a valid ELF binary.",
                error_summary="Invalid ELF AppImage payload",
            )

        actual_sha = hasher.hexdigest().lower()
        unverified_warning = ""
        if expected_sha and actual_sha != expected_sha:
            return ExecutionResult(
                success=False,
                exit_code=1,
                stderr=f"SHA256 checksum mismatch! Expected: {expected_sha}, Got: {actual_sha}.",
                error_summary="Checksum mismatch: AppImage refused",
            )
        if not expected_sha:
            unverified_warning = "Warning: AppImage updated without a published SHA256 checksum."
            logger.warning("%s (%s)", unverified_warning, target)

        orig_mode = stat.S_IMODE(target.stat().st_mode)
        new_mode = orig_mode | stat.S_IXUSR
        if new_mode & stat.S_IRGRP:
            new_mode |= stat.S_IXGRP
        if new_mode & stat.S_IROTH:
            new_mode |= stat.S_IXOTH
        os.chmod(tmp_path, new_mode)

        shutil.copy2(target, backup_path)
        os.replace(tmp_path, dest_path)
        tmp_path = None

        if dest_path != parent_dir / target.name:
            failed_launchers = _update_desktop_launchers(target, dest_path)
            if failed_launchers:
                names = ", ".join(p.name for p in failed_launchers)
                warn_msg = (
                    f"Updated binary to {dest_path}, but failed updating desktop launcher(s) "
                    f"({names}); kept superseded binary {target} intact."
                )
                logger.warning(warn_msg)
                return ExecutionResult(
                    success=True,
                    exit_code=0,
                    stdout=f"Updated AppImage to {dest_path} (backup: {backup_path.name}).",
                    stderr=warn_msg,
                )
            target.unlink(missing_ok=True)

        return ExecutionResult(
            success=True,
            exit_code=0,
            stdout=f"Updated AppImage to {dest_path} (backup: {backup_path.name}).",
            stderr=unverified_warning,
        )
    except (urllib.error.URLError, OSError, ValueError) as exc:
        logger.error("AppImage atomic replacement failed for %s: %s", target, exc)
        return ExecutionResult(
            success=False,
            exit_code=1,
            stderr=str(exc),
            error_summary=f"AppImage update failed: {exc}",
        )
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
