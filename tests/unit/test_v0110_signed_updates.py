"""Unit tests for v0.11.0 detached Ed25519 signed self-update verification."""
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ulum.utils import self_update
from ulum.utils.self_update import SelfUpdater


def _generate_ed25519_keypair(directory: Path, prefix: str = "release") -> tuple[Path, Path]:
    priv = directory / f"{prefix}.key"
    pub = directory / f"{prefix}.pub"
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
    return priv, pub


def _sign_file(artifact: Path, priv_key: Path, sig_out: Path) -> Path:
    subprocess.run(
        [
            "openssl",
            "pkeyutl",
            "-sign",
            "-rawin",
            "-inkey",
            str(priv_key),
            "-in",
            str(artifact),
            "-out",
            str(sig_out),
        ],
        check=True,
        capture_output=True,
    )
    return sig_out


def _make_url_opener(responses_by_url: dict[str, list[bytes]]):
    mock_opener = MagicMock()

    def fake_open(req, timeout=30):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        chunks = responses_by_url[url]
        resp = MagicMock()
        resp.read.side_effect = list(chunks) + [b""]
        resp.__enter__.return_value = resp
        return resp

    mock_opener.open.side_effect = fake_open
    return mock_opener


def test_verify_release_signature_valid(tmp_path: Path):
    priv, pub = _generate_ed25519_keypair(tmp_path)
    artifact = tmp_path / "ulum_0.11.0_all.deb"
    artifact.write_bytes(b"valid-deb-payload" * 100)
    sig = _sign_file(artifact, priv, tmp_path / "ulum_0.11.0_all.deb.sig")

    ok, msg = self_update.verify_release_signature(artifact, sig, pub)
    assert ok is True, msg


def test_verify_release_signature_tampered_artifact(tmp_path: Path):
    priv, pub = _generate_ed25519_keypair(tmp_path)
    artifact = tmp_path / "ulum_0.11.0_all.deb"
    artifact.write_bytes(b"valid-deb-payload" * 100)
    sig = _sign_file(artifact, priv, tmp_path / "ulum_0.11.0_all.deb.sig")

    artifact.write_bytes(b"tampered-deb-payload" * 100)
    ok, msg = self_update.verify_release_signature(artifact, sig, pub)
    assert ok is False
    assert msg


def test_verify_release_signature_wrong_pubkey(tmp_path: Path):
    priv1, _pub1 = _generate_ed25519_keypair(tmp_path, "signer")
    _priv2, pub2 = _generate_ed25519_keypair(tmp_path, "other")
    artifact = tmp_path / "ulum_0.11.0_all.deb"
    artifact.write_bytes(b"valid-deb-payload" * 100)
    sig = _sign_file(artifact, priv1, tmp_path / "ulum_0.11.0_all.deb.sig")

    ok, msg = self_update.verify_release_signature(artifact, sig, pub2)
    assert ok is False
    assert msg


def test_verify_release_signature_missing_files_fail_closed(tmp_path: Path):
    priv, pub = _generate_ed25519_keypair(tmp_path)
    artifact = tmp_path / "ulum_0.11.0_all.deb"
    artifact.write_bytes(b"valid-deb-payload" * 100)
    sig = _sign_file(artifact, priv, tmp_path / "ulum_0.11.0_all.deb.sig")

    ok, _ = self_update.verify_release_signature(tmp_path / "missing.deb", sig, pub)
    assert ok is False
    ok, _ = self_update.verify_release_signature(artifact, tmp_path / "missing.sig", pub)
    assert ok is False
    ok, _ = self_update.verify_release_signature(artifact, sig, tmp_path / "missing.pub")
    assert ok is False


def test_verify_release_signature_rejects_empty_and_oversized_sig(tmp_path: Path):
    _priv, pub = _generate_ed25519_keypair(tmp_path)
    artifact = tmp_path / "ulum_0.11.0_all.deb"
    artifact.write_bytes(b"valid-deb-payload" * 100)

    empty_sig = tmp_path / "empty.sig"
    empty_sig.write_bytes(b"")
    ok, _ = self_update.verify_release_signature(artifact, empty_sig, pub)
    assert ok is False

    big_sig = tmp_path / "big.sig"
    big_sig.write_bytes(b"\x00" * (64 * 1024 + 1))
    ok, _ = self_update.verify_release_signature(artifact, big_sig, pub)
    assert ok is False


