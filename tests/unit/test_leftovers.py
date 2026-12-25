from pathlib import Path
from ulum.core.models import ApplicationRecord, ScopeType, SourceType
from ulum.removal.leftovers import LeftoverScanner

def test_leftover_scanner_detects_uninstalled_flatpak(temp_db, tmp_path, monkeypatch):
    repo, _ = temp_db
    fake_home = tmp_path / "home"
    var_app = fake_home / ".var" / "app"
    var_app.mkdir(parents=True)
    
    # One installed flatpak app, one leftover dir
    app = ApplicationRecord(
        source=SourceType.FLATPAK,
        source_scope=ScopeType.USER,
        package_id="org.mozilla.firefox",
        display_name="Firefox",
        installed_version="125.0",
    )
    repo.save_applications([app])

    # Leftover directory: org.videolan.vlc
    leftover_dir = var_app / "org.videolan.vlc"
    leftover_dir.mkdir()
    (leftover_dir / "cache.bin").write_text("data", encoding="utf-8")

    # Valid directory for installed app
    (var_app / "org.mozilla.firefox").mkdir()

    monkeypatch.setattr(Path, "home", lambda: fake_home)

    scanner = LeftoverScanner(repo)
    candidates = scanner.scan_leftovers()

    assert len(candidates) == 1
    assert candidates[0].path == leftover_dir
    assert candidates[0].candidate_type == "flatpak_data"
    assert candidates[0].confidence.value == "verified"

def test_leftover_scanner_aborts_on_empty_inventory(temp_db, tmp_path, monkeypatch):
    repo, _ = temp_db
    fake_home = tmp_path / "home"
    var_app = fake_home / ".var" / "app"
    var_app.mkdir(parents=True)
    (var_app / "org.mozilla.firefox").mkdir()

    monkeypatch.setattr(Path, "home", lambda: fake_home)
    scanner = LeftoverScanner(repo)
    # Empty inventory in DB must return 0 candidates to prevent accidental wipe
    assert scanner.scan_leftovers() == []

def test_leftover_scanner_protects_desktop_and_substring_apps(temp_db, tmp_path, monkeypatch):
    repo, _ = temp_db
    fake_home = tmp_path / "home"
    config_dir = fake_home / ".config"
    config_dir.mkdir(parents=True)

    # Installed: google-chrome-stable
    app = ApplicationRecord(
        source=SourceType.APT,
        source_scope=ScopeType.SYSTEM,
        package_id="google-chrome-stable",
        display_name="Google Chrome",
        installed_version="125.0",
    )
    repo.save_applications([app])

    # 1. Config dir named "google-chrome" (substring of package)
    (config_dir / "google-chrome").mkdir()
    # 2. Config dir named "dconf" or "cinnamon" (desktop environment generic dirs)
    (config_dir / "cinnamon").mkdir()
    (config_dir / "dconf").mkdir()
    # 3. Real leftover
    (config_dir / "uninstalled-old-app").mkdir()

    monkeypatch.setattr(Path, "home", lambda: fake_home)
    scanner = LeftoverScanner(repo)
    candidates = scanner.scan_leftovers()

    assert len(candidates) == 1
    assert candidates[0].path == config_dir / "uninstalled-old-app"


def test_leftover_scanner_respects_flatpak_branch_suffix(temp_db, tmp_path, monkeypatch):
    repo, _ = temp_db
    fake_home = tmp_path / "home"
    var_app = fake_home / ".var" / "app"
    var_app.mkdir(parents=True)
    (var_app / "org.gnome.Platform").mkdir()

    app = ApplicationRecord(
        source=SourceType.FLATPAK,
        source_scope=ScopeType.SYSTEM,
        package_id="org.gnome.Platform//51",
        display_name="GNOME Platform",
        installed_version="51",
    )
    repo.save_applications([app])
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    scanner = LeftoverScanner(repo)
    assert scanner.scan_leftovers() == []


def test_leftover_scanner_batches_adapter_lookup_and_fails_safe(temp_db, tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    repo, _ = temp_db
    fake_home = tmp_path / "home"
    var_app = fake_home / ".var" / "app"
    var_app.mkdir(parents=True)
    (var_app / "org.installed.Live").mkdir()
    (var_app / "org.gone.One").mkdir()
    (var_app / "org.gone.Two").mkdir()

    # Inventory only has an unrelated APT app so Flatpak check runs
    apt_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.0")
    repo.save_applications([apt_app])
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    live_fp = ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "org.installed.Live//stable", "Live", "1.0")
    mock_fp = MagicMock()
    mock_fp.is_available.return_value = True
    mock_fp.list_installed.return_value = [live_fp]

    scanner = LeftoverScanner(repo, adapters={"flatpak": mock_fp})
    cands = scanner.scan_leftovers()
    assert mock_fp.list_installed.call_count == 1
    assert mock_fp.verify_state.call_count == 0
    assert {c.path.name for c in cands} == {"org.gone.One", "org.gone.Two"}

    # Fail-safe: if list_installed() raises, do NOT flag ~/.var/app/* as leftovers
    mock_fp.list_installed.side_effect = RuntimeError("dbus unavailable")
    assert scanner.scan_leftovers() == []


def test_leftover_scanner_respects_multi_arch_flatpak_refs_and_history(temp_db, tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from ulum.removal.leftovers import _collect_removal_history_evidence

    repo, _ = temp_db
    fake_home = tmp_path / "home"
    var_app = fake_home / ".var" / "app"
    var_app.mkdir(parents=True)
    (var_app / "org.example.App").mkdir()
    (var_app / "org.live.MultiArch").mkdir()

    # Installed inventory holds multi-arch Flatpak refs (app_id/arch/branch)
    apps = [
        ApplicationRecord(
            SourceType.FLATPAK,
            ScopeType.SYSTEM,
            "org.example.App/x86_64/stable",
            "Example App",
            "1.0",
            arch="x86_64",
            branch="stable",
        ),
        ApplicationRecord(
            SourceType.FLATPAK,
            ScopeType.SYSTEM,
            "org.example.App/aarch64/stable",
            "Example App",
            "1.0",
            arch="aarch64",
            branch="stable",
        ),
    ]
    repo.save_applications(apps)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    # Live adapter also returns a multi-arch ref not yet in DB
    live_multi = ApplicationRecord(
        SourceType.FLATPAK,
        ScopeType.USER,
        "org.live.MultiArch/i386/stable",
        "Live Multi",
        "1.0",
        arch="i386",
        branch="stable",
    )
    mock_fp = MagicMock()
    mock_fp.is_available.return_value = True
    mock_fp.list_installed.return_value = [live_multi]

    scanner = LeftoverScanner(repo, adapters={"flatpak": mock_fp})
    assert scanner.scan_leftovers() == []

    # Removal history evidence normalizes multi-arch Flatpak package IDs to base app ID
    repo.record_removal_history(
        source="flatpak",
        package_id="org.removed.App/x86_64/stable",
        application_name="Removed App",
        removal_mode="complete",
        removed_packages=["org.removed.App/x86_64/stable"],
        removed_paths=[],
        preserved_paths=[],
        status="success",
        exit_code=0,
        started_at="2026-12-25T00:00:00Z",
        finished_at="2026-12-25T00:00:01Z",
    )
    evidence = _collect_removal_history_evidence(repo)
    assert "org.removed.app" in evidence
    assert "org.removed.App/x86_64/stable" in evidence["org.removed.app"]


