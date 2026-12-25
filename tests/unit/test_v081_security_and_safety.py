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


def test_repo_copy_main_writes_validated_bytes_without_toctou_reread(tmp_path: Path):
    src = tmp_path / "good.list"
    valid_text = "deb http://archive.ubuntu.com/ubuntu noble main\n"
    src.write_text(valid_text, encoding="utf-8")
    dst = tmp_path / "dst.list"
    secret = tmp_path / "secret.txt"
    secret.write_text("root:!:20000:0:99999:7:::\n", encoding="utf-8")

    orig_validate = helper._validate_apt_source_content

    def swap_after_validate(content: str, dst_name: str):
        ok, err = orig_validate(content, dst_name)
        # Simulate attacker swapping src for a symlink to a secret right after validation
        src.unlink()
        os.symlink(secret, src)
        return ok, err

    with patch("ulum.utils.helper._is_allowed_apt_source_target", return_value=True), \
         patch("ulum.utils.helper._validate_apt_source_content", side_effect=swap_after_validate), \
         patch("ulum.utils.helper.subprocess.run", side_effect=AssertionError("cp must not re-read src")):
        rc = helper.main(["repo-copy", str(src), str(dst)])

    assert rc == 0
    assert dst.read_text(encoding="utf-8") == valid_text


def test_deb_install_main_uses_private_staged_copy_against_toctou(tmp_path: Path):
    safe_dir = tmp_path / "safe"
    safe_dir.mkdir(mode=0o700)
    ulum_deb = _build_minimal_deb(safe_dir, "ulum", "ulum_0.8.1_all.deb")
    evil_deb = _build_minimal_deb(safe_dir, "evil", "evil_0.8.1_all.deb")
    seen_install_cmds = []
    seen_dpkg_paths = []
    real_run = subprocess.run

    def intercept_run(cmd, *args, **kwargs):
        if cmd[0] == "dpkg-deb":
            seen_dpkg_paths.append(cmd[2])
            res = real_run(cmd, *args, **kwargs)
            # Simulate attacker swapping the original path with evil.deb after metadata check
            ulum_deb.unlink()
            os.symlink(evil_deb, ulum_deb)
            return res
        if cmd[0] == "apt-get":
            seen_install_cmds.append(list(cmd))
            staged_path = Path(cmd[-1])
            assert staged_path.exists()
            assert (staged_path.parent.stat().st_mode & 0o777) == 0o700
            assert (staged_path.stat().st_mode & 0o777) == 0o600
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real_run(cmd, *args, **kwargs)

    with patch("ulum.utils.helper.subprocess.run", side_effect=intercept_run), \
         patch("ulum.utils.helper.shutil.which", return_value="/usr/bin/apt-get"):
        rc = helper.main(["deb-install", str(ulum_deb)])

    assert rc == 0
    assert len(seen_dpkg_paths) == 1
    assert len(seen_install_cmds) == 1
    staged_arg = seen_install_cmds[0][-1]
    assert staged_arg != str(ulum_deb)
    assert staged_arg == seen_dpkg_paths[0]
    assert not Path(staged_arg).parent.exists()


def test_rm_stale_lock_fails_closed_when_fuser_exits_zero_with_empty_stdout():
    lock = "/var/lib/dpkg/lock-frontend"

    def fake_fuser_empty_zero(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, "   \n", "")

    with patch("ulum.utils.helper.os.path.islink", return_value=False), \
         patch("ulum.utils.helper.os.path.exists", return_value=True), \
         patch("ulum.utils.helper.shutil.which", return_value="/usr/bin/fuser"), \
         patch("ulum.utils.helper.subprocess.run", side_effect=fake_fuser_empty_zero):
        cmd, _, err = helper.resolve_helper_command(["rm-stale-lock", lock])
        assert cmd is None and err


def test_repo_copy_rejects_tmpdir_root_bypass(tmp_path: Path):
    outside_dir = Path.home() / ".ulum_test_tmpdir_root"
    outside_dir.mkdir(exist_ok=True)
    outside_file = outside_dir / "valid.list"
    try:
        outside_file.write_text("deb http://archive.ubuntu.com/ubuntu noble main\n", encoding="utf-8")
        with patch("ulum.utils.helper.tempfile.gettempdir", return_value="/"):
            cmd, _, err = helper.resolve_helper_command(
                ["repo-copy", str(outside_file), "/etc/apt/sources.list.d/test.list"]
            )
            assert cmd is None and err
    finally:
        outside_file.unlink(missing_ok=True)
        if outside_dir.exists():
            outside_dir.rmdir()


def test_repo_copy_allows_real_world_deb822_fields_and_mirror_schemes_and_rejects_bad_types_continuation(tmp_path: Path):
    src_sources = tmp_path / "distro.sources"
    src_sources.write_text(
        "X-Repolib-Name: Ubuntu Archive\n"
        "Types: deb deb-src\n"
        "URIs: mirror+https://mirrors.ubuntu.com/mirrors.txt mirror+file:/etc/apt/mirrors\n"
        "Suites: noble\n"
        "Components: main\n"
        "Snapshot: 20261201T000000Z\n"
        "PDiffs: yes\n"
        "Check-Valid-Until: yes\n"
        "Check-Date: yes\n"
        "Allow-Insecure: no\n"
        "Allow-Weak: no\n"
        "Allow-Downgrade-To-Insecure: no\n"
        "Date-Max-Future: 10\n"
        "InRelease-Path: InRelease\n",
        encoding="utf-8",
    )
    cmd, _, err = helper.resolve_helper_command(
        ["repo-copy", str(src_sources), "/etc/apt/sources.list.d/distro.sources"]
    )
    assert cmd == ["cp", str(src_sources), "/etc/apt/sources.list.d/distro.sources"] and err == ""

    src_list = tmp_path / "mirror.list"
    src_list.write_text("deb mirror+https://mirrors.ubuntu.com/mirrors.txt noble main\n", encoding="utf-8")
    cmd, _, err = helper.resolve_helper_command(
        ["repo-copy", str(src_list), "/etc/apt/sources.list.d/mirror.list"]
    )
    assert cmd == ["cp", str(src_list), "/etc/apt/sources.list.d/mirror.list"] and err == ""

    bad_types = tmp_path / "bad_types.sources"
    bad_types.write_text(
        "Types: deb\n"
        " arbitrary-garbage\n"
        "URIs: https://archive.ubuntu.com/ubuntu\n"
        "Suites: noble\n"
        "Components: main\n",
        encoding="utf-8",
    )
    cmd, _, err = helper.resolve_helper_command(
        ["repo-copy", str(bad_types), "/etc/apt/sources.list.d/bad_types.sources"]
    )
    assert cmd is None and err


def test_deb_install_rejects_ancestor_symlink_and_world_writable_ancestor(tmp_path: Path):
    real_world = tmp_path / "real_world"
    real_world.mkdir()
    os.chmod(real_world, 0o777)
    sub = real_world / "subdir"
    sub.mkdir(mode=0o755)
    os.chmod(sub, 0o755)
    deb_in_world_ancestor = _build_minimal_deb(sub, "ulum", "ulum_wa_0.8.1_all.deb")
    cmd, _, err = helper.resolve_helper_command(["deb-install", str(deb_in_world_ancestor)])
    assert cmd is None and err

    link_parent = tmp_path / "sym_ancestor"
    os.symlink(real_world, link_parent)
    deb_via_sym_ancestor = link_parent / "subdir" / "ulum_wa_0.8.1_all.deb"
    cmd, _, err = helper.resolve_helper_command(["deb-install", str(deb_via_sym_ancestor)])
    assert cmd is None and err


