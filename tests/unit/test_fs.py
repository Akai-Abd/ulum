import os
import stat
from pathlib import Path
from ulum.core.models import CleanupCandidate, ConfidenceLevel
from ulum.utils.fs import get_dir_size, parse_byte_size, remove_cleanup_candidates


def test_parse_byte_size():
    assert parse_byte_size("Need to get 145 MB of archives.") == 145 * 1024**2
    assert parse_byte_size("1,234 kB") == 1234 * 1024
    assert parse_byte_size("2.5 GB") == int(2.5 * 1024**3)
    assert parse_byte_size("512 B") == 512
    assert parse_byte_size("nothing here") == 0
    assert parse_byte_size("") == 0


def test_get_dir_size_skips_symlinks_and_handles_missing(tmp_path: Path):
    base = tmp_path / "appcache"
    sub = base / "nested"
    sub.mkdir(parents=True)
    (base / "a.bin").write_bytes(b"x" * 100)
    (sub / "b.bin").write_bytes(b"y" * 250)

    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"z" * 5000)
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "big.bin").write_bytes(b"w" * 9000)

    os.symlink(outside, base / "link_file")
    os.symlink(outside_dir, base / "link_dir")
    os.symlink(tmp_path / "nonexistent", base / "dangling")
    os.symlink(base, base / "self_loop")

    assert get_dir_size(base) == 350
    assert get_dir_size(outside) == 5000
    assert get_dir_size(base / "link_file") == 0
    assert get_dir_size(tmp_path / "does_not_exist") == 0


def test_remove_cleanup_candidates(temp_db, tmp_path: Path, monkeypatch):
    repo, _ = temp_db
    fake_home = tmp_path / "home"
    cfg = fake_home / ".config"
    cfg.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    valid_dir = cfg / "oldapp"
    valid_dir.mkdir()
    (valid_dir / "data").write_text("hi", encoding="utf-8")

    # Dangling symlink inside ~/.config pointing to another allowed path
    dangling = cfg / "deadlink"
    os.symlink(cfg / "gone_target", dangling)

    # Already deleted path (should be pruned cleanly without counting as deleted)
    already_gone = cfg / "missing_app"

    # Unsafe path outside allowed base (must be skipped)
    unsafe = tmp_path / "important_dir"
    unsafe.mkdir()

    # Save all candidates
    cands = [
        CleanupCandidate(valid_dir, "config", "old", ConfidenceLevel.VERIFIED),
        CleanupCandidate(dangling, "config", "dead link", ConfidenceLevel.VERIFIED),
        CleanupCandidate(already_gone, "config", "already removed", ConfidenceLevel.VERIFIED),
        CleanupCandidate(unsafe, "config", "unsafe", ConfidenceLevel.VERIFIED),
    ]
    repo.save_cleanup_candidates(cands, source="system", package_id="<residual>")

    skipped = []
    deleted_paths = []
    deleted, errors = remove_cleanup_candidates(
        repo.get_cleanup_candidates(confidence="verified"),
        repo,
        on_deleted=lambda p: deleted_paths.append(p),
        on_skipped=lambda p, r: skipped.append((p, r)),
    )

    assert deleted == 2
    assert errors == []
    assert not valid_dir.exists()
    assert not dangling.is_symlink()
    assert unsafe.exists()
    assert len(skipped) == 1 and skipped[0][0] == unsafe
    assert set(deleted_paths) == {valid_dir, dangling}
    # Only the skipped unsafe path remains in DB
    remaining = repo.get_cleanup_candidates(confidence="verified")
    assert [r["path"] for r in remaining] == [str(unsafe)]


def test_remove_cleanup_candidates_reports_errors(temp_db, tmp_path: Path, monkeypatch):
    repo, _ = temp_db
    fake_home = tmp_path / "home"
    cfg = fake_home / ".config"
    cfg.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    target = cfg / "locked_app"
    target.mkdir()
    repo.save_cleanup_candidates(
        [CleanupCandidate(target, "config", "test", ConfidenceLevel.VERIFIED)],
        source="system",
        package_id="<residual>",
    )

    def boom(_p):
        raise PermissionError("denied")

    monkeypatch.setattr("ulum.utils.fs.shutil.rmtree", boom)
    seen_errors = []
    deleted, errors = remove_cleanup_candidates(
        repo.get_cleanup_candidates(confidence="verified"),
        repo,
        on_error=lambda p, e: seen_errors.append((p, str(e))),
    )
    assert deleted == 0
    assert len(errors) == 1 and "denied" in errors[0]
    assert len(seen_errors) == 1