def test_verify_release_signature_rejects_symlinks_and_fifo(tmp_path: Path):
    priv, pub = _generate_ed25519_keypair(tmp_path)
    artifact = tmp_path / "ulum_0.11.0_all.deb"
    artifact.write_bytes(b"valid-deb-payload" * 100)
    sig = _sign_file(artifact, priv, tmp_path / "ulum_0.11.0_all.deb.sig")

    art_link = tmp_path / "art_link.deb"
    os.symlink(artifact, art_link)
    sig_link = tmp_path / "sig_link.sig"
    os.symlink(sig, sig_link)
    pub_link = tmp_path / "pub_link.pub"
    os.symlink(pub, pub_link)

    assert self_update.verify_release_signature(art_link, sig, pub)[0] is False
    assert self_update.verify_release_signature(artifact, sig_link, pub)[0] is False
    assert self_update.verify_release_signature(artifact, sig, pub_link)[0] is False

    fifo_sig = tmp_path / "fifo.sig"
    os.mkfifo(fifo_sig)
    assert self_update.verify_release_signature(artifact, fifo_sig, pub)[0] is False


def test_verify_release_signature_missing_openssl_fails_closed(tmp_path: Path):
    priv, pub = _generate_ed25519_keypair(tmp_path)
    artifact = tmp_path / "ulum_0.11.0_all.deb"
    artifact.write_bytes(b"valid-deb-payload" * 100)
    sig = _sign_file(artifact, priv, tmp_path / "ulum_0.11.0_all.deb.sig")

    with patch("ulum.utils.self_update.shutil.which", return_value=None):
        ok, msg = self_update.verify_release_signature(artifact, sig, pub)
    assert ok is False
    assert "openssl" in msg.lower()


def test_check_latest_release_extracts_signature_url():
    deb_url = "https://github.com/Akai-Abd/ulum/releases/download/v0.11.0/ulum_0.11.0_all.deb"
    sig_url = f"{deb_url}.sig"
    other_sig_url = "https://github.com/Akai-Abd/ulum/releases/download/v0.11.0/other_0.11.0_all.deb.sig"

    def _run(assets: list[dict[str, str]]):
        payload = json.dumps({
            "tag_name": "v0.11.0",
            "name": "ULUM 0.11.0",
            "body": f"- **SHA256**: `{'a' * 64}`\n",
            "assets": assets,
        }).encode("utf-8")
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = payload
        mock_resp.__enter__.return_value = mock_resp
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        with patch("urllib.request.build_opener", return_value=mock_opener):
            return SelfUpdater.check_latest_release(current_version="0.10.0")

    # .sig listed BEFORE .deb should still match
    res = _run([
        {"name": "other_0.11.0_all.deb.sig", "browser_download_url": other_sig_url},
        {"name": "ulum_0.11.0_all.deb.sig", "browser_download_url": sig_url},
        {"name": "ulum_0.11.0_all.deb", "browser_download_url": deb_url},
    ])
    assert res["success"] is True
    assert res["signature_url"] == sig_url

    # No matching .deb.sig
    res_none = _run([
        {"name": "other_0.11.0_all.deb.sig", "browser_download_url": other_sig_url},
        {"name": "ulum_0.11.0_all.deb", "browser_download_url": deb_url},
    ])
    assert res_none["success"] is True
    assert res_none["signature_url"] is None


