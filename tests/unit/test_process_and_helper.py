import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command
from ulum.utils.process import run_cmd_stream
from ulum.utils.self_update import SelfUpdater


def test_run_cmd_stream_collects_lines_and_exit_code():
    seen = []
    res = run_cmd_stream(
        [sys.executable, "-c", "print('line1'); print('line2', flush=True)"],
        on_line=seen.append,
    )
    assert res.returncode == 0
    assert seen == ["line1", "line2"]
    assert "line1" in res.stdout and "line2" in res.stdout


def test_run_cmd_stream_cancel_stops_process():
    cancel = threading.Event()
    seen = []

    def on_line(line: str):
        seen.append(line)
        cancel.set()

    res = run_cmd_stream(
        [sys.executable, "-c", "import time; print('started', flush=True); time.sleep(30)"],
        on_line=on_line,
        cancel_event=cancel,
        timeout=10,
    )
    assert res.returncode == 130
    assert "cancelled" in res.stderr.lower()
    assert seen == ["started"]


def test_run_cmd_stream_timeout():
    with pytest.raises(subprocess.TimeoutExpired):
        run_cmd_stream(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            timeout=0.3,
        )


def test_helper_resolve_allowlist_and_rejections(tmp_path: Path):
    cmd, env, err = resolve_helper_command(["apt-upgrade", "curl"])
    assert err == ""
    assert cmd[:4] == ["apt-get", "install", "-y", "-o"]
    assert cmd[-1] == "curl"
    assert env["DEBIAN_FRONTEND"] == "noninteractive"

    # Reject unknown actions, flag injection, non-kernel packages in kernel-purge
    assert resolve_helper_command(["rm", "-rf", "/"])[0] is None
    assert resolve_helper_command(["apt-upgrade", "--eval=bad"])[0] is None
    assert resolve_helper_command(["apt-remove", "-y"])[0] is None
    assert resolve_helper_command(["kernel-purge", "curl"])[0] is None
    assert resolve_helper_command(["kernel-purge", "linux-image-6.8.0-50-generic"])[0] == [
        "apt-get", "purge", "-y", "linux-image-6.8.0-50-generic"
    ]

    # Valid .deb passes dpkg-deb Package=ulum check; symlinked .deb is rejected
    pkg_dir = tmp_path / "pkg_ulum"
    (pkg_dir / "DEBIAN").mkdir(parents=True)
    (pkg_dir / "usr" / "share" / "ulum").mkdir(parents=True)
    (pkg_dir / "DEBIAN" / "control").write_text(
        "Package: ulum\nVersion: 0.4.4\nSection: admin\nPriority: optional\n"
        "Architecture: all\nMaintainer: Test <test@example.com>\nDescription: Test\n",
        encoding="utf-8",
    )
    (pkg_dir / "usr" / "share" / "ulum" / "pad.bin").write_bytes(os.urandom(2048))
    fake_deb = tmp_path / "ulum_0.4.4_all.deb"
    build = subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(pkg_dir), str(fake_deb)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    cmd_deb, _, err_deb = resolve_helper_command(["deb-install", "--allow-downgrades", str(fake_deb)])
    assert err_deb == "" and "--allow-downgrades" in cmd_deb

    link_deb = tmp_path / "link.deb"
    os.symlink(fake_deb, link_deb)
    assert resolve_helper_command(["deb-install", str(link_deb)])[0] is None

    # Mapping native commands -> helper args
    assert map_command_to_helper_args(["apt-get", "update"]) == ["apt-update"]
    assert map_command_to_helper_args(["dpkg", "--configure", "-a"]) == ["dpkg-configure"]
    assert map_command_to_helper_args(["apt-get", "purge", "-y", "linux-image-6.8.0-49-generic"]) == [
        "kernel-purge", "linux-image-6.8.0-49-generic"
    ]
    assert map_command_to_helper_args(["flatpak", "update", "-y", "--noninteractive", "--system", "org.test.App"]) == [
        "flatpak-system-update", "org.test.App"
    ]
    assert map_command_to_helper_args(["bash", "-c", "id"]) is None


