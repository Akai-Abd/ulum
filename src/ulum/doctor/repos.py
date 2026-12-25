import datetime
import hashlib
import os
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse
from ulum.core.config import get_user_home
from ulum.core.system import parse_os_release
from ulum.db.database import get_db_path, init_db
from ulum.db.repository import Repository
from ulum.doctor.keyring import parse_deb822_stanzas
from ulum.utils.logging import logger
from ulum.utils.process import command_exists, run_cmd

_LIST_ENTRY_RE = re.compile(
    r"^(deb|deb-src)(?:\s+\[([^\]]+)\])?\s+"
    r"((?:https?|ftp|file|mirror(?:\+(?:https?|file))?|tor\+https?|tor\+http|copy|cdrom):\S+)"
    r"\s+(\S+)(?:\s+(.*))?$"
)
_ULUM_DISABLED_LINE_RE = re.compile(r"^#\s*DISABLED BY ULUM(?:\s*\([^)]*\))?:\s?(.*)$")
_LIST_SIGNED_BY_RE = re.compile(r"(?:^|\s)signed-by=([^\s\]]+)")
_UBUNTU_ARCHIVE_HOSTS = (
    "ubuntu.com",
    "ppa.launchpadcontent.net",
    "ppa.launchpad.net",
    "archive.canonical.com",
)
_UBUNTU_CODENAMES = frozenset({
    "trusty",
    "xenial",
    "bionic",
    "focal",
    "jammy",
    "kinetic",
    "lunar",
    "mantic",
    "noble",
    "oracular",
    "plucky",
    "questing",
    "resolute",
})
_SUITE_SUFFIX_RE = re.compile(r"-(updates|security|backports|proposed|dbgsym)$")