def _make_redirect_opener_factory(redirect_map: dict[str, str], captured_handlers: list):
    """Build a fake build_opener that routes redirects through the real handler passed in."""
    import io
    import urllib.error
    import urllib.request
    from email.message import Message

    class _FakeHTTPSHandler(urllib.request.BaseHandler):
        handler_order = 400

        def https_open(self, req):
            target = redirect_map.get(req.full_url)
            if target is not None:
                headers = Message()
                headers["Location"] = target
                return self.parent.error(
                    "http", req, io.BytesIO(b""), 302, "Found", headers
                )
            return io.BytesIO(b"should-never-download")

    real_build_opener = urllib.request.build_opener

    def fake_build_opener(*handlers):
        captured_handlers.extend(handlers)
        return real_build_opener(_FakeHTTPSHandler(), *handlers)

    return fake_build_opener


def test_pinned_redirect_handler_blocks_untrusted_and_downgraded_redirects():
    import urllib.error
    import urllib.request
    from ulum.utils import self_update

    handler = self_update._PinnedRedirectHandler()
    req = urllib.request.Request(
        "https://github.com/Akai-Abd/ulum/releases/download/v0.8.1/ulum_0.8.1_all.deb"
    )

    for bad_url in (
        "https://evil.example/a.deb",
        "http://github.com/a.deb",
        "https://github.com.evil.example/a.deb",
        "https://github.com@evil.example/a.deb",
        "https://github.com:8443/a.deb",
        "file:///etc/passwd",
        "https://[invalid/a.deb",
        "https://evil.example\\@github.com/a.deb",
        "https://github.com/a.deb\r\nX-Injected: 1",
    ):
        with pytest.raises(urllib.error.URLError):
            handler.redirect_request(req, None, 302, "Found", {}, bad_url)

    for good_url in (
        "https://github.com/Akai-Abd/ulum/releases/download/v0.8.1/ulum_0.8.1_all.deb",
        "https://objects.githubusercontent.com/github-production-release-asset/ulum.deb",
        "https://release-assets.githubusercontent.com/ulum.deb",
    ):
        next_req = handler.redirect_request(req, None, 302, "Found", {}, good_url)
        assert next_req is not None and next_req.full_url == good_url


def test_apply_update_and_check_latest_release_reject_malformed_urls_and_redirects():
    import urllib.request
    from ulum.utils import self_update
    from ulum.utils.self_update import SelfUpdater

    valid_sha = "a" * 64
    for bad_url in (
        "https://[invalid/ulum.deb",
        "https://github.com:8443/ulum.deb",
        "https://github.com@evil.example/ulum.deb",
        "https://github.com/ulum.deb ",
        "https://evil.example\\@github.com/ulum.deb",
    ):
        with patch("urllib.request.urlopen", side_effect=AssertionError("must not call urlopen")):
            res = SelfUpdater.apply_update(bad_url, expected_sha256=valid_sha)
        assert not res.success
        assert "untrusted download URL" in res.stderr

    start_url = "https://github.com/Akai-Abd/ulum/releases/download/v0.8.1/ulum_0.8.1_all.deb"
    hop1_url = "https://objects.githubusercontent.com/release/ulum_0.8.1_all.deb"
    for redirect_map in (
        {start_url: "https://evil.example/a.deb"},
        {start_url: "http://github.com/a.deb"},
        {start_url: hop1_url, hop1_url: "https://evil.example/a.deb"},
        {start_url: hop1_url, hop1_url: "http://objects.githubusercontent.com/a.deb"},
    ):
        captured: list = []
        with patch.object(
            urllib.request,
            "build_opener",
            side_effect=_make_redirect_opener_factory(redirect_map, captured),
        ), patch("urllib.request.urlopen", side_effect=AssertionError("must not call urlopen")), \
             patch("ulum.utils.self_update.run_cmd", side_effect=AssertionError("must not install")):
            res = SelfUpdater.apply_update(start_url, expected_sha256=valid_sha)
        assert not res.success
        assert "redirect" in res.stderr.lower()
        assert any(isinstance(h, self_update._PinnedRedirectHandler) for h in captured)

    api_captured: list = []
    with patch.object(
        urllib.request,
        "build_opener",
        side_effect=_make_redirect_opener_factory(
            {self_update.API_URL: "https://evil.example/latest.json"},
            api_captured,
        ),
    ), patch("urllib.request.urlopen", side_effect=AssertionError("must not call urlopen")):
        rel = SelfUpdater.check_latest_release()
    assert rel["success"] is False
    assert rel["update_available"] is False
    assert "redirect" in rel["error"].lower()
    assert any(isinstance(h, self_update._PinnedRedirectHandler) for h in api_captured)


def test_check_latest_release_requires_labeled_sha256():
    import json
    from unittest.mock import MagicMock
    from ulum.utils.self_update import SelfUpdater

    def _run_with_body(body: str):
        payload = json.dumps({
            "tag_name": "v0.9.9",
            "name": "ULUM 0.9.9",
            "body": body,
            "assets": [
                {
                    "name": "ulum_0.9.9_all.deb",
                    "browser_download_url": "https://github.com/Akai-Abd/ulum/releases/download/v0.9.9/ulum_0.9.9_all.deb",
                }
            ],
        }).encode("utf-8")
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.read.return_value = payload
        mock_resp.__enter__.return_value = mock_resp
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        with patch("urllib.request.build_opener", return_value=mock_opener), \
             patch("urllib.request.urlopen", side_effect=AssertionError("must not call urlopen")):
            return SelfUpdater.check_latest_release()

    for unlabeled_body in (
        f"Commit: {'a' * 64}\n{'b' * 64}\n",
        f"SHA256 notes below\n{'c' * 64}\n",
        f"MYSHA256: {'d' * 64}\n",
        f"SHA256: {'e' * 64}0\n",
    ):
        res = _run_with_body(unlabeled_body)
        assert res["success"] is True
        assert res["sha256"] is None, f"Unexpected SHA256 accepted from: {unlabeled_body!r}"

    real_hash = "f" * 64
    res_md = _run_with_body(f"Commit: {'1' * 64}\n- **SHA256**: `{real_hash}`\n")
    assert res_md["sha256"] == real_hash

    upper_hash = "AB" * 32
    res_hyphen = _run_with_body(f"SHA-256: {upper_hash}\n")
    assert res_hyphen["sha256"] == upper_hash.lower()


