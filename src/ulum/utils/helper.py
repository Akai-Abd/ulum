"""Narrow allow-listed privileged helper invoked via pkexec (/usr/bin/ulum-helper).

Only fixed package-management, kernel-purge, lock-repair, and verified self-update
actions are accepted. No arbitrary shell or flag injection is permitted.
"""
import errno
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import FrozenSet, List, Optional, Sequence, Tuple

_KERNEL_PKG_RE = re.compile(r"^linux-(image|headers|modules|modules-extra)-[\d.]+[\w.+-]*$")
_PKG_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9.+:_/~-]*\Z")
_APT_UPGRADE_PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+:_-]*[A-Za-z0-9.+:_]$|^[A-Za-z0-9]$")
_DNF_PKG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9.+:_-]*\Z")
_PACMAN_PKG_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9@._+-]*\Z")
_SNAP_NAME_RE = re.compile(r"\A[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\Z")
_SNAP_REV_RE = re.compile(r"^\d+$")
_FWUPD_DEVICE_ID_RE = re.compile(r"\A(?:[0-9a-fA-F]{40}|[A-Za-z0-9][A-Za-z0-9._-]*)\Z")
_COMMIT_SHA_RE = re.compile(r"\A[0-9a-f]{40,64}\Z")
_SNAPSHOT_COMMENT_RE = re.compile(r"^[A-Za-z0-9 ._:/()+-]{1,120}$")
_APT_LIST_LINE_RE = re.compile(
    r"^(?:deb|deb-src)(?:\s+\[([^\]]+)\])?\s+"
    r"(?:https?|mirror(?:\+(?:https?|file))?|tor\+https?|tor\+http|cdrom):\S+"
    r"\s+\S+(?:\s+\S+)*$"
)
_APT_URI_SCHEME_RE = re.compile(
    r"^(?:https?|mirror(?:\+(?:https?|file))?|tor\+https?|tor\+http|cdrom):\S+$"
)
_DISALLOWED_APT_SECURITY_KEYS = frozenset({
    "trusted",
    "allow-insecure",
    "allow-weak",
    "allow-downgrade-to-insecure",
})
_DEFAULT_RELEASE_PUBKEY = Path("/usr/share/ulum/release.pub")
_MAX_SIGNATURE_BYTES = 64 * 1024
_DEB822_FIELD_RE = re.compile(r"^([A-Za-z][A-Za-z-]*):\s*(.*)$")
_DEB822_ALLOWED_KEYS = frozenset({
    "types",
    "uris",
    "suites",
    "components",
    "signed-by",
    "enabled",
    "architectures",
    "trusted",
    "by-hash",
    "languages",
    "targets",
    "x-repolib-name",
    "snapshot",
    "pdiffs",
    "check-valid-until",
    "check-date",
    "allow-insecure",
    "allow-weak",
    "allow-downgrade-to-insecure",
    "date-max-future",
    "inrelease-path",
})
_DEB822_MULTILINE_KEYS = frozenset({
    "types",
    "uris",
    "suites",
    "components",
    "signed-by",
    "architectures",
    "languages",
    "targets",
})
_FUSER_PID_RE = re.compile(r"^(\d+)[cefrumF]*$")
_MAX_APT_SOURCE_BYTES = 1024 * 1024
_MAX_DEB_BYTES = 100 * 1024 * 1024
_MAX_BATCH_MANIFEST_BYTES = 65536
_MAX_BATCH_STEPS = 32
_BATCH_DISALLOWED_ACTIONS = frozenset({
    "batch-update",
    "apt-prestage",
    "apt-install",
    "flatpak-system-install",
    "snap-install",
    "repo-copy",
    "deb-install",
    "rm-stale-lock",
    "snap-clean-cache",
    "clear-crash-reports",
})
_BATCH_PHASE_SOURCES = {
    "apt-update": "apt",
    "apt-upgrade": "apt",
    "apt-remove": "apt",
    "apt-purge": "apt",
    "apt-fix-broken": "apt",
    "apt-autoremove": "apt",
    "apt-autoclean": "apt",
    "apt-purge-rc": "apt",
    "apt-mark-auto": "apt",
    "dpkg-configure": "apt",
    "kernel-purge": "apt",
    "dnf-upgrade": "dnf",
    "dnf-remove": "dnf",
    "pacman-upgrade": "pacman",
    "pacman-remove": "pacman",
    "snap-refresh": "snap",
    "snap-remove": "snap",
    "snap-remove-revision": "snap",
    "snap-revert": "snap",
    "flatpak-system-update": "flatpak",
    "flatpak-system-update-commit": "flatpak",
    "flatpak-system-uninstall": "flatpak",
    "flatpak-system-uninstall-unused": "flatpak",
    "fwupd-refresh": "fwupd",
    "fwupd-update": "fwupd",
}
_PHASE_START_RE = re.compile(r"^\[ULUM_PHASE:([A-Za-z0-9_-]+)\]$")
_PHASE_DONE_RE = re.compile(r"^\[ULUM_PHASE_DONE:([A-Za-z0-9_-]+):(-?\d+)\]$")
_DPKG_FORCE_OPTS = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]
_ENV_SAFE = {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"}
_ALLOWED_LOCK_FILES = frozenset({
    "/var/lib/dpkg/lock-frontend",
    "/var/lib/dpkg/lock",
    "/var/lib/apt/lists/lock",
    "/var/cache/apt/archives/lock",
    "/var/lib/rpm/.rpm.lock",
    "/var/cache/dnf/metadata_lock.pid",
    "/run/dnf/dnf.pid",
    "/var/lib/pacman/db.lck",
})
_ALLOWED_JOURNAL_VACUUM_SIZES = frozenset({"100M", "200M", "500M", "1G"})
_SNAP_CACHE_DIR = Path("/var/lib/snapd/cache")
_CRASH_DIR = Path("/var/crash")
_CRASH_EXTENSIONS = frozenset({".crash", ".upload", ".uploaded"})
_APT_SOURCES_LIST = Path("/etc/apt/sources.list")


def is_kernel_package(pkg: str) -> bool:
    """Return True if pkg refers to a Linux kernel image, headers, or modules package."""
    base = pkg.split(":", 1)[0]
    return bool(
        _KERNEL_PKG_RE.match(base)
        or base.startswith(("linux-image-", "linux-headers-", "linux-modules-", "linux-modules-extra-"))
    )
_APT_SOURCES_DIR = Path("/etc/apt/sources.list.d")
_BACKUP_SUFFIX_RE = re.compile(r"\.ulum-backup-\d{8}-\d{6}(?:-\d+)?$")


def _is_allowed_apt_source_target(path_str: str) -> bool:
    if not path_str or "\x00" in path_str:
        return False
    p = Path(path_str)
    if not p.is_absolute() or ".." in p.parts:
        return False
    if p.is_symlink():
        return False
    base_name = _BACKUP_SUFFIX_RE.sub("", p.name)
    if p.parent == Path("/etc/apt"):
        return base_name == _APT_SOURCES_LIST.name
    if p.parent == _APT_SOURCES_DIR:
        return base_name.endswith(".list") or base_name.endswith(".sources")
    return False


def _get_invoking_uid() -> Tuple[Optional[int], str]:
    """Return the unprivileged invoking UID from PKEXEC_UID or SUDO_UID when elevated."""
    for env_key in ("PKEXEC_UID", "SUDO_UID"):
        raw = os.environ.get(env_key)
        if raw is None:
            continue
        if not raw or not raw.isdigit():
            return None, f"Invalid {env_key} environment value: {raw!r}"
        return int(raw), ""
    return None, ""


def _get_allowed_owner_uids() -> Tuple[Optional[FrozenSet[int]], str]:
    invoking_uid, err = _get_invoking_uid()
    if err:
        return None, err
    if invoking_uid is not None:
        return frozenset({0, invoking_uid}), ""
    if os.geteuid() == 0:
        return frozenset({0}), ""
    return frozenset({0, os.geteuid()}), ""


def _get_user_subdir(*parts: str) -> Optional[Path]:
    invoking_uid, err = _get_invoking_uid()
    if err:
        return None
    try:
        if invoking_uid is not None:
            home = Path(pwd.getpwuid(invoking_uid).pw_dir)
        else:
            home = Path.home()
        return home.joinpath(*parts)
    except Exception:
        return None


def _get_user_backup_dir() -> Optional[Path]:
    return _get_user_subdir(".local", "share", "ulum", "backups")


def _get_user_rollback_dir() -> Optional[Path]:
    return _get_user_subdir(".local", "share", "ulum", "rollback")


def _get_allowed_temp_roots() -> FrozenSet[Path]:
    candidates = [Path("/tmp")]
    if os.geteuid() != 0:
        candidates.append(Path(tempfile.gettempdir()))
    safe_roots = set()
    for cand in candidates:
        try:
            resolved = cand.resolve(strict=True)
            if resolved == Path("/"):
                continue
            st = os.stat(resolved)
            if not stat.S_ISDIR(st.st_mode):
                continue
            if (st.st_mode & stat.S_IWOTH) and not (st.st_mode & stat.S_ISVTX):
                continue
            if os.geteuid() == 0 and st.st_uid != 0:
                continue
            safe_roots.add(resolved)
        except OSError:
            continue
    return frozenset(safe_roots)


def _is_allowed_repo_copy_src_location(src: Path) -> bool:
    try:
        resolved = src.resolve(strict=True)
    except OSError:
        return False

    if _is_allowed_apt_source_target(str(src)):
        if resolved.parent in (Path("/etc/apt").resolve(), _APT_SOURCES_DIR.resolve()):
            return True

    if any(root in resolved.parents for root in _get_allowed_temp_roots()):
        return True

    backup_dir = _get_user_backup_dir()
    if backup_dir is not None:
        try:
            if resolved.parent == backup_dir.resolve() and _BACKUP_SUFFIX_RE.search(resolved.name):
                return True
        except OSError:
            return False

    return False


def _validate_deb822_field_value(key: str, value: str, line_no: int) -> Tuple[bool, str]:
    if key == "uris":
        for uri in value.split():
            if not _APT_URI_SCHEME_RE.match(uri):
                return False, f"Invalid URI on line {line_no}: {uri!r}"
    elif key == "types":
        for entry_type in value.split():
            if entry_type not in ("deb", "deb-src"):
                return False, f"Invalid DEB822 type on line {line_no}: {entry_type!r}"
    elif key == "enabled":
        if value.lower() not in ("yes", "no"):
            return False, f"Invalid Enabled value on line {line_no}: {value!r}"
    elif key in _DISALLOWED_APT_SECURITY_KEYS:
        if value.lower() not in ("no", "false"):
            return False, f"Disallowed insecure APT option {key}={value!r} on line {line_no}."
    return True, ""


def _validate_apt_source_content(content: str, dst_name: str) -> Tuple[bool, str]:
    if "\x00" in content:
        return False, "APT source content contains NUL bytes."
    if any(ord(ch) < 32 and ch not in ("\n", "\r", "\t") for ch in content):
        return False, "APT source content contains invalid control characters."

    base_name = _BACKUP_SUFFIX_RE.sub("", dst_name)
    if base_name.endswith(".sources"):
        current_key: Optional[str] = None
        for line_no, raw_line in enumerate(content.splitlines(), start=1):
            stripped = raw_line.strip()
            if not stripped:
                current_key = None
                continue
            if stripped.startswith("#"):
                continue
            if raw_line[0] in (" ", "\t"):
                if current_key not in _DEB822_MULTILINE_KEYS:
                    return False, f"Unexpected continuation line {line_no} in DEB822 source."
                if stripped != ".":
                    ok, err = _validate_deb822_field_value(current_key, stripped, line_no)
                    if not ok:
                        return False, err
                continue

            match = _DEB822_FIELD_RE.match(raw_line)
            if not match:
                return False, f"Invalid DEB822 field syntax on line {line_no}."
            key = match.group(1).lower()
            value = match.group(2).strip()
            if key not in _DEB822_ALLOWED_KEYS:
                return False, f"Disallowed DEB822 field {key!r} on line {line_no}."
            current_key = key
            if value:
                ok, err = _validate_deb822_field_value(key, value, line_no)
                if not ok:
                    return False, err
        return True, ""

    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _APT_LIST_LINE_RE.match(stripped)
        if not match:
            return False, f"Invalid APT source entry on line {line_no}."
        opts_block = match.group(1) or ""
        for opt in opts_block.split():
            if "=" not in opt:
                continue
            opt_key, opt_val = opt.split("=", 1)
            norm_opt_key = opt_key.strip().rstrip("+-").lower()
            if norm_opt_key in _DISALLOWED_APT_SECURITY_KEYS and opt_val.strip().lower() not in ("no", "false"):
                return False, f"Disallowed insecure APT option {opt!r} on line {line_no}."
    return True, ""


def _read_validated_repo_copy_bytes(src_str: str, dst_str: str) -> Tuple[Optional[bytes], str]:
    if not _is_allowed_apt_source_target(dst_str):
        return None, f"Refusing non-APT destination path in repo-copy: {dst_str!r}"
    if not src_str or "\x00" in src_str:
        return None, f"Invalid source path in repo-copy: {src_str!r}"
    src = Path(src_str)
    if not src.is_absolute() or ".." in src.parts or src.is_symlink():
        return None, f"Source must be an existing non-symlink file: {src_str!r}"
    if not _is_allowed_repo_copy_src_location(src):
        return None, f"Source path is outside allowed APT/staging directories: {src_str!r}"

    allowed_uids, uid_err = _get_allowed_owner_uids()
    if allowed_uids is None:
        return None, uid_err

    try:
        fd = os.open(src_str, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        return None, f"Failed to open source file safely: {exc}"

    try:
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                return None, f"Source must be a regular file: {src_str!r}"
            if st.st_uid not in allowed_uids:
                return None, f"Source file owner uid {st.st_uid} is not permitted for repo-copy."
            if st.st_size > _MAX_APT_SOURCE_BYTES:
                return None, "Source file exceeds maximum allowed APT source size."
            raw = fh.read(_MAX_APT_SOURCE_BYTES + 1)
    except OSError as exc:
        return None, f"Failed reading source file: {exc}"

    if len(raw) > _MAX_APT_SOURCE_BYTES:
        return None, "Source file exceeds maximum allowed APT source size."
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "Source file must be valid UTF-8 text."

    ok, err = _validate_apt_source_content(text, Path(dst_str).name)
    if not ok:
        return None, err
    return raw, ""


def _validate_repo_copy(src_str: str, dst_str: str) -> Tuple[bool, str]:
    raw, err = _read_validated_repo_copy_bytes(src_str, dst_str)
    return (raw is not None), err


def _validate_apt_install_tokens(tokens: Sequence[str]) -> Tuple[bool, str]:
    if not tokens:
        return False, "At least one package argument is required."
    for tok in tokens:
        if (
            not tok
            or tok.startswith("-")
            or tok.endswith(("-", "+", "_"))
            or ".." in tok
            or "/" in tok
            or "~" in tok
            or not _APT_UPGRADE_PKG_RE.fullmatch(tok)
        ):
            return False, f"Invalid apt-install package argument: {tok!r}"
    return True, ""


def _validate_snap_install_name(tokens: Sequence[str]) -> Tuple[bool, str]:
    if len(tokens) != 1:
        return False, "snap-install expects exactly one <snap-name>."
    name = tokens[0]
    if not name or name.startswith("-") or name.lower().endswith(".snap") or not _SNAP_NAME_RE.fullmatch(name):
        return False, f"Invalid snap name: {name!r}"
    return True, ""


def _validate_flatpak_install_pair(tokens: Sequence[str]) -> Tuple[bool, str]:
    if len(tokens) != 2:
        return False, "flatpak-system-install expects <remote> <ref>."
    ok, err = _validate_pkg_tokens(tokens, require_non_empty=True)
    if not ok:
        return False, err
    remote, ref = tokens[0], tokens[1]
    if ".." in remote or "/" in remote or ":" in remote:
        return False, f"Invalid flatpak remote: {remote!r}"
    if ".." in ref or ":" in ref or ref.lower().endswith((".flatpakref", ".flatpak")):
        return False, f"Invalid flatpak ref: {ref!r}"
    return True, ""


def _validate_apt_upgrade_tokens(tokens: Sequence[str]) -> Tuple[bool, str]:
    for tok in tokens:
        if not tok or tok.startswith("-") or not _APT_UPGRADE_PKG_RE.fullmatch(tok):
            return False, f"Invalid apt-upgrade package argument: {tok!r}"
    return True, ""


def _validate_pkg_tokens(tokens: Sequence[str], require_non_empty: bool = False) -> Tuple[bool, str]:
    if require_non_empty and not tokens:
        return False, "At least one package argument is required."
    for tok in tokens:
        if not tok or tok.startswith("-") or not _PKG_ID_RE.match(tok):
            return False, f"Invalid package argument: {tok!r}"
    return True, ""


def _validate_dnf_pkg_tokens(tokens: Sequence[str], require_non_empty: bool = False) -> Tuple[bool, str]:
    if require_non_empty and not tokens:
        return False, "At least one package argument is required."
    for tok in tokens:
        if (
            not tok
            or tok.startswith("-")
            or tok.lower().endswith(".rpm")
            or not _DNF_PKG_RE.match(tok)
        ):
            return False, f"Invalid DNF package argument: {tok!r}"
    return True, ""


def _resolve_dnf_prog() -> str:
    return "dnf5" if shutil.which("dnf5") else "dnf"


def _validate_pacman_pkg_tokens(tokens: Sequence[str], require_non_empty: bool = False) -> Tuple[bool, str]:
    if require_non_empty and not tokens:
        return False, "At least one package argument is required."
    for tok in tokens:
        if (
            not tok
            or tok.startswith("-")
            or ".pkg.tar" in tok.lower()
            or not _PACMAN_PKG_RE.match(tok)
        ):
            return False, f"Invalid Pacman package argument: {tok!r}"
    return True, ""


def _validate_deb_ancestors(p: Path) -> Tuple[bool, str]:
    for idx, ancestor in enumerate(p.parents):
        try:
            anc_stat = os.lstat(ancestor)
        except OSError as exc:
            return False, f"Cannot inspect package directory {ancestor}: {exc}"
        if not stat.S_ISDIR(anc_stat.st_mode):
            return False, f"Package path ancestor must not be a symlink or non-directory: {ancestor}"
        if anc_stat.st_mode & stat.S_IWOTH:
            if idx == 0 or not (anc_stat.st_mode & stat.S_ISVTX):
                return False, f"Refusing to install .deb under world-writable directory: {ancestor}"
    return True, ""


def _parse_deb_install_args(rest: Sequence[str]) -> Tuple[bool, Optional[str], str]:
    allow_downgrades = False
    args = list(rest)
    if args and args[0] == "--allow-downgrades":
        allow_downgrades = True
        args = args[1:]
    if len(args) != 1:
        return False, None, "deb-install expects [--allow-downgrades] <path.deb>."
    return allow_downgrades, args[0], ""


def _verify_staged_deb_signature(
    source_deb_path: Path,
    staged_deb_path: Path,
    stage_dir: Path,
    allowed_uids: FrozenSet[int],
    allow_downgrades: bool,
) -> Tuple[bool, str]:
    """Verify detached Ed25519 signature inside root helper when release.pub is bundled."""
    pubkey = _DEFAULT_RELEASE_PUBKEY
    if not os.path.lexists(pubkey):
        return True, ""
    if allow_downgrades:
        rollback_dir = _get_user_rollback_dir()
        if rollback_dir is not None:
            try:
                rb_resolved = rollback_dir.resolve()
                if rb_resolved in source_deb_path.resolve().parents:
                    # Only allow unsigned local dpkg-repack rollbacks when strictly downgrading
                    # an already-installed version (blocks dropping a spoofed "newer" unsigned .deb).
                    cur_q = subprocess.run(
                        ["dpkg-query", "-W", "-f=${Version}", "ulum"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        env={"LC_ALL": "C.UTF-8"},
                    )
                    deb_q = subprocess.run(
                        ["dpkg-deb", "-f", str(staged_deb_path), "Version"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        env={"LC_ALL": "C.UTF-8"},
                    )
                    if cur_q.returncode == 0 and deb_q.returncode == 0:
                        cur_ver = cur_q.stdout.strip()
                        deb_ver = deb_q.stdout.strip()
                        if cur_ver and deb_ver:
                            cmp_res = subprocess.run(
                                ["dpkg", "--compare-versions", deb_ver, "lt", cur_ver],
                                capture_output=True,
                                timeout=10,
                                env={"LC_ALL": "C.UTF-8"},
                            )
                            if cmp_res.returncode == 0:
                                return True, ""
            except (OSError, subprocess.SubprocessError):
                pass
    try:
        pub_st = os.lstat(pubkey)
    except OSError as exc:
        return False, f"Cannot inspect release public key: {exc}"
    if stat.S_ISLNK(pub_st.st_mode) or not stat.S_ISREG(pub_st.st_mode):
        return False, "Refusing invalid release public key."
    openssl_bin = shutil.which("openssl")
    if not openssl_bin:
        return False, "openssl binary not found; cannot verify .deb signature."

    sig_src = Path(f"{source_deb_path}.sig")
    try:
        sig_fd = os.open(str(sig_src), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        return False, f"Missing or unreadable detached release signature ({sig_src.name}): {exc}"

    staged_sig = stage_dir / f"{staged_deb_path.name}.sig"
    try:
        with os.fdopen(sig_fd, "rb") as s_fh:
            sig_st = os.fstat(s_fh.fileno())
            if not stat.S_ISREG(sig_st.st_mode):
                return False, "Detached release signature must be a regular non-symlink file."
            if sig_st.st_uid not in allowed_uids:
                return False, f"Refusing release signature owned by untrusted uid {sig_st.st_uid}."
            if sig_st.st_size <= 0 or sig_st.st_size > _MAX_SIGNATURE_BYTES:
                return False, "Invalid detached release signature size."
            sig_bytes = s_fh.read(_MAX_SIGNATURE_BYTES + 1)
            if not sig_bytes or len(sig_bytes) > _MAX_SIGNATURE_BYTES:
                return False, "Invalid detached release signature size."
        dst_fd = os.open(str(staged_sig), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(dst_fd, "wb") as dst_fh:
            dst_fh.write(sig_bytes)
        proc = subprocess.run(
            [
                openssl_bin,
                "pkeyutl",
                "-verify",
                "-pubin",
                "-rawin",
                "-inkey",
                str(pubkey),
                "-sigfile",
                str(staged_sig),
                "-in",
                str(staged_deb_path),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            env={"LC_ALL": "C.UTF-8"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Release signature verification error: {exc}"

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        return False, f"Release signature verification failed: {detail}"
    return True, ""


def _stage_and_validate_deb(
    path_str: str,
    allow_downgrades: bool = False,
) -> Tuple[Optional[str], Optional[Path], str]:
    if not path_str or "\x00" in path_str or not path_str.endswith(".deb"):
        return None, None, "Rollback/update file must be a .deb package."
    p = Path(path_str)
    if not p.is_absolute() or ".." in p.parts:
        return None, None, "Package path must be absolute without traversal segments."
    if p.is_symlink():
        return None, None, "Refusing to install a symlinked .deb file."

    ok, err = _validate_deb_ancestors(p)
    if not ok:
        return None, None, err

    allowed_uids, uid_err = _get_allowed_owner_uids()
    if allowed_uids is None:
        return None, None, uid_err

    try:
        fd = os.open(path_str, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        return None, None, f"Failed to open package file safely: {exc}"

    stage_dir: Optional[Path] = None
    try:
        with os.fdopen(fd, "rb") as src_fh:
            st = os.fstat(src_fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                return None, None, "Package file must be a regular non-symlink file."
            if st.st_uid not in allowed_uids:
                return None, None, f"Refusing .deb owned by untrusted uid {st.st_uid}."
            if st.st_size < 1000:
                return None, None, "Package file is unexpectedly small or corrupt."
            if st.st_size > _MAX_DEB_BYTES:
                return None, None, "Package file exceeds maximum allowed size (100 MB)."

            stage_dir = Path(tempfile.mkdtemp(prefix="ulum_deb_", dir="/tmp" if os.geteuid() == 0 else None))
            staged_path = stage_dir / p.name
            dst_fd = os.open(
                str(staged_path),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
            )
            total = 0
            with os.fdopen(dst_fd, "wb") as dst_fh:
                while True:
                    chunk = src_fh.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > _MAX_DEB_BYTES:
                        raise ValueError("Package file exceeds maximum allowed size (100 MB).")
                    dst_fh.write(chunk)
            if total < 1000:
                raise ValueError("Package file is unexpectedly small or corrupt.")

        res = subprocess.run(
            ["dpkg-deb", "-f", str(staged_path), "Package"],
            capture_output=True,
            text=True,
            timeout=15,
            env={"LC_ALL": "C.UTF-8"},
        )
        if res.returncode != 0:
            raise ValueError(f"Failed to inspect .deb metadata (exit {res.returncode}).")
        pkg_name = res.stdout.strip()
        if pkg_name != "ulum":
            raise ValueError(f"Refusing .deb package {pkg_name!r}: only 'ulum' is permitted.")
        sig_ok, sig_err = _verify_staged_deb_signature(
            p,
            staged_path,
            stage_dir,
            allowed_uids,
            allow_downgrades=allow_downgrades,
        )
        if not sig_ok:
            raise ValueError(sig_err)
        return str(staged_path), stage_dir, ""
    except Exception as exc:
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
        return None, None, str(exc)


def _validate_deb_file(path_str: str, allow_downgrades: bool = False) -> Tuple[bool, str]:
    staged_path, stage_dir, err = _stage_and_validate_deb(path_str, allow_downgrades=allow_downgrades)
    if stage_dir is not None:
        shutil.rmtree(stage_dir, ignore_errors=True)
    return (staged_path is not None), err


def _check_lock_not_active(lock_path: str) -> Tuple[bool, str]:
    if os.path.islink(lock_path):
        return False, f"Refusing symlinked lock path: {lock_path!r}"
    if not os.path.exists(lock_path):
        return True, ""
    if not shutil.which("fuser"):
        return False, f"Cannot verify lock liveness for {lock_path}: 'fuser' is not available."

    try:
        res = subprocess.run(
            ["fuser", lock_path],
            capture_output=True,
            text=True,
            timeout=10,
            env={"LC_ALL": "C.UTF-8"},
        )
    except Exception as exc:
        return False, f"Failed to verify lock liveness for {lock_path}: {exc}"

    if res.returncode not in (0, 1):
        return False, f"fuser failed (exit {res.returncode}) while checking lock: {lock_path}"

    tokens = res.stdout.strip().split()
    if res.returncode == 0 and not tokens:
        return False, f"fuser exited 0 with no PIDs while checking lock: {lock_path}"

    for token in tokens:
        match = _FUSER_PID_RE.match(token)
        if not match:
            return False, f"Unexpected fuser output while checking lock {lock_path}: {token!r}"
        pid = int(match.group(1))
        try:
            os.kill(pid, 0)
            return False, f"Refusing to remove active lock {lock_path}: held by live PID {pid}."
        except PermissionError:
            return False, f"Refusing to remove lock {lock_path}: PID {pid} is alive (permission denied)."
        except ProcessLookupError:
            continue
        except OSError as exc:
            if exc.errno == errno.ESRCH:
                continue
            return False, f"Refusing to remove lock {lock_path}: failed checking PID {pid} ({exc})."
    return True, ""


def resolve_helper_command(argv: Sequence[str]) -> Tuple[Optional[List[str]], dict, str]:
    """Validate helper argv and map to the exact native command + environment.

    Returns (cmd_list, extra_env, error_message). On rejection, cmd_list is None.
    """
    if not argv:
        return None, {}, "Missing helper action."

    action = argv[0]
    rest = list(argv[1:])

    if action == "batch-update":
        return None, {}, "batch-update cannot be nested or resolved as a direct sub-command."

    if action == "apt-update":
        if rest:
            return None, {}, "apt-update accepts no extra arguments."
        return ["apt-get", "update"], dict(_ENV_SAFE), ""

    if action == "apt-prestage":
        if rest:
            return None, {}, "apt-prestage accepts no extra arguments."
        return ["apt-get", "dist-upgrade", "-d", "-y"], dict(_ENV_SAFE), ""

    if action == "apt-install":
        ok, err = _validate_apt_install_tokens(rest)
        if not ok:
            return None, {}, err
        return ["apt-get", "install", "-y"] + rest, dict(_ENV_SAFE), ""

    if action == "apt-upgrade":
        ok, err = _validate_apt_upgrade_tokens(rest)
        if not ok:
            return None, {}, err
        if rest:
            return ["apt-get", "install", "-y"] + _DPKG_FORCE_OPTS + rest, dict(_ENV_SAFE), ""
        return ["apt-get", "dist-upgrade", "-y"] + _DPKG_FORCE_OPTS, dict(_ENV_SAFE), ""

    if action in ("apt-remove", "apt-purge"):
        if len(rest) != 1:
            return None, {}, f"{action} expects exactly one package ID."
        ok, err = _validate_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        verb = "purge" if action == "apt-purge" else "remove"
        return ["apt-get", verb, "-y", rest[0]], dict(_ENV_SAFE), ""

    if action == "apt-fix-broken":
        if rest:
            return None, {}, "apt-fix-broken accepts no extra arguments."
        return ["apt-get", "install", "-f", "-y"], dict(_ENV_SAFE), ""

    if action == "apt-autoremove":
        if rest:
            return None, {}, "apt-autoremove accepts no extra arguments."
        return ["apt-get", "autoremove", "-y"], dict(_ENV_SAFE), ""

    if action == "apt-autoclean":
        if rest:
            return None, {}, "apt-autoclean accepts no extra arguments."
        return ["apt-get", "autoclean"], dict(_ENV_SAFE), ""

    if action == "apt-purge-rc":
        ok, err = _validate_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        for pkg in rest:
            if is_kernel_package(pkg):
                return None, {}, f"Refusing kernel package in apt-purge-rc: {pkg!r}"
        return ["dpkg", "--purge"] + rest, dict(_ENV_SAFE), ""

    if action == "snap-clean-cache":
        if rest:
            return None, {}, "snap-clean-cache accepts no extra arguments."
        return ["__internal__", "snap-clean-cache"], {"LC_ALL": "C.UTF-8"}, ""

    if action == "journal-vacuum":
        if len(rest) != 1 or rest[0] not in _ALLOWED_JOURNAL_VACUUM_SIZES:
            return None, {}, f"journal-vacuum expects one of {sorted(_ALLOWED_JOURNAL_VACUUM_SIZES)}, got {rest!r}."
        return ["journalctl", f"--vacuum-size={rest[0]}"], {"LC_ALL": "C.UTF-8"}, ""

    if action == "clear-crash-reports":
        if rest:
            return None, {}, "clear-crash-reports accepts no extra arguments."
        return ["__internal__", "clear-crash-reports"], {"LC_ALL": "C.UTF-8"}, ""

    if action == "apt-mark-auto":
        ok, err = _validate_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        return ["apt-mark", "auto"] + rest, {"LC_ALL": "C.UTF-8"}, ""

    if action == "dnf-upgrade":
        ok, err = _validate_dnf_pkg_tokens(rest, require_non_empty=False)
        if not ok:
            return None, {}, err
        return [_resolve_dnf_prog(), "upgrade", "-y"] + rest, {"LC_ALL": "C.UTF-8"}, ""

    if action == "dnf-remove":
        if len(rest) != 1:
            return None, {}, "dnf-remove expects exactly one package ID."
        ok, err = _validate_dnf_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        return [_resolve_dnf_prog(), "remove", "-y", rest[0]], {"LC_ALL": "C.UTF-8"}, ""

    if action == "pacman-upgrade":
        ok, err = _validate_pacman_pkg_tokens(rest, require_non_empty=False)
        if not ok:
            return None, {}, err
        return ["pacman", "-Syu", "--noconfirm"] + rest, {"LC_ALL": "C.UTF-8"}, ""

    if action == "pacman-remove":
        if len(rest) != 1:
            return None, {}, "pacman-remove expects exactly one package ID."
        ok, err = _validate_pacman_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        return ["pacman", "-Rns", "--noconfirm", rest[0]], {"LC_ALL": "C.UTF-8"}, ""

    if action == "rm-stale-lock":
        if len(rest) != 1 or rest[0] not in _ALLOWED_LOCK_FILES:
            return None, {}, f"Refusing unsupported lock path: {rest!r}"
        ok, err = _check_lock_not_active(rest[0])
        if not ok:
            return None, {}, err
        return ["rm", "-f", rest[0]], {"LC_ALL": "C.UTF-8"}, ""

    if action == "repo-copy":
        if len(rest) != 2:
            return None, {}, "repo-copy expects <src-file> <apt-source-dst>."
        ok, err = _validate_repo_copy(rest[0], rest[1])
        if not ok:
            return None, {}, err
        return ["cp", rest[0], rest[1]], {"LC_ALL": "C.UTF-8"}, ""

    if action == "dpkg-configure":
        if rest:
            return None, {}, "dpkg-configure accepts no extra arguments."
        return ["dpkg", "--configure", "-a"], dict(_ENV_SAFE), ""

    if action == "snap-refresh":
        ok, err = _validate_pkg_tokens(rest, require_non_empty=False)
        if not ok:
            return None, {}, err
        return ["snap", "refresh"] + rest, {"LC_ALL": "C.UTF-8"}, ""

    if action == "snap-install":
        ok, err = _validate_snap_install_name(rest)
        if not ok:
            return None, {}, err
        return ["snap", "install", rest[0]], {"LC_ALL": "C.UTF-8"}, ""

    if action == "snap-remove":
        purge = False
        if rest and rest[0] == "--purge":
            purge = True
            rest = rest[1:]
        if len(rest) != 1:
            return None, {}, "snap-remove expects [--purge] <snap-name>."
        ok, err = _validate_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        cmd = ["snap", "remove"] + (["--purge"] if purge else []) + [rest[0]]
        return cmd, {"LC_ALL": "C.UTF-8"}, ""

    if action == "snap-remove-revision":
        if len(rest) != 2:
            return None, {}, "snap-remove-revision expects <snap-name> <revision>."
        ok, err = _validate_pkg_tokens([rest[0]], require_non_empty=True)
        if not ok:
            return None, {}, err
        if not _SNAP_REV_RE.match(rest[1]):
            return None, {}, f"Invalid snap revision: {rest[1]!r}"
        return ["snap", "remove", rest[0], f"--revision={rest[1]}"], {"LC_ALL": "C.UTF-8"}, ""

    if action == "snap-revert":
        if len(rest) != 1:
            return None, {}, "snap-revert expects <snap-name>."
        ok, err = _validate_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        return ["snap", "revert", rest[0]], {"LC_ALL": "C.UTF-8"}, ""

    if action == "flatpak-system-uninstall-unused":
        if rest:
            return None, {}, "flatpak-system-uninstall-unused accepts no extra arguments."
        return ["flatpak", "uninstall", "-y", "--noninteractive", "--system", "--unused"], {"LC_ALL": "C.UTF-8"}, ""

    if action == "flatpak-system-install":
        ok, err = _validate_flatpak_install_pair(rest)
        if not ok:
            return None, {}, err
        return (
            ["flatpak", "install", "--system", "-y", "--noninteractive", rest[0], rest[1]],
            {"LC_ALL": "C.UTF-8"},
            "",
        )

    if action == "flatpak-system-update":
        ok, err = _validate_pkg_tokens(rest, require_non_empty=False)
        if not ok:
            return None, {}, err
        return ["flatpak", "update", "-y", "--noninteractive", "--system"] + rest, {"LC_ALL": "C.UTF-8"}, ""

    if action == "flatpak-system-update-commit":
        if len(rest) != 2:
            return None, {}, "flatpak-system-update-commit expects <ref> <commit>."
        ref, commit = rest[0], rest[1]
        if ".." in ref or "\x00" in ref:
            return None, {}, f"Invalid flatpak ref: {ref!r}"
        ok, err = _validate_pkg_tokens([ref], require_non_empty=True)
        if not ok:
            return None, {}, err
        if not _COMMIT_SHA_RE.fullmatch(commit):
            return None, {}, f"Invalid flatpak commit SHA: {commit!r}"
        return (
            ["flatpak", "update", "-y", "--noninteractive", "--system", f"--commit={commit}", ref],
            {"LC_ALL": "C.UTF-8"},
            "",
        )

    if action == "flatpak-system-uninstall":
        if len(rest) != 1:
            return None, {}, "flatpak-system-uninstall expects <app-ref>."
        ok, err = _validate_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        cmd = ["flatpak", "uninstall", "-y", "--noninteractive", "--system", rest[0]]
        return cmd, {"LC_ALL": "C.UTF-8"}, ""

    if action == "fwupd-refresh":
        if rest:
            return None, {}, "fwupd-refresh accepts no extra arguments."
        return ["fwupdmgr", "refresh", "--force"], {"LC_ALL": "C.UTF-8"}, ""

    if action == "fwupd-update":
        if len(rest) != 1:
            return None, {}, "fwupd-update expects exactly one <device-id>."
        dev_id = rest[0]
        if not dev_id or dev_id.startswith("-") or not _FWUPD_DEVICE_ID_RE.fullmatch(dev_id):
            return None, {}, f"Invalid fwupd device ID: {dev_id!r}"
        return ["fwupdmgr", "update", "-y", dev_id], {"LC_ALL": "C.UTF-8"}, ""

    if action == "kernel-purge":
        if not rest:
            return None, {}, "kernel-purge requires at least one kernel package."
        for pkg in rest:
            if not _KERNEL_PKG_RE.match(pkg):
                return None, {}, f"Refusing non-kernel package in kernel-purge: {pkg!r}"
        return ["apt-get", "purge", "-y"] + rest, dict(_ENV_SAFE), ""

    if action == "snapshot-create":
        if len(rest) != 2:
            return None, {}, "snapshot-create expects <timeshift|snapper> <comment>."
        tool, comment = rest[0], rest[1]
        if not _SNAPSHOT_COMMENT_RE.match(comment) or comment.startswith("-"):
            return None, {}, f"Invalid snapshot comment: {comment!r}"
        if tool == "timeshift":
            return ["timeshift", "--create", "--comments", comment, "--tags", "O"], {"LC_ALL": "C.UTF-8"}, ""
        if tool == "snapper":
            return ["snapper", "create", "--description", comment], {"LC_ALL": "C.UTF-8"}, ""
        return None, {}, f"Unsupported snapshot tool: {tool!r}"

    if action == "deb-install":
        allow_downgrades, deb_path, err = _parse_deb_install_args(rest)
        if deb_path is None:
            return None, {}, err
        ok, err = _validate_deb_file(deb_path, allow_downgrades=allow_downgrades)
        if not ok:
            return None, {}, err
        cmd = ["apt-get", "install", "--reinstall", "-y"]
        if allow_downgrades:
            cmd.append("--allow-downgrades")
        cmd.append(deb_path)
        return cmd, dict(_ENV_SAFE), ""

    return None, {}, f"Unsupported helper action: {action!r}"


def map_command_to_helper_args(cmd: Sequence[str]) -> Optional[List[str]]:
    """Translate a known native root command into narrow ulum-helper arguments when possible."""
    if not cmd:
        return None
    prog = Path(cmd[0]).name
    args = list(cmd[1:])

    if prog == "apt-get":
        if args == ["update"]:
            return ["apt-update"]
        if args[:2] == ["install", "-f"]:
            return ["apt-fix-broken"]
        if args in (["autoremove", "-y"], ["autoremove"]):
            return ["apt-autoremove"]
        if args == ["autoclean"]:
            return ["apt-autoclean"]
        if args and args[0] == "dist-upgrade":
            if "-d" in args[1:] or "--download-only" in args[1:]:
                extra = [a for a in args[1:] if a not in ("-d", "--download-only", "-y")]
                if not extra:
                    return ["apt-prestage"]
                return None
            pkgs = [a for a in args[1:] if a != "-y" and not a.startswith("-o") and not a.startswith("Dpkg::")]
            if not pkgs:
                return ["apt-upgrade"]
        if args and args[0] == "install":
            # Filter known safe options
            allow_down = "--allow-downgrades" in args
            reinstall = "--reinstall" in args
            only_upgrade = "--only-upgrade" in args
            has_dpkg_opts = False
            filtered: List[str] = []
            skip_next = False
            for a in args[1:]:
                if skip_next:
                    if a.startswith("Dpkg::Options::="):
                        has_dpkg_opts = True
                    skip_next = False
                    continue
                if a == "-o":
                    skip_next = True
                    continue
                if a.startswith("-oDpkg::Options::="):
                    has_dpkg_opts = True
                    continue
                if a in ("-y", "--reinstall", "--allow-downgrades", "--only-upgrade"):
                    continue
                filtered.append(a)
            if len(filtered) == 1 and filtered[0].endswith(".deb") and reinstall:
                return (["deb-install", "--allow-downgrades", filtered[0]] if allow_down else ["deb-install", filtered[0]])
            if filtered:
                if only_upgrade or has_dpkg_opts:
                    ok, _ = _validate_apt_upgrade_tokens(filtered)
                    if ok:
                        return ["apt-upgrade"] + filtered
                else:
                    ok, _ = _validate_apt_install_tokens(filtered)
                    if ok:
                        return ["apt-install"] + filtered
        if args[:2] == ["remove", "-y"] and len(args) == 3:
            return ["apt-remove", args[2]]
        if args[:2] == ["purge", "-y"]:
            pkgs = args[2:]
            if pkgs and all(_KERNEL_PKG_RE.match(p) for p in pkgs):
                return ["kernel-purge"] + pkgs
            if len(pkgs) == 1:
                return ["apt-purge", pkgs[0]]

    if prog == "dpkg" and args == ["--configure", "-a"]:
        return ["dpkg-configure"]

    if prog in ("dnf", "dnf5"):
        if args and args[0] == "upgrade":
            pkgs = [a for a in args[1:] if a != "-y"]
            ok, _ = _validate_dnf_pkg_tokens(pkgs, require_non_empty=False)
            if ok:
                return ["dnf-upgrade"] + pkgs
        if args[:2] == ["remove", "-y"] and len(args) == 3:
            ok, _ = _validate_dnf_pkg_tokens([args[2]], require_non_empty=True)
            if ok:
                return ["dnf-remove", args[2]]

    if prog == "pacman":
        if args and args[0] == "-Syu":
            pkgs = [a for a in args[1:] if a != "--noconfirm"]
            ok, _ = _validate_pacman_pkg_tokens(pkgs, require_non_empty=False)
            if ok:
                return ["pacman-upgrade"] + pkgs
        if args[:2] == ["-Rns", "--noconfirm"] and len(args) == 3:
            ok, _ = _validate_pacman_pkg_tokens([args[2]], require_non_empty=True)
            if ok:
                return ["pacman-remove", args[2]]

    if prog == "dpkg" and args[:1] == ["--purge"]:
        pkgs = args[1:]
        ok, _ = _validate_pkg_tokens(pkgs, require_non_empty=True)
        if ok and all(not is_kernel_package(p) for p in pkgs):
            return ["apt-purge-rc"] + pkgs

    if prog == "journalctl" and len(args) == 1 and args[0].startswith("--vacuum-size="):
        size = args[0].split("=", 1)[1]
        if size in _ALLOWED_JOURNAL_VACUUM_SIZES:
            return ["journal-vacuum", size]

    if prog == "apt-mark" and args[:1] == ["auto"]:
        pkgs = args[1:]
        ok, _ = _validate_pkg_tokens(pkgs, require_non_empty=True)
        if ok:
            return ["apt-mark-auto"] + pkgs

    if prog == "rm" and len(args) == 2 and args[0] == "-f" and args[1] in _ALLOWED_LOCK_FILES:
        return ["rm-stale-lock", args[1]]

    if prog == "cp" and len(args) == 2 and _is_allowed_apt_source_target(args[1]):
        return ["repo-copy", args[0], args[1]]

    if prog == "snap":
        if args and args[0] == "install":
            ok, _ = _validate_snap_install_name(args[1:])
            if ok:
                return ["snap-install", args[1]]
        if args and args[0] == "refresh":
            pkgs = args[1:]
            if all(_PKG_ID_RE.match(p) and not p.startswith("-") for p in pkgs):
                return ["snap-refresh"] + pkgs
        if args and args[0] == "remove":
            rest = args[1:]
            if len(rest) == 2 and rest[1].startswith("--revision="):
                rev = rest[1].split("=", 1)[1]
                if _SNAP_REV_RE.match(rev) and _PKG_ID_RE.match(rest[0]) and not rest[0].startswith("-"):
                    return ["snap-remove-revision", rest[0], rev]
            if len(rest) == 2 and rest[0] == "--purge":
                return ["snap-remove", "--purge", rest[1]]
            if len(rest) == 1 and not rest[0].startswith("-"):
                return ["snap-remove", rest[0]]
        if args and args[0] == "revert":
            rest = args[1:]
            if len(rest) == 1:
                ok, _ = _validate_pkg_tokens(rest, require_non_empty=True)
                if ok:
                    return ["snap-revert", rest[0]]

    if prog == "fwupdmgr":
        if args == ["refresh", "--force"]:
            return ["fwupd-refresh"]
        if len(args) == 3 and args[:2] == ["update", "-y"]:
            dev_id = args[2]
            if dev_id and not dev_id.startswith("-") and _FWUPD_DEVICE_ID_RE.fullmatch(dev_id):
                return ["fwupd-update", dev_id]

    if prog == "timeshift" and len(args) == 5 and args[0] == "--create" and args[1] == "--comments" and args[3] == "--tags" and args[4] == "O":
        if _SNAPSHOT_COMMENT_RE.match(args[2]) and not args[2].startswith("-"):
            return ["snapshot-create", "timeshift", args[2]]

    if prog == "snapper" and len(args) == 3 and args[0] == "create" and args[1] == "--description":
        if _SNAPSHOT_COMMENT_RE.match(args[2]) and not args[2].startswith("-"):
            return ["snapshot-create", "snapper", args[2]]

    if prog == "flatpak" and "--system" in args:
        if args[:1] == ["install"]:
            rest = [a for a in args[1:] if a not in ("-y", "--noninteractive", "--system")]
            ok, _ = _validate_flatpak_install_pair(rest)
            if ok:
                return ["flatpak-system-install", rest[0], rest[1]]
        if args[:1] == ["uninstall"] and "--unused" in args:
            return ["flatpak-system-uninstall-unused"]
        if args[:1] == ["update"]:
            commit_tokens = [a for a in args[1:] if a.startswith("--commit=")]
            if commit_tokens:
                if len(commit_tokens) != 1:
                    return None
                sha = commit_tokens[0].split("=", 1)[1]
                if not _COMMIT_SHA_RE.fullmatch(sha):
                    return None
                remaining = [
                    a for a in args[1:]
                    if a not in ("-y", "--noninteractive", "--system") and a != commit_tokens[0]
                ]
                if len(remaining) != 1:
                    return None
                ref = remaining[0]
                if ".." in ref or "\x00" in ref:
                    return None
                ok, _ = _validate_pkg_tokens([ref], require_non_empty=True)
                if not ok:
                    return None
                return ["flatpak-system-update-commit", ref, sha]
            refs = [a for a in args[1:] if a not in ("-y", "--noninteractive", "--system")]
            if all(_PKG_ID_RE.match(r) and not r.startswith("-") for r in refs):
                return ["flatpak-system-update"] + refs
        if args[:1] == ["uninstall"]:
            if "--delete-data" in args:
                return None
            refs = [a for a in args[1:] if a not in ("-y", "--noninteractive", "--system")]
            if len(refs) == 1 and _PKG_ID_RE.match(refs[0]) and not refs[0].startswith("-"):
                return ["flatpak-system-uninstall", refs[0]]

    if prog == "ulum-helper" and cmd[0] in ("ulum-helper", "/usr/bin/ulum-helper"):
        if len(args) == 2 and args[0] == "batch-update":
            steps, _ = validate_batch_manifest(args[1])
            if steps is not None:
                return ["batch-update", args[1]]

    return None


def _batch_phase_name(action: str) -> str:
    return _BATCH_PHASE_SOURCES.get(action) or action.split("-", 1)[0]


def parse_phase_marker(line: str) -> Optional[Tuple[str, str, Optional[int]]]:
    """Parse [ULUM_PHASE:<src>] or [ULUM_PHASE_DONE:<src>:<exit_code>].

    Returns ('phase', source, None), ('phase_done', source, exit_code), or None.
    """
    stripped = line.strip()
    m_start = _PHASE_START_RE.match(stripped)
    if m_start:
        return ("phase", m_start.group(1), None)
    m_done = _PHASE_DONE_RE.match(stripped)
    if m_done:
        return ("phase_done", m_done.group(1), int(m_done.group(2)))
    return None


def validate_batch_manifest(raw_json: str) -> Tuple[Optional[List[List[str]]], str]:
    """Validate a batch-update JSON manifest against size, count, and allow-list rules."""
    if not isinstance(raw_json, str):
        return None, "Batch manifest must be a JSON string."
    if len(raw_json) > _MAX_BATCH_MANIFEST_BYTES:
        return None, "Batch manifest exceeds maximum allowed size of 64 KB."
    try:
        encoded = raw_json.encode("utf-8")
    except UnicodeEncodeError as exc:
        return None, f"Batch manifest contains invalid UTF-8 characters: {exc}"
    if len(encoded) > _MAX_BATCH_MANIFEST_BYTES:
        return None, "Batch manifest exceeds maximum allowed size of 64 KB."
    try:
        parsed = json.loads(raw_json)
    except (ValueError, TypeError, RecursionError) as exc:
        return None, f"Invalid batch manifest JSON: {exc}"
    if not isinstance(parsed, list):
        return None, "Batch manifest root must be a JSON array."
    if not parsed:
        return None, "Batch manifest must contain at least one action."
    if len(parsed) > _MAX_BATCH_STEPS:
        return None, f"Batch manifest exceeds maximum of {_MAX_BATCH_STEPS} steps."

    validated: List[List[str]] = []
    for idx, step in enumerate(parsed):
        if not isinstance(step, list) or not step:
            return None, f"Batch step {idx} must be a non-empty array."
        if not all(isinstance(tok, str) and tok != "" and "\x00" not in tok for tok in step):
            return None, f"Batch step {idx} contains an invalid token."
        action = step[0]
        if action in _BATCH_DISALLOWED_ACTIONS:
            if action == "batch-update":
                return None, f"Batch step {idx} rejected: nested batch-update is not allowed."
            return None, f"Batch step {idx} rejected: action {action!r} is not allowed in batch-update."
        cmd, _env, err = resolve_helper_command(step)
        if cmd is None:
            return None, f"Batch step {idx} rejected: {err}"
        if not cmd or cmd[0] == "__internal__":
            return None, f"Batch step {idx} rejected: internal action {action!r} is not allowed in batch-update."
        validated.append(list(step))

    return validated, ""


def _exec_batch_update(rest: Sequence[str]) -> int:
    if len(rest) != 1:
        sys.stderr.write("ulum-helper rejected request: batch-update expects exactly one JSON manifest argument.\n")
        return 2
    steps, err = validate_batch_manifest(rest[0])
    if steps is None:
        sys.stderr.write(f"ulum-helper rejected request: {err}\n")
        return 2

    for step in steps:
        phase = _batch_phase_name(step[0])
        cmd, extra_env, step_err = resolve_helper_command(step)
        if cmd is None or not cmd or cmd[0] == "__internal__":
            sys.stderr.write(f"ulum-helper rejected request: {step_err or 'disallowed batch action'}\n")
            print(f"[ULUM_PHASE:{phase}]", flush=True)
            print(f"[ULUM_PHASE_DONE:{phase}:2]", flush=True)
            return 2

        print(f"[ULUM_PHASE:{phase}]", flush=True)
        if not shutil.which(cmd[0]):
            sys.stderr.write(f"ulum-helper error: binary not found: {cmd[0]}\n")
            print(f"[ULUM_PHASE_DONE:{phase}:127]", flush=True)
            return 127

        # Fresh env copy per step so one action's extra_env cannot leak into another.
        full_env = os.environ.copy()
        full_env.update(extra_env)
        proc = subprocess.run(cmd, env=full_env)
        print(f"[ULUM_PHASE_DONE:{phase}:{proc.returncode}]", flush=True)
        if proc.returncode != 0:
            return proc.returncode

    return 0


def _exec_repo_copy(rest: Sequence[str]) -> int:
    if len(rest) != 2:
        sys.stderr.write("ulum-helper rejected request: repo-copy expects <src-file> <apt-source-dst>.\n")
        return 2
    raw, err = _read_validated_repo_copy_bytes(rest[0], rest[1])
    if raw is None:
        sys.stderr.write(f"ulum-helper rejected request: {err}\n")
        return 2

    dst_path = Path(rest[1])
    tmp_name: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(dir=dst_path.parent, prefix=".ulum-repo-", delete=False) as tf:
            tmp_name = tf.name
            tf.write(raw)
            tf.flush()
            os.fsync(tf.fileno())
        os.chmod(tmp_name, 0o644)
        if os.path.islink(dst_path):
            sys.stderr.write(f"ulum-helper rejected request: refusing symlink destination {rest[1]!r}\n")
            return 2
        os.replace(tmp_name, dst_path)
        tmp_name = None
        return 0
    except OSError as exc:
        sys.stderr.write(f"ulum-helper error writing APT source {rest[1]!r}: {exc}\n")
        return 1
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _exec_deb_install(rest: Sequence[str]) -> int:
    allow_downgrades, deb_path, err = _parse_deb_install_args(rest)
    if deb_path is None:
        sys.stderr.write(f"ulum-helper rejected request: {err}\n")
        return 2
    staged_deb, stage_dir, err = _stage_and_validate_deb(deb_path, allow_downgrades=allow_downgrades)
    if staged_deb is None or stage_dir is None:
        sys.stderr.write(f"ulum-helper rejected request: {err}\n")
        return 2
    try:
        if not shutil.which("apt-get"):
            sys.stderr.write("ulum-helper error: binary not found: apt-get\n")
            return 127
        cmd = ["apt-get", "install", "--reinstall", "-y"]
        if allow_downgrades:
            cmd.append("--allow-downgrades")
        cmd.append(staged_deb)
        full_env = os.environ.copy()
        full_env.update(_ENV_SAFE)
        proc = subprocess.run(cmd, env=full_env)
        return proc.returncode
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def _safe_unlink_direct_files(
    target_dir: Path,
    allowed_extensions: Optional[FrozenSet[str]] = None,
) -> Tuple[int, List[str]]:
    """Unlink only non-symlink regular files directly inside target_dir using dir_fd."""
    if target_dir.is_symlink():
        return 0, [f"Refusing symlink directory: {target_dir}"]
    if not target_dir.exists():
        return 0, []

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    try:
        dir_fd = os.open(str(target_dir), flags)
    except OSError as exc:
        return 0, [f"Failed to open directory safely ({target_dir}): {exc}"]

    removed = 0
    errors: List[str] = []
    try:
        with os.scandir(dir_fd) as entries:
            for entry in entries:
                name = entry.name
                if name in (".", ".."):
                    continue
                if allowed_extensions is not None and Path(name).suffix.lower() not in allowed_extensions:
                    continue
                try:
                    st = os.lstat(name, dir_fd=dir_fd)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    errors.append(f"Failed to stat {name}: {exc}")
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                try:
                    os.unlink(name, dir_fd=dir_fd)
                    removed += 1
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    errors.append(f"Failed to unlink {name}: {exc}")
    except OSError as exc:
        errors.append(f"Failed to scan directory ({target_dir}): {exc}")
    finally:
        os.close(dir_fd)
    return removed, errors


def _exec_snap_clean_cache(rest: Sequence[str]) -> int:
    if rest:
        sys.stderr.write("ulum-helper rejected request: snap-clean-cache accepts no extra arguments.\n")
        return 2
    _, errors = _safe_unlink_direct_files(_SNAP_CACHE_DIR, allowed_extensions=None)
    if errors:
        sys.stderr.write("\n".join(errors) + "\n")
        return 1
    return 0


def _exec_clear_crash_reports(rest: Sequence[str]) -> int:
    if rest:
        sys.stderr.write("ulum-helper rejected request: clear-crash-reports accepts no extra arguments.\n")
        return 2
    _, errors = _safe_unlink_direct_files(_CRASH_DIR, allowed_extensions=_CRASH_EXTENSIONS)
    if errors:
        sys.stderr.write("\n".join(errors) + "\n")
        return 1
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] == "batch-update":
        return _exec_batch_update(raw_args[1:])
    if raw_args and raw_args[0] == "repo-copy":
        return _exec_repo_copy(raw_args[1:])
    if raw_args and raw_args[0] == "deb-install":
        return _exec_deb_install(raw_args[1:])
    if raw_args and raw_args[0] == "snap-clean-cache":
        return _exec_snap_clean_cache(raw_args[1:])
    if raw_args and raw_args[0] == "clear-crash-reports":
        return _exec_clear_crash_reports(raw_args[1:])

    cmd, extra_env, err = resolve_helper_command(raw_args)
    if cmd is None:
        sys.stderr.write(f"ulum-helper rejected request: {err}\n")
        return 2

    if not shutil.which(cmd[0]):
        sys.stderr.write(f"ulum-helper error: binary not found: {cmd[0]}\n")
        return 127

    full_env = os.environ.copy()
    full_env.update(extra_env)
    proc = subprocess.run(cmd, env=full_env)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
