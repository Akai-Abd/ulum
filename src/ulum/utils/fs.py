"""Shared filesystem, byte-size parsing, and safe cleanup deletion utilities."""
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple
from ulum.db.repository import Repository
from ulum.removal.safety import SafetyValidator
from ulum.utils.logging import logger

_BYTE_SIZE_RE = re.compile(r"([\d.,]+)\s*([kKMGT]?B)", re.IGNORECASE)
_BYTE_MULTIPLIERS = {
    "B": 1,
    "KB": 1024,
    "MB": 1024**2,
    "GB": 1024**3,
    "TB": 1024**4,
}


def parse_byte_size(text: str) -> int:
    """Parse a human-readable byte size string (e.g. '145 MB', '1,234 kB') into bytes."""
    if not text:
        return 0
    m = _BYTE_SIZE_RE.search(text)
    if not m:
        return 0
    num_str = m.group(1).replace(",", "")
    unit = m.group(2).upper()
    try:
        return int(float(num_str) * _BYTE_MULTIPLIERS.get(unit, 1))
    except ValueError:
        return 0


def get_dir_size(path: Path) -> int:
    """Calculate size of a file or directory iteratively using os.scandir() without following symlinks."""
    try:
        st = path.lstat()
    except OSError:
        return 0

    if path.is_symlink():
        return 0
    if not path.is_dir():
        return st.st_size

    total = 0
    stack: List[str] = [str(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _open_dir_nofollow(path: Path) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    return os.open(path, flags)


def safe_remove_path(path: Path) -> None:
    """Remove a file, symlink, or directory without following symlinks on the target."""
    st = os.lstat(path)
    if stat.S_ISDIR(st.st_mode):
        fd = _open_dir_nofollow(path)
        try:
            fst = os.fstat(fd)
            if not stat.S_ISDIR(fst.st_mode) or (fst.st_dev, fst.st_ino) != (st.st_dev, st.st_ino):
                raise OSError(f"Directory '{path}' changed during removal validation.")
            shutil.rmtree(path)
        finally:
            os.close(fd)
    else:
        path.unlink()


def remove_cleanup_candidates(
    candidates: Sequence[dict],
    repo: Repository,
    on_deleted: Optional[Callable[[Path], None]] = None,
    on_skipped: Optional[Callable[[Path, str], None]] = None,
    on_error: Optional[Callable[[Path, Exception], None]] = None,
) -> Tuple[int, List[str]]:
    """Safely validate and remove cleanup candidates, pruning stale DB entries."""
    deleted = 0
    errors: List[str] = []

    for c in candidates:
        p = Path(c["path"])
        is_valid, reason = SafetyValidator.validate_cleanup_path(p)
        if not is_valid:
            logger.warning("Skipped cleanup path %s: %s", p, reason)
            if on_skipped:
                on_skipped(p, reason)
            continue

        if not p.exists() and not p.is_symlink():
            repo.mark_candidate_removed(str(p))
            continue

        try:
            safe_remove_path(p)
            repo.mark_candidate_removed(str(p))
            deleted += 1
            if on_deleted:
                on_deleted(p)
        except Exception as e:
            logger.error("Failed to delete %s: %s", p, e)
            errors.append(f"{p}: {e}")
            if on_error:
                on_error(p, e)

    return deleted, errors


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Atomically write UTF-8 text to path via temp file, fsync, and os.replace."""
    target = Path(path)
    if target.is_symlink():
        raise OSError(f"Refusing to overwrite symlink destination: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=target.parent,
            prefix=f".{target.name}.",
            delete=False,
        ) as tf:
            tmp_name = tf.name
            tf.write(content)
            tf.flush()
            os.fsync(tf.fileno())
        os.replace(tmp_name, target)
        tmp_name = None
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
