"""Unit tests for v0.10.0 GPG keyring expiry check and structured APT repo manager."""
import subprocess
from pathlib import Path
from unittest.mock import patch

from ulum.db.database import init_db
from ulum.db.repository import Repository
from ulum.doctor.health import SystemDoctor
from ulum.doctor.keyring import collect_signed_by_keyrings, inspect_keyrings, parse_deb822_stanzas
from ulum.doctor.repos import AptRepoDoctor


FIXED_NOW = 1_766_620_800.0  # 2025-12-25T00:00:00Z


def _make_gpg_colons(
    validity: str = "",
    key_id: str = "AABBCCDDEEFF0011",
    expires_ts: str = "",
    fpr: str = "00112233445566778899AABBCCDDEEFF00112233",
    uid: str = "Example Repo Signing Key <repo@example.com>",
) -> str:
    return "\n".join([
        f"pub:{validity}:4096:1:{key_id}:1700000000:{expires_ts}:::-:::scESC::::::23::0:",
        f"fpr:::::::::{fpr}:",
        f"uid:{validity}::::1700000000::DEADBEEF::{uid}::::::::::0:",
    ])


def test_inspect_keyrings_flags_expired_and_expiring_soon_only(tmp_path: Path):
    trusted_dir = tmp_path / "trusted.gpg.d"
    trusted_dir.mkdir()
    expired_file = trusted_dir / "expired.gpg"
    soon_file = trusted_dir / "soon.gpg"
    valid_file = trusted_dir / "valid.gpg"
    for f in (expired_file, soon_file, valid_file):
        f.write_bytes(b"fake-keyring-data")

    ts_expired_status = str(int(FIXED_NOW - 86400))
    ts_soon = str(int(FIXED_NOW + 10 * 86400))
    ts_valid = str(int(FIXED_NOW + 90 * 86400))

    outputs = {
        str(expired_file): _make_gpg_colons(validity="e", key_id="1111111111111111", expires_ts=ts_expired_status, uid="Expired Key"),
        str(soon_file): _make_gpg_colons(validity="", key_id="2222222222222222", expires_ts=ts_soon, uid="Soon Key"),
        str(valid_file): _make_gpg_colons(validity="", key_id="3333333333333333", expires_ts=ts_valid, uid="Far Future Key"),
    }

    def fake_run(cmd, **_kw):
        assert cmd[:6] == ["gpg", "--batch", "--no-tty", "--show-keys", "--with-colons", "--"]
        assert _kw.get("require_root", False) is False
        return subprocess.CompletedProcess(cmd, 0, stdout=outputs[cmd[6]], stderr="")

    with patch("ulum.doctor.keyring.command_exists", return_value=True), \
         patch("ulum.doctor.keyring.run_cmd", side_effect=fake_run):
        res = inspect_keyrings(
            trusted_dir=trusted_dir,
            legacy_keyring=tmp_path / "trusted.gpg",
            now=FIXED_NOW,
        )

    assert res["deprecated_trusted_gpg"] is False
    assert len(res["expired_keys"]) == 1
    assert res["expired_keys"][0]["key_id"] == "1111111111111111"
    assert res["expired_keys"][0]["uid"] == "Expired Key"
    assert len(res["expiring_soon_keys"]) == 1
    assert res["expiring_soon_keys"][0]["key_id"] == "2222222222222222"
    assert res["expiring_soon_keys"][0]["days_remaining"] == 10


def test_inspect_keyrings_flags_past_timestamp_even_without_e_status(tmp_path: Path):
    kr = tmp_path / "past.asc"
    kr.write_text("placeholder", encoding="utf-8")
    ts_past = str(int(FIXED_NOW - 5 * 86400))

    def fake_run(cmd, **_kw):
        return subprocess.CompletedProcess(
            cmd, 0, stdout=_make_gpg_colons(validity="-", key_id="4444444444444444", expires_ts=ts_past), stderr=""
        )

    with patch("ulum.doctor.keyring.command_exists", return_value=True), \
         patch("ulum.doctor.keyring.run_cmd", side_effect=fake_run):
        res = inspect_keyrings(
            trusted_dir=tmp_path / "empty_dir",
            legacy_keyring=tmp_path / "missing.gpg",
            extra_keyrings=[kr],
            now=FIXED_NOW,
        )

    assert len(res["expired_keys"]) == 1
    assert res["expired_keys"][0]["key_id"] == "4444444444444444"
    assert res["expiring_soon_keys"] == []


