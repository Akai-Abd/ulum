from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord

def test_save_and_retrieve_applications(temp_db):
    repo, _ = temp_db
    app1 = ApplicationRecord(
        source=SourceType.APT,
        source_scope=ScopeType.SYSTEM,
        package_id="curl",
        display_name="curl",
        installed_version="7.88.1",
        install_location="/usr/bin/curl",
    )
    app2 = ApplicationRecord(
        source=SourceType.FLATPAK,
        source_scope=ScopeType.USER,
        package_id="org.mozilla.firefox",
        display_name="Firefox",
        installed_version="125.0",
    )
    repo.save_applications([app1, app2])

    apps = repo.get_applications()
    assert len(apps) == 2
    ids = {a.qualified_id for a in apps}
    assert "apt:curl" in ids
    assert "flatpak:org.mozilla.firefox" in ids

    # Test query by id
    retrieved = repo.get_application_by_id("apt:curl")
    assert retrieved is not None
    assert retrieved.display_name == "curl"

def test_updates_and_history(temp_db):
    repo, _ = temp_db
    app = ApplicationRecord(
        source=SourceType.APT,
        source_scope=ScopeType.SYSTEM,
        package_id="git",
        display_name="git",
        installed_version="2.43.0",
    )
    upd = UpdateRecord(application=app, available_version="2.43.2")
    repo.save_updates([upd])

    updates = repo.get_updates()
    assert len(updates) == 1
    assert updates[0]["package_id"] == "git"
    assert updates[0]["available_version"] == "2.43.2"

    repo.record_update_history(
        source="apt",
        package_id="git",
        previous_version="2.43.0",
        new_version="2.43.2",
        status="success",
        exit_code=0,
        started_at="2026-11-20T00:00:00Z",
        finished_at="2026-11-20T00:00:05Z",
    )
    history = repo.get_update_history()
    assert len(history) == 1
    assert history[0]["status"] == "success"

def test_removal_history(temp_db):
    repo, _ = temp_db
    repo.record_removal_history(
        source="snap",
        package_id="vlc",
        application_name="VLC",
        removal_mode="complete",
        removed_packages=["vlc"],
        removed_paths=["/home/user/snap/vlc"],
        preserved_paths=[],
        status="success",
        exit_code=0,
        started_at="2026-11-20T00:00:00Z",
        finished_at="2026-11-20T00:00:10Z",
    )
    hist = repo.get_removal_history()
    assert len(hist) == 1
    assert hist[0]["package_id"] == "vlc"
    assert "vlc" in hist[0]["removed_packages"]

def test_delete_application_and_prune(temp_db):
    repo, _ = temp_db
    app1 = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "7.88.1")
    app2 = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "vim", "vim", "9.0")
    repo.save_applications([app1, app2])
    repo.save_updates([UpdateRecord(app1, "7.88.2")])

    # Delete curl
    repo.delete_application("apt", "curl")
    assert repo.get_application_by_id("apt:curl") is None
    assert len(repo.get_updates()) == 0
    assert repo.get_application_by_id("apt:vim") is not None

    # Prune apt source with only vim
    repo.save_applications([app1], prune_source="apt")
    assert repo.get_application_by_id("apt:curl") is not None
    assert repo.get_application_by_id("apt:vim") is None

def test_delete_updates(temp_db):
    repo, _ = temp_db
    app1 = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "7.88.1")
    app2 = ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.app", "app", "1.0")
    repo.save_updates([UpdateRecord(app1, "7.88.2"), UpdateRecord(app2, "1.1")])
    assert len(repo.get_updates()) == 2

    repo.delete_update("apt", "curl")
    upds = repo.get_updates()
    assert len(upds) == 1
    assert upds[0]["package_id"] == "org.app"

    repo.delete_updates_by_source("flatpak")
    assert len(repo.get_updates()) == 0

def test_updates_urgency_field(temp_db):
    repo, _ = temp_db
    app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "7.88.1")
    upd = UpdateRecord(application=app, available_version="7.88.2", urgency="Security")
    repo.save_updates([upd])

    updates = repo.get_updates()
    assert len(updates) == 1
    assert updates[0]["urgency"] == "Security"

