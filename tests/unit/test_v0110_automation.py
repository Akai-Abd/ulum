"""Unit tests for v0.11.0 automation, apt-prestage helper, and background-run CLI."""

import datetime
import json
from pathlib import Path
import subprocess
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from ulum.cli.app import app
from ulum.core.config import AutomationConfig, UlumConfig, load_config, save_config
from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command


def _make_update(source: SourceType, pkg_id: str, urgency: str = "Normal") -> UpdateRecord:
    return UpdateRecord(
        application=ApplicationRecord(
            source=source,
            source_scope=ScopeType.SYSTEM,
            package_id=pkg_id,
            display_name=pkg_id,
            installed_version="1.0",
        ),
        available_version="2.0",
        urgency=urgency,
    )


def _make_orchestrator(
    *,
    automation: AutomationConfig | None = None,
    detailed_result: dict | None = None,
    side_effect: Exception | None = None,
):
    orc = MagicMock()
    orc.config = UlumConfig(automation=automation or AutomationConfig())
    if side_effect is not None:
        orc.check_updates_detailed.side_effect = side_effect
    else:
        orc.check_updates_detailed.return_value = detailed_result or {
            "updates": [],
            "deferred_updates": [],
            "source_status": {},
            "download_summary": {"total_bytes": 0},
            "is_cached": False,
            "cache_age_seconds": 0.0,
        }
    return orc


# --- Quiet hours ---


def test_is_in_quiet_hours_midnight_wraparound():
    from ulum.core.automation import is_in_quiet_hours

    assert is_in_quiet_hours("22:00-07:00", datetime.time(22, 0)) is True
    assert is_in_quiet_hours("22:00-07:00", datetime.time(23, 59)) is True
    assert is_in_quiet_hours("22:00-07:00", datetime.time(0, 0)) is True
    assert is_in_quiet_hours("22:00-07:00", datetime.time(6, 59)) is True
    assert is_in_quiet_hours("22:00-07:00", datetime.time(7, 0)) is False
    assert is_in_quiet_hours("22:00-07:00", datetime.time(12, 0)) is False
    assert is_in_quiet_hours("22:00-07:00", datetime.time(21, 59)) is False


def test_is_in_quiet_hours_same_day_and_invalid():
    from ulum.core.automation import is_in_quiet_hours

    assert is_in_quiet_hours("13:00-17:00", datetime.time(12, 59)) is False
    assert is_in_quiet_hours("13:00-17:00", datetime.time(13, 0)) is True
    assert is_in_quiet_hours("13:00-17:00", datetime.time(16, 30)) is True
    assert is_in_quiet_hours("13:00-17:00", datetime.time(17, 0)) is False

    # Equal start and end disables quiet hours
    assert is_in_quiet_hours("08:00-08:00", datetime.time(8, 0)) is False
    # None / empty / malformed inputs return False cleanly
    assert is_in_quiet_hours(None, datetime.time(2, 0)) is False
    assert is_in_quiet_hours("", datetime.time(2, 0)) is False
    assert is_in_quiet_hours("invalid", datetime.time(2, 0)) is False
    assert is_in_quiet_hours("25:00-07:00", datetime.time(2, 0)) is False
    assert is_in_quiet_hours("22:99-07:00", datetime.time(23, 0)) is False


# --- Webhook validation & payload shaping ---


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.com/hook",
        "file:///etc/passwd",
        "ftp://example.com/hook",
        "https://localhost/hook",
        "https://127.0.0.1/hook",
        "https://[::1]/hook",
        "https://0.0.0.0/hook",
        "https://user:pass@example.com/hook",
        "https:///no-host",
        "https://example.com/hook\nX-Evil: 1",
        "",
        None,
    ],
)
def test_webhook_rejects_unsafe_urls(bad_url):
    from ulum.core.automation import is_valid_webhook_url, send_webhook

    assert is_valid_webhook_url(bad_url) is False
    if bad_url is not None:
        with patch("ulum.core.automation.urllib.request.build_opener") as mock_opener:
            assert send_webhook(bad_url, {"title": "Test", "message": "Body"}) is False
            mock_opener.assert_not_called()


