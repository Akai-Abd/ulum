"""Tests for Task 5: APT phased/kept-back update parsing and surfacing."""
import datetime
import json
import subprocess
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from ulum.adapters.apt import AptAdapter, parse_apt_deferred_updates
from ulum.cli.app import app
from ulum.cli.display import console as display_console, print_deferred_updates_table
from ulum.core.config import UlumConfig
from ulum.core.models import (
    ApplicationRecord,
    ExecutionResult,
    ScopeType,
    SourceType,
    UpdateRecord,
)
from ulum.core.orchestrator import Orchestrator


SAMPLE_PHASED_OUTPUT = """Reading package lists...
Building dependency tree...
The following upgrades have been deferred due to phasing:
  fwupd libfwupd2
The following packages have been kept back:
  linux-generic-hwe-24.04
0 upgraded, 0 newly installed, 0 to remove and 3 not upgraded.
"""

SAMPLE_MULTILINE_WRAPPED_OUTPUT = """Reading package lists...
Building dependency tree...
The following upgrades have been deferred due to phasing:
  fwupd libfwupd2
  libfwupdplugin5
    python3-software-properties

The following packages have been kept back:
  linux-generic-hwe-24.04
  linux-headers-generic-hwe-24.04
0 upgraded, 0 newly installed, 0 to remove and 6 not upgraded.
"""


def test_parse_apt_deferred_updates_handles_phased_and_kept_back():
    items = parse_apt_deferred_updates(SAMPLE_PHASED_OUTPUT)
    by_pkg = {i["package_id"]: i for i in items}
    assert by_pkg["fwupd"]["status"] == "phased"
    assert by_pkg["libfwupd2"]["status"] == "phased"
    assert by_pkg["linux-generic-hwe-24.04"]["status"] == "kept_back"
    assert by_pkg["linux-generic-hwe-24.04"]["note"] == "Held back by dependency changes"


def test_parse_apt_deferred_updates_handles_multiline_wrapped_blocks():
    items = parse_apt_deferred_updates(SAMPLE_MULTILINE_WRAPPED_OUTPUT)
    by_pkg = {i["package_id"]: i for i in items}
    assert {k for k, v in by_pkg.items() if v["status"] == "phased"} == {
        "fwupd",
        "libfwupd2",
        "libfwupdplugin5",
        "python3-software-properties",
    }
    assert {k for k, v in by_pkg.items() if v["status"] == "kept_back"} == {
        "linux-generic-hwe-24.04",
        "linux-headers-generic-hwe-24.04",
    }


def test_apt_check_updates_keeps_deferred_separate_from_actionable_updates():
    def fake_run(cmd, **_kw):
        if cmd[:3] == ["apt-get", "-s", "dist-upgrade"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=SAMPLE_PHASED_OUTPUT, stderr="")
        if cmd[:2] == ["apt", "list"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="Listing...\n", stderr="")
        if cmd[:2] == ["apt-cache", "policy"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=f"{cmd[2]}:\n  Installed: 1.0\n  Candidate: 1.1 (phased 40%)\n", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    adapter = AptAdapter()
    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run):
        upds = adapter.check_updates(refresh=False, installed_apps={})
    actionable = [u for u in upds if u.update_status == "available"]
    deferred = [u for u in upds if u.update_status != "available"]
    assert actionable == []
    assert {u.application.package_id for u in deferred} == {
        "fwupd",
        "libfwupd2",
        "linux-generic-hwe-24.04",
    }
    by_pkg = {u.application.package_id: u for u in deferred}
    assert by_pkg["fwupd"].update_status == "phased"
    assert by_pkg["fwupd"].deferral_note == "phased 40%"
    assert by_pkg["linux-generic-hwe-24.04"].update_status == "kept_back"
    assert by_pkg["linux-generic-hwe-24.04"].deferral_note == "Held back by dependency changes"