def test_apply_update_rechecks_sha256_after_archiving(tmp_path: Path):
    import hashlib
    import tempfile
    from unittest.mock import MagicMock
    from ulum.utils.self_update import SelfUpdater

    fake_content = b"valid-deb-bytes" * 150
    real_sha = hashlib.sha256(fake_content).hexdigest()
    url = "https://github.com/Akai-Abd/ulum/releases/download/v0.9.9/ulum_0.9.9_all.deb"

    def _run_case(mode: str):
        created_dirs: list[str] = []
        real_mkdtemp = tempfile.mkdtemp

        def spy_mkdtemp(*args, **kwargs):
            d = real_mkdtemp(*args, **kwargs)
            created_dirs.append(d)
            return d

        def fake_archive(rollback_dir=None):
            deb_file = Path(created_dirs[-1]) / "ulum_latest.deb"
            if mode == "tamper":
                deb_file.write_bytes(b"tampered-deb-bytes" * 150)
            elif mode == "symlink":
                other = tmp_path / "other.deb"
                other.write_bytes(fake_content)
                deb_file.unlink()
                os.symlink(other, deb_file)
            return tmp_path / "ulum_0.8.0_all.deb"

        mock_resp = MagicMock()
        mock_resp.read.side_effect = [fake_content, b""]
        mock_resp.__enter__.return_value = mock_resp
        mock_opener = MagicMock()
        mock_opener.open.return_value = mock_resp
        run_cmd_mock = MagicMock(
            return_value=subprocess.CompletedProcess(["cmd"], 0, "ok", "")
        )
        with patch("urllib.request.build_opener", return_value=mock_opener), \
             patch("urllib.request.urlopen", side_effect=AssertionError("must not call urlopen")), \
             patch("ulum.utils.self_update.tempfile.mkdtemp", side_effect=spy_mkdtemp), \
             patch.object(SelfUpdater, "archive_current_package", side_effect=fake_archive), \
             patch("ulum.utils.self_update.run_cmd", run_cmd_mock):
            res = SelfUpdater.apply_update(url, expected_sha256=real_sha, require_sha256=True)
        return res, run_cmd_mock

    res_tamper, run_tamper = _run_case("tamper")
    assert not res_tamper.success
    assert "mismatch" in res_tamper.stderr.lower()
    run_tamper.assert_not_called()

    res_sym, run_sym = _run_case("symlink")
    assert not res_sym.success
    run_sym.assert_not_called()

    res_ok, run_ok = _run_case("clean")
    assert res_ok.success
    assert run_ok.call_count >= 1


def test_sha256_file_uses_o_nonblock_and_rejects_fifo(tmp_path: Path):
    from ulum.utils import self_update

    fifo_path = tmp_path / "trap.deb"
    os.mkfifo(fifo_path)
    seen_flags: list[int] = []
    real_open = os.open

    def spy_open(path, flags, *args, **kwargs):
        seen_flags.append(flags)
        return real_open(path, flags, *args, **kwargs)

    with patch("ulum.utils.self_update.os.open", side_effect=spy_open):
        with pytest.raises(OSError, match="non-regular"):
            self_update._sha256_file(fifo_path)

    assert seen_flags
    if hasattr(os, "O_NONBLOCK"):
        assert seen_flags[0] & os.O_NONBLOCK
    if hasattr(os, "O_NOFOLLOW"):
        assert seen_flags[0] & os.O_NOFOLLOW


def test_api_and_download_redirect_host_scoping():
    import io
    import json
    import urllib.request
    from email.message import Message
    from ulum.utils import self_update
    from ulum.utils.self_update import SelfUpdater

    payload = json.dumps({
        "tag_name": "v0.9.9",
        "name": "ULUM 0.9.9",
        "body": f"- **SHA256**: `{'a' * 64}`\n",
        "assets": [
            {
                "name": "ulum_0.9.9_all.deb",
                "browser_download_url": "https://github.com/Akai-Abd/ulum/releases/download/v0.9.9/ulum_0.9.9_all.deb",
            }
        ],
    }).encode("utf-8")

    def _make_json_opener(redirect_map: dict[str, str]):
        import urllib.response
        real_build_opener = urllib.request.build_opener

        class _FakeHTTPSHandler(urllib.request.BaseHandler):
            handler_order = 400

            def https_open(self, req):
                target = redirect_map.get(req.full_url)
                if target is not None:
                    headers = Message()
                    headers["Location"] = target
                    return self.parent.error(
                        "http", req, io.BytesIO(b""), 302, "Found", headers
                    )
                resp = urllib.response.addinfourl(
                    io.BytesIO(payload), Message(), req.full_url, code=200
                )
                resp.msg = "OK"
                return resp

        return lambda *handlers: real_build_opener(_FakeHTTPSHandler(), *handlers)

    api_target = "https://api.github.com/repositories/12345/releases/latest"
    with patch.object(
        urllib.request,
        "build_opener",
        side_effect=_make_json_opener({self_update.API_URL: api_target}),
    ):
        ok_res = SelfUpdater.check_latest_release()
    assert ok_res["success"] is True
    assert ok_res["latest_version"] == "0.9.9"
    assert ok_res["sha256"] == "a" * 64

    for bad_target in (
        "https://evil.example/latest.json",
        "http://api.github.com/repositories/12345/releases/latest",
    ):
        with patch.object(
            urllib.request,
            "build_opener",
            side_effect=_make_json_opener({self_update.API_URL: bad_target}),
        ):
            bad_res = SelfUpdater.check_latest_release()
        assert bad_res["success"] is False
        assert bad_res["update_available"] is False
        assert "redirect" in bad_res["error"].lower()

    start_dl = "https://github.com/Akai-Abd/ulum/releases/download/v0.8.1/ulum_0.8.1_all.deb"
    captured: list = []
    with patch.object(
        urllib.request,
        "build_opener",
        side_effect=_make_redirect_opener_factory(
            {start_dl: "https://api.github.com/repos/Akai-Abd/ulum/releases/assets/1"},
            captured,
        ),
    ), patch("ulum.utils.self_update.run_cmd", side_effect=AssertionError("must not install")):
        dl_res = SelfUpdater.apply_update(start_dl, expected_sha256="a" * 64)
    assert not dl_res.success
    assert "redirect" in dl_res.stderr.lower()


def test_safety_validator_fails_closed_on_exceptions(tmp_path: Path, monkeypatch):
    from ulum.removal import safety as safety_mod
    from ulum.removal.safety import SafetyValidator

    fake_home = tmp_path / "home"
    target = fake_home / ".config" / "oldapp"
    target.mkdir(parents=True)
    monkeypatch.setattr(safety_mod, "get_user_home", lambda: fake_home)

    real_resolve = Path.resolve

    def fail_on_target(self: Path, strict: bool = False):
        if self == target:
            raise OSError("simulated resolve failure")
        return real_resolve(self, strict=strict)

    with patch.object(Path, "resolve", fail_on_target):
        ok, reason = SafetyValidator.validate_cleanup_path(target)
    assert ok is False and reason

    def fail_on_etc(self: Path, strict: bool = False):
        if self == Path("/etc"):
            raise RuntimeError("simulated blacklist resolve failure")
        return real_resolve(self, strict=strict)

    with patch.object(Path, "resolve", fail_on_etc):
        ok, reason = SafetyValidator.validate_cleanup_path(target)
    assert ok is False and reason

    with patch.object(safety_mod, "get_protected_user_paths", side_effect=RuntimeError("boom")):
        ok, reason = SafetyValidator.validate_cleanup_path(target)
    assert ok is False and reason

    real_is_symlink = Path.is_symlink

    def fail_is_symlink(self: Path):
        if self == target:
            raise OSError("simulated lstat failure")
        return real_is_symlink(self)

    with patch.object(Path, "is_symlink", fail_is_symlink):
        ok, reason = SafetyValidator.validate_cleanup_path(target)
    assert ok is False and reason