def test_apply_update_valid_signature_and_refusals(tmp_path: Path):
    priv, pub = _generate_ed25519_keypair(tmp_path, "release")
    _priv_other, pub_other = _generate_ed25519_keypair(tmp_path, "other")

    deb_bytes = b"valid-signed-deb" * 100
    deb_sha = hashlib.sha256(deb_bytes).hexdigest()
    deb_file = tmp_path / "ulum_0.11.0_all.deb"
    deb_file.write_bytes(deb_bytes)
    sig_bytes = _sign_file(deb_file, priv, tmp_path / "ulum_0.11.0_all.deb.sig").read_bytes()

    deb_url = "https://github.com/Akai-Abd/ulum/releases/download/v0.11.0/ulum_0.11.0_all.deb"
    sig_url = f"{deb_url}.sig"

    # 1. Valid signature installs cleanly
    run_cmd_ok = MagicMock(return_value=subprocess.CompletedProcess(["cmd"], 0, "ok", ""))
    opener = _make_url_opener({deb_url: [deb_bytes], sig_url: [sig_bytes]})
    with patch("urllib.request.build_opener", return_value=opener), \
         patch.object(SelfUpdater, "archive_current_package", return_value=None), \
         patch("ulum.utils.self_update.run_cmd", run_cmd_ok):
        res = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=deb_sha,
            require_sha256=True,
            signature_url=sig_url,
            pubkey_path=pub,
        )
    assert res.success is True, res.stderr
    assert run_cmd_ok.call_count >= 1

    # 2. Tampered artifact (even with matching SHA256 for tampered bytes!) fails signature check
    bad_bytes = b"tampered-deb-data" * 100
    bad_sha = hashlib.sha256(bad_bytes).hexdigest()
    run_cmd_bad = MagicMock(return_value=subprocess.CompletedProcess(["cmd"], 0, "ok", ""))
    opener_bad = _make_url_opener({deb_url: [bad_bytes], sig_url: [sig_bytes]})
    with patch("urllib.request.build_opener", return_value=opener_bad), \
         patch.object(SelfUpdater, "archive_current_package", return_value=None), \
         patch("ulum.utils.self_update.run_cmd", run_cmd_bad):
        res_bad = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=bad_sha,
            require_sha256=True,
            signature_url=sig_url,
            pubkey_path=pub,
        )
    assert res_bad.success is False
    assert "signature" in (res_bad.stderr or "").lower()
    run_cmd_bad.assert_not_called()

    # 3. Wrong public key fails closed
    run_cmd_wrong = MagicMock(return_value=subprocess.CompletedProcess(["cmd"], 0, "ok", ""))
    opener_wrong = _make_url_opener({deb_url: [deb_bytes], sig_url: [sig_bytes]})
    with patch("urllib.request.build_opener", return_value=opener_wrong), \
         patch.object(SelfUpdater, "archive_current_package", return_value=None), \
         patch("ulum.utils.self_update.run_cmd", run_cmd_wrong):
        res_wrong = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=deb_sha,
            require_sha256=True,
            signature_url=sig_url,
            pubkey_path=pub_other,
        )
    assert res_wrong.success is False
    assert "signature" in (res_wrong.stderr or "").lower()
    run_cmd_wrong.assert_not_called()

    # 4. Missing signature_url fails closed when pubkey exists or require_signature=True
    with patch("urllib.request.build_opener", side_effect=AssertionError("must not download")):
        res_no_sig_auto = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=deb_sha,
            pubkey_path=pub,
        )
        res_no_sig_req = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=deb_sha,
            pubkey_path=tmp_path / "nonexistent.pub",
            require_signature=True,
        )
    assert res_no_sig_auto.success is False
    assert res_no_sig_req.success is False

    # 5. Dangling symlink pubkey fails closed instead of falling back to unsigned
    dangling_pub = tmp_path / "dangling.pub"
    os.symlink(tmp_path / "does_not_exist.pub", dangling_pub)
    with patch("urllib.request.build_opener", side_effect=AssertionError("must not download")):
        res_dangling = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=deb_sha,
            signature_url=sig_url,
            pubkey_path=dangling_pub,
        )
    assert res_dangling.success is False

    # 6. Untrusted signature URL host fails closed before downloading
    with patch("urllib.request.build_opener", side_effect=AssertionError("must not download")):
        res_evil_host = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=deb_sha,
            signature_url="https://evil.example/ulum_0.11.0_all.deb.sig",
            pubkey_path=pub,
        )
        res_http_sig = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=deb_sha,
            signature_url="http://github.com/Akai-Abd/ulum/releases/download/v0.11.0/ulum.deb.sig",
            pubkey_path=pub,
        )
    assert res_evil_host.success is False
    assert res_http_sig.success is False

    # 7. Oversized signature download (> 64 KB) fails closed
    run_cmd_big = MagicMock()
    opener_big = _make_url_opener({deb_url: [deb_bytes], sig_url: [b"x" * (64 * 1024 + 1)]})
    with patch("urllib.request.build_opener", return_value=opener_big), \
         patch("ulum.utils.self_update.run_cmd", run_cmd_big):
        res_big = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=deb_sha,
            signature_url=sig_url,
            pubkey_path=pub,
        )
    assert res_big.success is False
    run_cmd_big.assert_not_called()

    # 8. Missing pubkey with require_signature=None keeps SHA256-only path working
    run_cmd_unsigned = MagicMock(return_value=subprocess.CompletedProcess(["cmd"], 0, "ok", ""))
    opener_unsigned = _make_url_opener({deb_url: [deb_bytes]})
    with patch("urllib.request.build_opener", return_value=opener_unsigned), \
         patch.object(SelfUpdater, "archive_current_package", return_value=None), \
         patch("ulum.utils.self_update.run_cmd", run_cmd_unsigned):
        res_unsigned = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=deb_sha,
            pubkey_path=tmp_path / "absent.pub",
        )
    assert res_unsigned.success is True
    assert run_cmd_unsigned.call_count >= 1


