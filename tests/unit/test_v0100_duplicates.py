"""Unit and CLI tests for v0.10.0 cross-source duplicate app detection."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from ulum.cli.app import app as cli_app
from ulum.core.duplicates import find_duplicate_apps
from ulum.core.models import ApplicationRecord, ScopeType, SourceType
from ulum.db.database import init_db
from ulum.db.repository import Repository


def _make_app(
    source: SourceType,
    package_id: str,
    display_name: str = "",
    *,
    scope: ScopeType = ScopeType.SYSTEM,
    version: str = "1.0.0",
    install_location: str | None = None,
) -> ApplicationRecord:
    return ApplicationRecord(
        source=source,
        source_scope=scope,
        package_id=package_id,
        display_name=display_name or package_id,
        installed_version=version,
        install_location=install_location,
    )


def test_apt_and_flatpak_firefox_grouped():
    apps = [
        _make_app(SourceType.APT, "firefox", "firefox"),
        _make_app(
            SourceType.FLATPAK,
            "org.mozilla.firefox",
            "Firefox",
            scope=ScopeType.SYSTEM,
        ),
        _make_app(SourceType.APT, "curl", "curl"),
    ]
    groups = find_duplicate_apps(apps, desktop_dirs=[])
    assert len(groups) == 1
    assert groups[0]["canonical_name"] == "firefox"
    qids = sorted(r.qualified_id for r in groups[0]["records"])
    assert qids == ["apt:firefox", "flatpak:org.mozilla.firefox"]


def test_flatpak_system_and_user_same_id_grouped():
    apps = [
        _make_app(
            SourceType.FLATPAK,
            "org.mozilla.firefox",
            "Firefox",
            scope=ScopeType.SYSTEM,
            install_location="/var/lib/flatpak/app/org.mozilla.firefox",
        ),
        _make_app(
            SourceType.FLATPAK,
            "org.mozilla.firefox",
            "Firefox",
            scope=ScopeType.USER,
            install_location="/home/user/.local/share/flatpak/app/org.mozilla.firefox",
        ),
    ]
    groups = find_duplicate_apps(apps, desktop_dirs=[])
    assert len(groups) == 1
    assert groups[0]["canonical_name"] == "firefox"
    scopes = sorted(r.source_scope.value for r in groups[0]["records"])
    assert scopes == ["system", "user"]


def test_identical_records_not_reported_as_duplicate():
    rec = _make_app(SourceType.APT, "firefox", "Firefox", scope=ScopeType.SYSTEM)
    assert find_duplicate_apps([rec, rec], desktop_dirs=[]) == []


def test_excludes_flatpak_runtimes_snap_bases_lib_apt_and_fwupd():
    apps = [
        # Flatpak runtime vs app/base sharing same suffix or name
        _make_app(
            SourceType.FLATPAK,
            "org.gnome.Platform",
            "Platform",
            install_location="/var/lib/flatpak/runtime/org.gnome.Platform/x86_64/46",
        ),
        _make_app(
            SourceType.FLATPAK,
            "org.kde.Platform",
            "Platform",
            install_location="/var/lib/flatpak/runtime/org.kde.Platform/x86_64/6.7",
        ),
        _make_app(
            SourceType.FLATPAK,
            "org.gtk.Gtk3theme.Yaru",
            "Yaru",
            install_location="/var/lib/flatpak/app/org.gtk.Gtk3theme.Yaru",
        ),
        _make_app(
            SourceType.FLATPAK,
            "org.gtk.Gtk3theme.Yaru",
            "Yaru",
            scope=ScopeType.USER,
            install_location="/home/user/.local/share/flatpak/app/org.gtk.Gtk3theme.Yaru",
        ),
        # Snap bases
        _make_app(SourceType.SNAP, "core22", "core22"),
        _make_app(SourceType.APT, "core22", "core22"),
        _make_app(SourceType.SNAP, "snapd", "snapd"),
        _make_app(SourceType.APT, "snapd", "snapd"),
        _make_app(SourceType.SNAP, "bare", "bare"),
        _make_app(SourceType.APT, "bare", "bare"),
        # APT lib* packages must not create false positives
        _make_app(SourceType.APT, "libfoo", "foo"),
        _make_app(SourceType.FLATPAK, "org.example.foo", "foo"),
        _make_app(SourceType.APT, "libvlc5", "VLC"),
        _make_app(SourceType.APT, "vlc", "VLC"),
        # fwupd firmware devices excluded
        _make_app(SourceType.FWUPD, "system-firmware", "Firefox"),
        _make_app(SourceType.APT, "firefox", "Firefox"),
    ]
    assert find_duplicate_apps(apps, desktop_dirs=[]) == []


@pytest.mark.parametrize(
    ("canonical", "apt_id", "other_source", "other_id"),
    [
        ("firefox", "firefox", SourceType.FLATPAK, "org.mozilla.firefox"),
        ("vlc", "vlc", SourceType.FLATPAK, "org.videolan.VLC"),
        ("gimp", "gimp", SourceType.FLATPAK, "org.gimp.GIMP"),
        ("libreoffice", "libreoffice", SourceType.FLATPAK, "org.libreoffice.LibreOffice"),
        ("obs-studio", "obs-studio", SourceType.FLATPAK, "com.obsproject.Studio"),
        ("chromium", "chromium-browser", SourceType.SNAP, "chromium"),
        ("thunderbird", "thunderbird", SourceType.FLATPAK, "org.mozilla.Thunderbird"),
        ("code", "code", SourceType.FLATPAK, "com.visualstudio.code"),
    ],
)
def test_curated_alias_map(canonical, apt_id, other_source, other_id):
    apps = [
        _make_app(SourceType.APT, apt_id, apt_id),
        _make_app(other_source, other_id, other_id),
    ]
    groups = find_duplicate_apps(apps, desktop_dirs=[])
    assert len(groups) == 1
    assert groups[0]["canonical_name"] == canonical
    assert len(groups[0]["records"]) == 2


def test_desktop_entry_name_normalization_and_missing_dir_failsafe(tmp_path: Path):
    (tmp_path / "pkg-one.desktop").write_text(
        "[Desktop Entry]\nName=Super Editor\nName[fr]=Super Éditeur\nExec=pkg-one\n",
        encoding="utf-8",
    )
    (tmp_path / "super-editor_super-editor.desktop").write_text(
        "[Desktop Entry]\nName=Super Editor\nExec=super-editor\n",
        encoding="utf-8",
    )
    apps = [
        _make_app(SourceType.APT, "pkg-one", "pkg-one"),
        _make_app(SourceType.SNAP, "super-editor", "super-editor"),
    ]
    missing_dir = tmp_path / "does-not-exist"
    groups = find_duplicate_apps(apps, desktop_dirs=[missing_dir, tmp_path])
    assert len(groups) == 1
    assert groups[0]["canonical_name"] == "super-editor"
    assert sorted(r.qualified_id for r in groups[0]["records"]) == [
        "apt:pkg-one",
        "snap:super-editor",
    ]


def test_last_dotted_token_fallback():
    apps = [
        _make_app(SourceType.APT, "notesapp", "notesapp"),
        _make_app(SourceType.FLATPAK, "io.github.dev.NotesApp", "io.github.dev.NotesApp"),
    ]
    groups = find_duplicate_apps(apps, desktop_dirs=[])
    assert len(groups) == 1
    assert groups[0]["canonical_name"] == "notesapp"


def test_dotted_apt_packages_not_falsely_grouped():
    apps = [
        _make_app(SourceType.APT, "linux-image-6.8.0-45-generic"),
        _make_app(SourceType.APT, "linux-headers-6.8.0-45-generic"),
        _make_app(SourceType.APT, "linux-modules-6.8.0-45-generic"),
        _make_app(SourceType.APT, "linux-tools-6.8.0-45-generic"),
        _make_app(SourceType.APT, "foo.12"),
        _make_app(SourceType.APT, "bar.12"),
        _make_app(SourceType.APT, "alpha.so"),
        _make_app(SourceType.APT, "beta.so"),
    ]
    assert find_duplicate_apps(apps, desktop_dirs=[]) == []


def test_cli_duplicates_json_and_text(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "dup.db"
    monkeypatch.setenv("ULUM_DB_PATH", str(db_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    conn = init_db(db_path)
    repo = Repository(conn)
    repo.save_applications(
        [
            _make_app(SourceType.APT, "firefox", "Firefox", version="130.0"),
            _make_app(
                SourceType.FLATPAK,
                "org.mozilla.firefox",
                "Firefox",
                scope=ScopeType.USER,
                version="131.0",
            ),
            _make_app(SourceType.APT, "htop", "htop", version="3.3.0"),
        ]
    )

    runner = CliRunner()
    res_json = runner.invoke(cli_app, ["duplicates", "--json"])
    assert res_json.exit_code == 0, res_json.stdout
    payload = json.loads(res_json.stdout)
    assert payload["count"] == 1
    assert payload["total_records"] == 2
    assert len(payload["duplicates"]) == 1
    assert payload["duplicates"][0]["canonical_name"] == "firefox"
    qids = sorted(r["qualified_id"] for r in payload["duplicates"][0]["records"])
    assert qids == ["apt:firefox", "flatpak:org.mozilla.firefox"]

    res_text = runner.invoke(cli_app, ["duplicates"])
    assert res_text.exit_code == 0
    assert "firefox" in res_text.stdout.lower()
    assert "apt:firefox" in res_text.stdout
    assert "flatpak:org.mozilla.firefox" in res_text.stdout


def test_cli_duplicates_json_empty(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "empty_dup.db"
    monkeypatch.setenv("ULUM_DB_PATH", str(db_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    init_db(db_path)

    runner = CliRunner()
    res_json = runner.invoke(cli_app, ["duplicates", "--json"])
    assert res_json.exit_code == 0
    payload = json.loads(res_json.stdout)
    assert payload == {"duplicates": [], "count": 0, "total_records": 0}


def test_gui_duplicates_filter_and_summaries(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "gui_dup.db"
    monkeypatch.setenv("ULUM_DB_PATH", str(db_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    conn = init_db(db_path)
    repo = Repository(conn)
    repo.save_applications(
        [
            _make_app(SourceType.APT, "firefox", "Firefox"),
            _make_app(
                SourceType.FLATPAK,
                "org.mozilla.firefox",
                "Firefox",
                scope=ScopeType.USER,
            ),
            _make_app(SourceType.APT, "curl", "curl"),
        ]
    )
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.gui.window import MainWindow

        with patch.object(MainWindow, "_refresh_home_async"), patch.object(
            MainWindow, "_auto_check_updates_async"
        ):
            win = MainWindow()
    except Exception as e:
        pytest.skip(f"GTK4 display not available: {e}")

    try:
        assert hasattr(win, "duplicates_only_btn")
        assert hasattr(win, "doctor_duplicates_row")
        assert hasattr(win, "btn_doctor_view_duplicates")
        assert hasattr(win, "btn_leftover_duplicates")

        # Full list shows 3 apps
        assert win.inst_filter_model.get_n_items() == 3
        assert "1" in win.doctor_duplicates_row.get_title()
        assert win.btn_doctor_view_duplicates.get_sensitive() is True
        assert "1" in win.btn_leftover_duplicates.get_label()
        assert win.btn_leftover_duplicates.get_sensitive() is True

        # Duplicates Only filter narrows to the 2 firefox installs
        win.duplicates_only_btn.set_active(True)
        assert win.inst_filter_model.get_n_items() == 2
        qids = sorted(
            win.inst_filter_model.get_item(i).qualified_id
            for i in range(win.inst_filter_model.get_n_items())
        )
        assert qids == ["apt:firefox", "flatpak:org.mozilla.firefox"]

        # Clearing filters resets duplicates toggle
        win._clear_installed_filters()
        assert win.duplicates_only_btn.get_active() is False
        assert win.inst_filter_model.get_n_items() == 3

        # Navigating from summary enables Duplicates Only and switches to Installed
        win._open_duplicates_view()
        assert win.view_stack.get_visible_child_name() == "installed"
        assert win.duplicates_only_btn.get_active() is True

        # reload_leftovers_from_db must not rerun find_duplicate_apps or clear summaries
        with patch("ulum.gui.window.find_duplicate_apps") as mock_find_dups:
            win.reload_leftovers_from_db()
            mock_find_dups.assert_not_called()
        assert "1" in win.doctor_duplicates_row.get_title()
        assert "1" in win.btn_leftover_duplicates.get_label()
    finally:
        win.destroy()


def test_multi_arch_flatpak_refs_grouped_by_base_id():
    from ulum.core.duplicates import _base_package_id

    assert _base_package_id("org.example.Widget/x86_64/stable") == "org.example.widget"
    assert _base_package_id("org.example.Widget/aarch64/beta") == "org.example.widget"
    apps = [
        _make_app(SourceType.APT, "firefox", "firefox"),
        _make_app(
            SourceType.FLATPAK,
            "org.mozilla.firefox/x86_64/stable",
            "Firefox",
            scope=ScopeType.SYSTEM,
        ),
        _make_app(
            SourceType.FLATPAK,
            "org.mozilla.firefox/aarch64/stable",
            "Firefox",
            scope=ScopeType.SYSTEM,
        ),
        _make_app(
            SourceType.FLATPAK,
            "org.example.Widget/x86_64/stable",
            "Widget X64",
            scope=ScopeType.SYSTEM,
        ),
        _make_app(
            SourceType.FLATPAK,
            "org.example.Widget/aarch64/stable",
            "Widget ARM",
            scope=ScopeType.USER,
        ),
    ]
    groups = find_duplicate_apps(apps, desktop_dirs=[])
    by_name = {g["canonical_name"]: sorted(r.qualified_id for r in g["records"]) for g in groups}
    assert by_name["firefox"] == [
        "apt:firefox",
        "flatpak:org.mozilla.firefox/aarch64/stable",
        "flatpak:org.mozilla.firefox/x86_64/stable",
    ]
    assert by_name["widget"] == [
        "flatpak:org.example.Widget/aarch64/stable",
        "flatpak:org.example.Widget/x86_64/stable",
    ]