def test_operation_history_and_v2_tables(temp_db):
    repo, _ = temp_db

    # Test operation history
    op_id = repo.record_operation_history(
        operation_type="update",
        target_id="apt:curl",
        source="apt",
        status="success",
        exit_code=0,
        approved_plan_summary="Update curl 7.88.1 -> 7.88.2",
    )
    assert op_id > 0
    history = repo.get_operation_history(operation_type="update")
    assert len(history) == 1
    assert history[0]["target_id"] == "apt:curl"
    assert history[0]["status"] == "success"

    # Test repo_fixes
    fix_id = repo.record_repo_fix(
        file_path="/etc/apt/sources.list.d/broken.list",
        line_number=1,
        line_text="deb http://example.com/ubuntu noble main",
        error="404 Not Found",
        backup_path="/etc/apt/sources.list.d/broken.list.ulum-backup",
    )
    assert fix_id > 0
    fixes = repo.get_repo_fixes()
    assert len(fixes) == 1
    assert fixes[0]["status"] == "disabled"
    repo.mark_repo_fix_restored(fix_id)
    assert repo.get_repo_fixes(status="restored")[0]["id"] == fix_id

    # Test kernel_cleans
    kc_id = repo.record_kernel_clean(
        kernel_release="6.8.0-140-generic",
        package_ids=["linux-image-6.8.0-140-generic"],
        estimated_freed_bytes=100000000,
        actual_freed_bytes=100000000,
    )
    assert kc_id > 0

    # Test appimage_integrations
    ai_id = repo.record_appimage_integration(
        binary_path="/home/user/app.AppImage",
        desktop_path="/home/user/.local/share/applications/app.desktop",
        display_name="Test App",
    )
    assert ai_id > 0

    # Test self_updates
    su_id = repo.record_self_update(
        from_version="0.3.0",
        to_version="0.4.0",
        download_sha256="abcdef123456",
        verified=True,
    )
    assert su_id > 0

def test_migration_v1_to_v2(tmp_path):
    import sqlite3
    from ulum.db.migrations import run_migrations

    db_path = tmp_path / "test_legacy_v1.db"
    conn = sqlite3.connect(str(db_path))

    # Manually create v1 schema without urgency and without v2 tables
    conn.executescript("""
        CREATE TABLE applications (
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
        );
        CREATE TABLE updates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            package_id TEXT NOT NULL,
            current_version TEXT NOT NULL,
            available_version TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            details TEXT,
            UNIQUE(source, package_id)
        );
        PRAGMA user_version = 1;
    """)

    # Verify user_version is 1 and urgency column doesn't exist
    cols = [r[1] for r in conn.execute("PRAGMA table_info(updates)").fetchall()]
    assert "urgency" not in cols

    # Run migrations
    run_migrations(conn)

    # Verify user_version is 5
    v = conn.execute("PRAGMA user_version").fetchone()[0]
    assert v == 5

    # Verify urgency, source_scope, and download_size_bytes columns were added
    cols_after = [r[1] for r in conn.execute("PRAGMA table_info(updates)").fetchall()]
    assert "urgency" in cols_after
    assert "source_scope" in cols_after
    assert "download_size_bytes" in cols_after

    # Verify new tables exist
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    assert "operation_history" in tables
    assert "repo_fixes" in tables
    assert "kernel_cleans" in tables
    assert "appimage_integrations" in tables
    assert "download_estimates" in tables
    assert "self_updates" in tables

    conn.close()