def test_webhook_allows_loopback_only_with_env_override(monkeypatch):
    from ulum.core.automation import is_valid_webhook_url

    assert is_valid_webhook_url("https://127.0.0.1:8443/hook") is False
    monkeypatch.setenv("ULUM_ALLOW_LOOPBACK_WEBHOOK", "1")
    assert is_valid_webhook_url("https://127.0.0.1:8443/hook") is True
    # http:// is STILL rejected even with loopback override
    assert is_valid_webhook_url("http://127.0.0.1:8443/hook") is False


def test_webhook_payload_generic_ntfy_and_gotify():
    from ulum.core.automation import send_webhook

    captured = {}

    class _FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeOpener:
        def open(self, req, timeout=None):
            captured["url"] = req.full_url
            captured["timeout"] = timeout
            captured["method"] = req.get_method()
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["data"] = req.data
            return _FakeResp()

    summary = {
        "title": "ULUM Updates",
        "message": "2 update(s) ready (1 security).",
        "total_updates": 2,
        "security_updates": 1,
        "reboot_required": False,
        "errors": [],
    }

    with patch("ulum.core.automation.urllib.request.build_opener", return_value=_FakeOpener()):
        # Generic JSON
        assert send_webhook("https://hooks.example.com/ulum", summary) is True
        assert captured["timeout"] == 10
        assert captured["method"] == "POST"
        assert "application/json" in captured["headers"]["content-type"]
        decoded = json.loads(captured["data"].decode("utf-8"))
        assert decoded["total_updates"] == 2
        assert decoded["security_updates"] == 1

        # ntfy plain text with Title & Priority headers
        assert send_webhook("https://ntfy.sh/my-ulum-topic", summary) is True
        assert "text/plain" in captured["headers"]["content-type"]
        assert captured["headers"]["title"] == "ULUM Updates"
        assert captured["headers"]["priority"] == "high"
        assert captured["data"].decode("utf-8") == "2 update(s) ready (1 security)."

        # Gotify JSON payload shape
        assert send_webhook("https://gotify.example.com/message?token=secret123", summary) is True
        assert "application/json" in captured["headers"]["content-type"]
        gotify = json.loads(captured["data"].decode("utf-8"))
        assert gotify["title"] == "ULUM Updates"
        assert gotify["message"] == "2 update(s) ready (1 security)."
        assert gotify["priority"] == 8


def test_webhook_does_not_log_secret_token(caplog):
    from ulum.core.automation import send_webhook

    fake_opener = MagicMock()
    fake_opener.open.side_effect = OSError("boom")
    with patch("ulum.core.automation.urllib.request.build_opener", return_value=fake_opener):
        with caplog.at_level("WARNING"):
            assert send_webhook("https://gotify.example.com/message?token=SUPERSECRET", {"title": "T", "message": "M"}) is False
    assert "SUPERSECRET" not in caplog.text


@pytest.mark.parametrize(
    "redirect_target",
    [
        "http://example.com/downgraded",
        "https://127.0.0.1/internal",
        "https://localhost/internal",
    ],
)
def test_webhook_rejects_unsafe_redirects(redirect_target):
    import urllib.error
    import urllib.request
    from ulum.core.automation import _SafeWebhookRedirectHandler

    handler = _SafeWebhookRedirectHandler()
    req = urllib.request.Request("https://hooks.example.com/start", data=b"{}", method="POST")
    with pytest.raises(urllib.error.URLError, match="unsafe webhook redirect"):
        handler.redirect_request(req, None, 302, "Found", {}, redirect_target)


def test_webhook_allows_safe_https_redirect():
    import urllib.request
    from ulum.core.automation import _SafeWebhookRedirectHandler

    handler = _SafeWebhookRedirectHandler()
    req = urllib.request.Request("https://hooks.example.com/start", data=b"{}", method="POST")
    redirected = handler.redirect_request(req, None, 302, "Found", {}, "https://hooks.example.org/final")
    assert redirected is not None
    assert redirected.full_url == "https://hooks.example.org/final"


# --- Background cycle: pre-staging, quiet hours, notifications ---


