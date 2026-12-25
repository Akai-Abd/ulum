"""View 3: Leftovers & Cleanup view builder."""
import os
import subprocess
import sys
from typing import TYPE_CHECKING, Dict, List

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk

from ulum.adapters.flatpak import FlatpakAdapter
from ulum.cli.display import format_bytes
from ulum.gui.dialogs import show_confirm_dialog, show_error_dialog, show_info_dialog
from ulum.gui.models import LeftoverItem
from ulum.gui.widgets import (
    SelectionBar,
    _confidence_rank,
    _make_action_bar,
    _make_button,
    _make_check_column,
    _make_filter_bar,
    _make_sorter,
    _make_text_column,
    _make_two_line_column,
)
from ulum.removal.system_cleanup import SystemCleaner
from ulum.utils.helper import _ALLOWED_JOURNAL_VACUUM_SIZES
from ulum.utils.process import HELPER_BIN_PATH, command_exists, is_root, run_cmd_stream

if TYPE_CHECKING:
    from ulum.gui.window import MainWindow

_JOURNAL_SIZE_CHOICES = ["100M", "200M", "500M", "1G"]
_INTERNAL_HELPER_ACTIONS = frozenset({"snap-clean-cache", "clear-crash-reports"})


def _build_internal_helper_cmd(action: str) -> tuple[List[str] | None, str]:
    if action not in _INTERNAL_HELPER_ACTIONS:
        return None, f"Unsupported helper action: {action!r}"
    if not (HELPER_BIN_PATH.is_file() and os.access(HELPER_BIN_PATH, os.X_OK)):
        return None, f"Privileged helper is not installed at {HELPER_BIN_PATH}."
    if is_root():
        return [str(HELPER_BIN_PATH), action], ""
    can_sudo_nopasswd = False
    if command_exists("sudo"):
        try:
            can_sudo_nopasswd = (
                subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=5).returncode == 0
            )
        except Exception:
            can_sudo_nopasswd = False
    is_gui_or_non_tty = (not sys.stdin.isatty()) or bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    )
    if not can_sudo_nopasswd and is_gui_or_non_tty and command_exists("pkexec"):
        return ["pkexec", str(HELPER_BIN_PATH), action], ""
    if command_exists("sudo"):
        return ["sudo", str(HELPER_BIN_PATH), action], ""
    if command_exists("pkexec"):
        return ["pkexec", str(HELPER_BIN_PATH), action], ""
    return None, "Root privileges required but neither 'sudo' nor 'pkexec' was found."


def _replace_expander_rows(expander: Adw.ExpanderRow, tracked: List[Gtk.Widget], new_rows: List[Gtk.Widget]) -> None:
    for old_row in tracked:
        expander.remove(old_row)
    tracked.clear()
    for row in new_rows:
        expander.add_row(row)
        tracked.append(row)


def _format_runtime_owners_text(owners: Dict[str, List[str]]) -> str:
    if not owners:
        return "No Flatpak runtime dependencies found (or Flatpak is not installed)."
    lines: List[str] = []
    for runtime_ref, apps in sorted(owners.items()):
        app_list = ", ".join(apps[:8])
        if len(apps) > 8:
            app_list += f" (+{len(apps) - 8} more)"
        lines.append(f"• {runtime_ref}: {app_list}")
    return "\n".join(lines)