def test_map_apt_install_vs_upgrade_and_trailing_newline_rejection():
    from ulum.utils.helper import _validate_apt_upgrade_tokens

    # Plain install routes to apt-install (no injected Dpkg::Options)
    assert map_command_to_helper_args(["apt-get", "install", "-y", "curl"]) == ["apt-install", "curl"]
    assert map_command_to_helper_args(["apt-get", "install", "-y", "curl", "git"]) == [
        "apt-install", "curl", "git"
    ]
    assert map_command_to_helper_args(["apt-get", "install", "-y", "curl\n"]) is None
    assert map_command_to_helper_args(["apt-get", "install", "-y", "../evil"]) is None

    # Upgrade invocations keep routing to apt-upgrade
    assert map_command_to_helper_args(
        [
            "apt-get",
            "install",
            "-y",
            "-o",
            "Dpkg::Options::=--force-confdef",
            "-o",
            "Dpkg::Options::=--force-confold",
            "curl",
        ]
    ) == ["apt-upgrade", "curl"]
    assert map_command_to_helper_args(["apt-get", "install", "-y", "--only-upgrade", "curl"]) == [
        "apt-upgrade", "curl"
    ]
    assert map_command_to_helper_args(
        ["apt-get", "install", "-y", "-oDpkg::Options::=--force-confold", "curl"]
    ) == ["apt-upgrade", "curl"]

    # _validate_apt_upgrade_tokens uses fullmatch (rejects trailing newline)
    ok, err = _validate_apt_upgrade_tokens(["curl\n"])
    assert ok is False and err
    assert resolve_helper_command(["apt-upgrade", "curl\n"])[0] is None
    assert map_command_to_helper_args(
        ["apt-get", "install", "-y", "--only-upgrade", "curl\n"]
    ) is None


def test_self_updater_rollback_archive_and_validation(tmp_path: Path):
    rb_dir = tmp_path / "rollback"
    rb_dir.mkdir()

    # Reject symlink & outside path
    outside = tmp_path / "ulum_0.4.0_all.deb"
    outside.write_bytes(b"x" * 1500)
    assert not SelfUpdater.rollback_to_package(outside, rollback_dir=rb_dir).success

    link = rb_dir / "ulum_0.4.1_all.deb"
    os.symlink(outside, link)
    assert not SelfUpdater.rollback_to_package(link, rollback_dir=rb_dir).success

    # Valid rollback archive calls apt-get --allow-downgrades
    archived = rb_dir / "ulum_0.4.3_all.deb"
    archived.write_bytes(b"x" * 1500)
    with patch("ulum.utils.self_update.run_cmd", return_value=subprocess.CompletedProcess(["apt-get"], 0, "ok", "")) as m:
        res = SelfUpdater.rollback_to_package(archived, rollback_dir=rb_dir)
        assert res.success is True
        called_cmd = m.call_args[0][0]
        assert "--allow-downgrades" in called_cmd
        assert str(archived.resolve()) in called_cmd

    # Archive prunes older files beyond MAX_ROLLBACK_ARCHIVES (3)
    for i, ver in enumerate(("0.4.0", "0.4.1", "0.4.2")):
        p = rb_dir / f"ulum_{ver}_all.deb"
        p.write_bytes(b"x" * 1200)
        os.utime(p, (1000 + i, 1000 + i))

    def fake_repack(cmd, cwd=None, **kw):
        (Path(cwd) / "ulum_0.4.4_all.deb").write_bytes(b"y" * 1500)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch("ulum.utils.self_update.shutil.which", return_value="/usr/bin/dpkg-repack"), \
         patch("ulum.utils.self_update.run_cmd", return_value=subprocess.CompletedProcess(["dpkg-query"], 0, "install ok installed", "")), \
         patch("subprocess.run", side_effect=fake_repack):
        saved = SelfUpdater.archive_current_package(rollback_dir=rb_dir, current_version="0.4.4")
        assert saved is not None and saved.exists()
        assert len(SelfUpdater.list_rollback_packages(rb_dir)) == 3