def test_prestage_skipped_on_metered_connection():
    from ulum.core.automation import run_background_cycle

    orc = _make_orchestrator(
        automation=AutomationConfig(prestage_downloads=True),
        detailed_result={
            "updates": [_make_update(SourceType.APT, "curl"), _make_update(SourceType.FLATPAK, "org.test.App")],
            "source_status": {"apt": {"status": "success", "count": 1, "error": None}},
        },
    )

    with patch("ulum.core.automation.check_metered_connection", return_value={"metered": True, "source": "nmcli", "detail": "yes"}), \
         patch("ulum.core.automation.get_reboot_status", return_value={"required": False, "packages": []}), \
         patch("ulum.core.automation.run_cmd") as mock_run_cmd, \
         patch("ulum.core.automation._send_desktop_notification", return_value=True):
        summary = run_background_cycle(orc, now_time=datetime.time(12, 0))

    mock_run_cmd.assert_not_called()
    assert summary["prestaged"] == []
    assert summary["prestage_skipped_reason"] == "metered_connection"


def test_prestage_runs_apt_and_flatpak_when_unmetered():
    from ulum.core.automation import run_background_cycle

    orc = _make_orchestrator(
        automation=AutomationConfig(prestage_downloads=True),
        detailed_result={
            "updates": [
                _make_update(SourceType.APT, "curl"),
                _make_update(SourceType.FLATPAK, "org.test.App"),
                _make_update(SourceType.FWUPD, "bios-1"),
            ],
            "source_status": {"apt": {"status": "success", "count": 1, "error": None}},
        },
    )

    def _fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch("ulum.core.automation.check_metered_connection", return_value={"metered": False, "source": "nmcli", "detail": "no"}), \
         patch("ulum.core.automation.get_reboot_status", return_value={"required": False, "packages": []}), \
         patch("ulum.core.automation._has_noninteractive_root", return_value=True), \
         patch("ulum.core.automation.run_cmd", side_effect=_fake_run) as mock_run_cmd, \
         patch("ulum.core.automation._send_desktop_notification", return_value=True):
        summary = run_background_cycle(orc, now_time=datetime.time(12, 0))

    called_cmds = [call.args[0] for call in mock_run_cmd.call_args_list]
    assert ["apt-get", "dist-upgrade", "-d", "-y"] in called_cmds
    assert ["flatpak", "update", "--no-deploy", "-y"] in called_cmds
    # Never run fwupd unattended
    assert all("fwupd" not in " ".join(c) for c in called_cmds)
    assert set(summary["prestaged"]) == {"apt", "flatpak"}
    assert summary["prestage_skipped_reason"] is None


def test_prestage_skips_apt_without_noninteractive_root():
    from ulum.core.automation import run_background_cycle

    orc_apt_only = _make_orchestrator(
        automation=AutomationConfig(prestage_downloads=True),
        detailed_result={
            "updates": [_make_update(SourceType.APT, "curl")],
            "source_status": {"apt": {"status": "success", "count": 1, "error": None}},
        },
    )
    with patch("ulum.core.automation.check_metered_connection", return_value={"metered": False, "source": "nmcli", "detail": "no"}), \
         patch("ulum.core.automation.get_reboot_status", return_value={"required": False, "packages": []}), \
         patch("ulum.core.automation._has_noninteractive_root", return_value=False), \
         patch("ulum.core.automation.run_cmd") as mock_run_cmd, \
         patch("ulum.core.automation._send_desktop_notification", return_value=True):
        summary_apt = run_background_cycle(orc_apt_only, now_time=datetime.time(12, 0))

    mock_run_cmd.assert_not_called()
    assert summary_apt["prestaged"] == []
    assert summary_apt["prestage_skipped_reason"] == "privilege_required"

    # Mixed APT + Flatpak skips APT (no require_root call) but still pre-stages Flatpak
    orc_mixed = _make_orchestrator(
        automation=AutomationConfig(prestage_downloads=True),
        detailed_result={
            "updates": [_make_update(SourceType.APT, "curl"), _make_update(SourceType.FLATPAK, "org.test.App")],
            "source_status": {"apt": {"status": "success", "count": 1, "error": None}},
        },
    )
    with patch("ulum.core.automation.check_metered_connection", return_value={"metered": False, "source": "nmcli", "detail": "no"}), \
         patch("ulum.core.automation.get_reboot_status", return_value={"required": False, "packages": []}), \
         patch("ulum.core.automation._has_noninteractive_root", return_value=False), \
         patch("ulum.core.automation.run_cmd", return_value=subprocess.CompletedProcess(["flatpak"], 0, "", "")) as mock_run_cmd, \
         patch("ulum.core.automation._send_desktop_notification", return_value=True):
        summary_mixed = run_background_cycle(orc_mixed, now_time=datetime.time(12, 0))

    assert mock_run_cmd.call_count == 1
    assert mock_run_cmd.call_args.args[0] == ["flatpak", "update", "--no-deploy", "-y"]
    assert mock_run_cmd.call_args.kwargs.get("require_root") is False
    assert summary_mixed["prestaged"] == ["flatpak"]
    assert summary_mixed["prestage_skipped_reason"] is None