def _refresh_extended_cleanup(win: "MainWindow") -> None:
    def task():
        rc_pkgs = SystemCleaner.get_dpkg_rc_packages()
        snap_cache = SystemCleaner.get_snap_cache_size()
        journal_bytes = SystemCleaner.get_journal_disk_usage()
        crashes = [str(p) for p in SystemCleaner.get_crash_reports()]
        owners = FlatpakAdapter().get_runtime_owners()
        return rc_pkgs, snap_cache, journal_bytes, crashes, owners

    def done(result, error):
        if error:
            show_error_dialog(win, "Cleanup Scan Failed", str(error))
            return
        rc_pkgs, snap_cache, journal_bytes, crashes, owners = result
        win._extended_cleanup_state = {
            "rc_pkgs": rc_pkgs,
            "snap_cache_bytes": snap_cache,
            "journal_bytes": journal_bytes,
            "crash_reports": crashes,
            "runtime_owners": owners,
        }

        win.row_clean_rc.set_subtitle(
            f"{len(rc_pkgs)} residual config-only package(s)"
            if rc_pkgs
            else "No residual rc packages found"
        )
        win.btn_clean_rc.set_sensitive(bool(rc_pkgs))
        rc_detail_rows: List[Gtk.Widget] = []
        if rc_pkgs:
            preview = ", ".join(rc_pkgs[:8])
            if len(rc_pkgs) > 8:
                preview += f" (+{len(rc_pkgs) - 8} more)"
            rc_detail_rows.append(
                Adw.ActionRow(use_markup=False, title="Packages", subtitle=preview)
            )
        _replace_expander_rows(win.row_clean_rc, win._rc_detail_rows, rc_detail_rows)

        win.row_clean_snap_cache.set_subtitle(format_bytes(snap_cache))
        win.btn_clean_snap_cache.set_sensitive(snap_cache > 0)

        win.row_clean_journal.set_subtitle(f"Current usage: {format_bytes(journal_bytes)}")
        win.btn_clean_journal.set_sensitive(journal_bytes > 0)

        win.row_clean_crash.set_subtitle(
            f"{len(crashes)} crash report file(s) in /var/crash"
            if crashes
            else "No crash reports found"
        )
        win.btn_clean_crash.set_sensitive(bool(crashes))
        crash_detail_rows: List[Gtk.Widget] = []
        if crashes:
            preview = ", ".join(os.path.basename(p) for p in crashes[:6])
            if len(crashes) > 6:
                preview += f" (+{len(crashes) - 6} more)"
            crash_detail_rows.append(
                Adw.ActionRow(use_markup=False, title="Files", subtitle=preview)
            )
        _replace_expander_rows(win.row_clean_crash, win._crash_detail_rows, crash_detail_rows)

        if owners:
            tooltip = f"{len(owners)} Flatpak runtime(s) in use:\n" + _format_runtime_owners_text(owners)
        else:
            tooltip = "Show which Flatpak apps depend on each installed runtime"
        win.btn_runtime_owners.set_tooltip_text(tooltip)
        win.toast("Refreshed extended cleanup diagnostics.")

    win.run_in_background(task, done)


def _show_runtime_owners(win: "MainWindow") -> None:
    cached = (getattr(win, "_extended_cleanup_state", None) or {}).get("runtime_owners")

    def display(owners: Dict[str, List[str]]) -> None:
        text = _format_runtime_owners_text(owners)
        win.btn_runtime_owners.set_tooltip_text(text)
        show_info_dialog(win, "Flatpak Runtime Owners", text)

    if cached is not None:
        display(cached)
        return

    def done(owners, error):
        if error:
            show_error_dialog(win, "Runtime Lookup Failed", str(error))
            return
        win._extended_cleanup_state["runtime_owners"] = owners or {}
        display(owners or {})

    win.run_in_background(lambda: FlatpakAdapter().get_runtime_owners(), done)


