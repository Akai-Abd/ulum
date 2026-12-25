"""Pure-Python ELF64 .upd_info parser for AppImage update detection."""

from __future__ import annotations

import os
import re
import struct
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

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
