"""View 4: Diagnostics (System Doctor) view builder."""
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from ulum.db.migrations import CURRENT_SCHEMA_VERSION
from ulum.gui.widgets import _make_action_bar, _make_button

if TYPE_CHECKING:
    from ulum.gui.window import MainWindow


def build_doctor_view(win: "MainWindow") -> None:
    page = Adw.PreferencesPage()

    actions_group = Adw.PreferencesGroup(title="Repair Actions")
    act_bar = _make_action_bar()
    win.btn_run_doctor = _make_button("Run Diagnostics", "view-refresh-symbolic", suggested=True)
    win.btn_run_doctor.connect("clicked", lambda _b: win.reload_doctor_data())
    act_bar.append(win.btn_run_doctor)

    btn_fix = _make_button("Fix 404 Repos", "tools-check-symbolic")
    btn_fix.connect("clicked", lambda _b: win.on_fix_repos_clicked())
    act_bar.append(btn_fix)

    btn_restore = _make_button("Restore Repo Backups", "edit-undo-symbolic")
    btn_restore.connect("clicked", lambda _b: win.on_restore_repos_clicked())
    act_bar.append(btn_restore)

    btn_locks = _make_button("Repair Stale Locks", "system-lock-screen-symbolic")
    btn_locks.connect("clicked", lambda _b: win.on_repair_locks_clicked())
    act_bar.append(btn_locks)
    actions_group.add(act_bar)
    page.add(actions_group)

    win.doctor_group = Adw.PreferencesGroup(title="8-Point System Health Checklist")
    placeholder = Adw.ActionRow(
        use_markup=False,
        title="Click 'Run Diagnostics' to inspect system health",
        subtitle=f"Checks distro, package managers, repos, /boot, SQLite v{CURRENT_SCHEMA_VERSION}, locks, freshness, and updates.",
    )
    win.doctor_group.add(placeholder)
    win._doctor_rows.append(placeholder)
    page.add(win.doctor_group)

    dup_group = Adw.PreferencesGroup(title="Cross-Source Duplicates")
    win.doctor_duplicates_row = Adw.ActionRow(
        use_markup=False,
        title="No duplicate apps detected",
        subtitle="All indexed applications are unique across sources and scopes.",
    )
    win.btn_doctor_view_duplicates = _make_button("View Duplicates", "edit-copy-symbolic")
    win.btn_doctor_view_duplicates.set_valign(Gtk.Align.CENTER)
    win.btn_doctor_view_duplicates.set_sensitive(False)
    win.btn_doctor_view_duplicates.connect("clicked", lambda _b: win._open_duplicates_view())
    win.doctor_duplicates_row.add_suffix(win.btn_doctor_view_duplicates)
    dup_group.add(win.doctor_duplicates_row)
    page.add(dup_group)

    win.repos_group = Adw.PreferencesGroup()
    win.repos_group.set_title("APT Repositories and Keyrings")
    win.repos_group.set_description("Inspect configured APT sources, GPG key status, and enable or disable entries.")
    win.btn_refresh_repos = _make_button("Refresh", "view-refresh-symbolic")
    win.btn_refresh_repos.set_tooltip_text("Inspect APT repositories and GPG keyrings")
    win.btn_refresh_repos.connect("clicked", lambda _b: win.reload_repos_data())
    win.repos_group.set_header_suffix(win.btn_refresh_repos)

    win.repos_expander_row = Adw.ExpanderRow()
    win.repos_expander_row.set_use_markup(False)
    win.repos_expander_row.set_title("Repositories & Keyrings")
    win.repos_expander_row.set_subtitle("Click 'Run Diagnostics' or Refresh to inspect APT sources and GPG keyrings")
    win.repos_group.add(win.repos_expander_row)
    page.add(win.repos_group)

    win.view_stack.add_named(page, "doctor")