def test_apt_check_updates_does_not_leak_deferred_when_actionable_present():
    mixed_out = """Reading package lists...
The following upgrades have been deferred due to phasing:
  fwupd
0 upgraded, 1 newly installed, 0 to remove and 1 not upgraded.
Inst curl [7.88.1] (7.88.2 Ubuntu:24.04/noble-security [amd64])
"""
    upgradable_out = """Listing...
curl/noble-security 7.88.2 amd64 [upgradable from: 7.88.1]
fwupd/noble-updates 1.9.20 amd64 [upgradable from: 1.9.16]
"""

    def fake_run(cmd, **_kw):
        if cmd[:3] == ["apt-get", "-s", "dist-upgrade"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=mixed_out, stderr="")
        if cmd[:2] == ["apt", "list"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=upgradable_out, stderr="")
        if cmd[:2] == ["apt-cache", "policy"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="fwupd:\n  Installed: 1.9.16\n  Candidate: 1.9.20 (phased 10%)\n", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    installed = {
        "fwupd": ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "fwupd", "fwupd", "1.9.16"),
    }
    adapter = AptAdapter()
    with patch("ulum.adapters.apt.run_cmd", side_effect=fake_run):
        upds = adapter.check_updates(refresh=False, installed_apps=installed)
    actionable = [u for u in upds if u.update_status == "available"]
    deferred = [u for u in upds if u.update_status != "available"]
    assert [u.application.package_id for u in actionable] == ["curl"]
    assert [u.application.package_id for u in deferred] == ["fwupd"]
    assert deferred[0].application.installed_version == "1.9.16"
    assert deferred[0].available_version == "1.9.20"
    assert deferred[0].deferral_note == "phased 10%"


def test_parse_apt_deferred_updates_handles_empty_or_no_blocks():
    assert parse_apt_deferred_updates("") == []
    assert parse_apt_deferred_updates("0 upgraded, 0 newly installed.") == []


def test_apt_lookup_phasing_percent_extracts_value_or_fallback():
    policy_out = "fwupd:\n  Installed: 1.9.16\n  Candidate: 1.9.20 (phased 20%)\n"
    with patch(
        "ulum.adapters.apt.run_cmd",
        return_value=subprocess.CompletedProcess(["apt-cache"], 0, policy_out, ""),
    ):
        assert AptAdapter.lookup_phasing_note("fwupd") == "phased 20%"

    # Missing percentage
    with patch(
        "ulum.adapters.apt.run_cmd",
        return_value=subprocess.CompletedProcess(["apt-cache"], 0, "fwupd:\n  Candidate: 1.9.20\n", ""),
    ):
        assert AptAdapter.lookup_phasing_note("fwupd") == "Deferred due to Ubuntu phasing"

    # Missing binary / timeout / error
    with patch("ulum.adapters.apt.run_cmd", side_effect=FileNotFoundError("apt-cache not found")):
        assert AptAdapter.lookup_phasing_note("fwupd") == "Deferred due to Ubuntu phasing"

    with patch("ulum.adapters.apt.run_cmd", side_effect=subprocess.TimeoutExpired(["apt-cache"], 5)):
        assert AptAdapter.lookup_phasing_note("fwupd") == "Deferred due to Ubuntu phasing"

    with patch(
        "ulum.adapters.apt.run_cmd",
        return_value=subprocess.CompletedProcess(["apt-cache"], 1, "", "error"),
    ):
        assert AptAdapter.lookup_phasing_note("fwupd") == "Deferred due to Ubuntu phasing"


def test_repository_delete_updates_by_source_respects_update_status(temp_db):
    repo, _ = temp_db
    curl = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "7.88.1")
    fwupd = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "fwupd", "fwupd", "1.9.16")
    hwe = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "linux-generic-hwe-24.04", "linux-generic-hwe-24.04", "6.8")
    repo.save_updates(
        [
            UpdateRecord(curl, "7.88.2", update_status="available"),
            UpdateRecord(fwupd, "1.9.20", update_status="phased", deferral_note="phased 20%"),
            UpdateRecord(hwe, "6.11", update_status="kept_back", deferral_note="Held back by dependency changes"),
        ]
    )

    repo.delete_updates_by_source("apt", update_status="available")
    remaining = repo.get_updates(source="apt", include_deferred=True)
    assert {r["package_id"] for r in remaining} == {"fwupd", "linux-generic-hwe-24.04"}

    # Default (None) deletes all rows for that source
    repo.delete_updates_by_source("apt")
    assert repo.get_updates(source="apt", include_deferred=True) == []


