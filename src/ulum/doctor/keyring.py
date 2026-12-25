"""Read-only GPG keyring expiry inspection and DEB822 APT source helpers."""
import datetime
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from ulum.utils.logging import logger
from ulum.utils.process import command_exists, run_cmd

EXPIRING_SOON_DAYS = 30
_SECONDS_PER_DAY = 86400

_DEB822_FIELD_RE = re.compile(r"^([A-Za-z][A-Za-z-]*):\s*(.*)$")
_ULUM_DISABLED_RE = re.compile(r"^#\s*DISABLED BY ULUM(?:\s*\([^)]*\))?:\s?(.*)$")
_LIST_SIGNED_BY_RE = re.compile(r"(?:^|\s)signed-by=([^\s\]]+)")
_LIST_OPTIONS_RE = re.compile(r"^(?:#\s*(?:DISABLED BY ULUM(?:\s*\([^)]*\))?:\s*)?)?(?:deb|deb-src)\s+\[([^\]]+)\]")
_PGP_ARMOR_RE = re.compile(r"-----BEGIN PGP\b", re.IGNORECASE)
_COMPACT_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})$")


def _parse_gpg_timestamp(raw: str) -> Optional[float]:
    value = raw.strip()
    if not value:
        return None
    if value.isdigit():
        return float(int(value))
    m = _COMPACT_DATE_RE.match(value)
    if m:
        year, month, day, hour, minute, second = (int(g) for g in m.groups())
        try:
            dt = datetime.datetime(year, month, day, hour, minute, second, tzinfo=datetime.timezone.utc)
        except ValueError:
            return None
        return dt.timestamp()
    return None


