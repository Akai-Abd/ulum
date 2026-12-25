import os
import subprocess
from pathlib import Path

import pytest

from ulum.adapters.flatpak import FlatpakAdapter
from ulum.core.models import ApplicationRecord, ConfidenceLevel, ScopeType, SourceType
from ulum.removal.leftovers import LeftoverScanner
from ulum.removal.system_cleanup import SystemCleaner
from ulum.utils import helper
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command


def test_helper_cleanup_allowlists_and_rejections():
    # apt-purge-rc accepts non-kernel packages
    cmd, env, err = resolve_helper_command(["apt-purge-rc", "old-pkg", "another-pkg"])
    assert cmd is not None and err == ""
    assert cmd[-2:] == ["old-pkg", "another-pkg"]
    assert env["DEBIAN_FRONTEND"] == "noninteractive"

    # apt-purge-rc rejects empty, flags, and kernel packages
    assert resolve_helper_command(["apt-purge-rc"])[0] is None
    assert resolve_helper_command(["apt-purge-rc", "-y"])[0] is None
    assert resolve_helper_command(["apt-purge-rc", "--force-all"])[0] is None
    for kernel_pkg in (
        "linux-image-6.8.0-50-generic",
        "linux-headers-6.8.0-50-generic",
        "linux-modules-6.8.0-50-generic",
        "linux-modules-extra-6.8.0-50-generic",
        "linux-image-generic",
        "linux-image-6.8.0-50-generic:amd64",
    ):
        assert resolve_helper_command(["apt-purge-rc", kernel_pkg])[0] is None
        assert resolve_helper_command(["apt-purge-rc", "old-pkg", kernel_pkg])[0] is None

    # journal-vacuum exact allow-list
    for size in ("100M", "200M", "500M", "1G"):
        j_cmd, _, j_err = resolve_helper_command(["journal-vacuum", size])
        assert j_err == ""
        assert j_cmd == ["journalctl", f"--vacuum-size={size}"]

    for bad_arg in ("10M", "5G", "500m", "100M;id", "--rotate", ""):
        assert resolve_helper_command(["journal-vacuum", bad_arg])[0] is None
    assert resolve_helper_command(["journal-vacuum"])[0] is None
    assert resolve_helper_command(["journal-vacuum", "500M", "extra"])[0] is None

    # snap-clean-cache and clear-crash-reports accept zero args only
    assert resolve_helper_command(["snap-clean-cache"])[0] is not None
    assert resolve_helper_command(["snap-clean-cache", "extra"])[0] is None
    assert resolve_helper_command(["clear-crash-reports"])[0] is not None
    assert resolve_helper_command(["clear-crash-reports", "extra"])[0] is None

    # map_command_to_helper_args mappings
    assert map_command_to_helper_args(["dpkg", "--purge", "old-pkg", "libold1"]) == [
        "apt-purge-rc", "old-pkg", "libold1"
    ]
    assert map_command_to_helper_args(["dpkg", "--purge", "linux-image-6.8.0-50-generic"]) is None
    assert map_command_to_helper_args(["journalctl", "--vacuum-size=500M"]) == [
        "journal-vacuum", "500M"
    ]
    assert map_command_to_helper_args(["journalctl", "--vacuum-size=10M"]) is None


def test_helper_safe_unlink_snap_cache(tmp_path: Path, monkeypatch):
    cache_dir = tmp_path / "snap-cache"
    cache_dir.mkdir()
    outside = tmp_path / "secret.bin"
    outside.write_bytes(b"keep-me")

    regular_file = cache_dir / "abc123def456"
    regular_file.write_bytes(b"x" * 1024)
    symlink_file = cache_dir / "symlink-cache"
    os.symlink(outside, symlink_file)
    subdir = cache_dir / "nested"
    subdir.mkdir()
    nested_file = subdir / "inside-nested"
    nested_file.write_bytes(b"keep-nested")

    monkeypatch.setattr(helper, "_SNAP_CACHE_DIR", cache_dir)
    rc = helper.main(["snap-clean-cache"])
    assert rc == 0
    assert not regular_file.exists()
    assert symlink_file.is_symlink()
    assert outside.exists()
    assert subdir.is_dir()
    assert nested_file.exists()

    # Refuses if target directory itself is a symlink
    symlink_dir = tmp_path / "snap-cache-link"
    os.symlink(cache_dir, symlink_dir)
    monkeypatch.setattr(helper, "_SNAP_CACHE_DIR", symlink_dir)
    assert helper.main(["snap-clean-cache"]) != 0


