"""View 6: Settings & About view builder."""
import platform
from typing import TYPE_CHECKING, Dict, List

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from ulum import __version__
from ulum.core.system import get_system_info
from ulum.db.database import get_db_path
from ulum.db.migrations import CURRENT_SCHEMA_VERSION
from ulum.gui.widgets import ADAPTER_DESCRIPTIONS, _make_action_bar, _make_button

if TYPE_CHECKING:
    from ulum.gui.window import MainWindow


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