def test_quiet_hours_suppresses_non_security_but_security_bypasses():
    from ulum.core.automation import run_background_cycle

    orc_normal = _make_orchestrator(
        automation=AutomationConfig(quiet_hours="22:00-07:00"),
        detailed_result={
            "updates": [_make_update(SourceType.APT, "curl", urgency="Normal")],
            "source_status": {"apt": {"status": "success", "count": 1, "error": None}},
        },
    )
    orc_security = _make_orchestrator(
        automation=AutomationConfig(quiet_hours="22:00-07:00", webhook_url="https://hooks.example.com/ulum"),
        detailed_result={
            "updates": [_make_update(SourceType.APT, "openssl", urgency="Security")],
            "source_status": {"apt": {"status": "success", "count": 1, "error": None}},
        },
    )

    with patch("ulum.core.automation.check_metered_connection", return_value={"metered": False}), \
         patch("ulum.core.automation.get_reboot_status", return_value={"required": False, "packages": []}), \
         patch("ulum.core.automation._send_desktop_notification", return_value=True) as mock_notify, \
         patch("ulum.core.automation.send_webhook", return_value=True) as mock_webhook:
        s_normal = run_background_cycle(orc_normal, now_time=datetime.time(23, 30))
        assert s_normal["notified"] is False
        mock_notify.assert_not_called()

        s_sec = run_background_cycle(orc_security, now_time=datetime.time(23, 30))
        assert s_sec["notified"] is True
        assert s_sec["webhook_sent"] is True
        mock_notify.assert_called_once()
        mock_webhook.assert_called_once()
        assert "security" in mock_notify.call_args.args[1].lower()


def test_reboot_and_failed_check_notifications_emitted_even_in_quiet_hours():
    from ulum.core.automation import run_background_cycle

    # Reboot required with no updates
    orc_reboot = _make_orchestrator(
        automation=AutomationConfig(quiet_hours="22:00-07:00"),
        detailed_result={"updates": [], "source_status": {"apt": {"status": "success", "count": 0, "error": None}}},
    )
    with patch("ulum.core.automation.get_reboot_status", return_value={"required": True, "packages": ["linux-image-6.8"]}), \
         patch("ulum.core.automation._send_desktop_notification", return_value=True) as mock_notify:
        s_reboot = run_background_cycle(orc_reboot, now_time=datetime.time(2, 0))
    assert s_reboot["reboot_required"] is True
    assert s_reboot["notified"] is True
    assert "reboot" in mock_notify.call_args.args[1].lower()

    # Failed check exception
    orc_fail = _make_orchestrator(
        automation=AutomationConfig(quiet_hours="22:00-07:00"),
        side_effect=RuntimeError("network unreachable"),
    )
    with patch("ulum.core.automation.get_reboot_status", return_value={"required": False, "packages": []}), \
         patch("ulum.core.automation._send_desktop_notification", return_value=True) as mock_notify:
        s_fail = run_background_cycle(orc_fail, now_time=datetime.time(2, 0))
    assert s_fail["status"] == "error"
    assert s_fail["notified"] is True
    assert s_fail["errors"]
    assert "failed" in mock_notify.call_args.args[1].lower() or "error" in mock_notify.call_args.args[1].lower()

    # Failed adapter in source_status
    orc_partial = _make_orchestrator(
        automation=AutomationConfig(quiet_hours="22:00-07:00"),
        detailed_result={
            "updates": [],
            "source_status": {"apt": {"status": "failed", "count": 0, "error": "DNS lookup failed"}},
        },
    )
    with patch("ulum.core.automation.get_reboot_status", return_value={"required": False, "packages": []}), \
         patch("ulum.core.automation._send_desktop_notification", return_value=True) as mock_notify:
        s_partial = run_background_cycle(orc_partial, now_time=datetime.time(2, 0))
    assert s_partial["status"] == "error"
    assert s_partial["notified"] is True
    assert any("apt" in e.lower() for e in s_partial["errors"])