def test_helper_safe_unlink_crash_reports(tmp_path: Path, monkeypatch):
    crash_dir = tmp_path / "crash"
    crash_dir.mkdir()
    outside = tmp_path / "important.txt"
    outside.write_text("do not delete", encoding="utf-8")

    crash_file = crash_dir / "_usr_bin_foo.1000.crash"
    crash_file.write_text("crash", encoding="utf-8")
    upload_file = crash_dir / "_usr_bin_foo.1000.upload"
    upload_file.write_text("upload", encoding="utf-8")
    uploaded_file = crash_dir / "_usr_bin_foo.1000.uploaded"
    uploaded_file.write_text("uploaded", encoding="utf-8")
    wrong_ext = crash_dir / "notes.txt"
    wrong_ext.write_text("keep", encoding="utf-8")
    symlink_crash = crash_dir / "evil.crash"
    os.symlink(outside, symlink_crash)
    subdir_crash = crash_dir / "dir.crash"
    subdir_crash.mkdir()
    nested_crash = subdir_crash / "nested.crash"
    nested_crash.write_text("keep", encoding="utf-8")

    monkeypatch.setattr(helper, "_CRASH_DIR", crash_dir)
    rc = helper.main(["clear-crash-reports"])
    assert rc == 0
    assert not crash_file.exists()
    assert not upload_file.exists()
    assert not uploaded_file.exists()
    assert wrong_ext.exists()
    assert symlink_crash.is_symlink()
    assert outside.exists()
    assert subdir_crash.is_dir()
    assert nested_crash.exists()

    # Refuses if target directory itself is a symlink
    symlink_dir = tmp_path / "crash-link"
    os.symlink(crash_dir, symlink_dir)
    monkeypatch.setattr(helper, "_CRASH_DIR", symlink_dir)
    assert helper.main(["clear-crash-reports"]) != 0


def test_get_dpkg_rc_packages_filters_kernels_and_installed(monkeypatch):
    monkeypatch.setattr("ulum.removal.system_cleanup.command_exists", lambda b: b == "dpkg-query")
    dpkg_out = "\n".join([
        "bash\tinstall ok installed",
        "old-editor\tdeinstall ok config-files",
        "another-app\tdeinstall ok config-files",
        "linux-image-6.8.0-49-generic\tdeinstall ok config-files",
        "linux-headers-6.8.0-49-generic\tdeinstall ok config-files",
        "linux-modules-6.8.0-49-generic\tdeinstall ok config-files",
        "linux-modules-extra-6.8.0-49-generic\tdeinstall ok config-files",
        "linux-image-generic\tdeinstall ok config-files",
        "linux-image-6.8.0-49-generic:amd64\tdeinstall ok config-files",
        "vlc\tinstall ok installed",
    ])
    monkeypatch.setattr(
        "ulum.removal.system_cleanup.run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=dpkg_out, stderr=""),
    )
    assert SystemCleaner.get_dpkg_rc_packages() == ["another-app", "old-editor"]

    monkeypatch.setattr("ulum.removal.system_cleanup.command_exists", lambda _b: False)
    assert SystemCleaner.get_dpkg_rc_packages() == []


def test_get_snap_cache_size(tmp_path: Path):
    cache_dir = tmp_path / "snap-cache"
    cache_dir.mkdir()
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"z" * 4096)

    (cache_dir / "blob1").write_bytes(b"a" * 1000)
    (cache_dir / "blob2").write_bytes(b"b" * 500)
    os.symlink(outside, cache_dir / "blob-link")
    sub = cache_dir / "subdir"
    sub.mkdir()
    (sub / "nested").write_bytes(b"c" * 2000)

    assert SystemCleaner.get_snap_cache_size(cache_dir) == 1500
    assert SystemCleaner.get_snap_cache_size(tmp_path / "missing") == 0

    sym_dir = tmp_path / "sym-cache"
    os.symlink(cache_dir, sym_dir)
    assert SystemCleaner.get_snap_cache_size(sym_dir) == 0