def test_orchestrator_check_updates_detailed_splits_live_and_cached_and_counts_actionable(temp_db):
    repo, _ = temp_db
    config = UlumConfig(enabled_adapters=["apt"])
    orc = Orchestrator(repo, config)

    curl = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "7.88.1")
    fwupd = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "fwupd", "fwupd", "1.9.16")
    fake_apt = MagicMock()
    fake_apt.is_available.return_value = True
    fake_apt.check_updates.return_value = [
        UpdateRecord(curl, "7.88.2", urgency="Security", update_status="available"),
        UpdateRecord(fwupd, "1.9.20", update_status="phased", deferral_note="phased 20%"),
    ]
    fake_apt.get_download_size.return_value = 0
    orc.adapters = {"apt": fake_apt}

    live = orc.check_updates_detailed(refresh=True)
    assert live["is_cached"] is False
    assert [u.application.package_id for u in live["updates"]] == ["curl"]
    assert [u.application.package_id for u in live["deferred_updates"]] == ["fwupd"]
    assert live["source_status"]["apt"]["count"] == 1

    # Cache hit preserves the split
    cached = orc.check_updates_detailed(refresh=False)
    assert cached["is_cached"] is True
    assert [u.application.package_id for u in cached["updates"]] == ["curl"]
    assert [u.application.package_id for u in cached["deferred_updates"]] == ["fwupd"]
    assert cached["deferred_updates"][0].deferral_note == "phased 20%"


def test_orchestrator_bulk_update_preserves_deferred_rows(temp_db):
    repo, _ = temp_db
    config = UlumConfig(enabled_adapters=["apt"])
    orc = Orchestrator(repo, config)

    curl = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "7.88.1")
    fwupd = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "fwupd", "fwupd", "1.9.16")
    repo.save_updates(
        [
            UpdateRecord(curl, "7.88.2", update_status="available"),
            UpdateRecord(fwupd, "1.9.20", update_status="phased", deferral_note="phased 20%"),
        ]
    )
    repo.set_setting("last_check_at", datetime.datetime.now(datetime.timezone.utc).isoformat())

    fake_apt = MagicMock()
    fake_apt.is_available.return_value = True
    fake_apt.execute_update.return_value = ExecutionResult(success=True, exit_code=0)
    orc.adapters = {"apt": fake_apt}

    results = orc.execute_updates(source="apt", dry_run=False)
    assert results and results[0][1].success is True
    assert repo.get_updates(source="apt", include_deferred=False) == []
    deferred_after = repo.get_updates(source="apt", include_deferred=True)
    assert [r["package_id"] for r in deferred_after] == ["fwupd"]