def _confirm_and_run_rc_purge(win: "MainWindow") -> None:
    rc_pkgs = list((getattr(win, "_extended_cleanup_state", None) or {}).get("rc_pkgs") or [])
    if not rc_pkgs:
        return
    preview = ", ".join(rc_pkgs[:10])
    if len(rc_pkgs) > 10:
        preview += f" (+{len(rc_pkgs) - 10} more)"

    def execute() -> None:
        def task(on_line, cancel_event):
            on_line(f"[DPKG] Purging {len(rc_pkgs)} residual config-only package(s)...")
            return run_cmd_stream(
                ["dpkg", "--purge"] + rc_pkgs,
                require_root=True,
                timeout=300,
                env={"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"},
                on_line=on_line,
                cancel_event=cancel_event,
            )

        def done(res, err):
            if res is not None and res.returncode == 130:
                win.toast("Residual config purge cancelled.")
            elif err or (res is not None and res.returncode != 0):
                detail = str(err) if err else (res.stderr or res.stdout or f"Exit {res.returncode}")
                show_error_dialog(win, "RC Purge Failed", detail)
            else:
                win.toast(f"Purged {len(rc_pkgs)} residual package config(s).")
            _refresh_extended_cleanup(win)

        win.run_operation_stream("Purge Residual Configs", task, done)

    show_confirm_dialog(
        win,
        title=f"Purge {len(rc_pkgs)} Residual Config(s)?",
        message=f"Permanently purge leftover configuration files for:\n{preview}",
        confirm_label="Purge Configs",
        destructive=True,
        on_confirm=execute,
    )


def _confirm_and_run_internal_action(win: "MainWindow", action: str, title: str, message: str, confirm_label: str) -> None:
    def execute() -> None:
        def task(on_line, cancel_event):
            cmd, err = _build_internal_helper_cmd(action)
            if cmd is None:
                return subprocess.CompletedProcess([action], 1, stdout="", stderr=err)
            on_line(f"[HELPER] Running {action}...")
            return run_cmd_stream(cmd, require_root=False, timeout=120, on_line=on_line, cancel_event=cancel_event)

        def done(res, err):
            if res is not None and res.returncode == 130:
                win.toast(f"{title} cancelled.")
            elif err or (res is not None and res.returncode != 0):
                detail = str(err) if err else (res.stderr or res.stdout or f"Exit {res.returncode}")
                show_error_dialog(win, f"{title} Failed", detail)
            else:
                win.toast(f"{title} completed.")
            _refresh_extended_cleanup(win)

        win.run_operation_stream(title, task, done)

    show_confirm_dialog(
        win,
        title=f"{title}?",
        message=message,
        confirm_label=confirm_label,
        destructive=True,
        on_confirm=execute,
    )


def _confirm_and_run_journal_vacuum(win: "MainWindow") -> None:
    selected_idx = win.journal_size_dropdown.get_selected()
    size = _JOURNAL_SIZE_CHOICES[selected_idx] if 0 <= selected_idx < len(_JOURNAL_SIZE_CHOICES) else "500M"
    if size not in _ALLOWED_JOURNAL_VACUUM_SIZES:
        show_error_dialog(win, "Invalid Journal Size", f"Unsupported vacuum size: {size!r}")
        return

    def execute() -> None:
        def task(on_line, cancel_event):
            on_line(f"[JOURNAL] Vacuuming logs to max {size}...")
            return run_cmd_stream(
                ["journalctl", f"--vacuum-size={size}"],
                require_root=True,
                timeout=120,
                env={"LC_ALL": "C.UTF-8"},
                on_line=on_line,
                cancel_event=cancel_event,
            )

        def done(res, err):
            if res is not None and res.returncode == 130:
                win.toast("Journal vacuum cancelled.")
            elif err or (res is not None and res.returncode != 0):
                detail = str(err) if err else (res.stderr or res.stdout or f"Exit {res.returncode}")
                show_error_dialog(win, "Journal Vacuum Failed", detail)
            else:
                win.toast(f"Vacuumed systemd journal to {size}.")
            _refresh_extended_cleanup(win)

        win.run_operation_stream("Vacuum Systemd Journal", task, done)

    show_confirm_dialog(
        win,
        title=f"Vacuum Journal to {size}?",
        message=f"Remove archived systemd journal logs until disk usage is at or below {size}.",
        confirm_label="Vacuum Journal",
        destructive=True,
        on_confirm=execute,
    )