@pytest.mark.parametrize(
    "stdout,expected",
    [
        ("Archived and active journals take up 1.5G in the file system.\n", int(1.5 * 1024**3)),
        ("Archived and active journals take up 456.0M in the file system.\n", int(456.0 * 1024**2)),
        ("Archived and active journals take up 512K in the file system.\n", 512 * 1024),
        ("Archived and active journals take up 128B in the file system.\n", 128),
        ("Archived and active journals take up 0B in the file system.\n", 0),
        ("No journal files found.\n", 0),
    ],
)
def test_get_journal_disk_usage(monkeypatch, stdout: str, expected: int):
    monkeypatch.setattr("ulum.removal.system_cleanup.command_exists", lambda b: b == "journalctl")
    monkeypatch.setattr(
        "ulum.removal.system_cleanup.run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=""),
    )
    assert SystemCleaner.get_journal_disk_usage() == expected


def test_get_journal_disk_usage_handles_errors(monkeypatch):
    monkeypatch.setattr("ulum.removal.system_cleanup.command_exists", lambda _b: False)
    assert SystemCleaner.get_journal_disk_usage() == 0

    monkeypatch.setattr("ulum.removal.system_cleanup.command_exists", lambda _b: True)
    monkeypatch.setattr(
        "ulum.removal.system_cleanup.run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="denied"),
    )
    assert SystemCleaner.get_journal_disk_usage() == 0


def test_get_crash_reports_ignores_symlinks_and_subdirs(tmp_path: Path):
    crash_dir = tmp_path / "crash"
    crash_dir.mkdir()
    outside = tmp_path / "outside.crash"
    outside.write_text("target", encoding="utf-8")

    c1 = crash_dir / "app.1000.crash"
    c1.write_text("c1", encoding="utf-8")
    c2 = crash_dir / "app.1000.upload"
    c2.write_text("c2", encoding="utf-8")
    c3 = crash_dir / "app.1000.uploaded"
    c3.write_text("c3", encoding="utf-8")
    (crash_dir / "ignore.txt").write_text("nope", encoding="utf-8")
    os.symlink(outside, crash_dir / "link.crash")
    sub = crash_dir / "sub.crash"
    sub.mkdir()
    (sub / "inner.crash").write_text("inner", encoding="utf-8")

    reports = SystemCleaner.get_crash_reports(crash_dir)
    assert reports == sorted([c1, c2, c3])

    sym_dir = tmp_path / "crash-sym"
    os.symlink(crash_dir, sym_dir)
    assert SystemCleaner.get_crash_reports(sym_dir) == []
    assert SystemCleaner.get_crash_reports(tmp_path / "nonexistent") == []


def test_flatpak_get_runtime_owners(monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    fp_out = "\n".join([
        "org.gnome.TextEditor\torg.gnome.Platform/x86_64/46",
        "org.gnome.Calculator\torg.gnome.Platform//46",
        "org.gnome.TextEditor\torg.gnome.Platform/x86_64/46",
        "org.videolan.VLC\torg.kde.Platform/x86_64/5.15-23.08",
        "no-runtime-app\t",
    ])
    monkeypatch.setattr(
        "ulum.adapters.flatpak.run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=fp_out, stderr=""),
    )
    owners = adapter.get_runtime_owners()
    assert owners == {
        "org.gnome.Platform//46": ["org.gnome.Calculator", "org.gnome.TextEditor"],
        "org.kde.Platform//5.15-23.08": ["org.videolan.VLC"],
    }

    monkeypatch.setattr(adapter, "is_available", lambda: False)
    assert adapter.get_runtime_owners() == {}


def test_leftover_scanner_cautious_local_share(temp_db, tmp_path: Path, monkeypatch):
    repo, _ = temp_db
    fake_home = tmp_path / "home"
    local_share = fake_home / ".local" / "share"
    apps_dir = local_share / "applications"
    apps_dir.mkdir(parents=True)

    # Installed app
    repo.save_applications([
        ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "active-app", "Active App", "1.0"),
    ])
    # Explicitly removed app in removal history
    repo.record_removal_history(
        source="apt",
        package_id="removed-app",
        application_name="Removed App",
        removal_mode="standard",
        removed_packages=["removed-app"],
        removed_paths=[],
        preserved_paths=[],
        status="success",
        exit_code=0,
        started_at="2026-12-25T00:00:00+00:00",
        finished_at="2026-12-25T00:00:05+00:00",
    )

    # 1. Orphaned desktop entry pointing to missing binary -> flags ~/.local/share/old-app
    (apps_dir / "old-app.desktop").write_text(
        "[Desktop Entry]\nName=Old App\nExec=/nonexistent/bin/old-app %U\nStartupWMClass=old-app\n",
        encoding="utf-8",
    )
    orphan_share = local_share / "old-app"
    orphan_share.mkdir()
    (orphan_share / "data.db").write_bytes(b"1234")

    # 2. Removed history exact match -> flags ~/.local/share/removed-app
    removed_share = local_share / "removed-app"
    removed_share.mkdir()
    (removed_share / "state").write_bytes(b"12")

    # 3. Prefix lookalike of removed-app -> MUST NOT be flagged (no prefix guess)
    (local_share / "removed-app-extra").mkdir()

    # 4. Unrelated random folder with no desktop/history evidence -> MUST NOT be flagged
    (local_share / "random-notes").mkdir()

    # 5. Active app & protected XDG dirs -> MUST NOT be flagged
    (local_share / "active-app").mkdir()
    (local_share / "icons").mkdir()
    (local_share / "fonts").mkdir()

    monkeypatch.setattr("ulum.removal.leftovers.get_user_home", lambda: fake_home)
    monkeypatch.setattr("ulum.removal.safety.get_user_home", lambda: fake_home)
    monkeypatch.setattr("ulum.removal.leftovers._get_desktop_dirs", lambda h: [apps_dir])

    scanner = LeftoverScanner(repo)
    candidates = scanner.scan_leftovers()
    by_path = {c.path: c for c in candidates}

    assert orphan_share in by_path
    assert by_path[orphan_share].confidence == ConfidenceLevel.PROBABLE
    assert by_path[orphan_share].candidate_type == "data"

    assert removed_share in by_path
    assert by_path[removed_share].confidence == ConfidenceLevel.PROBABLE
    assert by_path[removed_share].candidate_type == "data"

    assert (local_share / "removed-app-extra") not in by_path
    assert (local_share / "random-notes") not in by_path
    assert (local_share / "active-app") not in by_path
    assert (local_share / "icons") not in by_path
    assert (local_share / "fonts") not in by_path