class AptRepoDoctor:
    """Diagnoses and repairs broken, obsolete, or 404 APT repositories."""

    SOURCES_DIR = Path("/etc/apt/sources.list.d")
    PRIMARY_SOURCES = Path("/etc/apt/sources.list")

    @classmethod
    def check_broken_sources(cls, allow_list: Optional[List[str]] = None) -> Tuple[List[Dict[str, Any]], str]:
        """Runs apt-get update to detect repositories returning 404 or missing release files."""
        if not command_exists("apt-get"):
            return [], "APT is not available on this system."

        res = run_cmd(["apt-get", "update"], require_root=True)
        output = (res.stdout or "") + "\n" + (res.stderr or "")

        broken_urls: List[Dict[str, str]] = []

        # Patterns for 404 or broken release files
        p404 = re.compile(r"Failed to fetch\s+([^\s]+)\s+404\s+Not Found", re.IGNORECASE)
        p_no_release = re.compile(r"The repository '([^\s]+)[^']*' does not have a Release file", re.IGNORECASE)
        p_gpg = re.compile(r"GPG error:\s+([^\s]+)", re.IGNORECASE)

        for line in output.splitlines():
            line = line.strip()
            m1 = p404.search(line)
            if m1:
                broken_urls.append({"url": m1.group(1), "reason": "404 Not Found"})
                continue
            m2 = p_no_release.search(line)
            if m2:
                broken_urls.append({"url": m2.group(1), "reason": "Missing Release file (obsolete distro)"})
                continue
            m3 = p_gpg.search(line)
            if m3:
                broken_urls.append({"url": m3.group(1), "reason": "GPG / key verification failure"})

        matched_entries = cls.find_source_files_for_urls(broken_urls, allow_list=allow_list)
        return matched_entries, output

    @classmethod
    def _normalize_url(cls, url: str) -> str:
        """Strips protocol and trailing parts for fuzzy matching in sources files."""
        clean = re.sub(r"^https?://", "", url).split("/dists/")[0].strip("/")
        return clean

    @classmethod
    def find_source_files_for_urls(
        cls, broken_urls: List[Dict[str, str]], allow_list: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """Maps detected broken URLs back to specific files and line numbers in /etc/apt."""
        results: List[Dict[str, Any]] = []
        if not broken_urls:
            return results

        allow_patterns = allow_list or []

        target_files: List[Path] = []
        if cls.PRIMARY_SOURCES.exists():
            target_files.append(cls.PRIMARY_SOURCES)
        if cls.SOURCES_DIR.exists():
            for p in cls.SOURCES_DIR.glob("*.list"):
                target_files.append(p)
            for p in cls.SOURCES_DIR.glob("*.sources"):
                target_files.append(p)

        for target in target_files:
            try:
                content = target.read_text(encoding="utf-8", errors="ignore")
            except Exception as e:
                logger.warning("Could not read %s: %s", target, e)
                continue

            lines = content.splitlines()
            for idx, line in enumerate(lines, start=1):
                raw = line.strip()
                if not raw or raw.startswith("#"):
                    continue

                # Check allow-list
                if any(allow_pat in raw for allow_pat in allow_patterns):
                    continue

                for b in broken_urls:
                    url_key = cls._normalize_url(b["url"])
                    if url_key and url_key in raw:
                        results.append({
                            "file": str(target),
                            "line_number": idx,
                            "line_content": line,
                            "url": b["url"],
                            "reason": b["reason"],
                            "file_type": "sources" if target.suffix == ".sources" else "list",
                        })
                        break

        return results

    @classmethod
    def create_backup(cls, file_path: Path) -> Path:
        """Creates a timestamped backup before modifying any sources list."""
        ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup_path = file_path.parent / f"{file_path.name}.ulum-backup-{ts}"
        try:
            if os.geteuid() == 0 or os.access(file_path.parent, os.W_OK):
                shutil.copy2(file_path, backup_path)
            else:
                cp_res = run_cmd(["cp", str(file_path), str(backup_path)], require_root=True)
                if cp_res.returncode != 0:
                    raise RuntimeError((cp_res.stderr or "").strip() or f"cp exited with code {cp_res.returncode}")
            logger.info("Created repository backup: %s", backup_path)
            return backup_path
        except Exception as e:
            logger.warning("Failed to create local backup in sources directory: %s", e)
            fallback_dir = get_user_home() / ".local" / "share" / "ulum" / "backups"
            fallback_dir.mkdir(parents=True, exist_ok=True)
            fallback_backup = fallback_dir / f"{file_path.name}.ulum-backup-{ts}"
            shutil.copy2(file_path, fallback_backup)
            return fallback_backup

    @classmethod
    def _write_source_file(cls, file_path: Path, new_content: str) -> Tuple[bool, str]:
        """Writes an APT source file directly if writable, or via allow-listed ulum-helper repo-copy."""
        if os.geteuid() == 0 or os.access(file_path, os.W_OK):
            file_path.write_text(new_content, encoding="utf-8")
            return True, ""

        tmp_name = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir="/tmp", delete=False) as tf:
                tf.write(new_content)
                tmp_name = tf.name
            cp_res = run_cmd(["cp", tmp_name, str(file_path)], require_root=True)
            if cp_res.returncode != 0:
                err = (cp_res.stderr or "").strip() or f"cp exited with code {cp_res.returncode}"
                return False, f"Failed updating {file_path}: {err}"
            return True, ""
        finally:
            if tmp_name and os.path.exists(tmp_name):
                os.unlink(tmp_name)

    @staticmethod
    def _canonical_uri(uri: str) -> str:
        parsed = urlparse(uri.strip())
        if parsed.scheme and parsed.netloc:
            path = parsed.path.rstrip("/")
            return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"
        return uri.strip().rstrip("/").lower()

    @staticmethod
    def _is_ubuntu_uri(uri: str) -> bool:
        host = (urlparse(uri).hostname or "").lower()
        return any(host == d or host.endswith(f".{d}") for d in _UBUNTU_ARCHIVE_HOSTS)

    @staticmethod
    def _make_repo_id(file_path: str, fmt: str, locator: int, uri: str, suites: List[str]) -> str:
        key = f"{file_path}|{fmt}|{locator}|{uri}|{' '.join(sorted(suites))}"
        return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]

    @classmethod
    def _load_repo_fixes(cls, db_path: Optional[Path] = None) -> List[Dict[str, Any]]:
        target = db_path if db_path is not None else get_db_path()
        if not target.exists():
            return []
        conn = None
        try:
            conn = sqlite3.connect(str(target), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            return Repository(conn).get_repo_fixes()
        except Exception as exc:
            logger.debug("Could not read repo_fixes from %s: %s", target, exc)
            return []
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    @classmethod
    def _expected_ubuntu_codename(cls, os_release_path: Path = Path("/etc/os-release")) -> str:
        try:
            info = parse_os_release(os_release_path)
        except OSError:
            return ""
        ubuntu_codename = info.get("UBUNTU_CODENAME", "").strip().lower()
        if ubuntu_codename:
            return ubuntu_codename
        if info.get("ID", "").strip().lower() == "ubuntu":
            return info.get("VERSION_CODENAME", "").strip().lower()
        return ""

    @classmethod
    def list_repositories(
        cls,
        db_path: Optional[Path] = None,
        os_release_path: Path = Path("/etc/os-release"),
    ) -> List[Dict[str, Any]]:
        """Return structured APT repositories (.list and DEB822 .sources) with health metadata."""
        entries: List[Dict[str, Any]] = []

        list_files: List[Path] = []
        if cls.PRIMARY_SOURCES.exists():
            list_files.append(cls.PRIMARY_SOURCES)
        sources_files: List[Path] = []
        try:
            if cls.SOURCES_DIR.is_dir():
                list_files.extend(sorted(cls.SOURCES_DIR.glob("*.list")))
                sources_files.extend(sorted(cls.SOURCES_DIR.glob("*.sources")))
        except OSError as exc:
            logger.warning("Could not list %s: %s", cls.SOURCES_DIR, exc)

        for target in list_files:
            try:
                content = target.read_text(encoding="utf-8", errors="ignore")
            except OSError as exc:
                logger.debug("Could not read %s: %s", target, exc)
                continue
            for idx, raw_line in enumerate(content.splitlines(), start=1):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                enabled = True
                candidate = stripped
                if stripped.startswith("#"):
                    m_disabled = _ULUM_DISABLED_LINE_RE.match(stripped)
                    if m_disabled:
                        candidate = m_disabled.group(1).strip()
                    else:
                        candidate = stripped.lstrip("#").strip()
                    enabled = False
                m = _LIST_ENTRY_RE.match(candidate)
                if not m:
                    continue
                entry_type, opts, uri, suite, rest = m.groups()
                components = rest.split() if rest else []
                signed_by = None
                if opts:
                    m_sb = _LIST_SIGNED_BY_RE.search(opts)
                    if m_sb:
                        signed_by = m_sb.group(1).strip()
                file_str = str(target)
                entries.append({
                    "id": cls._make_repo_id(file_str, "list", idx, uri, [suite]),
                    "file": file_str,
                    "line": idx,
                    "end_line": idx,
                    "stanza": None,
                    "format": "list",
                    "types": [entry_type],
                    "uris": [uri],
                    "uri": uri,
                    "suites": [suite],
                    "components": components,
                    "enabled": enabled,
                    "signed_by": signed_by,
                    "signed_by_inline": False,
                    "duplicate": False,
                    "codename_mismatch": False,
                    "last_failure": None,
                    "raw": raw_line,
                })

        for target in sources_files:
            try:
                content = target.read_text(encoding="utf-8", errors="ignore")
            except OSError as exc:
                logger.debug("Could not read %s: %s", target, exc)
                continue
            for stanza in parse_deb822_stanzas(content, target):
                file_str = str(target)
                entries.append({
                    "id": cls._make_repo_id(file_str, "sources", stanza["stanza"], stanza["uri"], stanza["suites"]),
                    "file": file_str,
                    "line": stanza["line"],
                    "end_line": stanza["end_line"],
                    "stanza": stanza["stanza"],
                    "format": "sources",
                    "types": stanza["types"],
                    "uris": stanza["uris"],
                    "uri": stanza["uri"],
                    "suites": stanza["suites"],
                    "components": stanza["components"],
                    "enabled": stanza["enabled"],
                    "signed_by": stanza["signed_by"],
                    "signed_by_inline": stanza["signed_by_inline"],
                    "duplicate": False,
                    "codename_mismatch": False,
                    "last_failure": None,
                    "raw": stanza["raw"],
                })

        # Duplicate detection across enabled entries
        key_to_ids: Dict[Tuple[str, str, str, str], Set[str]] = {}
        entry_keys: List[List[Tuple[str, str, str, str]]] = []
        for entry in entries:
            keys: List[Tuple[str, str, str, str]] = []
            if entry["enabled"]:
                comps = entry["components"] or [""]
                for etype in entry["types"]:
                    for uri in entry["uris"]:
                        norm_uri = cls._canonical_uri(uri)
                        for suite in entry["suites"]:
                            for comp in comps:
                                k = (etype, norm_uri, suite, comp)
                                keys.append(k)
                                key_to_ids.setdefault(k, set()).add(entry["id"])
            entry_keys.append(keys)

        for entry, keys in zip(entries, entry_keys):
            if keys and any(len(key_to_ids.get(k, ())) > 1 for k in keys):
                entry["duplicate"] = True

        # Ubuntu release codename mismatch detection
        expected_codename = cls._expected_ubuntu_codename(os_release_path)
        if expected_codename:
            for entry in entries:
                if not entry["enabled"]:
                    continue
                if not any(cls._is_ubuntu_uri(u) for u in entry["uris"]):
                    continue
                for suite in entry["suites"]:
                    base_suite = _SUITE_SUFFIX_RE.sub("", suite.strip().lower())
                    if base_suite in _UBUNTU_CODENAMES and base_suite != expected_codename:
                        entry["codename_mismatch"] = True
                        break

        # Last failure lookup from repo_fixes table (ordered newest-first)
        fixes = cls._load_repo_fixes(db_path=db_path)
        if fixes:
            for entry in entries:
                for fix in fixes:
                    if fix.get("file_path") != entry["file"]:
                        continue
                    fix_line = fix.get("line_number")
                    if fix_line is None or (entry["line"] <= fix_line <= entry["end_line"]):
                        entry["last_failure"] = {
                            "id": fix.get("id"),
                            "error": fix.get("error"),
                            "status": fix.get("status"),
                            "created_at": fix.get("created_at"),
                            "first_failed_at": fix.get("first_failed_at"),
                            "backup_path": fix.get("backup_path"),
                        }
                        break

        return entries

    @classmethod
    def set_repository_enabled(
        cls,
        repo_id: str,
        enabled: bool,
        dry_run: bool = False,
        db_path: Optional[Path] = None,
        os_release_path: Path = Path("/etc/os-release"),
    ) -> Tuple[bool, str]:
        """Enable or disable a single APT repository entry by ID and update repo_fixes."""
        entries = cls.list_repositories(db_path=db_path, os_release_path=os_release_path)
        entry = next((e for e in entries if e["id"] == repo_id), None)
        if entry is None:
            return False, f"Repository '{repo_id}' not found."

        action_word = "enable" if enabled else "disable"
        if entry["enabled"] == enabled:
            return True, f"Repository '{repo_id}' is already {action_word}d."

        file_path = Path(entry["file"])
        if dry_run:
            return True, f"Dry-run: Would {action_word} repository in {file_path}:{entry['line']}"

        try:
            backup_path = cls.create_backup(file_path)
            content = file_path.read_text(encoding="utf-8")
            lines = content.splitlines()
            start_idx = entry["line"] - 1
            end_idx = entry["end_line"] - 1

            if start_idx < 0 or end_idx >= len(lines):
                return False, f"Line range out of bounds in {file_path}."

            if entry["format"] == "list":
                orig_line = lines[start_idx]
                if not enabled:
                    lines[start_idx] = f"# DISABLED BY ULUM (manual): {orig_line}"
                else:
                    stripped = orig_line.strip()
                    m_disabled = _ULUM_DISABLED_LINE_RE.match(stripped)
                    if m_disabled:
                        lines[start_idx] = m_disabled.group(1)
                    else:
                        lines[start_idx] = re.sub(r"^\s*#\s*", "", orig_line)
            else:
                stanza_lines = lines[start_idx : end_idx + 1]
                # Unwrap ULUM line-level comments if present before setting Enabled field
                unwrapped = []
                for ln in stanza_lines:
                    m_disabled = _ULUM_DISABLED_LINE_RE.match(ln.strip())
                    unwrapped.append(m_disabled.group(1) if m_disabled else ln)
                target_val = "yes" if enabled else "no"
                replaced = False
                for idx, ln in enumerate(unwrapped):
                    if re.match(r"^Enabled\s*:", ln.strip(), re.IGNORECASE):
                        unwrapped[idx] = f"Enabled: {target_val}"
                        replaced = True
                        break
                if not replaced and not enabled:
                    unwrapped.append(f"Enabled: {target_val}")
                lines[start_idx : end_idx + 1] = unwrapped

            new_content = "\n".join(lines) + "\n"
            ok, err = cls._write_source_file(file_path, new_content)
            if not ok:
                return False, err
        except Exception as exc:
            return False, f"Failed to {action_word} repository in {file_path}: {exc}"

        # Record state change in repo_fixes
        conn = None
        try:
            target_db = db_path if db_path is not None else get_db_path()
            conn = init_db(target_db)
            repo = Repository(conn)
            if not enabled:
                repo.record_repo_fix(
                    file_path=entry["file"],
                    line_number=entry["line"],
                    line_text=entry.get("raw", ""),
                    error="Manually disabled via repository manager",
                    backup_path=str(backup_path),
                    status="disabled",
                )
            else:
                for fix in repo.get_repo_fixes(status="disabled"):
                    fix_line = fix.get("line_number")
                    if fix.get("file_path") == entry["file"] and (
                        fix_line is None or (entry["line"] <= fix_line <= entry["end_line"])
                    ):
                        repo.mark_repo_fix_restored(fix["id"])
        except Exception as exc:
            logger.warning("Failed updating repo_fixes for %s: %s", repo_id, exc)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

        return True, f"{'Enabled' if enabled else 'Disabled'} repository in {file_path.name}"

    @classmethod
    def disable_repository(cls, repo_id: str, **kwargs: Any) -> Tuple[bool, str]:
        return cls.set_repository_enabled(repo_id, False, **kwargs)

    @classmethod
    def enable_repository(cls, repo_id: str, **kwargs: Any) -> Tuple[bool, str]:
        return cls.set_repository_enabled(repo_id, True, **kwargs)

    @classmethod
    def disable_broken_entry(
        cls,
        entry: Dict[str, Any],
        dry_run: bool = False,
        backup_cache: Optional[Dict[str, str]] = None,
    ) -> Tuple[bool, str]:
        """Disables the broken entry by commenting out the line (or DEB822 stanza) after backing up."""
        file_path = Path(entry["file"])
        if not file_path.exists():
            return False, f"File {file_path} does not exist"

        if dry_run:
            return True, f"Dry-run: Would disable entry in {file_path}:{entry['line_number']}"

        try:
            # Create safety backup once per file per fix batch
            file_key = str(file_path)
            if backup_cache is not None and file_key in backup_cache:
                backup_path = Path(backup_cache[file_key])
            else:
                backup_path = cls.create_backup(file_path)
                if backup_cache is not None:
                    backup_cache[file_key] = str(backup_path)
            entry["backup_path"] = str(backup_path)

            content = file_path.read_text(encoding="utf-8")
            lines = content.splitlines()
            target_line_idx = entry["line_number"] - 1

            if 0 <= target_line_idx < len(lines):
                orig_line = lines[target_line_idx]
                if not orig_line.strip().startswith("#"):
                    reason = entry.get("reason", "broken")
                    if entry.get("file_type") == "sources" or file_path.suffix == ".sources":
                        # Comment out entire DEB822 stanza to avoid leaving malformed apt stanzas
                        start = target_line_idx
                        while start > 0 and lines[start - 1].strip():
                            start -= 1
                        end = target_line_idx
                        while end + 1 < len(lines) and lines[end + 1].strip():
                            end += 1
                        for idx in range(start, end + 1):
                            if lines[idx].strip() and not lines[idx].strip().startswith("#"):
                                lines[idx] = f"# DISABLED BY ULUM ({reason}): {lines[idx]}"
                    else:
                        lines[target_line_idx] = f"# DISABLED BY ULUM ({reason}): {orig_line}"
                    new_content = "\n".join(lines) + "\n"
                    ok, err = cls._write_source_file(file_path, new_content)
                    if not ok:
                        return False, err
                    return True, f"Disabled broken repository in {file_path.name}"
            return False, "Line number out of range or already disabled"
        except Exception as e:
            return False, f"Failed updating {file_path}: {e}"

    @classmethod
    def restore_all_backups(cls) -> Dict[str, Any]:
        """Restores repository files from their most recent .ulum-backup-* files."""
        fallback_dir = get_user_home() / ".local" / "share" / "ulum" / "backups"
        search_dirs = [cls.SOURCES_DIR, cls.PRIMARY_SOURCES.parent, fallback_dir]
        restored = []
        errors = []

        seen_targets = set()
        for sdir in search_dirs:
            if not sdir.exists():
                continue
            backup_files = sorted(sdir.glob("*.ulum-backup-*"), reverse=True)
            for bfile in backup_files:
                # Derive original target name: foo.list.ulum-backup-timestamp -> foo.list
                orig_name = re.sub(r"\.ulum-backup-.*$", "", bfile.name)
                if sdir == fallback_dir:
                    target_file = cls.PRIMARY_SOURCES if orig_name == cls.PRIMARY_SOURCES.name else (cls.SOURCES_DIR / orig_name)
                else:
                    target_file = sdir / orig_name
                if str(target_file) in seen_targets:
                    continue  # already restored from newer backup

                try:
                    if os.geteuid() == 0 or os.access(target_file.parent, os.W_OK):
                        shutil.copy2(bfile, target_file)
                    else:
                        cp_res = run_cmd(["cp", str(bfile), str(target_file)], require_root=True)
                        if cp_res.returncode != 0:
                            err = (cp_res.stderr or "").strip() or f"cp exited with code {cp_res.returncode}"
                            errors.append(f"Failed restoring {target_file}: {err}")
                            continue
                    seen_targets.add(str(target_file))
                    restored.append({"target": str(target_file), "from_backup": str(bfile)})
                    logger.info("Restored %s from %s", target_file, bfile)
                except Exception as e:
                    errors.append(f"Failed restoring {target_file}: {e}")

        return {
            "restored_count": len(restored),
            "restored_files": restored,
            "errors": errors,
            "success": len(errors) == 0,
        }

    @classmethod
    def fix_all_broken(cls, dry_run: bool = False, allow_list: Optional[List[str]] = None) -> Dict[str, Any]:
        """Scans and disables all broken APT repositories."""
        entries, _ = cls.check_broken_sources(allow_list=allow_list)
        disabled = []
        errors = []
        backup_cache: Dict[str, str] = {}

        for entry in entries:
            ok, msg = cls.disable_broken_entry(entry, dry_run=dry_run, backup_cache=backup_cache)
            if ok:
                disabled.append(entry)
            else:
                errors.append(msg)

        return {
            "found_count": len(entries),
            "disabled_count": len(disabled),
            "disabled_entries": disabled,
            "errors": errors,
            "success": len(errors) == 0,
        }