def build_leftovers_view(win: "MainWindow") -> None:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_margin_top(12)
    box.set_margin_bottom(12)
    box.set_margin_start(14)
    box.set_margin_end(14)

    tbar = _make_action_bar()
    win.btn_scan_leftovers = _make_button("Find Residual Files", "system-search-symbolic")
    win.btn_scan_leftovers.connect("clicked", lambda _b: win.on_scan_leftovers_clicked())
    tbar.append(win.btn_scan_leftovers)

    btn_clean = _make_button(
        "Clean Verified Leftovers", "user-trash-symbolic", destructive=True
    )
    btn_clean.connect("clicked", lambda _b: win.on_clean_leftovers_clicked())
    tbar.append(btn_clean)

    btn_orphans = _make_button("Clean Orphans & Cache", "edit-clear-all-symbolic")
    btn_orphans.connect("clicked", lambda _b: win.on_clean_system_clicked())
    tbar.append(btn_orphans)

    btn_kernels = _make_button("Clean Old Kernels", "edit-clear-symbolic")
    btn_kernels.connect("clicked", lambda _b: win.on_clean_kernels_clicked())
    tbar.append(btn_kernels)

    win.btn_runtime_owners = _make_button("Runtime Owners", "dialog-information-symbolic")
    win.btn_runtime_owners.set_tooltip_text("Show which Flatpak apps depend on each installed runtime")
    win.btn_runtime_owners.connect("clicked", lambda _b: _show_runtime_owners(win))
    tbar.append(win.btn_runtime_owners)
    box.append(tbar)

    win.leftover_filter_bar = _make_filter_bar()
    win.chk_leftover_select_all = Gtk.CheckButton(label="Select all leftovers")
    win.chk_leftover_select_all.connect("toggled", win._on_leftover_select_all_toggled)
    win.leftover_filter_bar.append(win.chk_leftover_select_all)
    box.append(win.leftover_filter_bar)

    win.leftover_store = Gio.ListStore.new(LeftoverItem)
    win.leftover_sort_model = Gtk.SortListModel.new(win.leftover_store, None)
    win.leftover_selection = Gtk.SingleSelection.new(win.leftover_sort_model)

    win.leftover_view = Gtk.ColumnView.new(win.leftover_selection)
    win.leftover_view.set_show_column_separators(False)
    win.leftover_view.set_show_row_separators(True)
    win.leftover_sort_model.set_sorter(win.leftover_view.get_sorter())

    win.leftover_view.append_column(_make_check_column(win._update_leftover_selected_count_label))
    win.leftover_view.append_column(
        _make_two_line_column(
            "Path & Evidence",
            lambda it: it.path,
            lambda it: it.evidence,
            expand=True,
            sorter=_make_sorter(lambda it: it.path),
        )
    )
    win.leftover_view.append_column(
        _make_text_column(
            "Type",
            "candidate_type",
            sorter=_make_sorter(lambda it: it.candidate_type),
        )
    )
    win.leftover_view.append_column(
        _make_text_column(
            "Confidence",
            "confidence",
            sorter=_make_sorter(lambda it: _confidence_rank(it.confidence)),
        )
    )
    win.leftover_view.append_column(
        _make_text_column(
            "Size",
            "size_label",
            sorter=_make_sorter(lambda it: int(it.estimated_size_bytes or 0)),
        )
    )

    scroller = Gtk.ScrolledWindow()
    scroller.set_vexpand(True)
    scroller.add_css_class("card")
    scroller.set_child(win.leftover_view)

    win.leftover_stack = Gtk.Stack()
    win.leftover_stack.set_vexpand(True)
    win.leftover_stack.add_named(scroller, "list")

    left_loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    left_loading.set_valign(Gtk.Align.CENTER)
    left_loading.set_halign(Gtk.Align.CENTER)
    win.leftover_loading_spinner = Gtk.Spinner()
    win.leftover_loading_spinner.set_size_request(32, 32)
    left_loading.append(win.leftover_loading_spinner)
    lbl_left_loading = Gtk.Label(label="Scanning for leftover files...")
    lbl_left_loading.add_css_class("title-3")
    left_loading.append(lbl_left_loading)
    win.leftover_stack.add_named(left_loading, "loading")

    left_empty = Adw.StatusPage(
        icon_name="user-trash-symbolic",
        title="No Leftovers Found",
        description="Scan your system to discover orphaned config, cache, and data folders.",
    )
    win.btn_leftover_empty_scan = _make_button("Find Residual Files", "system-search-symbolic", suggested=True)
    win.btn_leftover_empty_scan.set_halign(Gtk.Align.CENTER)
    win.btn_leftover_empty_scan.connect("clicked", lambda _b: win.on_scan_leftovers_clicked())
    left_empty.set_child(win.btn_leftover_empty_scan)
    win.leftover_stack.add_named(left_empty, "empty")
    win.leftover_store.connect(
        "items-changed",
        lambda *_a: win._sync_leftovers_stack_state(),
    )
    win._sync_leftovers_stack_state()
    box.append(win.leftover_stack)

    win.leftover_selection_bar = SelectionBar()
    win.btn_delete_leftovers = _make_button(
        "Delete Selected", "edit-delete-symbolic", destructive=True
    )
    win.btn_delete_leftovers.connect("clicked", lambda _b: win.on_clean_selected_leftover_clicked())
    win.leftover_selection_bar.add_action(win.btn_delete_leftovers)

    win.btn_ignore_leftovers = _make_button("Ignore Selected", "action-unavailable-symbolic")
    win.btn_ignore_leftovers.connect("clicked", lambda _b: win.on_ignore_selected_leftover_clicked())
    win.leftover_selection_bar.add_action(win.btn_ignore_leftovers)
    box.append(win.leftover_selection_bar)

    win._extended_cleanup_state = {}
    win._rc_detail_rows = []
    win._crash_detail_rows = []

    win.extended_cleanup_group = Adw.PreferencesGroup(
        title="Extended System Cleanup",
        description="Optional maintenance tasks — nothing is removed unless you explicitly run an action.",
    )
    win.btn_refresh_extended_cleanup = _make_button("Scan", "view-refresh-symbolic")
    win.btn_refresh_extended_cleanup.set_tooltip_text("Refresh rc configs, Snap cache, journald usage, crash reports, and Flatpak runtime owners")
    win.btn_refresh_extended_cleanup.connect("clicked", lambda _b: _refresh_extended_cleanup(win))
    win.extended_cleanup_group.set_header_suffix(win.btn_refresh_extended_cleanup)

    win.row_clean_rc = Adw.ExpanderRow(
        use_markup=False,
        title="Residual Package Configs (rc)",
        subtitle="Click Scan to inspect dpkg config-files packages",
    )
    win.btn_clean_rc = _make_button("Purge Configs", "edit-delete-symbolic", destructive=True)
    win.btn_clean_rc.set_valign(Gtk.Align.CENTER)
    win.btn_clean_rc.set_sensitive(False)
    win.btn_clean_rc.connect("clicked", lambda _b: _confirm_and_run_rc_purge(win))
    win.row_clean_rc.add_suffix(win.btn_clean_rc)
    win.extended_cleanup_group.add(win.row_clean_rc)

    win.row_clean_snap_cache = Adw.ExpanderRow(
        use_markup=False,
        title="Snap Download Cache",
        subtitle="Click Scan to check /var/lib/snapd/cache size",
    )
    win.btn_clean_snap_cache = _make_button("Clean Cache", "edit-clear-symbolic", destructive=True)
    win.btn_clean_snap_cache.set_valign(Gtk.Align.CENTER)
    win.btn_clean_snap_cache.set_sensitive(False)
    win.btn_clean_snap_cache.connect(
        "clicked",
        lambda _b: _confirm_and_run_internal_action(
            win,
            "snap-clean-cache",
            "Clean Snap Cache",
            "Delete regular cached download blobs directly inside /var/lib/snapd/cache. Symlinks and subdirectories are skipped.",
            "Clean Cache",
        ),
    )
    win.row_clean_snap_cache.add_suffix(win.btn_clean_snap_cache)
    win.row_clean_snap_cache.add_row(
        Adw.ActionRow(
            use_markup=False,
            title="Safe direct-file cleanup",
            subtitle="Only removes regular files inside /var/lib/snapd/cache via ulum-helper.",
        )
    )
    win.extended_cleanup_group.add(win.row_clean_snap_cache)

    win.row_clean_journal = Adw.ExpanderRow(
        use_markup=False,
        title="Systemd Journal Logs",
        subtitle="Click Scan to inspect journald disk usage",
    )
    win.btn_clean_journal = _make_button("Vacuum", "edit-clear-symbolic", destructive=True)
    win.btn_clean_journal.set_valign(Gtk.Align.CENTER)
    win.btn_clean_journal.set_sensitive(False)
    win.btn_clean_journal.connect("clicked", lambda _b: _confirm_and_run_journal_vacuum(win))
    win.row_clean_journal.add_suffix(win.btn_clean_journal)
    journal_size_row = Adw.ActionRow(
        use_markup=False,
        title="Maximum journal size",
        subtitle="Allowed vacuum targets enforced by ulum-helper",
    )
    win.journal_size_dropdown = Gtk.DropDown.new(Gtk.StringList.new(_JOURNAL_SIZE_CHOICES), None)
    win.journal_size_dropdown.set_selected(_JOURNAL_SIZE_CHOICES.index("500M"))
    win.journal_size_dropdown.set_valign(Gtk.Align.CENTER)
    journal_size_row.add_suffix(win.journal_size_dropdown)
    win.row_clean_journal.add_row(journal_size_row)
    win.extended_cleanup_group.add(win.row_clean_journal)

    win.row_clean_crash = Adw.ExpanderRow(
        use_markup=False,
        title="Crash Reports (/var/crash)",
        subtitle="Click Scan to inspect .crash/.upload/.uploaded files",
    )
    win.btn_clean_crash = _make_button("Clear Reports", "edit-delete-symbolic", destructive=True)
    win.btn_clean_crash.set_valign(Gtk.Align.CENTER)
    win.btn_clean_crash.set_sensitive(False)
    win.btn_clean_crash.connect(
        "clicked",
        lambda _b: _confirm_and_run_internal_action(
            win,
            "clear-crash-reports",
            "Clear Crash Reports",
            "Delete regular .crash, .upload, and .uploaded files directly inside /var/crash. Symlinks and subdirectories are skipped.",
            "Clear Reports",
        ),
    )
    win.row_clean_crash.add_suffix(win.btn_clean_crash)
    win.extended_cleanup_group.add(win.row_clean_crash)

    ext_scroller = Gtk.ScrolledWindow()
    ext_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    ext_scroller.set_propagate_natural_height(True)
    ext_scroller.set_max_content_height(240)
    ext_scroller.set_child(win.extended_cleanup_group)
    box.append(ext_scroller)

    win.ignored_leftovers_group = Adw.PreferencesGroup(
        title="Ignored Leftovers",
        description="Paths excluded from future residual file scans.",
    )
    ignored_scroller = Gtk.ScrolledWindow()
    ignored_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    ignored_scroller.set_propagate_natural_height(True)
    ignored_scroller.set_max_content_height(180)
    ignored_scroller.set_child(win.ignored_leftovers_group)
    box.append(ignored_scroller)
    win._ignored_leftover_rows = []
    win.reload_ignored_leftovers()

    win.view_stack.add_named(box, "leftovers")