def test_inspect_keyrings_ignores_unreadable_and_missing_and_flags_legacy(tmp_path: Path):
    legacy = tmp_path / "trusted.gpg"
    legacy.write_bytes(b"legacy-keyring-bytes")
    trusted_dir = tmp_path / "trusted.gpg.d"
    trusted_dir.mkdir()
    bad_kr = trusted_dir / "broken.gpg"
    bad_kr.write_bytes(b"corrupt")
    missing_kr = tmp_path / "does-not-exist.gpg"

    def fake_run(cmd, **_kw):
        assert cmd[:6] == ["gpg", "--batch", "--no-tty", "--show-keys", "--with-colons", "--"]
        if cmd[6] == str(bad_kr):
            return subprocess.CompletedProcess(cmd, 2, stdout="", stderr="gpg: no valid OpenPGP data found")
        raise PermissionError("Permission denied")

    with patch("ulum.doctor.keyring.command_exists", return_value=True), \
         patch("ulum.doctor.keyring.run_cmd", side_effect=fake_run):
        res = inspect_keyrings(
            trusted_dir=trusted_dir,
            legacy_keyring=legacy,
            extra_keyrings=[missing_kr],
            now=FIXED_NOW,
        )

    assert res["deprecated_trusted_gpg"] is True
    assert res["expired_keys"] == []
    assert res["expiring_soon_keys"] == []


def test_parse_deb822_handles_inline_signed_by_and_malformed_stanzas(tmp_path: Path):
    content = """
# Good stanza with keyring file
Types: deb deb-src
URIs: https://archive.ubuntu.com/ubuntu/
Suites: noble noble-updates
Components: main restricted
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg

# Malformed stanza (missing Suites and garbage line)
not a valid field line
URIs: https://broken.example.com/apt

# Inline PGP key stanza (must NOT be treated as a filesystem path)
Types: deb
URIs: https://inline.example.com/apt
Suites: stable
Components: main
Enabled: no
Signed-By:
 -----BEGIN PGP PUBLIC KEY BLOCK-----
 .
 mQINBFtestinlinekeydata==
 -----END PGP PUBLIC KEY BLOCK-----
""".lstrip()

    sources_file = tmp_path / "mixed.sources"
    sources_file.write_text(content, encoding="utf-8")

    stanzas = parse_deb822_stanzas(content, sources_file)
    assert len(stanzas) == 2

    first = stanzas[0]
    assert first["uris"] == ["https://archive.ubuntu.com/ubuntu/"]
    assert first["suites"] == ["noble", "noble-updates"]
    assert first["components"] == ["main", "restricted"]
    assert first["enabled"] is True
    assert first["signed_by"] == "/usr/share/keyrings/ubuntu-archive-keyring.gpg"
    assert first["signed_by_paths"] == ["/usr/share/keyrings/ubuntu-archive-keyring.gpg"]

    second = stanzas[1]
    assert second["uris"] == ["https://inline.example.com/apt"]
    assert second["enabled"] is False
    assert second["signed_by"] is None
    assert second["signed_by_inline"] is True
    assert second["signed_by_paths"] == []

    sources_dir = tmp_path / "sources.list.d"
    sources_dir.mkdir()
    (sources_dir / "mixed.sources").write_text(content, encoding="utf-8")
    keyrings = collect_signed_by_keyrings(sources_dir=sources_dir, primary_sources=tmp_path / "sources.list")
    assert keyrings == [Path("/usr/share/keyrings/ubuntu-archive-keyring.gpg")]


