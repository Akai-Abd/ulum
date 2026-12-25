import os
import sqlite3
import stat
import tempfile
import threading
from pathlib import Path

from ulum.utils.logging import logger

CURRENT_SCHEMA_VERSION = 5
_MIGRATION_LOCK = threading.Lock()


def _get_user_version(conn: sqlite3.Connection) -> int:
    cursor = conn.execute("PRAGMA user_version")
    row = cursor.fetchone()
    return int(row[0]) if row else 0


def _set_user_version(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(f"PRAGMA user_version = {version}")


def _get_main_db_path(conn: sqlite3.Connection) -> Path | None:
    for entry in conn.execute("PRAGMA database_list").fetchall():
        if entry[1] == "main" and entry[2]:
            return Path(entry[2])
    return None


def _backup_before_migration(conn: sqlite3.Connection, old_version: int) -> Path | None:
    """Create an atomic SQLite backup (<db>.bak-v<old>) before upgrading schema."""
    db_path = _get_main_db_path(conn)
    if db_path is None or not db_path.exists():
        return None

    backup_path = Path(f"{db_path}.bak-v{old_version}")
    try:
        st = os.lstat(backup_path)
    except FileNotFoundError:
        st = None
    if st is not None and not stat.S_ISLNK(st.st_mode) and stat.S_ISREG(st.st_mode) and st.st_size > 0:
        logger.warning(
            "Preserving existing pre-migration database backup: %s", backup_path
        )
        return backup_path

    tmp_path: Path | None = None
    src_conn: sqlite3.Connection | None = None
    backup_conn: sqlite3.Connection | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=db_path.parent,
            prefix=f".{db_path.name}.bak-v{old_version}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
        backup_conn = sqlite3.connect(str(tmp_path))
        if conn.in_transaction:
            # Avoid self-deadlock when backing up from a connection holding BEGIN IMMEDIATE.
            src_conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
            src_conn.backup(backup_conn)
        else:
            conn.backup(backup_conn)
        backup_conn.close()
        backup_conn = None
        if src_conn is not None:
            src_conn.close()
            src_conn = None
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, backup_path)
        tmp_path = None
        logger.info("Created pre-migration database backup: %s", backup_path)
        return backup_path
    finally:
        if backup_conn is not None:
            backup_conn.close()
        if src_conn is not None:
            src_conn.close()
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def run_migrations(conn: sqlite3.Connection) -> None:
    """Run all pending schema migrations atomically across threads and processes."""
    if _get_user_version(conn) >= CURRENT_SCHEMA_VERSION:
        return

    with _MIGRATION_LOCK:
        if _get_user_version(conn) >= CURRENT_SCHEMA_VERSION:
            return

        started_tx = False
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
            started_tx = True

        try:
            current_version = _get_user_version(conn)
            if current_version >= CURRENT_SCHEMA_VERSION:
                if started_tx:
                    conn.rollback()
                return

            if current_version > 0:
                _backup_before_migration(conn, current_version)

            if current_version < 1:
                # Baseline v0.3.0 schema
                for stmt in (
                    """
                    CREATE TABLE IF NOT EXISTS applications (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source TEXT NOT NULL,
                        source_scope TEXT NOT NULL,
                        package_id TEXT NOT NULL,
                        display_name TEXT NOT NULL,
                        installed_version TEXT NOT NULL,
                        install_location TEXT,
                        update_supported INTEGER NOT NULL DEFAULT 1,
                        remove_supported INTEGER NOT NULL DEFAULT 1,
                        last_scanned_at TEXT NOT NULL,
                        UNIQUE(source, source_scope, package_id)
                    )
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS updates (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source TEXT NOT NULL,
                        package_id TEXT NOT NULL,
                        current_version TEXT NOT NULL,
                        available_version TEXT NOT NULL,
                        detected_at TEXT NOT NULL,
                        details TEXT,
                        UNIQUE(source, package_id)
                    )
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS update_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source TEXT NOT NULL,
                        package_id TEXT NOT NULL,
                        previous_version TEXT,
                        new_version TEXT,
                        status TEXT NOT NULL,
                        exit_code INTEGER,
                        started_at TEXT NOT NULL,
                        finished_at TEXT NOT NULL,
                        error_summary TEXT
                    )
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS removal_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source TEXT NOT NULL,
                        package_id TEXT NOT NULL,
                        application_name TEXT NOT NULL,
                        removal_mode TEXT NOT NULL,
                        removed_packages TEXT,
                        removed_paths TEXT,
                        preserved_paths TEXT,
                        status TEXT NOT NULL,
                        exit_code INTEGER,
                        started_at TEXT NOT NULL,
                        finished_at TEXT NOT NULL,
                        error_summary TEXT
                    )
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS cleanup_candidates (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source TEXT NOT NULL,
                        package_id TEXT NOT NULL,
                        path TEXT NOT NULL,
                        candidate_type TEXT NOT NULL,
                        evidence TEXT NOT NULL,
                        confidence TEXT NOT NULL,
                        estimated_size INTEGER DEFAULT 0,
                        review_status TEXT DEFAULT 'pending',
                        detected_at TEXT NOT NULL,
                        UNIQUE(path)
                    )
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """,
                ):
                    conn.execute(stmt)
                _set_user_version(conn, 1)
                current_version = 1

            if current_version < 2:
                # Migration to version 2 (v0.4.0)
                table_info = conn.execute("PRAGMA table_info(updates)").fetchall()
                columns = [row[1] if isinstance(row, (list, tuple)) else row["name"] for row in table_info]
                if "urgency" not in columns:
                    conn.execute("ALTER TABLE updates ADD COLUMN urgency TEXT NOT NULL DEFAULT 'Unknown'")

                for stmt in (
                    """
                    CREATE TABLE IF NOT EXISTS repo_fixes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        file_path TEXT NOT NULL,
                        line_number INTEGER,
                        line_text TEXT,
                        error TEXT,
                        first_failed_at TEXT,
                        second_failed_at TEXT,
                        backup_path TEXT,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        restored_at TEXT
                    )
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS kernel_cleans (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        kernel_release TEXT NOT NULL,
                        package_ids TEXT,
                        is_booted INTEGER DEFAULT 0,
                        is_fallback INTEGER DEFAULT 0,
                        estimated_freed_bytes INTEGER DEFAULT 0,
                        actual_freed_bytes INTEGER DEFAULT 0,
                        snapshot_tool TEXT,
                        snapshot_id TEXT,
                        snapshot_taken INTEGER DEFAULT 0,
                        status TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        finished_at TEXT,
                        error_summary TEXT
                    )
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS appimage_integrations (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        binary_path TEXT NOT NULL,
                        desktop_path TEXT NOT NULL,
                        display_name TEXT NOT NULL,
                        backup_desktop_path TEXT,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        last_verified_at TEXT
                    )
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS download_estimates (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        scan_id TEXT,
                        source TEXT NOT NULL,
                        estimated_bytes INTEGER DEFAULT 0,
                        estimated_at TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        status TEXT NOT NULL
                    )
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS self_updates (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        from_version TEXT NOT NULL,
                        to_version TEXT NOT NULL,
                        release_url TEXT,
                        download_sha256 TEXT,
                        verified INTEGER DEFAULT 0,
                        rollback_artefact_path TEXT,
                        status TEXT NOT NULL,
                        started_at TEXT NOT NULL,
                        finished_at TEXT,
                        error_summary TEXT
                    )
                    """,
                    """
                    CREATE TABLE IF NOT EXISTS operation_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        operation_type TEXT NOT NULL,
                        target_id TEXT,
                        source TEXT,
                        status TEXT NOT NULL,
                        exit_code INTEGER,
                        approved_plan_summary TEXT,
                        backup_path TEXT,
                        snapshot_id TEXT,
                        started_at TEXT NOT NULL,
                        finished_at TEXT,
                        error_summary TEXT
                    )
                    """,
                    "CREATE INDEX IF NOT EXISTS idx_apps_source_pkg ON applications(source, package_id)",
                    "CREATE INDEX IF NOT EXISTS idx_updates_urgency ON updates(urgency, detected_at)",
                    "CREATE INDEX IF NOT EXISTS idx_op_history_type_started ON operation_history(operation_type, started_at)",
                ):
                    conn.execute(stmt)
                _set_user_version(conn, 2)
                current_version = 2
                logger.info("Database migrated to schema version 2 (v0.4.0)")

            if current_version < 3:
                # Migration to version 3: make updates table scope-aware (UNIQUE(source, source_scope, package_id))
                table_info = conn.execute("PRAGMA table_info(updates)").fetchall()
                columns = [row[1] if isinstance(row, (list, tuple)) else row["name"] for row in table_info]
                if "source_scope" not in columns:
                    for stmt in (
                        """
                        CREATE TABLE updates_v3 (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            source TEXT NOT NULL,
                            source_scope TEXT NOT NULL DEFAULT 'system',
                            package_id TEXT NOT NULL,
                            current_version TEXT NOT NULL,
                            available_version TEXT NOT NULL,
                            detected_at TEXT NOT NULL,
                            details TEXT,
                            urgency TEXT NOT NULL DEFAULT 'Unknown',
                            UNIQUE(source, source_scope, package_id)
                        )
                        """,
                        """
                        INSERT OR IGNORE INTO updates_v3 (
                            id, source, source_scope, package_id,
                            current_version, available_version, detected_at, details, urgency
                        )
                        SELECT
                            id, source, 'system', package_id,
                            current_version, available_version, detected_at, details, urgency
                        FROM updates
                        """,
                        "DROP TABLE updates",
                        "ALTER TABLE updates_v3 RENAME TO updates",
                        "CREATE INDEX IF NOT EXISTS idx_updates_urgency ON updates(urgency, detected_at)",
                        "CREATE INDEX IF NOT EXISTS idx_updates_source_scope ON updates(source, source_scope, package_id)",
                    ):
                        conn.execute(stmt)
                else:
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_updates_source_scope ON updates(source, source_scope, package_id)"
                    )
                _set_user_version(conn, 3)
                current_version = 3
                logger.info("Database migrated to schema version 3 (scope-aware updates)")

            if current_version < 4:
                # Migration to version 4: persist per-update download_size_bytes
                table_info = conn.execute("PRAGMA table_info(updates)").fetchall()
                columns = [row[1] if isinstance(row, (list, tuple)) else row["name"] for row in table_info]
                if "download_size_bytes" not in columns:
                    conn.execute("ALTER TABLE updates ADD COLUMN download_size_bytes INTEGER DEFAULT NULL")
                _set_user_version(conn, 4)
                current_version = 4
                logger.info("Database migrated to schema version 4 (download_size_bytes on updates)")

            if current_version < 5:
                # Migration to version 5: add update_history.metadata_json and updates deferral columns
                uh_info = conn.execute("PRAGMA table_info(update_history)").fetchall()
                uh_cols = {row[1] if isinstance(row, (list, tuple)) else row["name"] for row in uh_info}
                if uh_cols and "metadata_json" not in uh_cols:
                    conn.execute("ALTER TABLE update_history ADD COLUMN metadata_json TEXT DEFAULT NULL")

                up_info = conn.execute("PRAGMA table_info(updates)").fetchall()
                up_cols = {row[1] if isinstance(row, (list, tuple)) else row["name"] for row in up_info}
                if up_cols and "update_status" not in up_cols:
                    conn.execute("ALTER TABLE updates ADD COLUMN update_status TEXT NOT NULL DEFAULT 'available'")
                if up_cols and "deferral_note" not in up_cols:
                    conn.execute("ALTER TABLE updates ADD COLUMN deferral_note TEXT DEFAULT NULL")

                _set_user_version(conn, 5)
                current_version = 5
                logger.info("Database migrated to schema version 5 (metadata_json and deferred updates)")

            if started_tx:
                conn.commit()
        except Exception:
            if started_tx and conn.in_transaction:
                conn.rollback()
            raise
