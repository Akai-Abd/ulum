"""View 6: Settings & About view builder."""
from pathlib import Path
import platform
import threading
from typing import TYPE_CHECKING, Dict, List

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from ulum import __version__
from ulum.core.automation import _QUIET_HOURS_RE, is_valid_webhook_url
from ulum.core.config import (
    AutomationConfig,
    ConfigCorruptError,
    VALID_AUTOMATION_CADENCES,
    save_config,
)
from ulum.core.manifest import build_manifest, format_manifest, redact_manifest
from ulum.core.system import get_system_info
from ulum.db.database import get_db_path
from ulum.db.migrations import CURRENT_SCHEMA_VERSION
from ulum.gui.dialogs import show_error_dialog
from ulum.gui.widgets import ADAPTER_DESCRIPTIONS, _make_action_bar, _make_button
from ulum.utils.fs import atomic_write_text

if TYPE_CHECKING:
    from ulum.gui.window import MainWindow

_CADENCE_LABELS = [c.capitalize() for c in VALID_AUTOMATION_CADENCES]


def _is_valid_quiet_hours(value: str) -> bool:
    """Return True if value is a valid non-empty HH:MM-HH:MM window with distinct bounds."""
    match = _QUIET_HOURS_RE.match(value)
    if not match:
        return False
    sh, sm, eh, em = (int(g) for g in match.groups())
    if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
        return False
    return (sh, sm) != (eh, em)


def _get_automation_config(win: "MainWindow") -> AutomationConfig:
    auto_cfg = getattr(win.config, "automation", None)
    if not isinstance(auto_cfg, AutomationConfig):
        auto_cfg = AutomationConfig()
        win.config.automation = auto_cfg
    return auto_cfg


def _save_automation_config(win: "MainWindow", toast_msg: str) -> bool:
    try:
        save_config(win.config)
        win.toast(toast_msg)
        return True
    except ConfigCorruptError as e:
        show_error_dialog(win, "Config Save Error", str(e))
        return False
    except Exception as e:
        show_error_dialog(win, "Config Save Error", str(e))
        return False


def _set_entry_error(entry_row: Adw.EntryRow, warning_row: Adw.ActionRow, message: str | None) -> None:
    if message:
        entry_row.add_css_class("error")
        warning_row.set_subtitle(message)
        warning_row.set_visible(True)
    else:
        entry_row.remove_css_class("error")
        warning_row.set_subtitle("")
        warning_row.set_visible(False)


