"""View 3: Leftovers & Cleanup view builder."""
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk

from ulum.gui.models import LeftoverItem
from ulum.gui.widgets import (
    SelectionBar,
    _confidence_rank,
    _make_action_bar,
    _make_button,
    _make_check_column,
    _make_sorter,
    _make_text_column,
    _make_two_line_column,
)

if TYPE_CHECKING:
    from ulum.gui.window import MainWindow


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
    box.append(tbar)

    win.leftover_filter_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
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