def test_safe_removal_uses_o_nofollow_and_never_follows_symlinks(temp_db, tmp_path: Path, monkeypatch):
    import errno
    from ulum.core.models import (
        ApplicationRecord,
        CleanupCandidate,
        ConfidenceLevel,
        ExecutionResult,
        RemovalPlan,
        ScopeType,
        SourceType,
    )
    from ulum.removal.executor import RemovalExecutor
    from ulum.removal.safety import SafetyValidator
    from ulum.utils import fs as fs_mod

    repo, _ = temp_db
    fake_home = tmp_path / "home"
    cfg = fake_home / ".config"
    cfg.mkdir(parents=True)
    monkeypatch.setattr("ulum.removal.safety.get_user_home", lambda: fake_home)

    # 1. remove_cleanup_candidates opens directories with O_RDONLY | O_DIRECTORY | O_NOFOLLOW
    app_dir = cfg / "oldapp"
    app_dir.mkdir()
    (app_dir / "state.json").write_text("{}", encoding="utf-8")
    repo.save_cleanup_candidates(
        [CleanupCandidate(app_dir, "config", "old", ConfidenceLevel.VERIFIED)],
        source="system",
        package_id="<residual>",
    )
    seen_flags: list[int] = []
    real_open = os.open

    def spy_open(path, flags, *args, **kwargs):
        if Path(path) == app_dir:
            seen_flags.append(flags)
        return real_open(path, flags, *args, **kwargs)

    with patch.object(fs_mod.os, "open", side_effect=spy_open):
        deleted, errors = fs_mod.remove_cleanup_candidates(
            repo.get_cleanup_candidates(confidence="verified"),
            repo,
        )
    assert deleted == 1 and errors == []
    assert not app_dir.exists()
    required_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    assert seen_flags and (seen_flags[0] & required_flags) == required_flags

    # 2. ELOOP from os.open aborts removal without deleting outside directory
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    secret_file = outside / "keep.txt"
    secret_file.write_text("precious", encoding="utf-8")
    race_dir = cfg / "racedir"
    race_dir.mkdir()
    repo.save_cleanup_candidates(
        [CleanupCandidate(race_dir, "config", "old", ConfidenceLevel.VERIFIED)],
        source="system",
        package_id="<residual>",
    )

    def raise_eloop(path, flags, *args, **kwargs):
        if Path(path) == race_dir:
            raise OSError(errno.ELOOP, "Too many levels of symbolic links")
        return real_open(path, flags, *args, **kwargs)

    with patch.object(fs_mod.os, "open", side_effect=raise_eloop):
        deleted, errors = fs_mod.remove_cleanup_candidates(
            repo.get_cleanup_candidates(confidence="verified"),
            repo,
        )
    assert deleted == 0 and len(errors) == 1
    assert secret_file.read_text(encoding="utf-8") == "precious"

    # 3. RemovalExecutor uses O_NOFOLLOW and only unlinks symlink even if swapped post-validation
    exec_dir = cfg / "execapp"
    exec_dir.mkdir()
    (exec_dir / "data").write_text("x", encoding="utf-8")
    exec_link = cfg / "execlink"
    os.symlink(outside, exec_link)
    exec_flags: list[int] = []

    def spy_exec_open(path, flags, *args, **kwargs):
        if Path(path) == exec_dir:
            exec_flags.append(flags)
        return real_open(path, flags, *args, **kwargs)

    class _DummyAdapter:
        def execute_native_removal(self, _plan):
            return ExecutionResult(success=True, exit_code=0, removed_items=["execapp"])

    app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "execapp", "execapp", "1.0")
    plan = RemovalPlan(
        application=app,
        complete=True,
        native_command=["apt-get", "purge", "-y", "execapp"],
        packages_to_remove=["execapp"],
        dependencies_to_remove=[],
        cleanup_items=[
            CleanupCandidate(exec_dir, "config", "match", ConfidenceLevel.VERIFIED),
            CleanupCandidate(exec_link, "config", "match", ConfidenceLevel.VERIFIED),
        ],
        preserved_items=[],
    )
    with patch.object(SafetyValidator, "validate_cleanup_path", return_value=(True, "")), \
         patch.object(fs_mod.os, "open", side_effect=spy_exec_open):
        res = RemovalExecutor(_DummyAdapter()).execute(plan, dry_run=False, clean_files=True)
    assert res.success is True
    assert exec_flags and (exec_flags[0] & required_flags) == required_flags
    assert not exec_dir.exists()
    assert not exec_link.is_symlink()
    assert secret_file.read_text(encoding="utf-8") == "precious"

    # 4. Inode change between lstat and fstat fails safely
    swapped_dir = cfg / "swapped"
    swapped_dir.mkdir()
    other_dir = tmp_path / "other_inode"
    other_dir.mkdir()
    fake_stat = other_dir.stat()

    with patch.object(fs_mod.os, "fstat", return_value=fake_stat):
        with pytest.raises(OSError, match="changed"):
            fs_mod.safe_remove_path(swapped_dir)
    assert swapped_dir.exists()


def test_leftover_scanner_protects_expanded_generic_dirs_case_insensitively(temp_db, tmp_path: Path, monkeypatch):
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType
    from ulum.removal.leftovers import LeftoverScanner

    repo, _ = temp_db
    repo.save_applications([ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "bash", "bash", "5.2")])
    fake_home = tmp_path / "home"
    cfg = fake_home / ".config"
    cache = fake_home / ".cache"
    state = fake_home / ".local" / "state"
    cfg.mkdir(parents=True)
    cache.mkdir(parents=True)
    state.mkdir(parents=True)
    monkeypatch.setattr("ulum.removal.leftovers.get_user_home", lambda: fake_home)
    monkeypatch.setattr("ulum.removal.safety.get_user_home", lambda: fake_home)

    protected_mixed = [
        "git",
        "Code",
        "SSH",
        "gnupg",
        "Keyrings",
        "Mozilla",
        "google-chrome",
        "BraveSoftware",
        "jetbrains",
        "Docker",
        "OBS-Studio",
        "Discord",
        "virtualbox",
        "go-build",
        "NPM",
        "Cargo",
        "Rustup",
    ]
    for name in protected_mixed:
        (cfg / name).mkdir()
    for name in ("BraveSoftware", "go-build", "NPM"):
        (cache / name).mkdir()
    for name in ("Code", "Discord"):
        (state / name).mkdir()

    real_leftover = cfg / "uninstalled-foo-bar-xyz"
    real_leftover.mkdir()

    cands = LeftoverScanner(repo).scan_leftovers()
    paths = {c.path for c in cands}
    assert real_leftover in paths
    for name in protected_mixed:
        assert (cfg / name) not in paths, f"{name} must never be flagged as a leftover"
    for name in ("BraveSoftware", "go-build", "NPM"):
        assert (cache / name) not in paths
    for name in ("Code", "Discord"):
        assert (state / name) not in paths