def _build_automation_group(win: "MainWindow") -> Adw.PreferencesGroup:
    auto_cfg = _get_automation_config(win)
    group = Adw.PreferencesGroup(
        title="Automation",
        description="Configure background check cadence, download pre-staging, quiet hours, and HTTPS webhooks.",
    )
    win.automation_group = group
    win._suppress_automation_saves = True

    cadence_val = (auto_cfg.cadence or "daily").strip().lower()
    cadence_idx = (
        VALID_AUTOMATION_CADENCES.index(cadence_val)
        if cadence_val in VALID_AUTOMATION_CADENCES
        else VALID_AUTOMATION_CADENCES.index("daily")
    )
    win.automation_cadence_row = Adw.ComboRow(
        use_markup=False,
        title="Check Cadence",
        subtitle="How often background checks run (used by ulum-check.timer)",
        model=Gtk.StringList.new(_CADENCE_LABELS),
    )
    win.automation_cadence_row.set_selected(cadence_idx)

    def _on_cadence_changed(combo_row: Adw.ComboRow, _param) -> None:
        if getattr(win, "_suppress_automation_saves", False):
            return
        cfg = _get_automation_config(win)
        prev_cadence = cfg.cadence
        selected_idx = int(combo_row.get_selected())
        new_cadence = (
            VALID_AUTOMATION_CADENCES[selected_idx]
            if 0 <= selected_idx < len(VALID_AUTOMATION_CADENCES)
            else "daily"
        )
        # Guard against deferred GObject notify::selected emitted after a revert.
        if new_cadence == prev_cadence:
            return
        cfg.cadence = new_cadence
        if not _save_automation_config(win, f"Automation cadence set to {new_cadence}."):
            cfg.cadence = prev_cadence
            prev_idx = (
                VALID_AUTOMATION_CADENCES.index(prev_cadence)
                if prev_cadence in VALID_AUTOMATION_CADENCES
                else VALID_AUTOMATION_CADENCES.index("daily")
            )
            win._suppress_automation_saves = True
            combo_row.set_selected(prev_idx)
            win._suppress_automation_saves = False
        elif hasattr(win, "switch_schedule") and win.switch_schedule.get_active():
            # Re-render and reload ulum-check.timer so active cadence changes take effect immediately.
            import shutil
            import subprocess
            ulum_bin = shutil.which("ulum") or f"{Path.home()}/.local/bin/ulum"

            def _sync_timer():
                return subprocess.run(
                    [ulum_bin, "schedule", "--install"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )

            def _sync_done(res, error):
                if error or (res and res.returncode != 0):
                    detail = str(error) if error else ((res.stderr or res.stdout or "Failed reloading timer").strip())
                    show_error_dialog(win, "Background Timer Sync Error", detail)

            win.run_in_background(_sync_timer, _sync_done)

    win.automation_cadence_row.connect("notify::selected", _on_cadence_changed)
    group.add(win.automation_cadence_row)

    win.automation_prestage_row = Adw.SwitchRow(
        use_markup=False,
        title="Pre-stage Downloads",
        subtitle="Download updates in the background; skips metered connections and never installs unattended",
    )
    win.automation_prestage_row.set_active(bool(auto_cfg.prestage_downloads))

    def _on_prestage_toggled(switch_row: Adw.SwitchRow, _param) -> None:
        if getattr(win, "_suppress_automation_saves", False):
            return
        cfg = _get_automation_config(win)
        prev_val = bool(cfg.prestage_downloads)
        new_val = bool(switch_row.get_active())
        if new_val == prev_val:
            return
        cfg.prestage_downloads = new_val
        state_label = "enabled" if new_val else "disabled"
        if not _save_automation_config(win, f"Download pre-staging {state_label}."):
            cfg.prestage_downloads = prev_val
            win._suppress_automation_saves = True
            switch_row.set_active(prev_val)
            win._suppress_automation_saves = False

    win.automation_prestage_row.connect("notify::active", _on_prestage_toggled)
    group.add(win.automation_prestage_row)

    win.quiet_hours_entry_row = Adw.EntryRow(
        use_markup=False,
        title="Quiet Hours (HH:MM-HH:MM, optional)",
    )
    win.quiet_hours_entry_row.set_show_apply_button(True)
    win.quiet_hours_entry_row.set_text(auto_cfg.quiet_hours or "")
    win.quiet_hours_warning_row = Adw.ActionRow(
        use_markup=False,
        title="Invalid quiet hours",
        subtitle="",
    )
    win.quiet_hours_warning_row.set_visible(False)

    def _on_quiet_hours_changed(entry_row: Adw.EntryRow) -> None:
        raw = entry_row.get_text().strip()
        if not raw or _is_valid_quiet_hours(raw):
            _set_entry_error(entry_row, win.quiet_hours_warning_row, None)

    def _on_quiet_hours_apply(entry_row: Adw.EntryRow) -> None:
        raw = entry_row.get_text().strip()
        if raw and not _is_valid_quiet_hours(raw):
            _set_entry_error(
                entry_row,
                win.quiet_hours_warning_row,
                "Use HH:MM-HH:MM with distinct 24-hour times (e.g. 22:00-07:00), or leave empty to disable.",
            )
            return
        _set_entry_error(entry_row, win.quiet_hours_warning_row, None)
        cfg = _get_automation_config(win)
        prev_val = cfg.quiet_hours
        cfg.quiet_hours = raw or None
        msg = f"Quiet hours set to {raw}." if raw else "Quiet hours disabled."
        if not _save_automation_config(win, msg):
            cfg.quiet_hours = prev_val

    win.quiet_hours_entry_row.connect("changed", _on_quiet_hours_changed)
    win.quiet_hours_entry_row.connect("apply", _on_quiet_hours_apply)
    group.add(win.quiet_hours_entry_row)
    group.add(win.quiet_hours_warning_row)

    if auto_cfg.quiet_hours and not _is_valid_quiet_hours(auto_cfg.quiet_hours.strip()):
        _set_entry_error(
            win.quiet_hours_entry_row,
            win.quiet_hours_warning_row,
            "Use HH:MM-HH:MM with distinct 24-hour times (e.g. 22:00-07:00), or leave empty to disable.",
        )

    win.webhook_entry_row = Adw.EntryRow(
        use_markup=False,
        title="Webhook URL (HTTPS only, optional)",
    )
    win.webhook_entry_row.set_show_apply_button(True)
    win.webhook_entry_row.set_text(auto_cfg.webhook_url or "")
    win.webhook_warning_row = Adw.ActionRow(
        use_markup=False,
        title="Invalid webhook URL",
        subtitle="",
    )
    win.webhook_warning_row.set_visible(False)

    def _on_webhook_changed(entry_row: Adw.EntryRow) -> None:
        raw = entry_row.get_text().strip()
        if not raw or is_valid_webhook_url(raw):
            _set_entry_error(entry_row, win.webhook_warning_row, None)

    def _on_webhook_apply(entry_row: Adw.EntryRow) -> None:
        raw = entry_row.get_text().strip()
        if raw and not is_valid_webhook_url(raw):
            _set_entry_error(
                entry_row,
                win.webhook_warning_row,
                "Webhook URL must use https:// with a non-loopback host and no embedded credentials.",
            )
            return
        _set_entry_error(entry_row, win.webhook_warning_row, None)
        cfg = _get_automation_config(win)
        prev_val = cfg.webhook_url
        cfg.webhook_url = raw or None
        msg = "Webhook URL saved." if raw else "Webhook URL cleared."
        if not _save_automation_config(win, msg):
            cfg.webhook_url = prev_val

    win.webhook_entry_row.connect("changed", _on_webhook_changed)
    win.webhook_entry_row.connect("apply", _on_webhook_apply)
    group.add(win.webhook_entry_row)
    group.add(win.webhook_warning_row)

    if auto_cfg.webhook_url and not is_valid_webhook_url(auto_cfg.webhook_url.strip()):
        _set_entry_error(
            win.webhook_entry_row,
            win.webhook_warning_row,
            "Webhook URL must use https:// with a non-loopback host and no embedded credentials.",
        )

    win._suppress_automation_saves = False
    return group


def _export_manifest_to_path(win: "MainWindow", dest_path: Path) -> None:
    use_redact = bool(win.export_redact_row.get_active())
    win.btn_export_manifest.set_sensitive(False)

    def _finish(err: Exception | None) -> bool:
        win.btn_export_manifest.set_sensitive(True)
        if err is None:
            win.toast(f"Exported manifest to {dest_path.name}.")
        else:
            show_error_dialog(win, "Export Error", str(err))
        return False

    def _worker() -> None:
        err: Exception | None = None
        try:
            manifest = build_manifest(
                win.orchestrator,
                include_doctor=True,
                include_history=True,
            )
            if use_redact:
                host = manifest.get("host") or {}
                manifest = redact_manifest(
                    manifest,
                    username=str(host.get("username") or ""),
                    home_dir=str(host.get("home_dir") or ""),
                    hostname=str(host.get("hostname") or ""),
                )
            rendered = format_manifest(manifest, "json")
            atomic_write_text(dest_path, rendered)
        except Exception as exc:
            err = exc
        GLib.idle_add(_finish, err)

    threading.Thread(target=_worker, daemon=True).start()


def _build_export_group(win: "MainWindow") -> Adw.PreferencesGroup:
    group = Adw.PreferencesGroup(
        title="Export Manifest / Diagnostic Bundle",
        description="Save a portable JSON snapshot of installed software, settings, history, and diagnostics.",
    )
    win.export_group = group

    win.export_redact_row = Adw.SwitchRow(
        use_markup=False,
        title="Redact Personal Info",
        subtitle="Strip username, home directory path, hostname, and webhook URL from exported bundles",
    )
    win.export_redact_row.set_active(True)
    group.add(win.export_redact_row)

    export_actions_row = Adw.PreferencesRow()
    export_actions_row.set_activatable(False)
    export_flow = _make_action_bar()
    export_flow.set_margin_top(10)
    export_flow.set_margin_bottom(10)
    export_flow.set_margin_start(12)
    export_flow.set_margin_end(12)

    win.btn_export_manifest = _make_button("Export Manifest", "document-save-symbolic")

    def _on_save_finish(dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.save_finish(result)
        except GLib.Error as err:
            if err.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                return
            show_error_dialog(win, "Export Error", err.message)
            return
        if gfile is None:
            return
        target_path = gfile.get_path()
        if not target_path:
            show_error_dialog(win, "Export Error", "Selected destination does not have a local file path.")
            return
        _export_manifest_to_path(win, Path(target_path))

    def _on_export_clicked(_btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title="Export ULUM Manifest")
        dialog.set_initial_name("ulum-manifest.json")
        json_filter = Gtk.FileFilter()
        json_filter.set_name("JSON Manifest (*.json)")
        json_filter.add_pattern("*.json")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(json_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(json_filter)
        dialog.save(win, None, _on_save_finish)

    win.btn_export_manifest.connect("clicked", _on_export_clicked)
    export_flow.append(win.btn_export_manifest)
    export_actions_row.set_child(export_flow)
    group.add(export_actions_row)

    return group


def build_settings_view(win: "MainWindow") -> None:
    page = Adw.PreferencesPage()

    # Package Sources Group (persisted via save_config)
    sources_group = Adw.PreferencesGroup(
        title="Package Sources",
        description="Choose which package managers are included in scans and updates.",
    )
    enabled = set(win.config.enabled_adapters)
    win._suppress_adapter_saves = True
    win._adapter_switches: Dict[str, Adw.SwitchRow] = {}
    for key in ("apt", "flatpak", "snap", "appimage", "fwupd"):
        title = {
            "appimage": "AppImage",
            "fwupd": "Firmware (fwupd)",
        }.get(key, key.upper())
        row = Adw.SwitchRow(
            use_markup=False,
            title=title,
            subtitle=ADAPTER_DESCRIPTIONS[key],
        )
        row.set_active(key in enabled)
        row.connect("notify::active", win._on_adapter_toggled, key)
        sources_group.add(row)
        win._adapter_switches[key] = row

    win.devtools_expander_row = Adw.ExpanderRow(
        use_markup=False,
        title="Developer Tools",
        subtitle="Optional user-space toolchains (no administrator password required)",
    )
    win.devtools_expander_row.set_expanded(False)
    for key in ("pipx", "uv", "npm", "cargo"):
        row = Adw.SwitchRow(
            use_markup=False,
            title=key,
            subtitle=ADAPTER_DESCRIPTIONS[key],
        )
        row.set_active(key in enabled)
        row.connect("notify::active", win._on_adapter_toggled, key)
        win.devtools_expander_row.add_row(row)
        win._adapter_switches[key] = row
    sources_group.add(win.devtools_expander_row)
    win._suppress_adapter_saves = False
    page.add(sources_group)

    # Background Update Notifications Group (systemd user timer)
    notif_group = Adw.PreferencesGroup(
        title="Update Notifications",
        description="Automatically check for updates in the background and show desktop alerts.",
    )
    win._suppress_schedule_toggle = True
    win.switch_schedule = Adw.SwitchRow(
        use_markup=False,
        title="Daily Background Update Check",
        subtitle="Uses systemd user timer (ulum-check.timer) without asking for your password",
    )
    win.switch_schedule.connect("notify::active", win._on_schedule_toggled)
    win._suppress_schedule_toggle = False
    notif_group.add(win.switch_schedule)
    page.add(notif_group)
    page.add(_build_automation_group(win))
    page.add(_build_export_group(win))

    # Self-Updater Group
    self_group = Adw.PreferencesGroup(
        title="ULUM Application Updates",
        description="Verified downloads from GitHub with automatic rollback backups.",
    )
    win.self_status_row = Adw.ActionRow(
        use_markup=False,
        title=f"Current Version: v{__version__}",
        subtitle="Checksum verification enabled",
    )
    self_group.add(win.self_status_row)

    actions_row = Adw.PreferencesRow()
    actions_row.set_activatable(False)
    btn_flow = _make_action_bar()
    btn_flow.set_margin_top(10)
    btn_flow.set_margin_bottom(10)
    btn_flow.set_margin_start(12)
    btn_flow.set_margin_end(12)

    win.btn_check_self = _make_button("Check Releases", "view-refresh-symbolic")
    win.btn_check_self.connect("clicked", lambda _b: win.on_check_self_clicked())
    btn_flow.append(win.btn_check_self)

    win.btn_upgrade_self = Gtk.Button()
    upg_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    upg_box.append(Gtk.Image.new_from_icon_name("software-update-available-symbolic"))
    win.lbl_upgrade_btn = Gtk.Label(label="Upgrade Application")
    upg_box.append(win.lbl_upgrade_btn)
    win.btn_upgrade_self.set_child(upg_box)
    win.btn_upgrade_self.add_css_class("suggested-action")
    win.btn_upgrade_self.set_sensitive(False)
    win.btn_upgrade_self.connect("clicked", lambda _b: win.on_upgrade_self_clicked())
    btn_flow.append(win.btn_upgrade_self)
    actions_row.set_child(btn_flow)
    self_group.add(actions_row)

    win.channel_row = Adw.ComboRow(
        title="Update Channel",
        subtitle="Stable uses tagged releases; Nightly tracks rolling builds from main",
        model=Gtk.StringList.new(["Stable Releases", "Nightly Builds"]),
    )
    win._suppress_channel_save = True
    win.channel_row.set_selected(1 if getattr(win.config, "update_channel", "stable") == "nightly" else 0)
    win.channel_row.connect("notify::selected", win._on_update_channel_changed)
    win._suppress_channel_save = False
    self_group.add(win.channel_row)

    win.rollback_row = Adw.ActionRow(
        use_markup=False,
        title="Rollback Archive",
        subtitle="No rollback archive available yet. Created automatically before upgrades.",
    )
    self_group.add(win.rollback_row)

    rollback_actions_row = Adw.PreferencesRow()
    rollback_actions_row.set_activatable(False)
    rollback_flow = _make_action_bar()
    rollback_flow.set_margin_top(10)
    rollback_flow.set_margin_bottom(10)
    rollback_flow.set_margin_start(12)
    rollback_flow.set_margin_end(12)

    win.btn_rollback = _make_button("Restore Previous Rollback", "edit-undo-symbolic")
    win.btn_rollback.set_sensitive(False)
    win.btn_rollback.set_tooltip_text(
        "No rollback archive available yet. Archives are created automatically before upgrades."
    )
    win.btn_rollback.connect("clicked", lambda _b: win.on_rollback_clicked())
    rollback_flow.append(win.btn_rollback)
    rollback_actions_row.set_child(rollback_flow)
    self_group.add(rollback_actions_row)
    page.add(self_group)

    # Held & Excluded Packages Group
    win.holds_group = Adw.PreferencesGroup(
        title="Held &amp; Excluded Packages",
        description="Packages skipped during ULUM checks and bulk upgrades (plus read-only APT holds).",
    )
    win._hold_rows: List[Gtk.Widget] = []
    win._apt_holds_cache: List[str] = []
    win._apt_holds_loaded = False
    win._reload_holds_group(apt_holds=[])
    page.add(win.holds_group)

    # Environment & Security Group
    env_group = Adw.PreferencesGroup(title="Environment &amp; Security")
    info = get_system_info()
    for title, value in (
        ("Privilege Model", "Standard user; requests administrator permission only for changes"),
        ("Database Storage", str(get_db_path())),
        ("Schema Version", f"v{CURRENT_SCHEMA_VERSION}"),
        ("Platform Base", f"{info.distro_name} {info.distro_version}"),
        ("Architecture", f"{info.arch} ({platform.machine()})"),
        ("Kernel", info.kernel),
    ):
        row = Adw.ActionRow(use_markup=False, title=title, subtitle=value)
        env_group.add(row)
    page.add(env_group)

    win.view_stack.add_named(page, "settings")
