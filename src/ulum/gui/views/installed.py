"""View 2: Installed Software view builder."""
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, Gtk

from ulum.gui.models import InstalledAppItem
from ulum.gui.widgets import (
    KIND_OPTIONS,
    SOURCE_OPTIONS,
    _make_action_bar,
    _make_button,
    _make_sorter,
    _make_text_column,
    _make_two_line_column,
)

if TYPE_CHECKING:
    from ulum.gui.window import MainWindow


def build_installed_view(win: "MainWindow") -> None:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_margin_top(12)
    box.set_margin_bottom(12)
    box.set_margin_start(14)
    box.set_margin_end(14)

    filter_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    win.search_entry = Gtk.SearchEntry()
    win.search_entry.set_placeholder_text("Search installed software...")
    win.search_entry.set_hexpand(True)
    win.search_entry.connect(
        "search-changed", lambda _e: win.inst_filter.changed(Gtk.FilterChange.DIFFERENT)
    )
    filter_bar.append(win.search_entry)

    win.source_dropdown = Gtk.DropDown.new(Gtk.StringList.new(SOURCE_OPTIONS), None)
    win.source_dropdown.connect(
        "notify::selected", lambda *_a: win.inst_filter.changed(Gtk.FilterChange.DIFFERENT)
    )
    filter_bar.append(win.source_dropdown)

    win.kind_dropdown = Gtk.DropDown.new(Gtk.StringList.new(KIND_OPTIONS), None)
    win.kind_dropdown.connect(
        "notify::selected", lambda *_a: win.inst_filter.changed(Gtk.FilterChange.DIFFERENT)
    )
    filter_bar.append(win.kind_dropdown)
    box.append(filter_bar)

    win.inst_store = Gio.ListStore.new(InstalledAppItem)
    win.inst_filter = Gtk.CustomFilter.new(win._inst_filter_func)
    win.inst_filter_model = Gtk.FilterListModel.new(win.inst_store, win.inst_filter)
    win.inst_sort_model = Gtk.SortListModel.new(win.inst_filter_model, None)
    win.inst_selection = Gtk.SingleSelection.new(win.inst_sort_model)

    win.inst_view = Gtk.ColumnView.new(win.inst_selection)
    win.inst_view.set_show_column_separators(False)
    win.inst_view.set_show_row_separators(True)
    win.inst_sort_model.set_sorter(win.inst_view.get_sorter())

    win.inst_view.append_column(
        _make_two_line_column(
            "Package",
            lambda it: it.display_name,
            lambda it: it.qualified_id,
            expand=True,
            monospace_subtitle=True,
            sorter=_make_sorter(lambda it: it.display_name),
        )
    )
    win.inst_view.append_column(
        _make_text_column(
            "Type",
            "kind_label",
            sorter=_make_sorter(lambda it: it.kind_label),
        )
    )
    win.inst_view.append_column(
        _make_two_line_column(
            "Source & Scope",
            lambda it: it.source,
            lambda it: it.source_scope,
            sorter=_make_sorter(lambda it: (it.source.lower(), it.source_scope.lower())),
        )
    )
    win.inst_view.append_column(
        _make_text_column(
            "Version",
            "installed_version",
            monospace=True,
            sorter=_make_sorter(lambda it: it.installed_version),
        )
    )

    scroller = Gtk.ScrolledWindow()
    scroller.set_vexpand(True)
    scroller.add_css_class("card")
    scroller.set_child(win.inst_view)

    win.inst_stack = Gtk.Stack()
    win.inst_stack.set_vexpand(True)
    win.inst_stack.add_named(scroller, "list")
    inst_empty = Adw.StatusPage(
        icon_name="system-search-symbolic",
        title="No Matching Software",
        description="Try clearing the search query or changing the source/type filters.",
    )
    win.inst_stack.add_named(inst_empty, "empty")
    win.inst_filter_model.connect(
        "items-changed",
        lambda m, *_: win.inst_stack.set_visible_child_name("list" if m.get_n_items() > 0 else "empty"),
    )
    win.inst_stack.set_visible_child_name("empty")
    box.append(win.inst_stack)

    act_bar = _make_action_bar()
    btn_uninstall = _make_button("Standard Uninstall", "user-trash-symbolic")
    btn_uninstall.connect("clicked", lambda _b: win.on_remove_clicked(complete=False))
    act_bar.append(btn_uninstall)

    btn_complete = _make_button(
        "Complete Uninstall", "edit-delete-symbolic", destructive=True
    )
    btn_complete.connect("clicked", lambda _b: win.on_remove_clicked(complete=True))
    act_bar.append(btn_complete)

    btn_deps = _make_button("Inspect Dependencies", "dialog-information-symbolic")
    btn_deps.connect("clicked", lambda _b: win.on_inspect_deps_clicked())
    act_bar.append(btn_deps)

    btn_integrate = _make_button("Integrate AppImages", "list-add-symbolic", suggested=True)
    btn_integrate.connect("clicked", lambda _b: win.on_integrate_appimages_clicked())
    act_bar.append(btn_integrate)
    box.append(act_bar)

    win.view_stack.add_named(box, "installed")