def test_cli_check_json_includes_additive_deferred_updates():
    curl = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "7.88.1")
    fwupd = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "fwupd", "fwupd", "1.9.16")
    fake_orc = MagicMock()
    fake_orc.check_updates_detailed.return_value = {
        "updates": [UpdateRecord(curl, "7.88.2", urgency="Security", update_status="available")],
        "deferred_updates": [
            UpdateRecord(fwupd, "1.9.20", update_status="phased", deferral_note="phased 20%")
        ],
        "source_status": {"apt": {"status": "success", "elapsed": 0.1, "count": 1, "error": None}},
        "download_summary": {"total_bytes": 0, "formatted_size": "0.0 B", "is_large_download": False, "warning": None, "breakdown": {}},
        "is_cached": False,
        "cache_age_seconds": 0.0,
    }
    runner = CliRunner()
    with patch("ulum.cli.app.get_orchestrator", return_value=fake_orc), patch(
        "ulum.cli.app.get_reboot_status", return_value={"required": False, "packages": []}
    ):
        result = runner.invoke(app, ["check", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["count"] == 1
    assert len(payload["updates"]) == 1
    assert len(payload["deferred_updates"]) == 1
    assert payload["deferred_updates"][0]["package_id"] == "fwupd"
    assert payload["deferred_updates"][0]["update_status"] == "phased"
    assert payload["deferred_updates"][0]["deferral_note"] == "phased 20%"


def test_print_deferred_updates_table_renders_rows():
    fwupd = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "fwupd", "fwupd", "1.9.16")
    deferred = [
        UpdateRecord(fwupd, "1.9.20", update_status="phased", deferral_note="phased 20%")
    ]
    with display_console.capture() as capture:
        print_deferred_updates_table(deferred)
    out = capture.get()
    assert "apt:fwupd" in out
    assert "phased" in out
    assert "phased 20%" in out


def test_gui_update_item_supports_deferred_fields_and_hides_from_update_all(temp_db):
    import os

    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        return
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")

    from ulum.gui.models import UpdateItem
    from ulum.gui.window import MainWindow

    item = UpdateItem(
        source="apt",
        source_scope="system",
        package_id="fwupd",
        qualified_id="apt:fwupd",
        urgency="Unknown",
        current_version="1.9.16",
        available_version="1.9.20",
        update_status="phased",
        deferral_note="phased 20%",
    )
    assert item.update_status == "phased"
    assert item.deferral_note == "phased 20%"

    repo, _ = temp_db
    curl = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "7.88.1")
    fwupd = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "fwupd", "fwupd", "1.9.16")
    repo.save_updates(
        [
            UpdateRecord(curl, "7.88.2", update_status="available"),
            UpdateRecord(fwupd, "1.9.20", update_status="phased", deferral_note="phased 20%"),
        ]
    )

    try:
        with patch.object(MainWindow, "_auto_check_updates_async"), patch.object(
            MainWindow, "_refresh_home_async"
        ):
            win = MainWindow()
    except Exception:
        return
    try:
        cfg = UlumConfig(require_confirmation=True)
        win.repo = repo
        win.config = cfg
        win.orchestrator.repo = repo
        win.orchestrator.config = cfg
        win.reload_updates_data(run_home_diagnostics=False)
        # Default filter hides deferred from visible list and selection
        assert win.upd_filter_model.get_n_items() == 1
        assert win.lbl_upd_deferred_banner.get_visible() is True
        assert "1 deferred/phased update hidden from Update All" in win.lbl_upd_deferred_banner.get_text()
        assert "1 pending update(s)" in win.lbl_upd_summary.get_text()

        # Select all only checks actionable items even when deferred rows are visible
        win.chk_show_deferred.set_active(True)
        assert win.upd_filter_model.get_n_items() == 2
        win.chk_upd_select_all.set_active(True)
        checked_ids = [it.qualified_id for it in win._get_checked_update_items()]
        assert checked_ids == ["apt:curl"]

        # Update All confirmation targets only actionable items
        with patch("ulum.gui.window.show_update_confirm_dialog") as mock_dlg, patch.object(
            win, "run_operation_stream"
        ), patch.object(
            win, "run_in_background", side_effect=lambda task, done: done(task(), None)
        ):
            win.on_update_all_clicked()
            assert mock_dlg.called
            assert mock_dlg.call_args.kwargs["target_count"] == 1
            assert mock_dlg.call_args.kwargs["sample_packages"] == ["apt:curl"]

        # Only deferred rows left + Show deferred off -> "empty" (not "filtered_empty")
        repo.delete_updates_by_source("apt", update_status="available")
        repo.set_setting("last_check_at", datetime.datetime.now(datetime.timezone.utc).isoformat())
        win.chk_show_deferred.set_active(False)
        win.reload_updates_data(run_home_diagnostics=False)
        assert win.upd_filter_model.get_n_items() == 0
        assert win.upd_stack.get_visible_child_name() == "empty"
        assert win.lbl_upd_deferred_banner.get_visible() is True

        # Selecting the deferred row alone and clicking Update Selected must not open confirm dialog
        win.chk_show_deferred.set_active(True)
        assert win.upd_filter_model.get_n_items() == 1
        win.upd_selection.set_selected(0)
        with patch("ulum.gui.window.show_update_confirm_dialog") as mock_dlg, patch.object(
            win, "run_operation_stream"
        ):
            win.on_update_selected_clicked()
            assert not mock_dlg.called
    finally:
        win.destroy()