def test_apply_update_rechecks_signature_after_archiving(tmp_path: Path):
    priv, pub = _generate_ed25519_keypair(tmp_path, "release")
    deb_bytes = b"valid-signed-deb" * 100
    deb_sha = hashlib.sha256(deb_bytes).hexdigest()
    deb_file = tmp_path / "ulum_0.11.0_all.deb"
    deb_file.write_bytes(deb_bytes)
    sig_bytes = _sign_file(deb_file, priv, tmp_path / "ulum_0.11.0_all.deb.sig").read_bytes()

    deb_url = "https://github.com/Akai-Abd/ulum/releases/download/v0.11.0/ulum_0.11.0_all.deb"
    sig_url = f"{deb_url}.sig"

    created_dirs: list[str] = []
    real_mkdtemp = tempfile.mkdtemp

    def spy_mkdtemp(*args, **kwargs):
        d = real_mkdtemp(*args, **kwargs)
        created_dirs.append(d)
        return d

    def tamper_sig_during_archive(rollback_dir=None):
        sig_path = Path(created_dirs[-1]) / "ulum_latest.deb.sig"
        sig_path.write_bytes(b"corrupted" * 10)
        return None

    run_cmd_mock = MagicMock()
    opener = _make_url_opener({deb_url: [deb_bytes], sig_url: [sig_bytes]})
    with patch("urllib.request.build_opener", return_value=opener), \
         patch("ulum.utils.self_update.tempfile.mkdtemp", side_effect=spy_mkdtemp), \
         patch.object(SelfUpdater, "archive_current_package", side_effect=tamper_sig_during_archive), \
         patch("ulum.utils.self_update.run_cmd", run_cmd_mock):
        res = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=deb_sha,
            signature_url=sig_url,
            pubkey_path=pub,
        )
    assert res.success is False
    assert "signature" in (res.stderr or "").lower()
    run_cmd_mock.assert_not_called()
    assert not Path(created_dirs[-1]).exists()


def test_build_deb_and_release_workflow_signing_config():
    root = Path(__file__).resolve().parents[2]
    build_sh = (root / "scripts" / "build_deb.sh").read_text(encoding="utf-8")
    assert "assets/release.pub" in build_sh
    assert "/usr/share/ulum/release.pub" in build_sh

    workflow = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "RELEASE_SIGNING_KEY" in workflow
    assert "openssl pkeyutl -sign -rawin" in workflow
    assert ".sha256" in workflow
    assert ".sig" in workflow
    assert "trap " in workflow