def test_updates_dual_scope_and_v2_to_v3_migration(tmp_path):
    import sqlite3
    from ulum.db.migrations import run_migrations
    from ulum.db.repository import Repository

    db_path = tmp_path / "test_v2.db"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE applications (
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
        );
        CREATE TABLE updates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            package_id TEXT NOT NULL,
            current_version TEXT NOT NULL,
            available_version TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            details TEXT,
            urgency TEXT NOT NULL DEFAULT 'Unknown',
            UNIQUE(source, package_id)
        );
        INSERT INTO updates (source, package_id, current_version, available_version, detected_at, urgency)
        VALUES ('flatpak', 'com.spotify.Client', '1.0', '1.1', '2026-12-01T00:00:00+00:00', 'Unknown');
        PRAGMA user_version = 2;
    """)
    run_migrations(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5

    repo = Repository(conn)
    # Existing v2 row preserved with default scope 'system'
    existing = repo.get_updates()
    assert len(existing) == 1
    assert existing[0]["source_scope"] == "system"

    # Co-install same package in user scope without colliding
    fp_user = ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "com.spotify.Client", "Spotify", "1.0")
    fp_sys = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "com.spotify.Client", "Spotify", "1.0")
    repo.save_applications([fp_user, fp_sys])
    repo.save_updates([UpdateRecord(fp_user, "1.2")], clear_previous=False)

    both = repo.get_updates(source="flatpak")
    assert len(both) == 2
    assert {(r["source_scope"], r["available_version"]) for r in both} == {
        ("system", "1.1"),
        ("user", "1.2"),
    }

    assert len(repo.get_updates(source="flatpak", scope="user")) == 1
    repo.delete_update("flatpak", "com.spotify.Client", scope="user")
    remaining = repo.get_updates(source="flatpak")
    assert len(remaining) == 1 and remaining[0]["source_scope"] == "system"
    conn.close()


def test_updates_persist_download_size_bytes_and_cached_orchestrator(temp_db):
    import datetime
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator

    repo, _ = temp_db
    app = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.Big", "Big", "1.0")
    size_bytes = 12 * 1024 * 1024
    repo.save_applications([app])
    repo.save_updates([UpdateRecord(app, "1.1", download_size_bytes=size_bytes)])

    rows = repo.get_updates()
    assert len(rows) == 1
    assert rows[0]["download_size_bytes"] == size_bytes

    repo.set_setting("last_check_at", datetime.datetime.now(datetime.timezone.utc).isoformat())
    orc = Orchestrator(repo, UlumConfig())
    detailed = orc.check_updates_detailed(refresh=False)
    assert detailed["is_cached"] is True
    assert detailed["updates"][0].download_size_bytes == size_bytes


def test_run_migrations_is_safe_under_concurrent_init_db(tmp_path):
    import sqlite3
    import threading
    from ulum.db.database import init_db
    from ulum.db.migrations import CURRENT_SCHEMA_VERSION, run_migrations

    # 1. Fresh DB initialized concurrently by 8 threads
    fresh_db = tmp_path / "concurrent_fresh.db"
    errors = []
    barrier = threading.Barrier(8)

    def open_fresh():
        barrier.wait()
        try:
            conn = init_db(fresh_db)
            assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
            conn.close()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=open_fresh) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    assert not errors, f"Concurrent fresh init_db raised: {errors}"

    # 2. Existing v2 DB migrated concurrently by 6 separate connections (simulates CLI + GUI race)
    v2_db = tmp_path / "concurrent_v2.db"
    seed = sqlite3.connect(str(v2_db))
    seed.executescript("""
        CREATE TABLE updates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            package_id TEXT NOT NULL,
            current_version TEXT NOT NULL,
            available_version TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            details TEXT,
            urgency TEXT NOT NULL DEFAULT 'Unknown',
            UNIQUE(source, package_id)
        );
        CREATE TABLE update_history (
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
        );
        INSERT INTO updates (source, package_id, current_version, available_version, detected_at, urgency)
        VALUES ('apt', 'curl', '7.88.1', '7.88.2', '2026-12-01T00:00:00+00:00', 'Security');
        PRAGMA user_version = 2;
    """)
    seed.commit()
    seed.close()

    errors_v2 = []
    barrier_v2 = threading.Barrier(6)

    def migrate_v2():
        conn = sqlite3.connect(str(v2_db))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        barrier_v2.wait()
        try:
            run_migrations(conn)
            assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
        except Exception as exc:
            errors_v2.append(exc)
        finally:
            conn.close()

    threads_v2 = [threading.Thread(target=migrate_v2) for _ in range(6)]
    for t in threads_v2:
        t.start()
    for t in threads_v2:
        t.join(timeout=15)
    assert not errors_v2, f"Concurrent v2 migration raised: {errors_v2}"

    check = sqlite3.connect(str(v2_db))
    rows = check.execute("SELECT package_id, source_scope, update_status FROM updates").fetchall()
    check.close()
    assert rows == [("curl", "system", "available")]


