"""Tests for ULUM v0.9.0 Phase 1 foundations (Tasks 1–2)."""
import logging
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from ulum.adapters.apt import AptAdapter
from ulum.doctor.health import SystemDoctor
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command
from ulum.utils.logging import setup_logger


@pytest.fixture(autouse=True)
def _restore_ulum_logger_state():
    """Preserve global 'ulum' logger level and handlers across tests."""
    lg = logging.getLogger("ulum")
    saved_level = lg.level
    saved_handlers = list(lg.handlers)
    yield
    lg.setLevel(saved_level)
    for h in list(lg.handlers):
        if h not in saved_handlers:
            lg.removeHandler(h)
            try:
                h.close()
            except OSError:
                pass
    for h in saved_handlers:
        if h not in lg.handlers:
            lg.addHandler(h)


def test_deb_control_recommends_dpkg_repack():
    text = Path("scripts/build_deb.sh").read_text(encoding="utf-8")
    assert "Recommends: dpkg-repack" in text


def test_setup_logger_respects_config_log_level_and_debug_override(monkeypatch, tmp_path):
    monkeypatch.delenv("ULUM_DEBUG", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    lg = setup_logger(level_name="WARNING")
    assert lg.level == 30  # logging.WARNING
    lg_dbg = setup_logger(debug=True, level_name="ERROR")
    assert lg_dbg.level == 10  # logging.DEBUG
    # Resets cleanly when called again without debug
    lg_info = setup_logger(debug=False, level_name="INFO")
    assert lg_info.level == 20  # logging.INFO


def test_setup_logger_reads_load_config_and_falls_back_on_unknown(monkeypatch, tmp_path):
    monkeypatch.delenv("ULUM_DEBUG", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    mock_cfg = type("C", (), {"log_level": "ERROR"})()
    with patch("ulum.core.config.load_config", return_value=mock_cfg):
        lg = setup_logger()
    assert lg.level == logging.ERROR

    # Unknown level name falls back to INFO
    lg_bad = setup_logger(level_name="VERBOSE_BOGUS")
    assert lg_bad.level == logging.INFO

    # ULUM_DEBUG=1 overrides config and level_name
    monkeypatch.setenv("ULUM_DEBUG", "1")
    lg_env = setup_logger(level_name="ERROR")
    assert lg_env.level == logging.DEBUG


def test_doctor_version_check_passes_configured_channel():
    mock_cfg = type("C", (), {"update_channel": "nightly"})()
    with patch("ulum.doctor.health.load_config", return_value=mock_cfg), \
         patch("ulum.doctor.health.SelfUpdater.check_latest_release", return_value={"latest_version": "0.9.0", "update_available": False, "release_url": ""}) as mock_rel:
        SystemDoctor.check_version_and_updates(check_online=True)
    assert mock_rel.call_args.kwargs.get("channel") == "nightly"


def test_doctor_check_repositories_runs_live_with_pkexec():
    with patch("ulum.doctor.health.is_root", return_value=False), \
         patch("ulum.doctor.health.command_exists", side_effect=lambda b: b == "pkexec"), \
         patch("ulum.doctor.health.AptRepoDoctor.check_broken_sources", return_value=([], "")) as mock_chk:
        res = SystemDoctor.check_repositories(live_network=True)
    mock_chk.assert_called_once()
    assert res.name == "repositories"


def test_helper_allows_apt_mark_auto_and_rejects_bad_tokens():
    cmd, _env, err = resolve_helper_command(["apt-mark-auto", "libssl3", "libc6:i386"])
    assert err == "" and cmd == ["apt-mark", "auto", "libssl3", "libc6:i386"]
    assert map_command_to_helper_args(["apt-mark", "auto", "libssl3"]) == ["apt-mark-auto", "libssl3"]
    bad_cmd, _env, bad_err = resolve_helper_command(["apt-mark-auto", "--force"])
    assert bad_cmd is None and bad_err
    empty_cmd, _env, empty_err = resolve_helper_command(["apt-mark-auto"])
    assert empty_cmd is None and empty_err
    assert map_command_to_helper_args(["apt-mark", "auto"]) is None
    assert map_command_to_helper_args(["apt-mark", "auto", "--force"]) is None


def test_apt_execute_update_restores_auto_marks_only_for_previously_auto_packages():
    calls = []

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libssl3\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run):
        res = AptAdapter().execute_update(targets=["libssl3", "curl"])
    assert res.success is True
    assert ["apt-mark", "auto", "libssl3"] in calls
    assert not any(c[:2] == ["apt-mark", "auto"] and "curl" in c for c in calls)


def test_apt_execute_update_does_not_mask_upgrade_failure_with_auto_restore():
    calls = []

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libssl3\n", stderr="")
        if cmd[:2] == ["apt-get", "install"]:
            return subprocess.CompletedProcess(cmd, 100, stdout="", stderr="broken deps")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run):
        res = AptAdapter().execute_update(targets=["libssl3"])
    assert res.success is False and res.exit_code == 100
    assert not any(c[:2] == ["apt-mark", "auto"] for c in calls)


def test_apt_get_auto_installed_packages_handles_arch_and_failures():
    def fake_run_amd64(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="libssl3\nlibc6:i386\nlibfoo:amd64\nlibbar:i386\n", stderr=""
            )
        if cmd == ["dpkg", "--print-architecture"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="amd64\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run_amd64):
        matched = AptAdapter().get_auto_installed_packages(
            ["libssl3:amd64", "libssl3:i386", "libc6:i386", "libc6:amd64", "libfoo", "libbar", "curl"]
        )
    assert matched == ["libssl3:amd64", "libc6:i386", "libfoo"]

    # Unqualified native target aliases only native arch, never foreign arch (libfoo:i386)
    def fake_run_foreign_only(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libfoo:i386\nlibssl3\n", stderr="")
        if cmd == ["dpkg", "--print-architecture"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="amd64\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run_foreign_only):
        assert AptAdapter().get_auto_installed_packages(["libfoo", "libssl3:i386"]) == []

    # Qualified native target matches unqualified showauto, and vice versa
    def fake_run_native_alias(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libfoo\nlibbaz:amd64\n", stderr="")
        if cmd == ["dpkg", "--print-architecture"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="amd64\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run_native_alias):
        assert AptAdapter().get_auto_installed_packages(["libfoo:amd64", "libbaz"]) == ["libfoo:amd64", "libbaz"]

    # When dpkg --print-architecture is unavailable/fails, fall back to exact match only
    def fake_run_no_arch(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libfoo\nlibbar:amd64\nlibbaz:i386\n", stderr="")
        if cmd == ["dpkg", "--print-architecture"]:
            raise FileNotFoundError("dpkg")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run_no_arch):
        assert AptAdapter().get_auto_installed_packages(["libfoo", "libfoo:amd64", "libbar", "libbaz"]) == ["libfoo"]

    with patch("ulum.adapters.apt.run_cmd", side_effect=FileNotFoundError("apt-mark")):
        assert AptAdapter().get_auto_installed_packages(["libssl3"]) == []


def test_apt_execute_update_does_not_fail_if_auto_restore_fails():
    def fake_run(cmd, **_kw):
        if cmd == ["apt-mark", "showauto"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="libssl3\n", stderr="")
        if cmd[:2] == ["apt-mark", "auto"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="apt-mark error")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run):
        res = AptAdapter().execute_update(targets=["libssl3"])
    assert res.success is True and res.exit_code == 0
