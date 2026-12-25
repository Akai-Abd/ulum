"""View 1: Updates view builder."""
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk

from ulum.gui.models import UpdateItem
from ulum.gui.widgets import (
    SOURCE_OPTIONS,
    URGENCY_OPTIONS,
    SelectionBar,
    _make_action_bar,
    _make_button,
    _make_check_column,
    _make_filter_bar,
    _make_size_status_column,
    _make_sorter,
    _make_two_line_column,
    _make_urgency_column,
    _urgency_rank,
)

if TYPE_CHECKING:
    from ulum.gui.window import MainWindow


def build_updates_view(win: "MainWindow") -> None:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_margin_top(12)
    box.set_margin_bottom(12)
    box.set_margin_start(14)
    box.set_margin_end(14)

    win.upd_failure_banner = Adw.Banner(title="")
    win.upd_failure_banner.set_use_markup(False)
    win.upd_failure_banner.set_revealed(False)
    win.upd_failure_banner.set_button_label("Retry")
    win.upd_failure_banner.connect("button-clicked", lambda _b: win.on_check_updates_clicked())
    box.append(win.upd_failure_banner)

    tbar = _make_action_bar()
    win.btn_check_upd = _make_button("Check Updates", "view-refresh-symbolic")
    win.btn_check_upd.connect("clicked", lambda _b: win.on_check_updates_clicked())
    tbar.append(win.btn_check_upd)

    win.btn_sec_only = _make_button("Security Only", "security-high-symbolic")
    win.btn_sec_only.connect("clicked", lambda _b: win.on_update_security_only_clicked())
    tbar.append(win.btn_sec_only)

    win.btn_update_all = _make_button(
        "Update All", "software-update-available-symbolic", suggested=True
    )
    win.btn_update_all.connect("clicked", lambda _b: win.on_update_all_clicked())
    tbar.append(win.btn_update_all)
    box.append(tbar)

    win.upd_filter_bar = _make_filter_bar()
    win.chk_upd_select_all = Gtk.CheckButton(label="Select all")
    win.chk_upd_select_all.connect("toggled", win._on_upd_select_all_toggled)
    win.upd_filter_bar.append(win.chk_upd_select_all)

    def _on_upd_filter_changed(*_args) -> None:
        win.upd_filter.changed(Gtk.FilterChange.DIFFERENT)
        win._update_selected_count_label()
        win._sync_updates_stack_state()

    win.upd_source_dropdown = Gtk.DropDown.new(Gtk.StringList.new(SOURCE_OPTIONS), None)
    win.upd_source_dropdown.connect("notify::selected", _on_upd_filter_changed)
    win.upd_filter_bar.append(win.upd_source_dropdown)

    win.upd_urgency_dropdown = Gtk.DropDown.new(Gtk.StringList.new(URGENCY_OPTIONS), None)
    win.upd_urgency_dropdown.connect("notify::selected", _on_upd_filter_changed)
    win.upd_filter_bar.append(win.upd_urgency_dropdown)

    win.chk_show_deferred = Gtk.CheckButton(label="Show deferred")
    win.chk_show_deferred.set_tooltip_text(
        "Show APT phased and kept-back updates (excluded from Update All)"
    )
    win.chk_show_deferred.connect("toggled", _on_upd_filter_changed)
    win.upd_filter_bar.append(win.chk_show_deferred)
    box.append(win.upd_filter_bar)

    win.lbl_upd_deferred_banner = Gtk.Label(label="")
    win.lbl_upd_deferred_banner.add_css_class("caption")
    win.lbl_upd_deferred_banner.add_css_class("dim-label")
    win.lbl_upd_deferred_banner.set_xalign(0)
    win.lbl_upd_deferred_banner.set_visible(False)
    win.lbl_upd_deferred_banner.set_tooltip_text(
        "Deferred/phased and kept-back APT updates are hidden from Update All for safety. "
        "Enable 'Show deferred' to inspect them."
    )
    box.append(win.lbl_upd_deferred_banner)

    win.lbl_upd_fwupd_banner = Gtk.Label(
        label="Firmware updates require AC power (or >=30% battery) and a reboot. Never run unattended."
    )
    win.lbl_upd_fwupd_banner.add_css_class("caption")
    win.lbl_upd_fwupd_banner.add_css_class("cell-warning")
    win.lbl_upd_fwupd_banner.set_xalign(0)
    win.lbl_upd_fwupd_banner.set_visible(False)
    box.append(win.lbl_upd_fwupd_banner)

    win.upd_store = Gio.ListStore.new(UpdateItem)
    win.upd_filter = Gtk.CustomFilter.new(win._upd_filter_func)
    win.upd_filter_model = Gtk.FilterListModel.new(win.upd_store, win.upd_filter)
    win.upd_sort_model = Gtk.SortListModel.new(win.upd_filter_model, None)
    win.upd_selection = Gtk.SingleSelection.new(win.upd_sort_model)

    win.upd_view = Gtk.ColumnView.new(win.upd_selection)
    win.upd_view.set_show_column_separators(False)
    win.upd_view.set_show_row_separators(True)
    win.upd_sort_model.set_sorter(win.upd_view.get_sorter())

    win.upd_view.append_column(_make_check_column(win._update_selected_count_label))
    win.upd_view.append_column(
        _make_two_line_column(
            "Package",
            lambda it: it.package_id,
            lambda it: (
                f"Firmware · {it.source_scope} · AC power & reboot"
                if it.source == "fwupd"
                else f"{it.source} · {it.source_scope}"
            ),
            expand=True,
            sorter=_make_sorter(lambda it: it.package_id),
            tooltip_fn=lambda it: (
                "Firmware update — requires AC power (or >=30% battery) and a reboot."
                if it.source == "fwupd"
                else (getattr(it, "deferral_note", "") or "")
            ),
        )
    )
    win.upd_view.append_column(
        _make_two_line_column(
            "Version",
            lambda it: it.current_version or "-",
            lambda it: f"→ {it.available_version}" if it.available_version else "",
            monospace_subtitle=True,
            sorter=_make_sorter(lambda it: it.available_version),
        )
    )
    win.upd_view.append_column(
        _make_urgency_column(
            "Urgency",
            sorter=_make_sorter(lambda it: _urgency_rank(it.urgency)),
        )
    )
    win.upd_view.append_column(
        _make_size_status_column(
            "Size & Status",
            sorter=_make_sorter(lambda it: int(it.download_size_bytes or 0)),
        )
    )

    scroller = Gtk.ScrolledWindow()
    scroller.set_vexpand(True)
    scroller.add_css_class("card")
    scroller.set_child(win.upd_view)

    win.upd_stack = Gtk.Stack()
    win.upd_stack.set_vexpand(True)
    win.upd_stack.add_named(scroller, "list")

    upd_loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    upd_loading.set_valign(Gtk.Align.CENTER)
    upd_loading.set_halign(Gtk.Align.CENTER)
    win.upd_loading_spinner = Gtk.Spinner()
    win.upd_loading_spinner.set_size_request(32, 32)
    upd_loading.append(win.upd_loading_spinner)
    lbl_upd_loading = Gtk.Label(label="Checking for updates...")
    lbl_upd_loading.add_css_class("title-3")
    upd_loading.append(lbl_upd_loading)
    win.upd_stack.add_named(upd_loading, "loading")

    win.upd_empty_page = Adw.StatusPage(
        icon_name="software-update-available-symbolic",
        title="No Update Check Yet",
        description="Run a check to see available updates across your enabled package sources.",
    )
    win.btn_upd_empty_check = _make_button("Check Updates", "view-refresh-symbolic", suggested=True)
    win.btn_upd_empty_check.set_halign(Gtk.Align.CENTER)
    win.btn_upd_empty_check.connect("clicked", lambda _b: win.on_check_updates_clicked())
    win.upd_empty_page.set_child(win.btn_upd_empty_check)
    win.upd_stack.add_named(win.upd_empty_page, "empty")

    win.upd_filtered_empty_page = Adw.StatusPage(
        icon_name="system-search-symbolic",
        title="No Matching Updates",
        description="No pending updates match your current filters.",
    )
    win.btn_upd_clear_filters = _make_button("Clear Filters", "edit-clear-symbolic", suggested=True)
    win.btn_upd_clear_filters.set_halign(Gtk.Align.CENTER)
    win.btn_upd_clear_filters.connect("clicked", lambda _b: win._clear_updates_filters())
    win.upd_filtered_empty_page.set_child(win.btn_upd_clear_filters)
    win.upd_stack.add_named(win.upd_filtered_empty_page, "filtered_empty")

    win.upd_filter_model.connect(
        "items-changed",
        lambda *_a: win._sync_updates_stack_state(),
    )
    def _sync_fwupd_banner(*_a) -> None:
        has_fwupd = any(
            getattr(win.upd_store.get_item(i), "source", "") == "fwupd"
            for i in range(win.upd_store.get_n_items())
        )
        win.lbl_upd_fwupd_banner.set_visible(has_fwupd)

    win.upd_store.connect(
        "items-changed",
        lambda *_a: (win._sync_updates_stack_state(), _sync_fwupd_banner()),
    )
    _sync_fwupd_banner()
    win._sync_updates_stack_state()
    box.append(win.upd_stack)

    win.lbl_upd_summary = Gtk.Label(label="0 pending updates")
    win.lbl_upd_summary.add_css_class("caption")
    win.lbl_upd_summary.add_css_class("dim-label")
    win.lbl_upd_summary.set_xalign(0)
    box.append(win.lbl_upd_summary)

    win.upd_selection_bar = SelectionBar()
    win.btn_update_selected = _make_button(
        "Update Selected", "emblem-default-symbolic", suggested=True
    )
    win.btn_update_selected.connect("clicked", lambda _b: win.on_update_selected_clicked())
    win.upd_selection_bar.add_action(win.btn_update_selected)

    win.btn_hold_selected = _make_button("Hold", "changes-prevent-symbolic")
    win.btn_hold_selected.connect("clicked", lambda _b: win.on_hold_selected_clicked())
    win.upd_selection_bar.add_action(win.btn_hold_selected)

    win.btn_changelog = _make_button("Inspect Changelog", "text-x-generic-symbolic")
    win.btn_changelog.connect("clicked", lambda _b: win.on_inspect_changelog_clicked())
    win.upd_selection_bar.add_action(win.btn_changelog)
    box.append(win.upd_selection_bar)

    win.view_stack.add_named(box, "updates")