def test_leftover_scanner_checks_desktop_startup_wm_class_and_exec(temp_db, tmp_path: Path, monkeypatch):
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType
    from ulum.removal import leftovers as leftovers_mod
    from ulum.removal.leftovers import LeftoverScanner

    repo, _ = temp_db
    repo.save_applications([ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "bash", "bash", "5.2")])
    fake_home = tmp_path / "home"
    cfg = fake_home / ".config"
    apps_dir = fake_home / ".local" / "share" / "applications"
    cfg.mkdir(parents=True)
    apps_dir.mkdir(parents=True)
    monkeypatch.setattr("ulum.removal.leftovers.get_user_home", lambda: fake_home)
    monkeypatch.setattr("ulum.removal.safety.get_user_home", lambda: fake_home)

    (apps_dir / "custom.desktop").write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Custom Tool\n"
        "StartupWMClass=MyCustomWM-XYZ\n"
        "Exec=env FOO=1 /opt/Custom/bin/custom-launcher-xyz --gui %U\n"
        "\n"
        "[Desktop Action Extra]\n"
        "Name=Extra\n"
        "Exec=/usr/bin/action-only-tool-xyz\n",
        encoding="utf-8",
    )
    (apps_dir / "wrapper.desktop").write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Exec=sh -c \"/usr/bin/true\"\n",
        encoding="utf-8",
    )

    tokens = leftovers_mod._collect_desktop_app_tokens(fake_home)
    assert "mycustomwm-xyz" in tokens
    assert "custom-launcher-xyz" in tokens
    assert "action-only-tool-xyz" not in tokens
    assert "sh" not in tokens

    wm_dir = cfg / "mycustomwm-xyz"
    exec_dir = cfg / "Custom-Launcher-XYZ"
    action_dir = cfg / "action-only-tool-xyz"
    leftover_dir = cfg / "truly-unused-app-xyz"
    for d in (wm_dir, exec_dir, action_dir, leftover_dir):
        d.mkdir()

    cands = LeftoverScanner(repo).scan_leftovers()
    paths = {c.path for c in cands}
    assert wm_dir not in paths
    assert exec_dir not in paths
    assert action_dir in paths
    assert leftover_dir in paths


def test_load_and_save_config_protect_corrupt_toml_and_use_named_temp_file(tmp_path: Path, caplog):
    import concurrent.futures
    import tempfile
    from ulum.core import config as config_mod

    corrupt_path = tmp_path / "config.toml"
    corrupt_text = "enabled_adapters = [broken syntax\n# keep my comments\n"
    corrupt_path.write_text(corrupt_text, encoding="utf-8")

    with caplog.at_level("WARNING", logger="ulum"):
        cfg = config_mod.load_config(corrupt_path)
    assert cfg == config_mod.UlumConfig()
    assert any("config" in r.message.lower() for r in caplog.records)

    with pytest.raises(Exception):
        config_mod.save_config(cfg, config_path=corrupt_path)
    assert corrupt_path.read_text(encoding="utf-8") == corrupt_text
    assert list(tmp_path.glob("*.tmp")) == []

    # Direct save without prior load_config() must also refuse to overwrite corrupt TOML
    direct_corrupt = tmp_path / "direct_corrupt.toml"
    direct_corrupt.write_text(corrupt_text, encoding="utf-8")
    with pytest.raises(Exception):
        config_mod.save_config(config_mod.UlumConfig(), config_path=direct_corrupt)
    assert direct_corrupt.read_text(encoding="utf-8") == corrupt_text

    # Fixing the file and reloading clears the corrupt flag so saving works again
    corrupt_path.write_text('enabled_adapters = ["apt"]\n', encoding="utf-8")
    reloaded = config_mod.load_config(corrupt_path)
    assert reloaded.enabled_adapters == ["apt"]
    config_mod.save_config(reloaded, config_path=corrupt_path)
    assert config_mod.load_config(corrupt_path).enabled_adapters == ["apt"]

    # Deleting the corrupt file also allows recreating it cleanly
    direct_corrupt.unlink()
    config_mod.save_config(config_mod.UlumConfig(log_level="DEBUG"), config_path=direct_corrupt)
    assert config_mod.load_config(direct_corrupt).log_level == "DEBUG"

    # save_config uses NamedTemporaryFile(dir=path.parent, delete=False) instead of fixed .tmp
    valid_path = tmp_path / "atomic.toml"
    seen_calls: list[tuple[Path, bool, str]] = []
    real_ntf = tempfile.NamedTemporaryFile

    def spy_ntf(*args, **kwargs):
        f = real_ntf(*args, **kwargs)
        seen_calls.append((Path(kwargs["dir"]), kwargs["delete"], Path(f.name).name))
        return f

    with patch.object(config_mod.tempfile, "NamedTemporaryFile", side_effect=spy_ntf):
        config_mod.save_config(config_mod.UlumConfig(log_level="INFO"), config_path=valid_path)
        config_mod.save_config(config_mod.UlumConfig(log_level="DEBUG"), config_path=valid_path)

    assert len(seen_calls) == 2
    assert all(d == tmp_path and delete is False for d, delete, _ in seen_calls)
    assert seen_calls[0][2] != seen_calls[1][2]
    assert seen_calls[0][2] != "atomic.tmp"
    assert list(tmp_path.glob("*.tmp")) == []

    # Concurrent saves produce a valid TOML file with no leftover temp files
    def _save_worker(i: int):
        config_mod.save_config(
            config_mod.UlumConfig(excluded_packages=[f"apt:pkg-{i}"]),
            config_path=valid_path,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(_save_worker, range(20)))
    final_cfg = config_mod.load_config(valid_path)
    assert len(final_cfg.excluded_packages) == 1
    assert list(tmp_path.glob("*.tmp")) == []


def test_init_db_sets_busy_timeout_5000(tmp_path: Path):
    from ulum.db.database import init_db

    conn = init_db(tmp_path / "busy.db")
    try:
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert timeout == 5000
    finally:
        conn.close()


