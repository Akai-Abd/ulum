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
    SelectionBar,
    _make_action_bar,
    _make_button,
    _make_filter_bar,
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

    tbar = _make_action_bar()
    win.btn_integrate_appimages = _make_button(
        "Integrate AppImages", "list-add-symbolic", suggested=True
    )
    win.btn_integrate_appimages.connect("clicked", lambda _b: win.on_integrate_appimages_clicked())
    tbar.append(win.btn_integrate_appimages)
    box.append(tbar)

    win.inst_filter_bar = _make_filter_bar()
    win.search_entry = Gtk.SearchEntry()
    win.search_entry.set_placeholder_text("Search installed software...")
    win.search_entry.set_hexpand(True)
    win.search_entry.connect(
        "search-changed",
        lambda _e: (
            win.inst_filter.changed(Gtk.FilterChange.DIFFERENT),
            win._sync_installed_stack_state(),
        ),
    )
    win.inst_filter_bar.append(win.search_entry)

    win.source_dropdown = Gtk.DropDown.new(Gtk.StringList.new(SOURCE_OPTIONS), None)
    win.source_dropdown.connect(
        "notify::selected",
        lambda *_a: (
            win.inst_filter.changed(Gtk.FilterChange.DIFFERENT),
            win._sync_installed_stack_state(),
        ),
    )
    win.inst_filter_bar.append(win.source_dropdown)

    win.kind_dropdown = Gtk.DropDown.new(Gtk.StringList.new(KIND_OPTIONS), None)
    win.kind_dropdown.connect(
        "notify::selected",
        lambda *_a: (
            win.inst_filter.changed(Gtk.FilterChange.DIFFERENT),
            win._sync_installed_stack_state(),
        ),
    )
    win.inst_filter_bar.append(win.kind_dropdown)

    win.duplicates_only_btn = Gtk.ToggleButton(label="Duplicates Only")
    win.duplicates_only_btn.set_tooltip_text(
        "Show apps installed from multiple sources or scopes"
    )
    win.duplicates_only_btn.add_css_class("pill")
    win.duplicates_only_btn.connect(
        "toggled",
        lambda _b: (
            win.inst_filter.changed(Gtk.FilterChange.DIFFERENT),
            win._sync_installed_stack_state(),
        ),
    )
    win.inst_filter_bar.append(win.duplicates_only_btn)
    box.append(win.inst_filter_bar)

    win.inst_store = Gio.ListStore.new(InstalledAppItem)
    win.inst_filter = Gtk.CustomFilter.new(win._inst_filter_func)
    win.inst_filter_model = Gtk.FilterListModel.new(win.inst_store, win.inst_filter)
    win.inst_sort_model = Gtk.SortListModel.new(win.inst_filter_model, None)
    win.inst_selection = Gtk.SingleSelection.new(win.inst_sort_model)
    win.inst_selection.set_autoselect(False)
    win.inst_selection.set_can_unselect(True)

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

    inst_loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    inst_loading.set_valign(Gtk.Align.CENTER)
    inst_loading.set_halign(Gtk.Align.CENTER)
    win.inst_loading_spinner = Gtk.Spinner()
    win.inst_loading_spinner.set_size_request(32, 32)
    inst_loading.append(win.inst_loading_spinner)
    lbl_inst_loading = Gtk.Label(label="Scanning installed software...")
    lbl_inst_loading.add_css_class("title-3")
    inst_loading.append(lbl_inst_loading)
    win.inst_stack.add_named(inst_loading, "loading")

    win.inst_empty_page = Adw.StatusPage(
        icon_name="system-software-install-symbolic",
        title="No Installed Software Indexed",
        description="Scan your system to list APT, Flatpak, Snap, and AppImage packages.",
    )
    win.btn_inst_empty_scan = _make_button("Scan Apps", "system-search-symbolic", suggested=True)
    win.btn_inst_empty_scan.set_halign(Gtk.Align.CENTER)
    win.btn_inst_empty_scan.connect("clicked", lambda _b: win.on_scan_clicked())
    win.inst_empty_page.set_child(win.btn_inst_empty_scan)
    win.inst_stack.add_named(win.inst_empty_page, "empty")

    win.inst_filtered_empty_page = Adw.StatusPage(
        icon_name="system-search-symbolic",
        title="No Matching Software",
        description="Try clearing the search query or changing the source/type filters.",
    )
    win.btn_inst_clear_filters = _make_button("Clear Filters", "edit-clear-symbolic", suggested=True)
    win.btn_inst_clear_filters.set_halign(Gtk.Align.CENTER)
    win.btn_inst_clear_filters.connect("clicked", lambda _b: win._clear_installed_filters())
    win.inst_filtered_empty_page.set_child(win.btn_inst_clear_filters)
    win.inst_stack.add_named(win.inst_filtered_empty_page, "filtered_empty")

    win.inst_filter_model.connect(
        "items-changed",
        lambda *_a: win._sync_installed_stack_state(),
    )
    win.inst_store.connect(
        "items-changed",
        lambda *_a: win._sync_installed_stack_state(),
    )
    win._sync_installed_stack_state()
    box.append(win.inst_stack)

    win.inst_selection_bar = SelectionBar()
    win.btn_uninstall = _make_button("Standard Uninstall", "user-trash-symbolic")
    win.btn_uninstall.connect("clicked", lambda _b: win.on_remove_clicked(complete=False))
    win.inst_selection_bar.add_action(win.btn_uninstall)

    win.btn_complete_uninstall = _make_button(
        "Complete Uninstall", "edit-delete-symbolic", destructive=True
    )
    win.btn_complete_uninstall.connect("clicked", lambda _b: win.on_remove_clicked(complete=True))
    win.inst_selection_bar.add_action(win.btn_complete_uninstall)

    win.btn_inspect_deps = _make_button("Inspect Dependencies", "dialog-information-symbolic")
    win.btn_inspect_deps.connect("clicked", lambda _b: win.on_inspect_deps_clicked())
    win.inst_selection_bar.add_action(win.btn_inspect_deps)
    box.append(win.inst_selection_bar)

    win.inst_selection.connect(
        "notify::selected-item", lambda *_a: win._update_installed_selected_state()
    )
    win._update_installed_selected_state()

    win.view_stack.add_named(box, "installed")
