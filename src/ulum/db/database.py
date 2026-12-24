import os
import sqlite3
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

def init_db(db_path: Path | str | None = None) -> sqlite3.Connection:
    from ulum.db.migrations import run_migrations

    target = db_path if db_path is not None else get_db_path()
    conn = sqlite3.connect(str(target), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")

    run_migrations(conn)
    return conn