def test_run_migrations_creates_pre_migration_backup_and_skips_new_or_memory_db(tmp_path: Path):
    import sqlite3
    from ulum.db.database import init_db
    from ulum.db.migrations import CURRENT_SCHEMA_VERSION, run_migrations

    # 1. File-backed v1 DB gets a valid <db>.bak-v1 snapshot before upgrading
    v1_path = tmp_path / "legacy_v1.db"
    conn = sqlite3.connect(str(v1_path))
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
        INSERT INTO applications (
            source, source_scope, package_id, display_name,
            installed_version, last_scanned_at
        ) VALUES ('apt', 'system', 'curl', 'curl', '7.88.1', '2026-01-01T00:00:00Z');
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
    run_migrations(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
    conn.close()

    bak_v1 = Path(f"{v1_path}.bak-v1")
    assert bak_v1.exists()
    bak_conn = sqlite3.connect(str(bak_v1))
    try:
        assert bak_conn.execute("PRAGMA user_version").fetchone()[0] == 1
        rows = bak_conn.execute("SELECT package_id FROM applications").fetchall()
        assert rows == [("curl",)]
    finally:
        bak_conn.close()

    # 2. Brand-new DB (user_version == 0) creates no backup file
    fresh_path = tmp_path / "fresh.db"
    fresh_conn = init_db(fresh_path)
    fresh_conn.close()
    assert list(tmp_path.glob("fresh.db.bak-v*")) == []

    # 3. In-memory DB runs migrations without error and creates no backup
    mem_conn = sqlite3.connect(":memory:")
    try:
        run_migrations(mem_conn)
        assert mem_conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
    finally:
        mem_conn.close()

    # 4. File-backed v3 DB gets <db>.bak-v3 before upgrading to v4
    v3_path = tmp_path / "legacy_v3.db"
    v3_conn = init_db(v3_path)
    v3_conn.execute("PRAGMA user_version = 3")
    v3_conn.commit()
    run_migrations(v3_conn)
    assert v3_conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
    v3_conn.close()
    assert Path(f"{v3_path}.bak-v3").exists()

    # 5. Re-running migrations at current version does not create additional backups
    recheck_conn = sqlite3.connect(str(v1_path))
    try:
        run_migrations(recheck_conn)
    finally:
        recheck_conn.close()
    assert not Path(f"{v1_path}.bak-v{CURRENT_SCHEMA_VERSION}").exists()


def test_operation_lock_blocks_concurrent_acquirers_and_releases_cleanly(tmp_path: Path, monkeypatch):
    import sys
    from ulum.utils.oplock import OperationLock, OperationLockError

    lock_path = tmp_path / "locks" / "ulum.lock"
    sub_env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}

    # Blocks a second acquirer in the same process and a child subprocess
    with OperationLock(lock_path):
        assert lock_path.exists()
        with pytest.raises(OperationLockError):
            with OperationLock(lock_path):
                pytest.fail("Second lock acquisition must fail while held")

        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys\n"
                    "from ulum.utils.oplock import OperationLock, OperationLockError\n"
                    f"lock = OperationLock({str(lock_path)!r})\n"
                    "try:\n"
                    "    lock.acquire()\n"
                    "    print('ACQUIRED')\n"
                    "    sys.exit(0)\n"
                    "except OperationLockError:\n"
                    "    print('BLOCKED')\n"
                    "    sys.exit(42)\n"
                ),
            ],
            env=sub_env,
            capture_output=True,
            text=True,
        )
        assert probe.returncode == 42, f"stdout={probe.stdout!r} stderr={probe.stderr!r}"
        assert "BLOCKED" in probe.stdout

    # Acquires cleanly after release, including cross-process
    probe_after = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from ulum.utils.oplock import OperationLock\n"
                f"lock = OperationLock({str(lock_path)!r})\n"
                "with lock:\n"
                "    print('OK')\n"
            ),
        ],
        env=sub_env,
        capture_output=True,
        text=True,
    )
    assert probe_after.returncode == 0, probe_after.stderr
    assert "OK" in probe_after.stdout

    # Exception inside context manager still releases lock
    with pytest.raises(RuntimeError, match="boom"):
        with OperationLock(lock_path):
            raise RuntimeError("boom")
    with OperationLock(lock_path):
        pass

    # Default lock path honors XDG_DATA_HOME
    xdg_data = tmp_path / "xdg_data"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg_data))
    monkeypatch.delenv("PKEXEC_UID", raising=False)
    monkeypatch.delenv("SUDO_USER", raising=False)
    with OperationLock() as default_lock:
        assert default_lock.lock_path == xdg_data / "ulum" / "ulum.lock"
        assert default_lock.lock_path.exists()

    # Symlink target is rejected (O_NOFOLLOW)
    real_target = tmp_path / "real_file"
    real_target.write_text("", encoding="utf-8")
    sym_lock = tmp_path / "sym.lock"
    os.symlink(real_target, sym_lock)
    with pytest.raises((OperationLockError, OSError)):
        with OperationLock(sym_lock):
            pytest.fail("Symlink lock file must be rejected")


def test_setup_logger_adds_rotating_file_handler_and_avoids_duplicates(tmp_path: Path, monkeypatch):
    import logging
    from logging.handlers import RotatingFileHandler
    from ulum.utils.logging import setup_logger

    state_home = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state_home))
    monkeypatch.delenv("PKEXEC_UID", raising=False)
    monkeypatch.delenv("SUDO_USER", raising=False)

    log = logging.getLogger("ulum")
    saved_handlers = list(log.handlers)
    for h in saved_handlers:
        log.removeHandler(h)
    try:
        setup_logger()
        setup_logger(debug=True)
        log.info("v081 rotating log test message")
        for h in log.handlers:
            h.flush()

        expected_log = state_home / "ulum" / "ulum.log"
        assert expected_log.exists()
        assert "v081 rotating log test message" in expected_log.read_text(encoding="utf-8")

        rotating_handlers = [h for h in log.handlers if isinstance(h, RotatingFileHandler)]
        assert len(rotating_handlers) == 1
        assert Path(rotating_handlers[0].baseFilename) == expected_log.resolve()
        assert rotating_handlers[0].maxBytes == 1024 * 1024
        assert rotating_handlers[0].backupCount == 3

        stream_handlers = [
            h for h in log.handlers
            if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        ]
        assert len(stream_handlers) == 1

        # Unwritable XDG_STATE_HOME fails open without crashing
        blocker = tmp_path / "not_a_dir"
        blocker.write_text("file", encoding="utf-8")
        monkeypatch.setenv("XDG_STATE_HOME", str(blocker))
        safe_log = setup_logger()
        assert safe_log is log
        assert any(
            isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
            for h in safe_log.handlers
        )
    finally:
        for h in list(log.handlers):
            log.removeHandler(h)
            h.close()
        for h in saved_handlers:
            log.addHandler(h)


def test_repository_prune_history_bounds_tables_and_returns_count(temp_db):
    repo, _ = temp_db
    conn = repo.conn
    ts = "2026-12-01T00:00:00+00:00"

    for i in range(10):
        repo.record_update_history("apt", f"pkg-{i}", "1.0", "1.1", "success", 0, ts, ts)
    for i in range(8):
        repo.record_removal_history("apt", f"rem-{i}", f"Rem {i}", "purge", [f"rem-{i}"], [], [], "success", 0, ts, ts)
    for i in range(9):
        repo.record_operation_history("update", target_id=f"apt:op-{i}", source="apt")
    for i in range(7):
        repo.record_kernel_clean(f"6.8.0-{i}-generic", [f"linux-image-6.8.0-{i}"])
    for i in range(6):
        repo.record_self_update("0.8.0", f"0.8.{i + 1}")
    repo.record_repo_fix("/etc/apt/sources.list.d/bad.list", 1, "deb http://bad noble main", "404")

    with pytest.raises(ValueError):
        repo.prune_history(max_rows=-1)

    pruned = repo.prune_history(max_rows=5)
    assert pruned == (5 + 3 + 4 + 2 + 1)

    assert [r["package_id"] for r in repo.get_update_history(limit=20)] == [f"pkg-{i}" for i in range(9, 4, -1)]
    assert [r["package_id"] for r in repo.get_removal_history(limit=20)] == [f"rem-{i}" for i in range(7, 2, -1)]
    assert [r["target_id"] for r in repo.get_operation_history(limit=20)] == [f"apt:op-{i}" for i in range(8, 3, -1)]
    assert conn.execute("SELECT COUNT(*) FROM kernel_cleans").fetchone()[0] == 5
    assert conn.execute("SELECT COUNT(*) FROM self_updates").fetchone()[0] == 5

    # Idempotent when already bounded
    assert repo.prune_history(max_rows=5) == 0

    # Zero clears history tables while keeping active repo_fixes untouched
    assert repo.prune_history(max_rows=0) == 25
    assert repo.get_update_history(limit=20) == []
    assert repo.get_removal_history(limit=20) == []
    assert repo.get_operation_history(limit=20) == []
    assert conn.execute("SELECT COUNT(*) FROM kernel_cleans").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM self_updates").fetchone()[0] == 0
    assert len(repo.get_repo_fixes()) == 1


