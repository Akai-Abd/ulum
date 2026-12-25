"""Regression tests for critical review findings (#1-#18)."""
from __future__ import annotations

import datetime
import io
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ulum.adapters.apt import AptAdapter, parse_apt_upgradable_line
from ulum.adapters.appimage_update import atomic_replace_appimage, resolve_appimage_update
from ulum.adapters.devtools import PipxAdapter, UvToolAdapter
from ulum.adapters.fwupd import FwupdAdapter
from ulum.cli.app import _load_manifest_file
from ulum.core.automation import (
    _is_loopback_host,
    _resolves_to_blocked_ip,
    run_background_cycle,
    send_webhook,
)
from ulum.core.config import AutomationConfig, UlumConfig, _default_enabled_adapters, load_config
from ulum.core.manifest import build_manifest, diff_manifest, redact_manifest
from ulum.core.models import ApplicationRecord, ScopeType, SourceType
from ulum.core.orchestrator import Orchestrator
from ulum.core.system import SUPPORTED_DISTROS
from ulum.gui.tray import MENU_COMMANDS, MENU_ID_CHECK_NOW
from ulum.removal.leftovers import GENERIC_SYSTEM_DIRS, _LOCAL_SHARE_PROTECTED_DIRS
from ulum.removal.safety import get_allowed_cleanup_bases
from ulum.utils import helper
from ulum.utils.oplock import OperationLock
from ulum.utils.process import MAX_STREAM_BUFFER_BYTES, _append_capped_line, _select_escalation_cmd
from ulum.utils.self_update import MAX_RELEASE_JSON_BYTES, SelfUpdater, compare_versions


