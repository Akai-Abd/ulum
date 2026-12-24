"""View 5: Operation History view builder."""
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk

from ulum.gui.models import HistoryItem
from ulum.gui.widgets import (
    _make_button,
    _make_filter_bar,
    _make_history_status_column,
    _make_sorter,
    _make_text_column,
    _safe_int,
)

if TYPE_CHECKING:
    from ulum.gui.window import MainWindow


def build_history_view(win: "MainWindow") -> None:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_margin_top(12)
    box.set_margin_bottom(12)
    box.set_margin_start(14)
    box.set_margin_end(14)

    win.hist_filter_bar = _make_filter_bar()

    linked = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
    linked.add_css_class("linked")
    linked.set_halign(Gtk.Align.START)

    win.btn_hist_all = Gtk.ToggleButton(label="All")
    win.btn_hist_all.set_active(True)
    win.btn_hist_upd = Gtk.ToggleButton(label="Updates")
    win.btn_hist_upd.set_group(win.btn_hist_all)
    win.btn_hist_rem = Gtk.ToggleButton(label="Removals")
    win.btn_hist_rem.set_group(win.btn_hist_all)

    for btn in (win.btn_hist_all, win.btn_hist_upd, win.btn_hist_rem):
        btn.connect("toggled", lambda b: b.get_active() and win.reload_history_data())
        linked.append(btn)
    win.hist_filter_bar.append(linked)

    win.hist_search = Gtk.SearchEntry()
    win.hist_search.set_placeholder_text("Search history...")
    win.hist_search.set_hexpand(True)
    win.hist_search.connect(
        "search-changed",
        lambda _e: (
            win.hist_filter.changed(Gtk.FilterChange.DIFFERENT),
            win._sync_history_stack_state(),
        ),
    )
    win.hist_filter_bar.append(win.hist_search)

    win.btn_hist_revert = _make_button("Revert Selected", "edit-undo-symbolic")
    win.btn_hist_revert.set_sensitive(False)
    win.btn_hist_revert.set_tooltip_text("Revert the selected Snap or Flatpak update")
    win.btn_hist_revert.update_property([Gtk.AccessibleProperty.LABEL], ["Revert selected update"])
    win.btn_hist_revert.connect("clicked", win._on_history_revert_clicked)
    win.hist_filter_bar.append(win.btn_hist_revert)

    win.btn_hist_refresh = _make_button("Refresh", "view-refresh-symbolic")
    win.btn_hist_refresh.set_tooltip_text("Refresh history")
    win.btn_hist_refresh.update_property([Gtk.AccessibleProperty.LABEL], ["Refresh history"])
    win.btn_hist_refresh.connect("clicked", lambda _b: win.reload_history_data())
    win.hist_filter_bar.append(win.btn_hist_refresh)
    box.append(win.hist_filter_bar)

    win.hist_store = Gio.ListStore.new(HistoryItem)
    win.hist_filter = Gtk.CustomFilter.new(win._hist_filter_func)
    win.hist_filter_model = Gtk.FilterListModel.new(win.hist_store, win.hist_filter)
    win.hist_sort_model = Gtk.SortListModel.new(win.hist_filter_model, None)
    win.hist_selection = Gtk.SingleSelection.new(win.hist_sort_model)
    win.hist_selection.connect("selection-changed", lambda *_a: win._sync_history_revert_button())

    win.hist_view = Gtk.ColumnView.new(win.hist_selection)
    win.hist_view.set_show_column_separators(False)
    win.hist_view.set_show_row_separators(True)
    win.hist_view.connect("activate", win._on_history_row_activated)
    win.hist_sort_model.set_sorter(win.hist_view.get_sorter())

    win.hist_view.append_column(
        _make_text_column(
            "ID",
            "row_id",
            sorter=_make_sorter(lambda it: _safe_int(it.row_id)),
        )
    )
    win.hist_view.append_column(
        _make_text_column(
            "Operation / Source",
            "kind",
            sorter=_make_sorter(lambda it: it.kind),
        )
    )
    win.hist_view.append_column(
        _make_text_column(
            "Target / Package",
            "target",
            expand=True,
            monospace=True,
            sorter=_make_sorter(lambda it: it.target),
        )
    )
    win.hist_view.append_column(
        _make_text_column(
            "Versions",
            "version_transition",
            monospace=True,
            sorter=_make_sorter(lambda it: it.version_transition),
        )
    )
    win.hist_view.append_column(
        _make_history_status_column(
            "Status",
            sorter=_make_sorter(lambda it: it.status),
        )
    )
    win.hist_view.append_column(
        _make_text_column(
            "Date",
            "date",
            monospace=True,
            sorter=_make_sorter(lambda it: it.date),
        )
    )

    scroller = Gtk.ScrolledWindow()
    scroller.set_vexpand(True)
    scroller.add_css_class("card")
    scroller.set_child(win.hist_view)

    win.hist_stack = Gtk.Stack()
    win.hist_stack.set_vexpand(True)
    win.hist_stack.add_named(scroller, "list")
    hist_empty = Adw.StatusPage(
        icon_name="document-open-recent-symbolic",
        title="No History Recorded",
        description="Completed updates, removals, and maintenance operations will appear here.",
    )
    win.hist_stack.add_named(hist_empty, "empty")

    hist_filtered_empty = Adw.StatusPage(
        icon_name="system-search-symbolic",
        title="No Matching History",
        description="Try clearing the search query or switching history tabs.",
    )
    win.btn_hist_clear_search = _make_button("Clear Search", "edit-clear-symbolic", suggested=True)
    win.btn_hist_clear_search.set_halign(Gtk.Align.CENTER)
    win.btn_hist_clear_search.connect(
        "clicked",
        lambda _b: (
            win.hist_search.set_text(""),
            win.hist_filter.changed(Gtk.FilterChange.DIFFERENT),
            win._sync_history_stack_state(),
        ),
    )
    hist_filtered_empty.set_child(win.btn_hist_clear_search)
    win.hist_stack.add_named(hist_filtered_empty, "filtered_empty")

    win.hist_stack.set_visible_child_name("empty")
    box.append(win.hist_stack)

    win.view_stack.add_named(box, "history")