# --- Systemd unit rendering ---


@pytest.mark.parametrize("cadence,expected_cal", [("hourly", "hourly"), ("daily", "daily"), ("weekly", "weekly"), ("bogus", "daily")])
def test_render_systemd_units(cadence, expected_cal):
    from ulum.core.automation import render_systemd_units

    service, timer = render_systemd_units("/usr/bin/ulum", cadence)
    assert 'ExecStart="/usr/bin/ulum" background-run' in service
    assert "/bin/bash" not in service
    assert f"OnCalendar={expected_cal}" in timer
    assert "RandomizedDelaySec=15m" in timer
    assert "Persistent=true" in timer


# --- Config round-trip preserving appimage_sources ---


def test_automation_config_roundtrip_preserves_appimage_sources(tmp_path: Path):
    cfg_file = tmp_path / "config.toml"
    original = UlumConfig(
        enabled_adapters=["apt", "flatpak", "appimage"],
        excluded_packages=["apt:held-pkg"],
        appimage_sources={"Obsidian": "github:obsidianmd/obsidian-releases"},
        automation=AutomationConfig(
            cadence="weekly",
            quiet_hours="22:00-07:00",
            prestage_downloads=True,
            webhook_url="https://ntfy.sh/test-topic",
        ),
    )
    save_config(original, cfg_file)
    loaded = load_config(cfg_file)
    assert loaded.appimage_sources == {"Obsidian": "github:obsidianmd/obsidian-releases"}
    assert loaded.automation.cadence == "weekly"
    assert loaded.automation.quiet_hours == "22:00-07:00"
    assert loaded.automation.prestage_downloads is True
    assert loaded.automation.webhook_url == "https://ntfy.sh/test-topic"

    # Invalid cadence normalizes to daily
    cfg_file.write_text('[automation]\ncadence = "every-minute"\n', encoding="utf-8")
    assert load_config(cfg_file).automation.cadence == "daily"


# --- Helper allow-list ---


def test_helper_apt_prestage_allowlist():
    cmd, env, err = resolve_helper_command(["apt-prestage"])
    assert err == ""
    assert cmd == ["apt-get", "dist-upgrade", "-d", "-y"]
    assert env["DEBIAN_FRONTEND"] == "noninteractive"

    # Any extra arguments must be rejected
    bad_cmd, _, bad_err = resolve_helper_command(["apt-prestage", "curl"])
    assert bad_cmd is None
    assert bad_err

    # Native command maps to helper arg
    assert map_command_to_helper_args(["apt-get", "dist-upgrade", "-d", "-y"]) == ["apt-prestage"]
    assert map_command_to_helper_args(["apt-get", "dist-upgrade", "-d", "-y", "curl"]) is None


# --- CLI background-run & schedule ---


def test_cli_background_run_json(tmp_path, monkeypatch):
    monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "test_cli.db"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    fake_summary = {
        "status": "up_to_date",
        "total_updates": 0,
        "security_updates": 0,
        "reboot_required": False,
        "reboot_packages": [],
        "prestaged": [],
        "prestage_skipped_reason": "disabled",
        "quiet_hours_active": False,
        "notified": False,
        "webhook_sent": False,
        "errors": [],
    }
    runner = CliRunner()
    with patch("ulum.core.automation.run_background_cycle", return_value=fake_summary):
        res = runner.invoke(app, ["background-run", "--json"])
    assert res.exit_code == 0, res.stdout
    parsed = json.loads(res.stdout)
    assert parsed["status"] == "up_to_date"