def test_setup_logger_skips_user_home_log_when_elevated_for_user(tmp_path: Path, monkeypatch):
    import logging
    from logging.handlers import RotatingFileHandler
    from ulum.utils import logging as log_mod

    fake_home = tmp_path / "user_home"
    fake_home.mkdir()
    monkeypatch.setattr(log_mod, "get_user_home", lambda: fake_home)
    monkeypatch.setattr(log_mod.os, "geteuid", lambda: 0)

    log = logging.getLogger("ulum")
    saved_handlers = list(log.handlers)
    for h in saved_handlers:
        log.removeHandler(h)
    try:
        for env_key, env_val in (("PKEXEC_UID", "1000"), ("SUDO_USER", "alice")):
            monkeypatch.delenv("PKEXEC_UID", raising=False)
            monkeypatch.delenv("SUDO_USER", raising=False)
            monkeypatch.setenv(env_key, env_val)

            # Seed a stale managed handler and confirm setup_logger removes it
            stale_path = tmp_path / f"stale_{env_key}.log"
            stale_handler = RotatingFileHandler(str(stale_path))
            setattr(stale_handler, log_mod._MANAGED_HANDLER_ATTR, True)
            log.addHandler(stale_handler)

            log_mod.setup_logger()
            assert not [h for h in log.handlers if isinstance(h, RotatingFileHandler)]
            assert not (fake_home / ".local" / "state" / "ulum").exists()
            assert any(
                isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
                for h in log.handlers
            )
    finally:
        for h in list(log.handlers):
            log.removeHandler(h)
            h.close()
        for h in saved_handlers:
            log.addHandler(h)


def test_run_migrations_preserves_existing_non_empty_backup(tmp_path: Path, caplog):
    import sqlite3
    from ulum.db.migrations import CURRENT_SCHEMA_VERSION, run_migrations

    db_path = tmp_path / "retry_v1.db"
    backup_path = Path(f"{db_path}.bak-v1")
    sentinel = b"ORIGINAL-CLEAN-V1-BACKUP-SENTINEL"
    backup_path.write_bytes(sentinel)

    conn = sqlite3.connect(str(db_path))
    try:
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
        with caplog.at_level("WARNING", logger="ulum"):
            run_migrations(conn)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
    finally:
        conn.close()

    assert backup_path.read_bytes() == sentinel
    assert any("preserving existing pre-migration database backup" in r.message.lower() for r in caplog.records)


def test_get_system_info_matches_distro_families(tmp_path: Path):
    from ulum.core.system import get_system_info

    cases = [
        ("ubuntu", "Ubuntu", "24.04", True),
        ("ubuntu", "Ubuntu", "24.04.4", True),
        ("ubuntu", "Ubuntu", "24.04.10", True),
        ("ubuntu", "Ubuntu", "24.040", False),
        ("ubuntu", "Ubuntu", "24.10", True),
        ("ubuntu", "Ubuntu", "26.04", True),
        ("ubuntu", "Ubuntu", "22.04", False),
        ("linuxmint", "Linux Mint", "22", True),
        ("linuxmint", "Linux Mint", "22.4", True),
        ("linuxmint", "Linux Mint", "22.9", True),
        ("linuxmint", "Linux Mint", "220", False),
        ("linuxmint", "Linux Mint", "21.3", False),
        ("fedora", "Fedora Linux", "40", False),
    ]
    for distro_id, name, version_id, expected in cases:
        os_rel = tmp_path / f"{distro_id}_{version_id}.os-release"
        os_rel.write_text(
            f'NAME="{name}"\nID={distro_id}\nVERSION_ID="{version_id}"\n',
            encoding="utf-8",
        )
        info = get_system_info(os_release_path=os_rel)
        assert info.is_supported is expected, f"{distro_id} {version_id} expected {expected}"


def test_check_updates_detailed_invalidates_cache_when_dpkg_status_newer(temp_db, monkeypatch):
    import datetime
    import types
    from ulum.core.config import UlumConfig
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord
    from ulum.core.orchestrator import Orchestrator

    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt"]))
    apt_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1.0")
    repo.save_applications([apt_app])
    repo.save_updates([UpdateRecord(apt_app, "1.1")])

    now = datetime.datetime.now(datetime.timezone.utc)
    last_check = now - datetime.timedelta(seconds=60)
    repo.set_setting("last_check_at", last_check.isoformat())

    calls = []
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(
        orc.adapters["apt"],
        "check_updates",
        lambda refresh=False, installed_apps=None: calls.append(refresh) or [UpdateRecord(apt_app, "1.2")],
    )

    real_stat = os.stat

    def _patch_dpkg_mtime(mtime_or_exc):
        def fake_stat(path, *args, **kwargs):
            if str(path) == "/var/lib/dpkg/status":
                if isinstance(mtime_or_exc, Exception):
                    raise mtime_or_exc
                return types.SimpleNamespace(st_mtime=mtime_or_exc)
            return real_stat(path, *args, **kwargs)
        monkeypatch.setattr(os, "stat", fake_stat)

    # Older dpkg/status keeps cache valid
    _patch_dpkg_mtime((last_check - datetime.timedelta(seconds=30)).timestamp())
    res_cached = orc.check_updates_detailed(refresh=False)
    assert res_cached["is_cached"] is True
    assert calls == []

    # Missing/unreadable dpkg/status fails open to TTL cache
    _patch_dpkg_mtime(FileNotFoundError("no dpkg status"))
    res_missing = orc.check_updates_detailed(refresh=False)
    assert res_missing["is_cached"] is True
    assert calls == []

    # Newer dpkg/status invalidates cache (aware UTC last_check_at)
    _patch_dpkg_mtime((last_check + datetime.timedelta(seconds=10)).timestamp())
    res_stale = orc.check_updates_detailed(refresh=False)
    assert res_stale["is_cached"] is False
    assert calls == [False]
    assert res_stale["updates"][0].available_version == "1.2"

    # Naive ISO timestamp in last_check_at is handled without TypeError
    calls.clear()
    naive_last = (now - datetime.timedelta(seconds=60)).replace(tzinfo=None)
    repo.set_setting("last_check_at", naive_last.isoformat())
    _patch_dpkg_mtime((now - datetime.timedelta(seconds=10)).timestamp())
    res_naive = orc.check_updates_detailed(refresh=False)
    assert res_naive["is_cached"] is False
    assert calls == [False]


def test_scan_all_preserves_existing_rows_on_unexpected_empty_scan(temp_db, monkeypatch, caplog):
    from ulum.core.config import UlumConfig
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType
    from ulum.core.orchestrator import Orchestrator

    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt", "flatpak"]))
    apps = [
        ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.0"),
        ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "vim", "vim", "9.0"),
    ]
    repo.save_applications(apps)

    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["apt"], "list_installed", lambda: [])
    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["flatpak"], "list_installed", lambda: [])

    with caplog.at_level("WARNING", logger="ulum"):
        counts = orc.scan_all(sources=["apt", "flatpak"])

    remaining_apt = repo.get_applications(source="apt")
    assert [a.package_id for a in remaining_apt] == ["curl", "vim"]
    assert counts["apt"] == 2
    assert counts["flatpak"] == 0
    assert any("apt" in r.message.lower() and "preserving" in r.message.lower() for r in caplog.records)
    assert not any("flatpak" in r.message.lower() for r in caplog.records)


