"""Tests for ULUM v0.9.0 Phase 1 foundations (Task 1)."""
import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from ulum.doctor.health import SystemDoctor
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