def test_list_repositories_duplicates_codename_mismatch_and_last_failure(tmp_path: Path, monkeypatch):
    sources_dir = tmp_path / "sources.list.d"
    sources_dir.mkdir()
    primary = tmp_path / "sources.list"
    primary.write_text(
        "deb https://archive.ubuntu.com/ubuntu noble main restricted\n"
        "deb [signed-by=/usr/share/keyrings/foo.gpg] https://example.com/apt stable main\n",
        encoding="utf-8",
    )
    (sources_dir / "ubuntu.sources").write_text(
        "Types: deb\n"
        "URIs: https://archive.ubuntu.com/ubuntu/\n"
        "Suites: noble\n"
        "Components: main\n"
        "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
        "\n"
        "Types: deb\n"
        "URIs: https://ppa.launchpadcontent.net/test/ppa/ubuntu\n"
        "Suites: jammy\n"
        "Components: main\n",
        encoding="utf-8",
    )
    os_release = tmp_path / "os-release"
    os_release.write_text(
        'ID=linuxmint\nVERSION_ID="22"\nVERSION_CODENAME=wilma\nUBUNTU_CODENAME=noble\n',
        encoding="utf-8",
    )

    db_file = tmp_path / "ulum.db"
    conn = init_db(db_file)
    repo = Repository(conn)
    repo.record_repo_fix(
        file_path=str(primary),
        line_number=2,
        line_text="deb [signed-by=/usr/share/keyrings/foo.gpg] https://example.com/apt stable main",
        error="404 Not Found",
        status="disabled",
    )
    conn.close()

    monkeypatch.setattr(AptRepoDoctor, "PRIMARY_SOURCES", primary)
    monkeypatch.setattr(AptRepoDoctor, "SOURCES_DIR", sources_dir)

    entries = AptRepoDoctor.list_repositories(db_path=db_file, os_release_path=os_release)
    assert len(entries) == 4

    # Both primary line 1 and ubuntu.sources stanza 1 provide deb archive.ubuntu.com/ubuntu noble main
    dupes = [e for e in entries if e["duplicate"]]
    assert len(dupes) == 2

    # PPA using jammy on noble host should be flagged as codename_mismatch
    mismatches = [e for e in entries if e["codename_mismatch"]]
    assert len(mismatches) == 1
    assert "ppa.launchpadcontent.net" in mismatches[0]["uri"]

    # Primary line 2 has a last_failure from repo_fixes
    example_entry = next(e for e in entries if "example.com" in e["uri"])
    assert example_entry["signed_by"] == "/usr/share/keyrings/foo.gpg"
    assert example_entry["last_failure"] is not None
    assert example_entry["last_failure"]["error"] == "404 Not Found"


def test_set_repository_enabled_toggles_list_and_sources_and_updates_db(tmp_path: Path, monkeypatch):
    sources_dir = tmp_path / "sources.list.d"
    sources_dir.mkdir()
    primary = tmp_path / "sources.list"
    primary.write_text("deb https://example.com/repo stable main\n", encoding="utf-8")
    deb822 = sources_dir / "vendor.sources"
    deb822.write_text(
        "Types: deb\n"
        "URIs: https://vendor.example.com/apt\n"
        "Suites: stable\n"
        "Components: main\n",
        encoding="utf-8",
    )
    os_release = tmp_path / "os-release"
    os_release.write_text('ID=ubuntu\nVERSION_CODENAME=noble\n', encoding="utf-8")
    db_file = tmp_path / "ulum.db"
    conn = init_db(db_file)
    conn.close()

    monkeypatch.setattr(AptRepoDoctor, "PRIMARY_SOURCES", primary)
    monkeypatch.setattr(AptRepoDoctor, "SOURCES_DIR", sources_dir)

    entries = AptRepoDoctor.list_repositories(db_path=db_file, os_release_path=os_release)
    list_entry = next(e for e in entries if e["format"] == "list")
    src_entry = next(e for e in entries if e["format"] == "sources")

    # Disable and re-enable .list entry
    ok, msg = AptRepoDoctor.set_repository_enabled(list_entry["id"], False, db_path=db_file, os_release_path=os_release)
    assert ok, msg
    assert primary.read_text(encoding="utf-8").startswith("# DISABLED BY ULUM")

    conn = init_db(db_file)
    fixes = Repository(conn).get_repo_fixes(status="disabled")
    conn.close()
    assert len(fixes) == 1
    assert fixes[0]["file_path"] == str(primary)

    ok, msg = AptRepoDoctor.set_repository_enabled(list_entry["id"], True, db_path=db_file, os_release_path=os_release)
    assert ok, msg
    assert not primary.read_text(encoding="utf-8").startswith("#")

    conn = init_db(db_file)
    restored = Repository(conn).get_repo_fixes(status="restored")
    conn.close()
    assert len(restored) == 1

    # Disable and re-enable DEB822 .sources entry via Enabled: no / yes
    ok, msg = AptRepoDoctor.set_repository_enabled(src_entry["id"], False, db_path=db_file, os_release_path=os_release)
    assert ok, msg
    assert "Enabled: no" in deb822.read_text(encoding="utf-8")

    ok, msg = AptRepoDoctor.set_repository_enabled(src_entry["id"], True, db_path=db_file, os_release_path=os_release)
    assert ok, msg
    assert "Enabled: yes" in deb822.read_text(encoding="utf-8")