def _parse_gpg_colons(output: str, keyring_path: Path, current_ts: float) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    expired: List[Dict[str, Any]] = []
    expiring_soon: List[Dict[str, Any]] = []
    soon_cutoff = current_ts + EXPIRING_SOON_DAYS * _SECONDS_PER_DAY

    current_key: Optional[Dict[str, Any]] = None

    def _finalize(key: Optional[Dict[str, Any]]) -> None:
        if not key:
            return
        expires_ts: Optional[float] = key.pop("_expires_ts")
        validity: str = key.pop("_validity")
        is_expired = validity == "e" or (expires_ts is not None and expires_ts <= current_ts)
        if expires_ts is not None:
            key["expires_at"] = datetime.datetime.fromtimestamp(expires_ts, tz=datetime.timezone.utc).isoformat()
            key["days_remaining"] = int((expires_ts - current_ts) // _SECONDS_PER_DAY)
        else:
            key["expires_at"] = None
            key["days_remaining"] = None

        if is_expired:
            key["reason"] = "expired"
            expired.append(key)
        elif expires_ts is not None and current_ts < expires_ts <= soon_cutoff:
            key["reason"] = "expiring_soon"
            expiring_soon.append(key)

    for line in output.splitlines():
        if not line:
            continue
        fields = line.split(":")
        rec_type = fields[0]
        if rec_type == "pub":
            _finalize(current_key)
            validity = fields[1] if len(fields) > 1 else ""
            key_id = fields[4] if len(fields) > 4 else ""
            expires_raw = fields[6] if len(fields) > 6 else ""
            current_key = {
                "keyring": str(keyring_path),
                "key_id": key_id,
                "fingerprint": "",
                "uid": "",
                "_validity": validity,
                "_expires_ts": _parse_gpg_timestamp(expires_raw),
            }
        elif rec_type == "fpr" and current_key is not None and not current_key["fingerprint"]:
            if len(fields) > 9:
                current_key["fingerprint"] = fields[9]
        elif rec_type == "uid" and current_key is not None and not current_key["uid"]:
            if len(fields) > 9:
                current_key["uid"] = fields[9]
        elif rec_type in ("sub", "sec", "ssb"):
            # Do not let subkey fingerprints overwrite primary key fingerprint.
            pass

    _finalize(current_key)
    return expired, expiring_soon


def _is_nonempty_regular_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _dedupe_paths(paths: Sequence[Path]) -> List[Path]:
    result: List[Path] = []
    seen: Set[str] = set()
    for p in paths:
        raw = str(p)
        if not raw or "\n" in raw or _PGP_ARMOR_RE.search(raw):
            continue
        try:
            key = os.path.normpath(str(p.resolve()))
        except OSError:
            key = os.path.normpath(raw)
        if key in seen:
            continue
        seen.add(key)
        result.append(p)
    return result


def inspect_keyrings(
    trusted_dir: Path = Path("/etc/apt/trusted.gpg.d"),
    legacy_keyring: Path = Path("/etc/apt/trusted.gpg"),
    extra_keyrings: Sequence[Path] = (),
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Inspect APT GPG keyrings strictly read-only for deprecated/expired/expiring keys."""
    current_ts = float(now if now is not None else datetime.datetime.now(datetime.timezone.utc).timestamp())
    deprecated = _is_nonempty_regular_file(legacy_keyring)

    candidates: List[Path] = []
    if deprecated:
        candidates.append(legacy_keyring)

    try:
        if trusted_dir.is_dir():
            for pattern in ("*.gpg", "*.asc"):
                candidates.extend(sorted(trusted_dir.glob(pattern)))
    except OSError as exc:
        logger.warning("Could not list keyring directory %s: %s", trusted_dir, exc)

    candidates.extend(extra_keyrings)
    keyring_paths = _dedupe_paths(candidates)

    if not command_exists("gpg"):
        return {
            "deprecated_trusted_gpg": deprecated,
            "expired_keys": [],
            "expiring_soon_keys": [],
        }

    expired_keys: List[Dict[str, Any]] = []
    expiring_soon_keys: List[Dict[str, Any]] = []

    for kr_path in keyring_paths:
        try:
            if not kr_path.is_file() or not os.access(kr_path, os.R_OK):
                logger.debug("Skipping unreadable or missing keyring: %s", kr_path)
                continue
            res = run_cmd(
                ["gpg", "--batch", "--no-tty", "--show-keys", "--with-colons", "--", str(kr_path)],
                require_root=False,
                timeout=15,
                env={"LC_ALL": "C.UTF-8"},
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("Skipping keyring %s due to error: %s", kr_path, exc)
            continue

        if res.returncode != 0 or not res.stdout:
            logger.debug("gpg failed for %s (exit %s)", kr_path, res.returncode)
            continue

        exp, soon = _parse_gpg_colons(res.stdout, kr_path, current_ts)
        expired_keys.extend(exp)
        expiring_soon_keys.extend(soon)

    return {
        "deprecated_trusted_gpg": deprecated,
        "expired_keys": expired_keys,
        "expiring_soon_keys": expiring_soon_keys,
    }


def _extract_signed_by(raw_values: List[str]) -> Tuple[Optional[str], List[str], bool]:
    joined = "\n".join(raw_values).strip()
    if not joined:
        return None, [], False
    if _PGP_ARMOR_RE.search(joined):
        return None, [], True

    paths: List[str] = []
    for chunk in raw_values:
        for token in chunk.replace(",", " ").split():
            if not token or token == ".":
                continue
            if token.startswith("/") or token.endswith((".gpg", ".asc", ".kbx")):
                paths.append(token)
    return (paths[0] if paths else None), paths, False


def parse_deb822_stanzas(content: str, file_path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Parse DEB822 .sources stanzas, gracefully skipping malformed blocks and inline PGP keys."""
    lines = content.splitlines()
    blocks: List[Tuple[int, int, List[str]]] = []

    idx = 0
    total = len(lines)
    while idx < total:
        if not lines[idx].strip():
            idx += 1
            continue
        start = idx
        while idx < total and lines[idx].strip():
            idx += 1
        blocks.append((start + 1, idx, lines[start:idx]))

    stanzas: List[Dict[str, Any]] = []
    stanza_index = 0
    source_label = str(file_path) if file_path is not None else "<memory>"

    for start_line, end_line, block_lines in blocks:
        non_empty = [ln for ln in block_lines if ln.strip()]
        if not non_empty:
            continue

        # Detect stanzas previously commented out line-by-line by ULUM (allowing plain # comments).
        has_ulum_disabled = any(_ULUM_DISABLED_RE.match(ln.strip()) for ln in non_empty)
        all_ulum_disabled = has_ulum_disabled and all(
            _ULUM_DISABLED_RE.match(ln.strip()) or ln.strip().startswith("#") for ln in non_empty
        )
        working_lines: List[str] = []
        if all_ulum_disabled:
            for ln in block_lines:
                m = _ULUM_DISABLED_RE.match(ln.strip())
                working_lines.append(m.group(1) if m else ln)
        else:
            working_lines = list(block_lines)

        fields: Dict[str, List[str]] = {}
        current_key: Optional[str] = None
        malformed = False
        has_non_comment = False

        for raw_line in working_lines:
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            has_non_comment = True
            if raw_line[0] in (" ", "\t"):
                if current_key is None:
                    logger.warning("Skipping malformed DEB822 stanza in %s:%d (unexpected continuation)", source_label, start_line)
                    malformed = True
                    break
                fields.setdefault(current_key, []).append(stripped)
                continue

            match = _DEB822_FIELD_RE.match(raw_line)
            if not match:
                logger.warning("Skipping malformed DEB822 stanza in %s:%d (invalid field syntax)", source_label, start_line)
                malformed = True
                break
            current_key = match.group(1).lower()
            value = match.group(2).strip()
            fields.setdefault(current_key, [])
            if value:
                fields[current_key].append(value)

        if malformed or not has_non_comment:
            continue

        uris = " ".join(fields.get("uris", [])).split()
        suites = " ".join(fields.get("suites", [])).split()
        if not uris or not suites:
            logger.warning("Skipping incomplete DEB822 stanza in %s:%d (missing URIs or Suites)", source_label, start_line)
            continue

        types = " ".join(fields.get("types", ["deb"])).split() or ["deb"]
        components = " ".join(fields.get("components", [])).split()

        enabled_vals = " ".join(fields.get("enabled", [])).strip().lower()
        if enabled_vals and enabled_vals not in ("yes", "no"):
            logger.warning("Skipping malformed DEB822 stanza in %s:%d (invalid Enabled value %r)", source_label, start_line, enabled_vals)
            continue
        enabled = (not all_ulum_disabled) and (enabled_vals != "no")

        signed_by, signed_by_paths, signed_by_inline = _extract_signed_by(fields.get("signed-by", []))
        stanza_index += 1
        stanzas.append({
            "file": str(file_path) if file_path is not None else "",
            "stanza": stanza_index,
            "line": start_line,
            "end_line": end_line,
            "types": types,
            "uris": uris,
            "uri": uris[0],
            "suites": suites,
            "components": components,
            "enabled": enabled,
            "disabled_by_ulum": all_ulum_disabled,
            "signed_by": signed_by,
            "signed_by_paths": signed_by_paths,
            "signed_by_inline": signed_by_inline,
            "raw": "\n".join(block_lines),
        })

    return stanzas


def collect_signed_by_keyrings(
    sources_dir: Path = Path("/etc/apt/sources.list.d"),
    primary_sources: Path = Path("/etc/apt/sources.list"),
) -> List[Path]:
    """Collect unique filesystem keyring paths referenced via Signed-By across APT sources."""
    raw_paths: List[Path] = []

    list_files: List[Path] = []
    if primary_sources.exists():
        list_files.append(primary_sources)
    sources_files: List[Path] = []
    try:
        if sources_dir.is_dir():
            list_files.extend(sorted(sources_dir.glob("*.list")))
            sources_files.extend(sorted(sources_dir.glob("*.sources")))
    except OSError as exc:
        logger.warning("Could not scan APT sources directory %s: %s", sources_dir, exc)

    for lfile in list_files:
        try:
            content = lfile.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            logger.debug("Could not read %s: %s", lfile, exc)
            continue
        for line in content.splitlines():
            m_opts = _LIST_OPTIONS_RE.match(line.strip())
            if not m_opts:
                continue
            m_sb = _LIST_SIGNED_BY_RE.search(m_opts.group(1))
            if m_sb:
                sb_val = m_sb.group(1).strip()
                if sb_val and not _PGP_ARMOR_RE.search(sb_val):
                    raw_paths.append(Path(sb_val))

    for sfile in sources_files:
        try:
            content = sfile.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            logger.debug("Could not read %s: %s", sfile, exc)
            continue
        for stanza in parse_deb822_stanzas(content, sfile):
            for sb_path in stanza.get("signed_by_paths", []):
                raw_paths.append(Path(sb_path))

    return _dedupe_paths(raw_paths)