def test_leftover_scanner_removal_history_filter_and_mixed_case_generic_dir(temp_db, tmp_path: Path, monkeypatch):
    repo, _ = temp_db
    fake_home = tmp_path / "home"
    local_share = fake_home / ".local" / "share"
    local_share.mkdir(parents=True)

    repo.save_applications([
        ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "active-app", "Active App", "1.0"),
    ])

    # Cancelled/failed removal with exit_code=0 must NOT be treated as successful evidence
    repo.record_removal_history(
        source="apt",
        package_id="cancelled-app",
        application_name="Cancelled App",
        removal_mode="standard",
        removed_packages=[],
        removed_paths=[],
        preserved_paths=[],
        status="cancelled",
        exit_code=0,
        started_at="2026-12-25T00:00:00+00:00",
        finished_at="2026-12-25T00:00:01+00:00",
    )
    # status=success with non-zero exit_code must NOT be treated as successful evidence
    repo.record_removal_history(
        source="apt",
        package_id="failed-nonzero",
        application_name="Failed Nonzero",
        removal_mode="standard",
        removed_packages=[],
        removed_paths=[],
        preserved_paths=[],
        status="success",
        exit_code=1,
        started_at="2026-12-25T00:00:00+00:00",
        finished_at="2026-12-25T00:00:01+00:00",
    )
    # Mixed-case protected dir in GENERIC_SYSTEM_DIRS ("JetBrains") must remain protected
    repo.record_removal_history(
        source="apt",
        package_id="jetbrains",
        application_name="JetBrains",
        removal_mode="standard",
        removed_packages=["jetbrains"],
        removed_paths=[],
        preserved_paths=[],
        status="success",
        exit_code=0,
        started_at="2026-12-25T00:00:00+00:00",
        finished_at="2026-12-25T00:00:01+00:00",
    )

    (local_share / "cancelled-app").mkdir()
    (local_share / "failed-nonzero").mkdir()
    (local_share / "JetBrains").mkdir()

    monkeypatch.setattr("ulum.removal.leftovers.get_user_home", lambda: fake_home)
    monkeypatch.setattr("ulum.removal.safety.get_user_home", lambda: fake_home)
    monkeypatch.setattr("ulum.removal.leftovers._get_desktop_dirs", lambda h: [])

    candidates = LeftoverScanner(repo).scan_leftovers()
    flagged = {c.path.name for c in candidates}
    assert "cancelled-app" not in flagged
    assert "failed-nonzero" not in flagged
    assert "JetBrains" not in flagged