def test_apt_execute_update_fails_on_nonzero_bulk_refresh(monkeypatch):
    from ulum.adapters import apt as apt_module
    from ulum.adapters.apt import AptAdapter

    adapter = AptAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    calls = []

    def fake_run_cmd(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["apt-get", "update"]:
            return subprocess.CompletedProcess(
                cmd, 100, "", "E: Failed to fetch http://archive.example/InRelease\n"
            )
        raise AssertionError(f"Must not run upgrade after failed apt-get update: {cmd}")

    monkeypatch.setattr(apt_module, "run_cmd", fake_run_cmd)
    res = adapter.execute_update()
    assert res.success is False
    assert res.exit_code == 100
    assert "apt-get update" in (res.error_summary or "")
    assert "Failed to fetch" in (res.error_summary or "")
    assert calls == [["apt-get", "update"]]

    # Streaming path also aborts cleanly and reports failure via on_line
    stream_calls = []
    emitted_lines = []

    def fake_run_cmd_stream(cmd, on_line=None, **kwargs):
        stream_calls.append(list(cmd))
        if cmd[:2] == ["apt-get", "update"]:
            return subprocess.CompletedProcess(cmd, 100, "", "E: Temporary failure resolving host\n")
        raise AssertionError(f"Must not run upgrade after failed apt-get update: {cmd}")

    monkeypatch.setattr(apt_module, "run_cmd_stream", fake_run_cmd_stream)
    res_stream = adapter.execute_update(on_line=emitted_lines.append)
    assert res_stream.success is False
    assert res_stream.exit_code == 100
    assert "apt-get update" in (res_stream.error_summary or "")
    assert any("apt-get update" in line for line in emitted_lines)
    assert stream_calls == [["apt-get", "update"]]


def test_build_deb_defines_executable_postinst_and_prerm():
    build_script = Path(__file__).resolve().parents[2] / "scripts" / "build_deb.sh"
    text = build_script.read_text(encoding="utf-8")
    assert "$PKG_DIR/DEBIAN/postinst" in text
    assert 'chmod 0755 "$PKG_DIR/DEBIAN/postinst"' in text
    assert "$PKG_DIR/DEBIAN/prerm" in text
    assert 'chmod 0755 "$PKG_DIR/DEBIAN/prerm"' in text
    assert "update-desktop-database" in text
    assert "gtk-update-icon-cache" in text
    assert "py3clean" in text


def test_release_workflow_has_deb_helper_smoke_test():
    workflow = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release.yml"
    text = workflow.read_text(encoding="utf-8")
    assert "ulum-helper" in text
    assert "repo-copy /etc/shadow /etc/apt/sources.list.d/evil.list" in text
    assert "apt-upgrade curl-" in text


def test_build_deb_lintian_compliance_metadata_and_docs():
    import re

    build_script = Path(__file__).resolve().parents[2] / "scripts" / "build_deb.sh"
    text = build_script.read_text(encoding="utf-8")

    assert "umask 022" in text
    assert "polkitd | policykit-1, pkexec" in text
    assert "policykit-1 | polkitd" not in text
    assert "psmisc" in text
    assert "Recommends: dpkg-repack" in text
    assert "levisdavid555@gmail.com" not in text
    assert 'chmod 0755 "$PKG_DIR/usr/bin/ulum"' in text
    assert "usr/share/doc/ulum/copyright" in text
    assert "usr/share/doc/ulum/changelog.gz" in text
    assert "gzip -9 -n" in text

    desc_match = re.search(r"(?m)^Description: .*\n((?: .*\n)+)", text)
    assert desc_match is not None, "Expected extended Description lines in DEBIAN/control"
    for line in desc_match.group(1).splitlines():
        assert len(line) <= 80, f"Extended description line exceeds 80 chars ({len(line)}): {line!r}"


def test_desktop_entry_has_single_main_category():
    desktop_file = Path(__file__).resolve().parents[2] / "assets" / "ulum.desktop"
    lines = desktop_file.read_text(encoding="utf-8").splitlines()
    assert "Categories=System;PackageManager;" in lines


def test_ci_and_release_workflows_are_pinned_and_gated():
    import re
    import yaml

    repo_root = Path(__file__).resolve().parents[2]
    checkout_sha = "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683"
    release_sha = "softprops/action-gh-release@da05d552573ad5aba039eaac05058a918a7bf631"
    pinned_re = re.compile(r"^[^@]+@[0-9a-f]{40}$")

    ci_path = repo_root / ".github" / "workflows" / "ci.yml"
    release_path = repo_root / ".github" / "workflows" / "release.yml"
    assert ci_path.exists(), "Expected .github/workflows/ci.yml to exist"

    ci_text = ci_path.read_text(encoding="utf-8")
    release_text = release_path.read_text(encoding="utf-8")

    ci_data = yaml.safe_load(ci_text)
    release_data = yaml.safe_load(release_text)
    assert isinstance(ci_data, dict) and "pull_request" in (ci_data.get("on") or ci_data.get(True, {}))
    assert isinstance(release_data, dict)

    assert "actions/setup-python" not in release_text
    assert checkout_sha in ci_text
    assert checkout_sha in release_text
    assert release_sha in release_text

    for wf_name, wf_data in (("ci.yml", ci_data), ("release.yml", release_data)):
        for job in wf_data.get("jobs", {}).values():
            for step in job.get("steps", []):
                uses = step.get("uses")
                if uses:
                    assert pinned_re.match(uses), f"Unpinned action in {wf_name}: {uses!r}"

    for wf_text in (ci_text, release_text):
        assert "desktop-file-validate assets/ulum.desktop" in wf_text
        assert "lintian" in wf_text
        assert "ulum-helper" in wf_text
        assert "repo-copy /etc/shadow /etc/apt/sources.list.d/evil.list" in wf_text
        assert "apt-upgrade curl-" in wf_text

    assert "xvfb-run -a" in ci_text and "pytest" in ci_text
    assert ci_text.index("./scripts/build_deb.sh") < ci_text.index("lintian --fail-on error")
    assert release_text.index("lintian --fail-on error") < release_text.index("Upload Stable Release Asset")
    assert release_text.index("desktop-file-validate assets/ulum.desktop") < release_text.index("Upload Stable Release Asset")


def test_disable_broken_entry_stages_tempfile_in_tmp_ignoring_tmpdir(tmp_path: Path, monkeypatch):
    import tempfile
    from ulum.doctor import repos as repos_mod
    from ulum.doctor.repos import AptRepoDoctor

    source_file = tmp_path / "broken.list"
    source_file.write_text("deb https://example.invalid/ubuntu noble main\n", encoding="utf-8")
    custom_tmp = tmp_path / "custom_tmp"
    custom_tmp.mkdir()
    backup_file = tmp_path / "broken.list.ulum-backup-20261225-000000"

    monkeypatch.setenv("TMPDIR", str(custom_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(os, "access", lambda _path, _mode: False)

    captured: list[tuple[list[str], bool]] = []

    def fake_run_cmd(cmd, require_root=False, **_kwargs):
        captured.append((list(cmd), require_root))
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")

    entry = {
        "file": str(source_file),
        "line_number": 1,
        "reason": "404 Not Found",
        "file_type": "list",
    }

    with patch.object(AptRepoDoctor, "create_backup", return_value=backup_file), \
         patch.object(repos_mod, "run_cmd", side_effect=fake_run_cmd):
        ok, msg = AptRepoDoctor.disable_broken_entry(entry)

    assert ok is True, msg
    assert len(captured) == 1
    cmd, require_root = captured[0]
    assert require_root is True
    assert cmd[0] == "cp" and cmd[2] == str(source_file)
    staged_path = Path(cmd[1])
    assert staged_path.parent == Path("/tmp"), f"Expected /tmp staging dir, got {staged_path}"
    assert not staged_path.exists()