def test_doctor_check_repositories_surfaces_keyring_and_repo_warnings():
    fake_keyring_report = {
        "deprecated_trusted_gpg": True,
        "expired_keys": [{"keyring": "/etc/apt/trusted.gpg.d/old.gpg", "key_id": "1111", "uid": "Old"}],
        "expiring_soon_keys": [{"keyring": "/etc/apt/trusted.gpg.d/soon.gpg", "key_id": "2222", "uid": "Soon", "days_remaining": 5}],
    }
    fake_repos = [
        {"id": "a", "enabled": True, "duplicate": True, "codename_mismatch": False},
        {"id": "b", "enabled": True, "duplicate": True, "codename_mismatch": True},
    ]

    with patch("ulum.doctor.health.collect_signed_by_keyrings", return_value=[]), \
         patch("ulum.doctor.health.inspect_keyrings", return_value=fake_keyring_report), \
         patch("ulum.doctor.health.AptRepoDoctor.list_repositories", return_value=fake_repos):
        res = SystemDoctor.check_repositories(live_network=False)

    assert res.name == "repositories"
    assert res.status == "warn"
    assert res.details["deprecated_trusted_gpg"] is True
    assert res.details["expired_keys_count"] == 1
    assert res.details["expiring_soon_keys_count"] == 1
    assert res.details["duplicate_entries_count"] == 2
    assert res.details["codename_mismatch_count"] == 1
    assert "expired" in res.message.lower()
    assert "trusted.gpg" in res.message.lower()


def test_set_repository_enabled_uses_privileged_copy_when_unwritable(tmp_path: Path, monkeypatch):
    sources_dir = tmp_path / "sources.list.d"
    sources_dir.mkdir()
    primary = tmp_path / "sources.list"
    primary.write_text("deb https://example.com/repo stable main\n", encoding="utf-8")
    os_release = tmp_path / "os-release"
    os_release.write_text('ID=ubuntu\nVERSION_CODENAME=noble\n', encoding="utf-8")
    db_file = tmp_path / "ulum.db"
    init_db(db_file).close()

    monkeypatch.setattr(AptRepoDoctor, "PRIMARY_SOURCES", primary)
    monkeypatch.setattr(AptRepoDoctor, "SOURCES_DIR", sources_dir)
    entry = AptRepoDoctor.list_repositories(db_path=db_file, os_release_path=os_release)[0]

    copied_cmds = []

    def fake_run(cmd, **kw):
        copied_cmds.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch("ulum.doctor.repos.os.geteuid", return_value=1000), \
         patch("ulum.doctor.repos.os.access", return_value=False), \
         patch("ulum.doctor.repos.run_cmd", side_effect=fake_run):
        ok, msg = AptRepoDoctor.disable_repository(entry["id"], db_path=db_file, os_release_path=os_release)

    assert ok, msg
    assert any(cmd[0] == "cp" and cmd[2] == str(primary) and kw.get("require_root") is True for cmd, kw in copied_cmds)


def test_list_repositories_preserves_ulum_disabled_deb822_with_leading_comment(tmp_path: Path, monkeypatch):
    sources_dir = tmp_path / "sources.list.d"
    sources_dir.mkdir()
    primary = tmp_path / "sources.list"
    deb822 = sources_dir / "vendor.sources"
    deb822.write_text(
        "# Vendor repository added by installer\n"
        "# DISABLED BY ULUM (404 Not Found): Types: deb\n"
        "# DISABLED BY ULUM (404 Not Found): URIs: https://vendor.example.com/apt\n"
        "# DISABLED BY ULUM (404 Not Found): Suites: stable\n"
        "# DISABLED BY ULUM (404 Not Found): Components: main\n",
        encoding="utf-8",
    )
    os_release = tmp_path / "os-release"
    os_release.write_text('ID=ubuntu\nVERSION_CODENAME=noble\n', encoding="utf-8")
    db_file = tmp_path / "ulum.db"
    init_db(db_file).close()

    monkeypatch.setattr(AptRepoDoctor, "PRIMARY_SOURCES", primary)
    monkeypatch.setattr(AptRepoDoctor, "SOURCES_DIR", sources_dir)

    entries = AptRepoDoctor.list_repositories(db_path=db_file, os_release_path=os_release)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["format"] == "sources"
    assert entry["uri"] == "https://vendor.example.com/apt"
    assert entry["suites"] == ["stable"]
    assert entry["enabled"] is False

    ok, msg = AptRepoDoctor.enable_repository(entry["id"], db_path=db_file, os_release_path=os_release)
    assert ok, msg
    updated = deb822.read_text(encoding="utf-8")
    assert "# Vendor repository added by installer" in updated
    assert "DISABLED BY ULUM" not in updated
    assert "URIs: https://vendor.example.com/apt" in updated