def _build_minimal_ulum_deb(dest_dir: Path, filename: str = "ulum_1.1.0_all.deb") -> Path:
    pkg_dir = dest_dir / f"pkg_{filename}"
    (pkg_dir / "DEBIAN").mkdir(parents=True)
    (pkg_dir / "usr" / "share" / "ulum").mkdir(parents=True)
    (pkg_dir / "DEBIAN" / "control").write_text(
        "Package: ulum\nVersion: 1.1.0\nSection: admin\nPriority: optional\n"
        "Architecture: all\nMaintainer: Test <test@example.com>\nDescription: Test\n",
        encoding="utf-8",
    )
    (pkg_dir / "usr" / "share" / "ulum" / "pad.bin").write_bytes(os.urandom(2048))
    deb_path = dest_dir / filename
    res = subprocess.run(
        ["dpkg-deb", "--build", "--root-owner-group", str(pkg_dir), str(deb_path)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    return deb_path


def test_release_workflow_and_build_script_enforce_signing():
    root = Path(__file__).resolve().parents[2]
    wf = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert 'ULUM_REQUIRE_RELEASE_PUBKEY: "1"' in wf
    assert "RELEASE_SIGNING_KEY is required for stable tag releases." in wf
    assert "fail_on_unmatched_files: true" in wf

    build_sh = (root / "scripts" / "build_deb.sh").read_text(encoding="utf-8")
    assert "ULUM_REQUIRE_RELEASE_PUBKEY" in build_sh


def test_self_update_caps_api_json_size():
    class _OversizedResp:
        status = 200

        def read(self, n=-1):
            return b"{" * (MAX_RELEASE_JSON_BYTES + 1)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    with patch("ulum.utils.self_update._open_pinned_url", return_value=_OversizedResp()):
        res = SelfUpdater.check_latest_release(current_version="1.0.0")
    assert res["success"] is False
    assert "size" in res["error"].lower()


def test_repo_copy_blocks_file_ftp_copy_and_insecure_options(tmp_path: Path):
    dst_list = "/etc/apt/sources.list.d/evil.list"
    dst_sources = "/etc/apt/sources.list.d/evil.sources"
    for bad_line in (
        "deb file:///tmp/evilrepo ./\n",
        "deb copy:///tmp/evilrepo ./\n",
        "deb ftp://example.com/ubuntu noble main\n",
        "deb [trusted=yes] https://example.com/ubuntu noble main\n",
        "deb [allow-insecure=yes] https://example.com/ubuntu noble main\n",
    ):
        f = tmp_path / "bad.list"
        f.write_text(bad_line, encoding="utf-8")
        cmd, _, err = helper.resolve_helper_command(["repo-copy", str(f), dst_list])
        assert cmd is None and err, f"Expected rejection for: {bad_line!r}"

    bad_src = tmp_path / "bad.sources"
    bad_src.write_text(
        "Types: deb\nURIs: https://example.com/ubuntu\nSuites: noble\nComponents: main\nTrusted: yes\n",
        encoding="utf-8",
    )
    cmd, _, err = helper.resolve_helper_command(["repo-copy", str(bad_src), dst_sources])
    assert cmd is None and err


def test_deb_install_verifies_signature_when_pubkey_present(tmp_path: Path):
    safe_dir = tmp_path / "safe"
    safe_dir.mkdir(mode=0o700)
    deb_path = _build_minimal_ulum_deb(safe_dir)

    key_dir = tmp_path / "keys"
    key_dir.mkdir(mode=0o700)
    priv = key_dir / "release.key"
    pub = key_dir / "release.pub"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(priv)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)],
        check=True,
        capture_output=True,
    )

    with patch.object(helper, "_DEFAULT_RELEASE_PUBKEY", pub):
        # Missing signature fails closed
        cmd, _, err = helper.resolve_helper_command(["deb-install", str(deb_path)])
        assert cmd is None and "signature" in err.lower()

        # --allow-downgrades outside rollback dir also fails without signature
        cmd, _, err = helper.resolve_helper_command(["deb-install", "--allow-downgrades", str(deb_path)])
        assert cmd is None and "signature" in err.lower()

        # Valid detached signature passes
        sig_path = Path(f"{deb_path}.sig")
        subprocess.run(
            ["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(priv), "-in", str(deb_path), "-out", str(sig_path)],
            check=True,
            capture_output=True,
        )
        cmd, _, err = helper.resolve_helper_command(["deb-install", str(deb_path)])
        assert cmd is not None and err == ""


def test_apt_and_fwupd_skip_root_refresh_when_disallowed():
    apt = AptAdapter()
    with patch.object(apt, "is_available", return_value=True), \
         patch("ulum.adapters.apt.run_cmd") as mock_run:
        mock_run.side_effect = [
            subprocess.CompletedProcess(["apt"], 0, "", ""),
            subprocess.CompletedProcess(["apt-get"], 0, "0 upgraded, 0 newly installed, 0 to remove.", ""),
        ]
        apt.check_updates(refresh=True, allow_root_refresh=False)
        for call in mock_run.call_args_list:
            assert call.kwargs.get("require_root", False) is False
        assert apt.last_notice and "unattended" in apt.last_notice.lower()

    fwupd = FwupdAdapter()
    with patch.object(fwupd, "is_available", return_value=True), \
         patch("ulum.adapters.fwupd.run_cmd") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(["fwupdmgr"], 2, "", "")
        fwupd.check_updates(refresh=True, allow_root_refresh=False)
        assert all(c.kwargs.get("require_root", False) is False for c in mock_run.call_args_list)
        assert fwupd.last_notice and "unattended" in fwupd.last_notice.lower()


def test_background_cycle_respects_operation_lock(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    orc = MagicMock()
    orc.config = UlumConfig(automation=AutomationConfig())
    lock = OperationLock()
    with lock:
        summary = run_background_cycle(orc, now_time=datetime.time(12, 0))
    assert summary["status"] == "locked"
    orc.check_updates_detailed.assert_not_called()


def test_sudo_routes_mapped_commands_through_helper(tmp_path: Path):
    fake_helper = tmp_path / "ulum-helper"
    fake_helper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_helper.chmod(0o755)
    with patch("ulum.utils.process.HELPER_BIN_PATH", fake_helper), \
         patch("ulum.utils.process.command_exists", side_effect=lambda b: b == "sudo"), \
         patch("ulum.utils.process.subprocess.run", return_value=subprocess.CompletedProcess(["sudo"], 0)):
        cmd = _select_escalation_cmd(
            ["rm", "-f", "/var/lib/dpkg/lock"],
            [],
            lambda c, e: ["pkexec"] + c,
        )
    assert cmd == ["sudo", str(fake_helper), "rm-stale-lock", "/var/lib/dpkg/lock"]


def test_appimage_flags_unverified_checksum_and_can_require_sha(tmp_path: Path):
    app = ApplicationRecord(
        source=SourceType.APPIMAGE,
        source_scope=ScopeType.USER,
        package_id="Demo.AppImage",
        display_name="Demo",
        installed_version="1.0.0",
        install_location=str(tmp_path / "Demo.AppImage"),
    )
    release_payload = {
        "tag_name": "v2.0.0",
        "body": "Multiple assets, no checksum line",
        "assets": [
            {"name": "Demo-x86_64.AppImage", "browser_download_url": "https://github.com/o/r/releases/download/v2.0.0/Demo-x86_64.AppImage", "size": 1000},
            {"name": "Demo-arm64.AppImage", "browser_download_url": "https://github.com/o/r/releases/download/v2.0.0/Demo-arm64.AppImage", "size": 1000},
        ],
    }
    with patch("ulum.adapters.appimage_update._fetch_github_release", return_value=release_payload):
        resolved = resolve_appimage_update(app, "github:o/r|Demo-x86_64*.AppImage")
    assert resolved is not None
    assert resolved.checksum_verified is False
    assert "[unverified checksum]" in (resolved.record.details or "")

    target = tmp_path / "Demo.AppImage"
    target.write_bytes(b"\x7fELF" + b"\x00" * 16)
    res = atomic_replace_appimage(
        target,
        "https://github.com/o/r/releases/download/v2.0.0/Demo-x86_64.AppImage",
        expected_sha256=None,
        require_sha256=True,
    )
    assert res.success is False
    assert "sha256" in (res.stderr or "").lower()


def test_webhook_blocks_link_local_and_dns_loopback():
    assert _is_loopback_host("169.254.169.254") is True
    with patch("ulum.core.automation.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 0))]):
        assert _resolves_to_blocked_ip("sneaky.example.com") is True
        with patch("ulum.core.automation.urllib.request.build_opener") as mock_opener:
            assert send_webhook("https://sneaky.example.com/hook", {"title": "T", "message": "M"}) is False
            mock_opener.assert_not_called()


def test_background_cycle_deduplicates_alerts(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    store: dict[str, str] = {}
    orc = MagicMock()
    orc.config = UlumConfig(automation=AutomationConfig())
    orc.repo.get_setting.side_effect = lambda k: store.get(k)
    orc.repo.set_setting.side_effect = lambda k, v: store.__setitem__(k, v)
    orc.repo.prune_history.return_value = 0
    orc.check_updates_detailed.return_value = {
        "updates": [
            MagicMock(
                urgency="Security",
                application=MagicMock(source=SourceType.APT),
            )
        ],
        "source_status": {"apt": {"status": "success", "count": 1, "error": None}},
    }

    with patch("ulum.core.automation.get_reboot_status", return_value={"required": False, "packages": []}), \
         patch("ulum.core.automation._send_desktop_notification", return_value=True) as mock_notify:
        s1 = run_background_cycle(orc, now_time=datetime.time(12, 0))
        s2 = run_background_cycle(orc, now_time=datetime.time(13, 0))
    assert s1["notified"] is True
    assert s2["notified"] is False
    assert mock_notify.call_count == 1


def test_manifest_size_cap_and_compare_versions(tmp_path: Path):
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (10 * 1024 * 1024 + 10))
    with pytest.raises(ValueError, match="maximum allowed size"):
        _load_manifest_file(big)

    assert compare_versions("1.2.0-rc1", "1.2.0") == -1
    assert compare_versions("1.2.0-beta.2", "1.2.0-alpha.1") == 1
    assert compare_versions("1.2.0", "1.2.0") == 0
    assert compare_versions("2.0.0", "1.9.9") == 1
    assert compare_versions("1.2.0-build123", "1.2.0") == 0


def test_helper_honors_sudo_uid_and_rejects_trusted_plus_option(tmp_path: Path):
    with patch("ulum.utils.helper.os.geteuid", return_value=0), \
         patch.dict(os.environ, {"SUDO_UID": "1000"}, clear=True):
        uids, err = helper._get_allowed_owner_uids()
        assert err == "" and uids == frozenset({0, 1000})
        fake_pw = MagicMock(pw_dir="/home/alice")
        with patch("ulum.utils.helper.pwd.getpwuid", return_value=fake_pw):
            assert helper._get_user_backup_dir() == Path("/home/alice/.local/share/ulum/backups")
            assert helper._get_user_rollback_dir() == Path("/home/alice/.local/share/ulum/rollback")

    bad_list = tmp_path / "plus.list"
    bad_list.write_text("deb [trusted+=yes] https://example.com/ubuntu noble main\n", encoding="utf-8")
    cmd, _, err = helper.resolve_helper_command(["repo-copy", str(bad_list), "/etc/apt/sources.list.d/evil.list"])
    assert cmd is None and err


def test_stream_buffer_cap_and_leftover_self_protection():
    from collections import deque

    buf: deque[str] = deque()
    size = [0]
    chunk = "a" * (1024 * 1024)
    for _ in range(6):
        _append_capped_line(buf, chunk, size)
    assert size[0] <= MAX_STREAM_BUFFER_BYTES
    assert "ulum" in GENERIC_SYSTEM_DIRS
    assert "ulum" in _LOCAL_SHARE_PROTECTED_DIRS


def test_multidistro_defaults_and_manifest_sources(temp_db):
    assert "debian" in SUPPORTED_DISTROS
    assert "26.04*" in SUPPORTED_DISTROS["ubuntu"]
    assert "43*" in SUPPORTED_DISTROS["fedora"]

    fake_backend = MagicMock(primary_source="dnf")
    with patch("ulum.core.backend.detect_backend", return_value=fake_backend):
        defaults = _default_enabled_adapters()
    assert "dnf" in defaults and "apt" not in defaults

    repo, _ = temp_db
    apps = [
        ApplicationRecord(SourceType.DNF, ScopeType.SYSTEM, "ripgrep.x86_64", "ripgrep", "14.0"),
        ApplicationRecord(SourceType.PACMAN, ScopeType.SYSTEM, "neovim", "neovim", "0.10"),
        ApplicationRecord(SourceType.PIPX, ScopeType.USER, "ruff", "ruff", "0.8"),
    ]
    repo.save_applications(apps)
    orc = Orchestrator(repo, UlumConfig())
    with patch("ulum.core.manifest._list_apt_manual", return_value=[]), \
         patch("ulum.core.manifest._list_flatpak_remotes", return_value={}):
        manifest = build_manifest(orc)
    assert manifest["packages"]["dnf"] == ["ripgrep.x86_64"]
    assert manifest["packages"]["pacman"] == ["neovim"]
    assert manifest["packages"]["devtools"] == {"pipx": ["ruff"]}
    diff = diff_manifest(manifest, [])
    assert diff["dnf"] == ["ripgrep.x86_64"]
    assert diff["pacman"] == ["neovim"]
    assert diff["devtools"] == {"pipx": ["ruff"]}


def test_apt_security_origin_and_batched_phasing_and_repo_upsert(temp_db):
    # Third-party PPA containing "security" in name must not match OS security pocket
    parsed = parse_apt_upgradable_line(
        "foo/my-security-tools 2.0 amd64 [upgradable from: 1.0]"
    )
    assert parsed is not None and parsed["urgency"] == "Unknown"
    parsed_sec = parse_apt_upgradable_line(
        "openssl/noble-security 3.0.14 amd64 [upgradable from: 3.0.13]"
    )
    assert parsed_sec is not None and parsed_sec["urgency"] == "Security"

    # Batched phasing lookup uses one apt-cache policy call
    policy_out = (
        "pkg-a:\n  Candidate: 2.0\n  Version table:\n     2.0 500 (phased 40%)\n"
        "pkg-b:\n  Candidate: 3.0\n  Version table:\n     3.0 500 (phased 20%)\n"
    )
    with patch("ulum.adapters.apt.run_cmd", return_value=subprocess.CompletedProcess(["apt-cache"], 0, policy_out, "")) as mock_run:
        notes = AptAdapter.lookup_phasing_notes(["pkg-a", "pkg-b"])
    assert mock_run.call_count == 1
    assert notes == {"pkg-a": "phased 40%", "pkg-b": "phased 20%"}

    # save_applications updates update_supported on conflict
    repo, _ = temp_db
    repo.save_applications([ApplicationRecord(SourceType.CARGO, ScopeType.USER, "rg", "rg", "14.0", update_supported=False)])
    assert repo.get_applications(source="cargo")[0].update_supported is False
    repo.save_applications([ApplicationRecord(SourceType.CARGO, ScopeType.USER, "rg", "rg", "14.0", update_supported=True)])
    assert repo.get_applications(source="cargo")[0].update_supported is True

    # prune_history covers download_estimates
    repo.record_download_estimate("apt", 1024)
    repo.record_download_estimate("apt", 2048)
    assert repo.prune_history(max_rows=1) == 1


def test_config_list_validation_redaction_xdg_and_tray(tmp_path: Path, monkeypatch):
    bad_cfg = tmp_path / "config.toml"
    bad_cfg.write_text('enabled_adapters = "apt"\n', encoding="utf-8")
    loaded = load_config(bad_cfg)
    assert isinstance(loaded.enabled_adapters, list)

    redacted = redact_manifest(
        {
            "host": {"username": "ai", "home_dir": "/home/ai", "hostname": "box1"},
            "note": "maintenance failed for https://admin:supersecret@repo.example.com/pkg",
        },
        username="ai",
        home_dir="/home/ai",
        hostname="box1",
    )
    # Short username "ai" must not corrupt "maintenance" or "failed"
    assert "maintenance failed" in redacted["note"]
    assert "supersecret" not in redacted["note"]
    assert "<redacted>@" in redacted["note"]

    custom_xdg = tmp_path / "xdg_cfg"
    custom_xdg.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(custom_xdg))
    monkeypatch.delenv("PKEXEC_UID", raising=False)
    monkeypatch.delenv("SUDO_USER", raising=False)
    assert custom_xdg.resolve() in get_allowed_cleanup_bases()
    assert MENU_COMMANDS[MENU_ID_CHECK_NOW] == ("ulum", "background-run")
    assert PipxAdapter.supports_outdated_check is False
    assert UvToolAdapter.supports_outdated_check is False
