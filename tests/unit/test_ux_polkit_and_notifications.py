import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from ulum.cli.app import app
from ulum.core.models import ApplicationRecord, ExecutionResult, ScopeType, SourceType, UpdateRecord

runner = CliRunner()


def test_polkit_policy_uses_auth_admin_keep_for_active_session():
    policy_path = Path("assets/org.ulum.pkexec.policy")
    root = ET.parse(policy_path).getroot()
    defaults = root.find(".//defaults")
    assert defaults is not None
    assert defaults.findtext("allow_active") == "auth_admin_keep"
    assert defaults.findtext("allow_any") == "auth_admin"
    assert defaults.findtext("allow_inactive") == "auth_admin"


def test_schedule_service_guards_notify_send_and_reports_security_count(tmp_path, monkeypatch):
    monkeypatch.setattr("ulum.cli.app.get_user_home", lambda: tmp_path)

    class DummyProc:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr("subprocess.run", lambda cmd, **kw: DummyProc())
    res = runner.invoke(app, ["schedule", "--install"])
    assert res.exit_code == 0
    systemd_dir = tmp_path / ".config" / "systemd" / "user"
    svc = (systemd_dir / "ulum-check.service").read_text(encoding="utf-8")
    timer = (systemd_dir / "ulum-check.timer").read_text(encoding="utf-8")
    assert "Type=oneshot" in svc
    assert "ExecStart=" in svc
    assert svc.strip().endswith("background-run")
    assert "command -v" not in svc
    assert "OnCalendar=" in timer


def test_gui_drawer_error_state_auto_close_completion_popup_and_auto_notify(temp_db, monkeypatch):
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import GLib
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    try:
        with patch.object(MainWindow, "_refresh_home_async"), patch.object(
            MainWindow, "_auto_check_updates_async"
        ):
            win = MainWindow()
    except Exception as e:
        pytest.skip(f"GTK4 display not available: {e}")

    try:
        repo, _ = temp_db
        win.repo = repo
        win.orchestrator.repo = repo

        info_dialogs = []
        error_dialogs = []
        toasts = []
        notifications = []
        monkeypatch.setattr("ulum.gui.window.show_info_dialog", lambda _p, t, m: info_dialogs.append((t, m)))
        monkeypatch.setattr("ulum.gui.window.show_error_dialog", lambda _p, t, m: error_dialogs.append((t, m)))
        monkeypatch.setattr(win, "toast", lambda msg, timeout=3: toasts.append(msg))
        monkeypatch.setattr(win, "_send_desktop_notification", lambda title, body: notifications.append((title, body)))

        # Make GLib.idle_add execute inline for deterministic testing
        monkeypatch.setattr(GLib, "idle_add", lambda fn, *args: fn(*args) or 0)
        monkeypatch.setattr(GLib, "timeout_add", lambda _ms, _fn: 1)

        # 1. ExecutionResult(success=False) must finish drawer as error, keep it open, expand log
        finished_states = []
        orig_finish = win.drawer.finish
        monkeypatch.setattr(win.drawer, "finish", lambda st, label=None: finished_states.append(st) or orig_finish(st, label))

        class SyncThread:
            def __init__(self, target, daemon=True):
                self._target = target
            def start(self):
                self._target()

        monkeypatch.setattr("ulum.gui.window.threading.Thread", SyncThread)
        win.run_operation_stream(
            "Failing Task",
            lambda _on_line, _cancel: ExecutionResult(success=False, exit_code=1, error_summary="boom"),
        )
        assert finished_states[-1] == "error"
        assert win.drawer.revealer.get_reveal_child() is True
        assert win.drawer.log_expander.get_expanded() is True

        # 2. Successful stream task must auto-close the drawer
        win.run_operation_stream(
            "OK Task",
            lambda _on_line, _cancel: ExecutionResult(success=True, exit_code=0),
        )
        assert finished_states[-1] == "ok"
        assert win.drawer.revealer.get_reveal_child() is False

        # 3. Cancelled update shows calm toast, NOT an error dialog
        monkeypatch.setattr(win, "run_in_background", lambda task, done: done(task(), None))
        monkeypatch.setattr(win.orchestrator, "execute_updates", lambda **kw: [("apt", ExecutionResult(success=False, exit_code=130, error_summary="Operation cancelled by user."))])
        monkeypatch.setattr(win, "_sync_after_update", lambda r: r)
        monkeypatch.setattr("ulum.gui.window.show_update_confirm_dialog", lambda _p, **kw: kw["on_confirm_options"](False) if "on_confirm_options" in kw else kw["on_confirm"]())
        repo.save_updates([UpdateRecord(ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1"), "2")])
        win.reload_updates_data(run_home_diagnostics=False)
        win.on_update_all_clicked()
        assert error_dialogs == []
        assert any("cancel" in t.lower() for t in toasts)

        # 4. Successful update shows completion popup dialog (not just a toast)
        monkeypatch.setattr(win.orchestrator, "execute_updates", lambda **kw: [("apt", ExecutionResult(success=True, exit_code=0))])
        win.on_update_all_clicked()
        assert any("complete" in t.lower() for t, _m in info_dialogs)

        # 5. Doctor fix_repos errors must NOT toast "All APT repositories are healthy."
        toasts.clear()
        error_dialogs.clear()
        monkeypatch.setattr("ulum.gui.window.AptRepoDoctor.fix_all_broken", lambda dry_run=False: {"disabled_count": 0, "errors": ["Permission denied"]})
        monkeypatch.setattr(win, "reload_doctor_data", lambda: None)
        win.on_fix_repos_clicked()
        assert len(error_dialogs) == 1
        assert not any("healthy" in t.lower() for t in toasts)

        # 6. Auto-check on startup triggers desktop notification when fresh updates exist
        upd = UpdateRecord(ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "openssl", "openssl", "3.0"), "3.1", urgency="Security")
        monkeypatch.setattr(win.orchestrator, "check_updates_detailed", lambda refresh=False: {"updates": [upd], "is_cached": False})
        win._auto_check_updates_async()
        assert len(notifications) == 1
        assert "1" in notifications[0][1]
        assert "security" in notifications[0][1].lower()

        # 7. Settings has the background notification switch
        assert hasattr(win, "switch_schedule")
    finally:
        win.destroy()
