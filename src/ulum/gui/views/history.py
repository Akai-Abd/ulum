"""View 5: Operation History view builder."""
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk

from ulum.gui.models import HistoryItem
from ulum.gui.widgets import (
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
    box.append(linked)

    win.hist_store = Gio.ListStore.new(HistoryItem)
    win.hist_sort_model = Gtk.SortListModel.new(win.hist_store, None)
    win.hist_selection = Gtk.SingleSelection.new(win.hist_sort_model)

    win.hist_view = Gtk.ColumnView.new(win.hist_selection)
    win.hist_view.set_show_column_separators(False)
    win.hist_view.set_show_row_separators(True)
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
    win.hist_stack.set_visible_child_name("empty")
    box.append(win.hist_stack)

    win.view_stack.add_named(box, "history")
