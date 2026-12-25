import os
import sqlite3
import time
from pathlib import Path
from ulum.core.config import get_user_home

def get_data_dir() -> Path:
    if os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_USER"):
        base = get_user_home() / ".local" / "share"
    else:
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg else get_user_home() / ".local" / "share"
    data_dir = base / "ulum"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir

def get_db_path() -> Path:
    override = os.environ.get("ULUM_DB_PATH")
    if override:
        path = Path(override)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    return get_data_dir() / "ulum.db"

def _enable_wal_mode(conn: sqlite3.Connection, timeout_seconds: float = 5.0) -> None:
    """Enable WAL mode while retrying transient lock races during concurrent first open."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            if row and str(row[0]).lower() == "wal":
                return
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and time.monotonic() < deadline:
                time.sleep(0.05)
                continue
            raise


def init_db(db_path: Path | str | None = None) -> sqlite3.Connection:
    from ulum.db.migrations import run_migrations

    target = db_path if db_path is not None else get_db_path()
    conn = sqlite3.connect(str(target), check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        _enable_wal_mode(conn)
        conn.execute("PRAGMA foreign_keys=ON")
        run_migrations(conn)
        return conn
    except Exception:
        conn.close()
        raise
