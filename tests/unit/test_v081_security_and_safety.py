"""Regression tests for ULUM v0.8.1 security and data-safety hotfixes."""
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from ulum.utils import helper, process


def _build_minimal_deb(tmp_path: Path, pkg_name: str, filename: str) -> Path:
    pkg_dir = tmp_path / f"pkg_{pkg_name}_{filename}"
    debian_dir = pkg_dir / "DEBIAN"
    data_dir = pkg_dir / "usr" / "share" / pkg_name
    debian_dir.mkdir(parents=True)
    data_dir.mkdir(parents=True)
    (debian_dir / "control").write_text(
        f"Package: {pkg_name}\n"
        "Version: 0.8.1\n"
        "Section: admin\n"
        "Priority: optional\n"
        "Architecture: all\n"
        "Maintainer: Test <test@example.com>\n"
        "Description: Test package for security regression tests\n",
        encoding="utf-8",
    )
    # Pad with incompressible bytes above the 1000-byte minimum size check
    (data_dir / "pad.bin").write_bytes(os.urandom(2048))
    deb_path = tmp_path / filename
    res = subprocess.run(
        ["dpkg-deb", "--build", "--root-owner-group", str(pkg_dir), str(deb_path)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    assert deb_path.stat().st_size >= 1000
    return deb_path


def test_repo_copy_rejects_non_apt_content_and_accepts_valid_formats(tmp_path: Path):
    shadow_file = tmp_path / "shadow.list"
    shadow_file.write_text("root:!:20000:0:99999:7:::\n", encoding="utf-8")
    dst_list = "/etc/apt/sources.list.d/test.list"
    cmd, _, err = helper.resolve_helper_command(["repo-copy", str(shadow_file), dst_list])
    assert cmd is None and err

    # Reject valid-looking .list content placed inside a .sources destination or shadow inside .sources
    bad_sources = tmp_path / "bad.sources"
    bad_sources.write_text("root:!:20000:0:99999:7:::\n", encoding="utf-8")
    dst_sources = "/etc/apt/sources.list.d/test.sources"
    cmd, _, err = helper.resolve_helper_command(["repo-copy", str(bad_sources), dst_sources])
    assert cmd is None and err

    # Reject valid APT content when file owner mismatches PKEXEC_UID
    valid_list = tmp_path / "valid.list"
    valid_list.write_text(
        "# comment\n"
        "deb http://archive.ubuntu.com/ubuntu noble main restricted\n"
        "deb-src [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://archive.ubuntu.com/ubuntu noble main\n",
        encoding="utf-8",
    )
    with patch.dict(os.environ, {"PKEXEC_UID": str(os.getuid() + 1234)}):
        cmd, _, err = helper.resolve_helper_command(["repo-copy", str(valid_list), dst_list])
        assert cmd is None and err

    # Reject valid APT content from an unapproved directory outside temp/APT/backup dirs
    unapproved_dir = Path.home() / ".ulum_test_disallowed_repo_copy"
    unapproved_dir.mkdir(exist_ok=True)
    unapproved_file = unapproved_dir / "valid.list"
    try:
        unapproved_file.write_text("deb http://archive.ubuntu.com/ubuntu noble main\n", encoding="utf-8")
        cmd, _, err = helper.resolve_helper_command(["repo-copy", str(unapproved_file), dst_list])
        assert cmd is None and err
    finally:
        unapproved_file.unlink(missing_ok=True)
        if unapproved_dir.exists():
            unapproved_dir.rmdir()

    # Reject dangling symlink destination
    with patch("ulum.utils.helper.Path.is_symlink", return_value=True):
        assert helper._is_allowed_apt_source_target(dst_list) is False

    # Accept valid .list file from staging directory
    cmd, _, err = helper.resolve_helper_command(["repo-copy", str(valid_list), dst_list])
    assert cmd == ["cp", str(valid_list), dst_list] and err == ""

    # Accept valid DEB822 .sources file
    valid_sources = tmp_path / "ubuntu.sources"
    valid_sources.write_text(
        "# Ubuntu sources\n"
        "Types: deb deb-src\n"
        "URIs: http://archive.ubuntu.com/ubuntu/\n"
        "Suites: noble noble-updates\n"
        "Components: main restricted universe multiverse\n"
        "Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n"
        "Enabled: yes\n"
        "Architectures: amd64\n",
        encoding="utf-8",
    )
    cmd, _, err = helper.resolve_helper_command(["repo-copy", str(valid_sources), dst_sources])
    assert cmd == ["cp", str(valid_sources), dst_sources] and err == ""


def test_repo_copy_rejects_invalid_pkexec_uid_and_bad_deb822_uri(tmp_path: Path):
    valid_list = tmp_path / "valid.list"
    valid_list.write_text("deb http://archive.ubuntu.com/ubuntu noble main\n", encoding="utf-8")
    dst_list = "/etc/apt/sources.list.d/test.list"
    with patch.dict(os.environ, {"PKEXEC_UID": "not-a-uid"}):
        cmd, _, err = helper.resolve_helper_command(["repo-copy", str(valid_list), dst_list])
        assert cmd is None and err

    bad_uri_sources = tmp_path / "bad_uri.sources"
    bad_uri_sources.write_text(
        "Types: deb\n"
        "URIs: /etc/shadow\n"
        "Suites: noble\n"
        "Components: main\n",
        encoding="utf-8",
    )
    cmd, _, err = helper.resolve_helper_command(
        ["repo-copy", str(bad_uri_sources), "/etc/apt/sources.list.d/bad.sources"]
    )
    assert cmd is None and err


def test_deb_install_rejects_wrong_package_world_writable_parent_and_bad_owner(tmp_path: Path):
    evil_deb = _build_minimal_deb(tmp_path, "evil", "evil_0.8.1_all.deb")
    cmd, _, err = helper.resolve_helper_command(["deb-install", str(evil_deb)])
    assert cmd is None and "ulum" in err.lower()
    assert helper.main(["deb-install", str(evil_deb)]) == 2

    # Raw bytes fake .deb must fail closed
    corrupt_deb = tmp_path / "corrupt.deb"
    corrupt_deb.write_bytes(b"x" * 2048)
    cmd, _, err = helper.resolve_helper_command(["deb-install", str(corrupt_deb)])
    assert cmd is None and err

    # Valid ulum package in safe directory is accepted
    safe_dir = tmp_path / "safe"
    safe_dir.mkdir(mode=0o700)
    ulum_deb = _build_minimal_deb(safe_dir, "ulum", "ulum_0.8.1_all.deb")
    cmd, _, err = helper.resolve_helper_command(["deb-install", str(ulum_deb)])
    assert err == "" and cmd == ["apt-get", "install", "--reinstall", "-y", str(ulum_deb)]

    # Reject world-writable parent directory
    world_dir = tmp_path / "world"
    world_dir.mkdir()
    os.chmod(world_dir, 0o777)
    world_deb = _build_minimal_deb(world_dir, "ulum", "ulum_ww_0.8.1_all.deb")
    cmd, _, err = helper.resolve_helper_command(["deb-install", str(world_deb)])
    assert cmd is None and err

    # Reject mismatched PKEXEC_UID owner
    with patch.dict(os.environ, {"PKEXEC_UID": str(os.getuid() + 1234)}):
        cmd, _, err = helper.resolve_helper_command(["deb-install", str(ulum_deb)])
        assert cmd is None and err


def test_apt_upgrade_rejects_trailing_dash_and_slash_tokens():
    for bad_pkg in ("curl-", "curl/experimental", "libfoo:amd64-", "foo~bar"):
        cmd, _, err = helper.resolve_helper_command(["apt-upgrade", bad_pkg])
        assert cmd is None and err, f"Expected rejection for {bad_pkg!r}"
        assert helper.map_command_to_helper_args(["apt-get", "install", "-y", bad_pkg]) is None

    for good_pkg in ("curl", "g++", "libssl3t64:amd64", "python3-rich"):
        cmd, _, err = helper.resolve_helper_command(["apt-upgrade", good_pkg])
        assert err == "" and cmd is not None and cmd[-1] == good_pkg


def test_rm_stale_lock_refuses_live_pid_and_fails_closed():
    lock = "/var/lib/dpkg/lock-frontend"
    live_pid = os.getpid()

    def fake_fuser_live(cmd, **kw):
        assert cmd == ["fuser", lock]
        return subprocess.CompletedProcess(cmd, 0, f"{live_pid}\n", "")

    with patch("ulum.utils.helper.os.path.islink", return_value=False), \
         patch("ulum.utils.helper.os.path.exists", return_value=True), \
         patch("ulum.utils.helper.shutil.which", return_value="/usr/bin/fuser"), \
         patch("ulum.utils.helper.subprocess.run", side_effect=fake_fuser_live):
        cmd, _, err = helper.resolve_helper_command(["rm-stale-lock", lock])
        assert cmd is None and str(live_pid) in err
        assert helper.main(["rm-stale-lock", lock]) == 2

    # PermissionError from os.kill must be treated as alive
    with patch("ulum.utils.helper.os.path.islink", return_value=False), \
         patch("ulum.utils.helper.os.path.exists", return_value=True), \
         patch("ulum.utils.helper.shutil.which", return_value="/usr/bin/fuser"), \
         patch("ulum.utils.helper.subprocess.run", side_effect=fake_fuser_live), \
         patch("ulum.utils.helper.os.kill", side_effect=PermissionError("denied")):
        cmd, _, err = helper.resolve_helper_command(["rm-stale-lock", lock])
        assert cmd is None and "alive" in err.lower()

    # fuser missing must fail closed
    with patch("ulum.utils.helper.os.path.islink", return_value=False), \
         patch("ulum.utils.helper.os.path.exists", return_value=True), \
         patch("ulum.utils.helper.shutil.which", return_value=None):
        cmd, _, err = helper.resolve_helper_command(["rm-stale-lock", lock])
        assert cmd is None and err

    # fuser returning exit code 1 with no PIDs allows stale lock cleanup
    def fake_fuser_none(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "", "")

    with patch("ulum.utils.helper.os.path.islink", return_value=False), \
         patch("ulum.utils.helper.os.path.exists", return_value=True), \
         patch("ulum.utils.helper.shutil.which", return_value="/usr/bin/fuser"), \
         patch("ulum.utils.helper.subprocess.run", side_effect=fake_fuser_none):
        cmd, _, err = helper.resolve_helper_command(["rm-stale-lock", lock])
        assert cmd == ["rm", "-f", lock] and err == ""


def test_build_deb_wrapper_uses_isolated_python_flag():
    build_script = Path(__file__).resolve().parents[2] / "scripts" / "build_deb.sh"
    text = build_script.read_text(encoding="utf-8")
    assert "exec /usr/bin/python3 -I -m ulum.utils.helper \"$@\"" in text


def test_process_fails_closed_when_helper_exists_and_command_unmapped(tmp_path: Path):
    fake_helper = tmp_path / "ulum-helper"
    fake_helper.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    os.chmod(fake_helper, 0o755)

    def fake_which(name: str):
        return "/usr/bin/pkexec" if name == "pkexec" else None

    env_clean = {k: v for k, v in os.environ.items() if k != "ULUM_ALLOW_DIRECT_PKEXEC"}
    with patch.object(process, "HELPER_BIN_PATH", fake_helper), \
         patch.object(process, "is_root", return_value=False), \
         patch.object(process, "command_exists", side_effect=lambda b: b == "pkexec"), \
         patch("ulum.utils.process.shutil.which", side_effect=fake_which), \
         patch.dict(os.environ, env_clean, clear=True):
        with pytest.raises(PermissionError, match="unmapped"):
            process._prepare_cmd_and_env(["bash", "-c", "id"], require_root=True)

    # Explicit dev override permits fallback
    with patch.object(process, "HELPER_BIN_PATH", fake_helper), \
         patch.object(process, "is_root", return_value=False), \
         patch.object(process, "command_exists", side_effect=lambda b: b == "pkexec"), \
         patch("ulum.utils.process.shutil.which", side_effect=fake_which), \
         patch.dict(os.environ, {**env_clean, "ULUM_ALLOW_DIRECT_PKEXEC": "1"}, clear=True):
        cmd, _ = process._prepare_cmd_and_env(["bash", "-c", "id"], require_root=True)
        assert cmd[0] == "pkexec" and cmd[1] == "bash"
