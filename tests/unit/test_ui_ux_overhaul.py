"""Headless GTK4/Libadwaita tests for the ULUM UI/UX Overhaul."""
import re
import warnings

import pytest

from ulum.db.migrations import CURRENT_SCHEMA_VERSION


def _load_gtk():
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")
    return Gtk, Adw


def _walk_widgets(root):
    stack = [root]
    while stack:
        widget = stack.pop()
        yield widget
        child = widget.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()


def _css_block(css: str, selector: str) -> str:
    match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", css, re.DOTALL)
    assert match is not None, f"CSS block for {selector} not found"
    return match.group(1)


def _create_window():
    from unittest.mock import patch

    Gtk, Adw = _load_gtk()
    from ulum.gui.window import MainWindow

    try:
        # Prevent ~40 headless tests from leaking unjoined startup daemon threads
        # (live SystemDoctor/sqlite3 workers that triggered SIGSEGV in Python 3.14 CI).
        with (
            patch.object(MainWindow, "_refresh_home_async", return_value=None),
            patch.object(MainWindow, "_auto_check_updates_async", return_value=None),
        ):
            win = MainWindow()
    except Exception as exc:
        pytest.skip(f"GTK4 display not available: {exc}")
    return Gtk, Adw, win


def test_diagnostics_placeholder_uses_current_schema_version():
    Gtk, Adw, win = _create_window()
    try:
        subtitles = [
            row.get_subtitle() or ""
            for row in _walk_widgets(win.doctor_group)
            if isinstance(row, Adw.ActionRow)
        ]
        joined = "\n".join(subtitles)
        assert f"SQLite v{CURRENT_SCHEMA_VERSION}" in joined
        assert "SQLite v3" not in joined
    finally:
        win.destroy()


def test_css_status_chip_and_pills_wcag_safe_contrast(monkeypatch):
    Gtk, _Adw = _load_gtk()
    from ulum.gui import window as window_mod

    captured_css = []
    orig_load = Gtk.CssProvider.load_from_string

    def _capture_load(self, data):
        captured_css.append(data)
        return orig_load(self, data)

    monkeypatch.setattr(Gtk.CssProvider, "load_from_string", _capture_load)
    window_mod._init_styles()

    assert captured_css, "Expected _init_styles() to load CSS"
    css = captured_css[-1]

    status_chip = _css_block(css, ".status-chip")
    assert "#ffffff" not in status_chip.lower()

    for selector, raw_fg in (
        (".pill-danger", "@error_color"),
        (".pill-warning", "@warning_color"),
        (".pill-info", "@accent_color"),
    ):
        block = _css_block(css, selector)
        assert f"color: {raw_fg}" not in block, (
            f"{selector} should not use {raw_fg} text on light alpha tint"
        )
        assert (
            "@window_fg_color" in block
            or "_fg_color" in block
        ), f"{selector} must use a high-contrast foreground token"


def test_removal_dialog_action_row_layout_and_monospace_scoping(monkeypatch):
    Gtk, Adw, win = _create_window()
    from ulum.core.models import (
        ApplicationRecord,
        RemovalPlan,
        ScopeType,
        SourceType,
    )
    from ulum.gui.dialogs import show_removal_confirm_dialog

    try:
        app = ApplicationRecord(
            SourceType.APT, ScopeType.SYSTEM, "obs-studio", "OBS Studio", "30.0"
        )
        plan = RemovalPlan(
            application=app,
            complete=True,
            native_command=["apt-get", "purge", "-y", "obs-studio"],
            packages_to_remove=["obs-studio", "obs-plugins"],
            dependencies_to_remove=["libunused0"],
            cleanup_items=[],
            preserved_items=[],
            freed_package_bytes=10 * 1024 * 1024,
            estimated_freed_bytes=10 * 1024 * 1024,
        )
        monkeypatch.setattr(Adw.AlertDialog, "choose", lambda *_a: None)
        dlg = show_removal_confirm_dialog(win, plan)

        chk = dlg._autoremove_check
        assert isinstance(chk, Gtk.CheckButton)
        auto_row = chk.get_ancestor(Adw.ActionRow)
        assert auto_row is not None
        assert auto_row.get_child() is not chk
        assert auto_row.get_activatable_widget() is chk
        assert "autoremove" in (auto_row.get_title() or "").lower()

        extra = dlg.get_extra_child()
        assert extra is not None
        widgets = list(_walk_widgets(extra))
        action_rows = [w for w in widgets if isinstance(w, Adw.ActionRow)]
        for row in action_rows:
            assert not row.has_css_class("monospace"), (
                f"Adw.ActionRow {row.get_title()!r} must not have .monospace on the full row"
            )

        mono_labels = [
            w.get_text()
            for w in widgets
            if isinstance(w, Gtk.Label) and w.has_css_class("monospace")
        ]
        assert "apt-get purge -y obs-studio" in mono_labels
        assert "obs-studio, obs-plugins" in mono_labels
    finally:
        win.destroy()


def test_sidebar_footer_and_settings_use_plain_user_facing_copy():
    Gtk, Adw, win = _create_window()
    try:
        texts = []
        schema_row_subtitles = []
        for widget in _walk_widgets(win):
            if isinstance(widget, Gtk.Label):
                texts.append(widget.get_text() or "")
            if isinstance(widget, Adw.ActionRow):
                title = widget.get_title() or ""
                subtitle = widget.get_subtitle() or ""
                texts.extend([title, subtitle])
                if title == "Schema Version":
                    schema_row_subtitles.append(subtitle)
            if isinstance(widget, Adw.PreferencesGroup):
                texts.extend([widget.get_title() or "", widget.get_description() or ""])

        combined = "\n".join(texts)
        for jargon in (
            "ulum-helper",
            "GitHub-host-pinned",
            "Scope-Aware Updates Active",
            "dpkg-repack",
        ):
            assert jargon not in combined, f"Found internal jargon in UI copy: {jargon!r}"

        assert schema_row_subtitles == [f"v{CURRENT_SCHEMA_VERSION}"]
    finally:
        win.destroy()


def _capture_factory_handlers(monkeypatch, Gtk, builder):
    handlers = {}
    orig_connect = Gtk.SignalListItemFactory.connect

    def _spy_connect(self, signal_name, callback, *args):
        handlers[signal_name] = callback
        return orig_connect(self, signal_name, callback, *args)

    monkeypatch.setattr(Gtk.SignalListItemFactory, "connect", _spy_connect)
    col = builder()
    return col, handlers


class _StubListItem:
    def __init__(self, item=None):
        self._item = item
        self._child = None

    def get_item(self):
        return self._item

    def set_item(self, item):
        self._item = item

    def get_child(self):
        return self._child

    def set_child(self, child):
        self._child = child


def test_update_selected_disabled_when_last_item_unchecked(temp_db):
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord

    Gtk, _Adw, win = _create_window()
    try:
        repo, _ = temp_db
        win.repo = repo
        win.orchestrator.repo = repo
        repo.save_updates(
            [
                UpdateRecord(
                    ApplicationRecord(
                        SourceType.APT, ScopeType.SYSTEM, "pkg-a", "pkg-a", "1.0"
                    ),
                    "2.0",
                ),
                UpdateRecord(
                    ApplicationRecord(
                        SourceType.APT, ScopeType.SYSTEM, "pkg-b", "pkg-b", "1.0"
                    ),
                    "2.0",
                ),
            ]
        )
        win.reload_updates_data(run_home_diagnostics=False)
        assert not win.btn_update_selected.get_sensitive()

        win.upd_store.get_item(0).selected = True
        win._update_selected_count_label()
        assert win.btn_update_selected.get_sensitive()
        assert win.btn_update_selected.get_child().get_last_child().get_text() == "Update Selected (1)"

        # Uncheck the last checked item: button must immediately become insensitive.
        win.upd_store.get_item(0).selected = False
        win._update_selected_count_label()
        assert not win.btn_update_selected.get_sensitive()
        assert win.btn_update_selected.get_child().get_last_child().get_text() == "Update Selected"
    finally:
        win.destroy()


def test_check_column_updates_accessible_label_on_rebind(monkeypatch):
    Gtk, _Adw = _load_gtk()
    from ulum.gui.models import LeftoverItem, UpdateItem
    from ulum.gui.window import _make_check_column

    _col, handlers = _capture_factory_handlers(
        monkeypatch, Gtk, lambda: _make_check_column()
    )
    a11y_calls = []
    reset_calls = []
    orig_update = Gtk.CheckButton.update_property
    orig_reset = Gtk.CheckButton.reset_property

    def _spy_update(self, props, values):
        a11y_calls.append((list(props), list(values)))
        return orig_update(self, props, values)

    def _spy_reset(self, prop):
        reset_calls.append(prop)
        return orig_reset(self, prop)

    monkeypatch.setattr(Gtk.CheckButton, "update_property", _spy_update)
    monkeypatch.setattr(Gtk.CheckButton, "reset_property", _spy_reset)

    list_item = _StubListItem()
    handlers["setup"](None, list_item)
    chk = list_item.get_child()
    assert isinstance(chk, Gtk.CheckButton)

    item_a = UpdateItem(
        source="apt",
        source_scope="system",
        package_id="firefox",
        qualified_id="apt:firefox",
        urgency="Security",
        current_version="130.0",
        available_version="131.0",
        selected=False,
    )
    item_b = UpdateItem(
        source="flatpak",
        source_scope="user",
        package_id="org.gnome.Calculator",
        qualified_id="flatpak:org.gnome.Calculator",
        urgency="Feature",
        current_version="46.0",
        available_version="47.0",
        selected=True,
    )
    leftover = LeftoverItem(
        path="/home/user/.config/orphan-app",
        candidate_type="config",
        confidence="high",
        estimated_size_bytes=4096,
        size_label="4 KB",
        evidence="No installed package matches",
    )

    list_item.set_item(item_a)
    handlers["bind"](None, list_item)
    assert a11y_calls[-1][0] == [Gtk.AccessibleProperty.LABEL]
    assert "apt:firefox" in a11y_calls[-1][1][0]

    # Re-bind the exact same recycled CheckButton to a different row.
    list_item.set_item(item_b)
    handlers["bind"](None, list_item)
    assert a11y_calls[-1][0] == [Gtk.AccessibleProperty.LABEL]
    assert "flatpak:org.gnome.Calculator" in a11y_calls[-1][1][0]
    assert "apt:firefox" not in a11y_calls[-1][1][0]
    assert chk.get_active() is True

    # Works for LeftoverItem rows using item.path as identifier.
    list_item.set_item(leftover)
    handlers["bind"](None, list_item)
    assert a11y_calls[-1][0] == [Gtk.AccessibleProperty.LABEL]
    assert "/home/user/.config/orphan-app" in a11y_calls[-1][1][0]

    # Unbind resets the accessible label so recycled widgets never leak stale names.
    handlers["unbind"](None, list_item)
    assert Gtk.AccessibleProperty.LABEL in reset_calls


def test_home_hero_deductions_not_duplicated_and_chips_have_full_tooltip(monkeypatch):
    from gi.repository import Pango
    from ulum.gui import window as window_mod

    Gtk, _Adw, win = _create_window()
    try:
        long_factor = "Pending security updates across APT and Flatpak runtime packages"
        assert len(long_factor) > 36

        monkeypatch.setattr(
            window_mod,
            "calculate_health_score",
            lambda *_a, **_kw: {
                "score": 72,
                "status": "Needs Attention",
                "deductions": [{"factor": long_factor, "points": -28}],
            },
        )
        monkeypatch.setattr(
            window_mod.SystemDoctor,
            "run_all_checks",
            lambda check_online=False: type("Doc", (), {"checks": [], "ok": True})(),
        )
        win.reload_home_data()

        assert (not win.lbl_health_deductions.get_visible()) or (
            win.lbl_health_deductions.get_text() == ""
        ), "Duplicate bullet deduction label must be hidden/empty when chips are shown"

        assert win.deductions_box.get_visible()
        chips = [w for w in _walk_widgets(win.deductions_box) if isinstance(w, Gtk.Button)]
        assert len(chips) == 1
        chip = chips[0]
        chip_label = chip.get_child()
        assert isinstance(chip_label, Gtk.Label)
        assert long_factor in chip_label.get_text()
        assert chip_label.get_ellipsize() == Pango.EllipsizeMode.END
        tooltip = chip.get_tooltip_text() or ""
        assert long_factor in tooltip
        assert "-28" in tooltip

        # When healthy (no deductions), the single summary label is visible and chips are hidden.
        monkeypatch.setattr(
            window_mod,
            "calculate_health_score",
            lambda *_a, **_kw: {"score": 100, "status": "Healthy", "deductions": []},
        )
        win.reload_home_data()
        assert win.lbl_health_deductions.get_visible()
        assert "No deductions active" in win.lbl_health_deductions.get_text()
        assert not win.deductions_box.get_visible()
    finally:
        win.destroy()


def test_history_view_empty_state_status_colors_and_short_labels(temp_db, monkeypatch):
    from ulum.gui.models import HistoryItem

    Gtk, Adw, win = _create_window()
    try:
        repo, _ = temp_db
        win.repo = repo

        assert win.btn_hist_all.get_label() == "All"
        assert win.btn_hist_upd.get_label() == "Updates"
        assert win.btn_hist_rem.get_label() == "Removals"

        assert isinstance(win.hist_stack, Gtk.Stack)
        empty_page = win.hist_stack.get_child_by_name("empty")
        assert isinstance(empty_page, Adw.StatusPage)
        assert win.hist_stack.get_child_by_name("list") is not None

        # Empty DB shows the StatusPage empty state.
        win.reload_history_data()
        assert win.hist_stack.get_visible_child_name() == "empty"

        # Recording an operation flips the stack to the list view.
        repo.record_operation_history(
            operation_type="update",
            target_id="apt:vim",
            source="apt",
            status="success",
            exit_code=0,
        )
        win.reload_history_data()
        assert win.hist_stack.get_visible_child_name() == "list"

        # Verify status column applies semantic color classes and clears stale ones on re-bind.
        from ulum.gui import window as window_mod

        _col, handlers = _capture_factory_handlers(
            monkeypatch, Gtk, lambda: window_mod._make_history_status_column("Status")
        )
        list_item = _StubListItem()
        handlers["setup"](None, list_item)
        lbl = list_item.get_child()
        assert isinstance(lbl, Gtk.Label)

        for status_val, expected_cls in (
            ("success", "cell-success"),
            ("failed", "cell-danger"),
            ("partial", "cell-warning"),
            ("cancelled", "cell-warning"),
        ):
            list_item.set_item(HistoryItem("1", "UPDATE", "apt:vim", status_val, "2026-12-25"))
            handlers["bind"](None, list_item)
            assert lbl.get_text() == status_val
            assert lbl.has_css_class(expected_cls), f"{status_val} should have .{expected_cls}"
            other_classes = {"cell-success", "cell-danger", "cell-warning", "cell-accent"} - {
                expected_cls
            }
            for stale in other_classes:
                assert not lbl.has_css_class(stale), f"{status_val} leaked stale .{stale}"
    finally:
        win.destroy()


def _collect_menu_items(menu_model, Gio):
    items = []
    for i in range(menu_model.get_n_items()):
        section = menu_model.get_item_link(i, Gio.MENU_LINK_SECTION)
        if section is not None:
            items.extend(_collect_menu_items(section, Gio))
            continue
        label = menu_model.get_item_attribute_value(i, Gio.MENU_ATTRIBUTE_LABEL, None)
        action = menu_model.get_item_attribute_value(i, Gio.MENU_ATTRIBUTE_ACTION, None)
        items.append((
            label.get_string() if label is not None else "",
            action.get_string() if action is not None else "",
        ))
    return items


def test_header_action_contextual_per_view_and_dispatches(monkeypatch):
    Gtk, _Adw, win = _create_window()
    try:
        expected = [
            ("home", "Check Updates", True, "on_check_updates_clicked"),
            ("updates", "Check Updates", True, "on_check_updates_clicked"),
            ("installed", "Scan Apps", True, "on_scan_clicked"),
            ("leftovers", "Scan Leftovers", True, "on_scan_leftovers_clicked"),
            ("doctor", "Run Diagnostics", True, "reload_doctor_data"),
            ("history", "Refresh", True, "reload_history_data"),
            ("settings", None, False, None),
        ]

        assert hasattr(win, "btn_header_action")
        assert not hasattr(win, "btn_scan"), "Permanent Scan System button should be replaced"

        for view_id, expected_label, expected_visible, handler_name in expected:
            win._select_view(view_id, show_content=True)
            assert win.btn_header_action.get_visible() is expected_visible, (
                f"View {view_id!r} header action visibility mismatch"
            )
            if expected_visible:
                lbl_widget = win.btn_header_action.get_child().get_last_child()
                assert isinstance(lbl_widget, Gtk.Label)
                assert lbl_widget.get_text() == expected_label
                assert win.btn_header_action.get_tooltip_text() == expected_label

                calls = []
                monkeypatch.setattr(win, handler_name, lambda c=calls, h=handler_name: c.append(h))
                win.btn_header_action.emit("clicked")
                assert calls == [handler_name], (
                    f"Clicking header action on {view_id!r} should call {handler_name}"
                )
    finally:
        win.destroy()


def test_primary_menu_items_a11y_and_window_actions(monkeypatch):
    Gtk, Adw = _load_gtk()
    from gi.repository import Gio
    from ulum import __version__

    a11y_calls = []
    orig_update = Gtk.MenuButton.update_property

    def _spy_update(self, props, values):
        a11y_calls.append((list(props), list(values)))
        return orig_update(self, props, values)

    monkeypatch.setattr(Gtk.MenuButton, "update_property", _spy_update)

    _Gtk, _Adw, win = _create_window()
    try:
        assert hasattr(win, "btn_menu")
        assert isinstance(win.btn_menu, Gtk.MenuButton)
        assert win.btn_menu.get_icon_name() == "open-menu-symbolic"
        assert win.btn_menu.get_tooltip_text() == "Main Menu"
        assert any(
            props == [Gtk.AccessibleProperty.LABEL] and values == ["Main Menu"]
            for props, values in a11y_calls
        ), "Primary Menu button must set AccessibleProperty.LABEL to 'Main Menu'"

        menu_model = win.btn_menu.get_menu_model()
        assert menu_model is not None
        menu_items = _collect_menu_items(menu_model, Gio)
        assert menu_items == [
            ("View Last Log", "win.view-last-log"),
            ("Keyboard Shortcuts", "win.show-shortcuts"),
            ("About ULUM", "win.about"),
        ]

        # All referenced win.* actions must be registered on the window.
        for action_name in ("view-last-log", "show-shortcuts", "about"):
            assert win.lookup_action(action_name) is not None, (
                f"Action win.{action_name} is not registered"
            )

        # view-last-log with empty buffer shows a toast instead of opening empty drawer.
        toasts = []
        monkeypatch.setattr(win, "toast", lambda msg, **_kw: toasts.append(msg))
        win.drawer.log_buffer.set_text("")
        win.drawer.revealer.set_reveal_child(False)
        win.lookup_action("view-last-log").activate(None)
        assert not win.drawer.revealer.get_reveal_child()
        assert toasts and "no operation log" in toasts[-1].lower()

        # view-last-log with existing output reveals and expands the drawer.
        win.drawer.log_buffer.set_text("Done updating apt:vim\n")
        win.drawer.log_expander.set_expanded(False)
        win.drawer.revealer.set_reveal_child(False)
        win.lookup_action("view-last-log").activate(None)
        assert win.drawer.revealer.get_reveal_child()
        assert win.drawer.log_expander.get_expanded()

        # show-shortcuts presents Adw.ShortcutsDialog (libadwaita >= 1.8) or
        # Gtk.ShortcutsWindow fallback (libadwaita < 1.8).
        if getattr(Adw, "ShortcutsDialog", None) is not None:
            presented_sw = []
            monkeypatch.setattr(
                Adw.ShortcutsDialog,
                "present",
                lambda self_dlg, parent=None: presented_sw.append((self_dlg, parent)),
            )
            win.lookup_action("show-shortcuts").activate(None)
            assert len(presented_sw) == 1
            sw_dlg, sw_parent = presented_sw[0]
            assert isinstance(sw_dlg, Adw.ShortcutsDialog)
            assert sw_parent is win
            assert win._shortcuts_window is sw_dlg

            # Re-activating while open reuses the existing dialog instance.
            win.lookup_action("show-shortcuts").activate(None)
            assert len(presented_sw) == 2
            assert presented_sw[1][0] is sw_dlg
            assert presented_sw[1][1] is win

            sw_dlg.emit("closed")
            assert win._shortcuts_window is None
        else:
            presented_sw = []
            monkeypatch.setattr(
                Gtk.ShortcutsWindow,
                "present",
                lambda self_sw: presented_sw.append(self_sw),
            )
            win.lookup_action("show-shortcuts").activate(None)
            assert len(presented_sw) == 1
            assert isinstance(presented_sw[0], Gtk.ShortcutsWindow)
            assert presented_sw[0].get_transient_for() is win
            presented_sw[0].emit("destroy")
            presented_sw[0].destroy()
            assert win._shortcuts_window is None

        # about presents an Adw.AboutDialog populated with ULUM metadata.
        presented = []
        monkeypatch.setattr(
            Adw.AboutDialog,
            "present",
            lambda self_dlg, parent=None: presented.append((self_dlg, parent)),
        )
        win.lookup_action("about").activate(None)
        assert len(presented) == 1
        dlg, parent = presented[0]
        assert parent is win
        assert isinstance(dlg, Adw.AboutDialog)
        assert dlg.get_application_name() == "ULUM"
        assert dlg.get_application_icon() == "ulum"
        assert dlg.get_version() == __version__
        assert dlg.get_license_type() == Gtk.License.MIT_X11
        assert "github.com/Akai-Abd/ulum" in (dlg.get_website() or "")
    finally:
        win.destroy()


def _column_titles(column_view):
    cols = column_view.get_columns()
    return [cols.get_item(i).get_title() or "" for i in range(cols.get_n_items())]


def _column_by_title(column_view, title):
    cols = column_view.get_columns()
    for i in range(cols.get_n_items()):
        col = cols.get_item(i)
        if (col.get_title() or "") == title:
            return col
    raise AssertionError(f"Column {title!r} not found in {_column_titles(column_view)}")


def _model_items(model):
    return [model.get_item(i) for i in range(model.get_n_items())]


def test_compact_two_line_column_counts_and_headers():
    _Gtk, _Adw, win = _create_window()
    try:
        upd_titles = _column_titles(win.upd_view)
        assert len(upd_titles) <= 5
        assert upd_titles == ["", "Package", "Version", "Urgency", "Size & Status"]

        inst_titles = _column_titles(win.inst_view)
        assert len(inst_titles) <= 4
        assert inst_titles == ["Package", "Type", "Source & Scope", "Version"]

        left_titles = _column_titles(win.leftover_view)
        assert len(left_titles) <= 5
        assert left_titles == ["", "Path & Evidence", "Type", "Confidence", "Size"]

        hist_titles = _column_titles(win.hist_view)
        assert hist_titles == ["ID", "Operation / Source", "Target / Package", "Versions", "Status", "Date"]
    finally:
        win.destroy()


def test_two_line_column_formatting_tooltip_and_live_status(monkeypatch):
    import inspect
    from gi.repository import Pango
    from ulum.gui.models import UpdateItem
    from ulum.gui import widgets as widgets_mod

    Gtk, _Adw = _load_gtk()
    # Both new helpers must serve tooltips lazily via query-tooltip, never eager set_tooltip_text.
    assert "set_tooltip_text" not in inspect.getsource(widgets_mod._make_two_line_column)
    assert "set_tooltip_text" not in inspect.getsource(widgets_mod._make_size_status_column)

    query_handlers = {}
    orig_box_connect = Gtk.Box.connect

    def _spy_box_connect(self, signal_name, callback, *args):
        if signal_name == "query-tooltip":
            query_handlers[self] = callback
        return orig_box_connect(self, signal_name, callback, *args)

    monkeypatch.setattr(Gtk.Box, "connect", _spy_box_connect)

    class _StubTooltip:
        def __init__(self):
            self.text = None

        def set_text(self, value):
            self.text = value

    def _query_tip(widget):
        cb = query_handlers[widget]
        tip = _StubTooltip()
        shown = cb(widget, 0, 0, False, tip)
        return shown, tip.text

    _col, handlers = _capture_factory_handlers(
        monkeypatch,
        Gtk,
        lambda: widgets_mod._make_two_line_column(
            "Package",
            lambda it: it.package_id,
            lambda it: f"{it.source} · {it.source_scope}" if it.source else "",
            expand=True,
            monospace_subtitle=True,
        ),
    )
    list_item = _StubListItem()
    handlers["setup"](None, list_item)
    cell = list_item.get_child()
    assert isinstance(cell, Gtk.Box)
    assert cell.get_has_tooltip() is True
    assert cell.get_tooltip_text() is None
    primary = cell.get_first_child()
    subtitle = cell.get_last_child()
    assert isinstance(primary, Gtk.Label)
    assert isinstance(subtitle, Gtk.Label)
    assert primary.get_use_markup() is False
    assert subtitle.get_use_markup() is False
    assert primary.get_ellipsize() == Pango.EllipsizeMode.END
    assert subtitle.get_ellipsize() == Pango.EllipsizeMode.END
    assert subtitle.has_css_class("dim-label")
    assert subtitle.has_css_class("caption")
    assert subtitle.has_css_class("monospace")

    item = UpdateItem(
        source="flatpak",
        source_scope="user",
        package_id="org.gnome.Calculator",
        qualified_id="flatpak:org.gnome.Calculator",
        urgency="Feature",
        current_version="46.0",
        available_version="47.0",
        download_size_bytes=2 * 1024 * 1024,
        download_size_label="2.0 MB",
        status_label="Pending",
    )
    list_item.set_item(item)
    handlers["bind"](None, list_item)
    assert primary.get_text() == "org.gnome.Calculator"
    assert subtitle.get_text() == "flatpak · user"
    assert subtitle.get_visible() is True
    assert _query_tip(cell) == (True, "org.gnome.Calculator\nflatpak · user")

    # (a) Rebinding recycled two-line cell to an item with empty subtitle hides subtitle
    # and updates lazy tooltip to primary-only; unbind clears lazy tooltip completely.
    item_no_sub = UpdateItem(
        source="",
        source_scope="",
        package_id="standalone-pkg",
        qualified_id="standalone-pkg",
        urgency="Unknown",
        current_version="1.0",
        available_version="1.1",
        download_size_bytes=512 * 1024,
        download_size_label="512.0 KB",
        status_label="Pending",
    )
    list_item.set_item(item_no_sub)
    handlers["bind"](None, list_item)
    assert primary.get_text() == "standalone-pkg"
    assert subtitle.get_text() == ""
    assert subtitle.get_visible() is False
    assert _query_tip(cell) == (True, "standalone-pkg")

    handlers["unbind"](None, list_item)
    assert _query_tip(cell) == (False, None)

    # Size & Status column updates live, uses lazy tooltip, and applies semantic CSS classes.
    _scol, shandlers = _capture_factory_handlers(
        monkeypatch, Gtk, lambda: widgets_mod._make_size_status_column("Size & Status")
    )
    s_item = _StubListItem()
    shandlers["setup"](None, s_item)
    s_cell = s_item.get_child()
    assert s_cell.get_has_tooltip() is True
    assert s_cell.get_tooltip_text() is None
    size_lbl = s_cell.get_first_child()
    status_lbl = s_cell.get_last_child()
    s_item.set_item(item)
    shandlers["bind"](None, s_item)
    assert size_lbl.get_text() == "2.0 MB"
    assert status_lbl.get_text() == "Pending"
    assert status_lbl.has_css_class("dim-label")
    assert _query_tip(s_cell) == (True, "2.0 MB · Pending")

    item.status_label = "Updating..."
    assert status_lbl.get_text() == "Updating..."
    assert status_lbl.has_css_class("cell-accent")
    assert _query_tip(s_cell) == (True, "2.0 MB · Updating...")

    item.status_label = "Done"
    assert status_lbl.get_text() == "Done"
    assert status_lbl.has_css_class("cell-success")
    assert not status_lbl.has_css_class("cell-accent")
    assert _query_tip(s_cell) == (True, "2.0 MB · Done")

    # (b) Rebinding directly to a second item WITHOUT unbind disconnects the first item's
    # notify::status-label handler so mutating the first item never leaks into the cell.
    s_item.set_item(item_no_sub)
    shandlers["bind"](None, s_item)
    assert size_lbl.get_text() == "512.0 KB"
    assert status_lbl.get_text() == "Pending"
    assert _query_tip(s_cell) == (True, "512.0 KB · Pending")

    item.status_label = "Failed"
    assert status_lbl.get_text() == "Pending"
    assert status_lbl.has_css_class("dim-label")
    assert not status_lbl.has_css_class("cell-danger")
    assert _query_tip(s_cell) == (True, "512.0 KB · Pending")

    item_no_sub.status_label = "Updating..."
    assert status_lbl.get_text() == "Updating..."
    assert status_lbl.has_css_class("cell-accent")
    assert _query_tip(s_cell) == (True, "512.0 KB · Updating...")

    # Unbinding disconnects notifications and clears the lazy tooltip.
    shandlers["unbind"](None, s_item)
    item_no_sub.status_label = "Failed"
    assert status_lbl.get_text() == "Updating..."
    assert _query_tip(s_cell) == (False, None)


def test_all_four_views_use_sort_list_model_with_working_column_sorters():
    from ulum.gui.models import HistoryItem, InstalledAppItem, LeftoverItem, UpdateItem

    Gtk, _Adw, win = _create_window()
    try:
        for prefix in ("upd", "inst", "leftover", "hist"):
            sort_model = getattr(win, f"{prefix}_sort_model")
            selection = getattr(win, f"{prefix}_selection")
            view = getattr(win, f"{prefix}_view")
            assert isinstance(sort_model, Gtk.SortListModel), f"{prefix} must use Gtk.SortListModel"
            assert selection.get_model() is sort_model
            assert sort_model.get_sorter() is view.get_sorter()

        # 1. Updates: Package, Version, Urgency (incl. None/unknown), Size (numeric bytes)
        win.upd_store.splice(0, win.upd_store.get_n_items(), [
            UpdateItem("apt", "system", "zlib1g", "apt:zlib1g", "Unknown", "1.2", "1.3", 100 * 1024, "100.0 KB"),
            UpdateItem("apt", "system", "curl", "apt:curl", "Security", "8.5", "8.6", 2 * 1024 * 1024, "2.0 MB"),
            UpdateItem("flatpak", "user", "gimp", "flatpak:gimp", "Feature", "2.10", "3.0", 512 * 1024, "512.0 KB"),
            UpdateItem("snap", "system", "mystery", "snap:mystery", None, "0.9", "0.9.5", 64 * 1024, "64.0 KB"),
        ])
        win.upd_view.sort_by_column(_column_by_title(win.upd_view, "Package"), Gtk.SortType.ASCENDING)
        assert [it.package_id for it in _model_items(win.upd_sort_model)] == ["curl", "gimp", "mystery", "zlib1g"]

        win.upd_view.sort_by_column(_column_by_title(win.upd_view, "Version"), Gtk.SortType.ASCENDING)
        assert [it.available_version for it in _model_items(win.upd_sort_model)] == ["0.9.5", "1.3", "3.0", "8.6"]

        win.upd_view.sort_by_column(_column_by_title(win.upd_view, "Urgency"), Gtk.SortType.ASCENDING)
        assert [it.urgency for it in _model_items(win.upd_sort_model)] == ["Security", "Feature", "Unknown", None]

        win.upd_view.sort_by_column(_column_by_title(win.upd_view, "Size & Status"), Gtk.SortType.DESCENDING)
        assert [it.package_id for it in _model_items(win.upd_sort_model)] == ["curl", "gimp", "zlib1g", "mystery"]

        # 2. Installed: Package, Type, Source & Scope, Version
        win.inst_store.splice(0, win.inst_store.get_n_items(), [
            InstalledAppItem("apt:vim", "Vim", "apt", "system", "9.0", kind_label="App"),
            InstalledAppItem("flatpak:org.blender.Blender", "Blender", "flatpak", "user", "4.2", is_runtime=False, kind_label="App"),
            InstalledAppItem("snap:core22", "core22", "snap", "system", "22.0", is_runtime=True, kind_label="Base"),
            InstalledAppItem("flatpak:org.gnome.Platform", "GNOME Platform", "flatpak", "system", "46.0", is_runtime=True, kind_label="Runtime"),
        ])
        win.inst_view.sort_by_column(_column_by_title(win.inst_view, "Package"), Gtk.SortType.ASCENDING)
        assert [it.display_name for it in _model_items(win.inst_sort_model)] == [
            "Blender",
            "core22",
            "GNOME Platform",
            "Vim",
        ]
        win.inst_view.sort_by_column(_column_by_title(win.inst_view, "Type"), Gtk.SortType.ASCENDING)
        assert [it.kind_label for it in _model_items(win.inst_sort_model)] == ["App", "App", "Base", "Runtime"]

        win.inst_view.sort_by_column(_column_by_title(win.inst_view, "Source & Scope"), Gtk.SortType.ASCENDING)
        assert [(it.source, it.source_scope) for it in _model_items(win.inst_sort_model)] == [
            ("apt", "system"),
            ("flatpak", "system"),
            ("flatpak", "user"),
            ("snap", "system"),
        ]
        win.inst_view.sort_by_column(_column_by_title(win.inst_view, "Version"), Gtk.SortType.ASCENDING)
        assert [it.installed_version for it in _model_items(win.inst_sort_model)] == ["22.0", "4.2", "46.0", "9.0"]

        # 3. Leftovers: Path & Evidence, Type, Size (numeric bytes), Confidence (incl. None/unknown)
        win.leftover_store.splice(0, win.leftover_store.get_n_items(), [
            LeftoverItem("/home/u/.config/zed", "config", "LOW", 500 * 1024, "500.0 KB", "unmatched"),
            LeftoverItem("/home/u/.cache/alpha", "cache", "VERIFIED", 10 * 1024 * 1024, "10.0 MB", "removed app"),
            LeftoverItem("/home/u/.local/share/mid", "data", "HIGH", 2 * 1024 * 1024, "2.0 MB", "orphan"),
            LeftoverItem("/home/u/.local/state/unk", "state", None, 128 * 1024, "128.0 KB", "mystery"),
        ])
        win.leftover_view.sort_by_column(_column_by_title(win.leftover_view, "Path & Evidence"), Gtk.SortType.ASCENDING)
        assert [it.path for it in _model_items(win.leftover_sort_model)] == [
            "/home/u/.cache/alpha",
            "/home/u/.config/zed",
            "/home/u/.local/share/mid",
            "/home/u/.local/state/unk",
        ]
        win.leftover_view.sort_by_column(_column_by_title(win.leftover_view, "Type"), Gtk.SortType.ASCENDING)
        assert [it.candidate_type for it in _model_items(win.leftover_sort_model)] == [
            "cache",
            "config",
            "data",
            "state",
        ]
        win.leftover_view.sort_by_column(_column_by_title(win.leftover_view, "Size"), Gtk.SortType.DESCENDING)
        assert [it.estimated_size_bytes for it in _model_items(win.leftover_sort_model)] == [
            10 * 1024 * 1024,
            2 * 1024 * 1024,
            500 * 1024,
            128 * 1024,
        ]
        win.leftover_view.sort_by_column(_column_by_title(win.leftover_view, "Confidence"), Gtk.SortType.ASCENDING)
        assert [it.confidence for it in _model_items(win.leftover_sort_model)] == ["VERIFIED", "HIGH", "LOW", None]

        # 4. History: ID (numeric), Operation / Source, Target / Package, Status, Date
        win.hist_store.splice(0, win.hist_store.get_n_items(), [
            HistoryItem("10", "UPDATE", "apt:vim", "success", "2026-12-20 10:00:00"),
            HistoryItem("2", "REMOVE", "apt:nano", "failed", "2026-12-24 08:00:00"),
            HistoryItem("3", "CLEAN", "apt:curl", "cancelled", "2026-12-22 12:00:00"),
        ])
        win.hist_view.sort_by_column(_column_by_title(win.hist_view, "ID"), Gtk.SortType.ASCENDING)
        assert [it.row_id for it in _model_items(win.hist_sort_model)] == ["2", "3", "10"]

        win.hist_view.sort_by_column(_column_by_title(win.hist_view, "Operation / Source"), Gtk.SortType.ASCENDING)
        assert [it.kind for it in _model_items(win.hist_sort_model)] == ["CLEAN", "REMOVE", "UPDATE"]

        win.hist_view.sort_by_column(_column_by_title(win.hist_view, "Target / Package"), Gtk.SortType.ASCENDING)
        assert [it.target for it in _model_items(win.hist_sort_model)] == ["apt:curl", "apt:nano", "apt:vim"]

        win.hist_view.sort_by_column(_column_by_title(win.hist_view, "Status"), Gtk.SortType.ASCENDING)
        assert [it.status for it in _model_items(win.hist_sort_model)] == ["cancelled", "failed", "success"]

        win.hist_view.sort_by_column(_column_by_title(win.hist_view, "Date"), Gtk.SortType.DESCENDING)
        assert [it.row_id for it in _model_items(win.hist_sort_model)] == ["2", "3", "10"]
        win.hist_view.sort_by_column(_column_by_title(win.hist_view, "Date"), Gtk.SortType.ASCENDING)
        assert [it.row_id for it in _model_items(win.hist_sort_model)] == ["10", "3", "2"]
    finally:
        win.destroy()


def _is_descendant(widget, ancestor) -> bool:
    cur = widget.get_parent()
    while cur is not None:
        if cur is ancestor:
            return True
        cur = cur.get_parent()
    return False


def test_filter_strip_contains_select_all_and_actions_move_to_selection_bar():
    Gtk, _Adw, win = _create_window()
    try:
        from ulum.gui.widgets import SelectionBar

        # Filter strips hold Select all on both Updates and Leftovers
        assert hasattr(win, "upd_filter_bar")
        assert _is_descendant(win.chk_upd_select_all, win.upd_filter_bar)
        assert _is_descendant(win.upd_source_dropdown, win.upd_filter_bar)
        assert _is_descendant(win.upd_urgency_dropdown, win.upd_filter_bar)

        assert hasattr(win, "leftover_filter_bar")
        assert _is_descendant(win.chk_leftover_select_all, win.leftover_filter_bar)

        # Bottom contextual SelectionBars exist and are Gtk.Revealer subclasses
        for attr in ("upd_selection_bar", "inst_selection_bar", "leftover_selection_bar"):
            bar = getattr(win, attr)
            assert isinstance(bar, SelectionBar)
            assert isinstance(bar, Gtk.Revealer)
            assert bar.get_transition_type() == Gtk.RevealerTransitionType.SLIDE_UP
            assert bar.get_reveal_child() is False

        # Selection-dependent actions live inside each view's SelectionBar
        for btn in (win.btn_update_selected, win.btn_hold_selected, win.btn_changelog):
            assert _is_descendant(btn, win.upd_selection_bar)
            assert btn.get_sensitive() is False

        for btn in (win.btn_uninstall, win.btn_complete_uninstall, win.btn_inspect_deps):
            assert _is_descendant(btn, win.inst_selection_bar)
            assert btn.get_sensitive() is False

        for btn in (win.btn_delete_leftovers, win.btn_ignore_leftovers):
            assert _is_descendant(btn, win.leftover_selection_bar)
            assert btn.get_sensitive() is False
    finally:
        win.destroy()


def test_selection_bar_reveals_hides_and_updates_sensitivity(temp_db):
    from ulum.core.models import (
        ApplicationRecord,
        CleanupCandidate,
        ConfidenceLevel,
        ScopeType,
        SourceType,
        UpdateRecord,
    )

    _Gtk, _Adw, win = _create_window()
    try:
        repo, _ = temp_db
        win.repo = repo
        win.orchestrator.repo = repo

        # Updates view
        repo.save_updates(
            [
                UpdateRecord(
                    ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "pkg-a", "pkg-a", "1.0"),
                    "2.0",
                ),
                UpdateRecord(
                    ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "pkg-b", "pkg-b", "1.0"),
                    "2.0",
                ),
            ]
        )
        win.reload_updates_data(run_home_diagnostics=False)
        assert win.upd_selection_bar.get_reveal_child() is False
        assert win.upd_selection_bar.count_label.get_text() == "0 selected"

        win.upd_store.get_item(0).selected = True
        win._update_selected_count_label()
        assert win.upd_selection_bar.get_reveal_child() is True
        assert win.upd_selection_bar.count_label.get_text() == "1 selected"
        for btn in (win.btn_update_selected, win.btn_hold_selected, win.btn_changelog):
            assert btn.get_sensitive() is True

        win.chk_upd_select_all.set_active(True)
        assert win.upd_selection_bar.count_label.get_text() == "2 selected"

        win.chk_upd_select_all.set_active(False)
        assert win.upd_selection_bar.get_reveal_child() is False
        assert win.upd_selection_bar.count_label.get_text() == "0 selected"
        for btn in (win.btn_update_selected, win.btn_hold_selected, win.btn_changelog):
            assert btn.get_sensitive() is False

        # Leftovers view
        repo.save_cleanup_candidates(
            [
                CleanupCandidate(
                    path="/tmp/ulum-t5-leftover-1",
                    candidate_type="cache",
                    evidence="orphan",
                    confidence=ConfidenceLevel.VERIFIED,
                    estimated_size_bytes=1024,
                ),
                CleanupCandidate(
                    path="/tmp/ulum-t5-leftover-2",
                    candidate_type="config",
                    evidence="orphan",
                    confidence=ConfidenceLevel.PROBABLE,
                    estimated_size_bytes=2048,
                ),
            ],
            source="system",
            package_id="<residual>",
        )
        win.reload_leftovers_from_db()
        assert win.leftover_selection_bar.get_reveal_child() is False
        assert win.leftover_selection_bar.count_label.get_text() == "0 selected"
        assert win.btn_delete_leftovers.get_sensitive() is False
        assert win.btn_ignore_leftovers.get_sensitive() is False

        win.chk_leftover_select_all.set_active(True)
        assert win.leftover_selection_bar.get_reveal_child() is True
        assert win.leftover_selection_bar.count_label.get_text() == "2 selected"
        assert win.btn_delete_leftovers.get_sensitive() is True
        assert win.btn_ignore_leftovers.get_sensitive() is True

        win.chk_leftover_select_all.set_active(False)
        assert win.leftover_selection_bar.get_reveal_child() is False
        assert win.leftover_selection_bar.count_label.get_text() == "0 selected"
        assert win.btn_delete_leftovers.get_sensitive() is False
        assert win.btn_ignore_leftovers.get_sensitive() is False
    finally:
        win.destroy()


def test_filtering_out_last_checked_update_hides_selection_bar(temp_db):
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord

    _Gtk, _Adw, win = _create_window()
    try:
        repo, _ = temp_db
        win.repo = repo
        win.orchestrator.repo = repo
        repo.save_updates(
            [
                UpdateRecord(
                    ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.0"),
                    "8.1",
                    urgency="Security",
                ),
                UpdateRecord(
                    ApplicationRecord(
                        SourceType.FLATPAK, ScopeType.USER, "org.gimp.GIMP", "GIMP", "2.10"
                    ),
                    "3.0",
                    urgency="Feature",
                ),
            ]
        )
        win.reload_updates_data(run_home_diagnostics=False)

        # Check only the APT Security update
        apt_item = next(
            win.upd_store.get_item(i)
            for i in range(win.upd_store.get_n_items())
            if win.upd_store.get_item(i).source == "apt"
        )
        apt_item.selected = True
        win._update_selected_count_label()
        assert win.upd_selection_bar.get_reveal_child() is True
        assert win.btn_update_selected.get_sensitive() is True

        # Source filter hides the checked row -> bar hides and buttons disable immediately
        win.upd_source_dropdown.set_selected(2)  # "flatpak"
        assert win.upd_selection_bar.get_reveal_child() is False
        assert win.upd_selection_bar.count_label.get_text() == "0 selected"
        assert win.btn_update_selected.get_sensitive() is False

        # Restore source filter -> checked row returns and bar reveals again
        win.upd_source_dropdown.set_selected(0)  # "All Sources"
        assert win.upd_selection_bar.get_reveal_child() is True
        assert win.upd_selection_bar.count_label.get_text() == "1 selected"
        assert win.btn_update_selected.get_sensitive() is True

        # Urgency filter hides the checked row -> bar hides and buttons disable immediately
        win.upd_urgency_dropdown.set_selected(3)  # "Feature"
        assert win.upd_selection_bar.get_reveal_child() is False
        assert win.upd_selection_bar.count_label.get_text() == "0 selected"
        assert win.btn_update_selected.get_sensitive() is False
    finally:
        win.destroy()


def test_installed_selection_bar_tracks_row_selection(temp_db):
    from ulum.gui.models import InstalledAppItem

    _Gtk, _Adw, win = _create_window()
    try:
        win.inst_store.splice(0, win.inst_store.get_n_items(), [])
        assert win.inst_selection_bar.get_reveal_child() is False
        assert win.inst_selection_bar.count_label.get_text() == "0 selected"
        for btn in (win.btn_uninstall, win.btn_complete_uninstall, win.btn_inspect_deps):
            assert btn.get_sensitive() is False

        win.inst_store.splice(
            0,
            0,
            [InstalledAppItem("apt:vim", "Vim", "apt", "system", "9.0", kind_label="App")],
        )
        # Nothing auto-selected until the user selects a row
        assert win.inst_selection.get_selected_item() is None
        assert win.inst_selection_bar.get_reveal_child() is False
        for btn in (win.btn_uninstall, win.btn_complete_uninstall, win.btn_inspect_deps):
            assert btn.get_sensitive() is False

        win.inst_selection.set_selected(0)
        assert win.inst_selection_bar.get_reveal_child() is True
        assert win.inst_selection_bar.count_label.get_text() == "1 selected"
        for btn in (win.btn_uninstall, win.btn_complete_uninstall, win.btn_inspect_deps):
            assert btn.get_sensitive() is True

        # Filtering out all rows clears selection and hides/disables single-row actions
        win.search_entry.set_text("nonexistent-package-xyz")
        win.search_entry.emit("search-changed")
        assert win.inst_selection.get_selected_item() is None
        assert win.inst_selection_bar.get_reveal_child() is False
        assert win.inst_selection_bar.count_label.get_text() == "0 selected"
        for btn in (win.btn_uninstall, win.btn_complete_uninstall, win.btn_inspect_deps):
            assert btn.get_sensitive() is False

        win.search_entry.set_text("")
        win.search_entry.emit("search-changed")
        assert win.inst_sort_model.get_n_items() == 1
        assert win.inst_selection_bar.get_reveal_child() is False

        win.inst_selection.set_selected(0)
        assert win.inst_selection.get_selected_item() is not None
        assert win.inst_selection_bar.get_reveal_child() is True
        for btn in (win.btn_uninstall, win.btn_complete_uninstall, win.btn_inspect_deps):
            assert btn.get_sensitive() is True
    finally:
        win.destroy()


def test_updates_and_installed_stack_states_and_clear_filters(temp_db):
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord
    from ulum.gui.models import InstalledAppItem

    Gtk, Adw, win = _create_window()
    try:
        repo, _ = temp_db
        win.repo = repo
        win.orchestrator.repo = repo

        # Updates stack must expose all four named states.
        for name in ("loading", "empty", "filtered_empty", "list"):
            assert win.upd_stack.get_child_by_name(name) is not None, (
                f"Updates stack missing child {name!r}"
            )

        # Never checked -> empty state must NOT claim "All Caught Up".
        win.reload_updates_data(run_home_diagnostics=False)
        assert win.upd_stack.get_visible_child_name() == "empty"
        assert "all caught up" not in (win.upd_empty_page.get_title() or "").lower()

        # Busy / loading state must show "loading" and spin the spinner.
        win._set_fetch_busy("updates", True)
        assert win.upd_stack.get_visible_child_name() == "loading"
        assert win.upd_loading_spinner.get_spinning() is True
        win._set_fetch_busy("updates", False)
        assert win.upd_loading_spinner.get_spinning() is False

        # Checked with 0 updates -> "All Caught Up".
        repo.set_setting("last_check_at", "2026-12-25T10:00:00+00:00")
        win.reload_updates_data(run_home_diagnostics=False)
        assert win.upd_stack.get_visible_child_name() == "empty"
        assert (win.upd_empty_page.get_title() or "") == "All Caught Up"

        # With updates present -> "list".
        repo.save_updates(
            [
                UpdateRecord(
                    ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.0"),
                    "8.1",
                    urgency="Feature",
                )
            ]
        )
        win.reload_updates_data(run_home_diagnostics=False)
        assert win.upd_stack.get_visible_child_name() == "list"

        # Filter hides all rows -> "filtered_empty" (NOT "empty").
        win.upd_source_dropdown.set_selected(2)  # flatpak
        assert win.upd_stack.get_visible_child_name() == "filtered_empty"
        assert isinstance(win.upd_filtered_empty_page, Adw.StatusPage)

        # Clicking Clear Filters resets dropdowns and restores "list".
        win.upd_urgency_dropdown.set_selected(1)  # Security
        win.btn_upd_clear_filters.emit("clicked")
        assert win.upd_source_dropdown.get_selected() == 0
        assert win.upd_urgency_dropdown.get_selected() == 0
        assert win.upd_stack.get_visible_child_name() == "list"

        # Installed stack must also expose all four named states.
        for name in ("loading", "empty", "filtered_empty", "list"):
            assert win.inst_stack.get_child_by_name(name) is not None, (
                f"Installed stack missing child {name!r}"
            )

        win.inst_store.splice(0, win.inst_store.get_n_items(), [])
        assert win.inst_stack.get_visible_child_name() == "empty"

        win._set_fetch_busy("installed", True)
        assert win.inst_stack.get_visible_child_name() == "loading"
        win._set_fetch_busy("installed", False)

        win.inst_store.splice(
            0,
            0,
            [InstalledAppItem("apt:vim", "Vim", "apt", "system", "9.0", kind_label="App")],
        )
        assert win.inst_stack.get_visible_child_name() == "list"

        win.search_entry.set_text("no-such-pkg-zzz")
        win.search_entry.emit("search-changed")
        assert win.inst_stack.get_visible_child_name() == "filtered_empty"

        win.source_dropdown.set_selected(2)
        win.kind_dropdown.set_selected(1)
        win.btn_inst_clear_filters.emit("clicked")
        assert win.search_entry.get_text() == ""
        assert win.source_dropdown.get_selected() == 0
        assert win.kind_dropdown.get_selected() == 0
        assert win.inst_stack.get_visible_child_name() == "list"
    finally:
        win.destroy()


def test_check_updates_uses_detailed_and_reveals_failure_banner(temp_db, monkeypatch):
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord

    _Gtk, Adw, win = _create_window()
    try:
        repo, _ = temp_db
        win.repo = repo
        win.orchestrator.repo = repo
        assert isinstance(win.upd_failure_banner, Adw.Banner)
        assert win.upd_failure_banner.get_revealed() is False

        calls = []
        upd = UpdateRecord(
            ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "openssl", "openssl", "3.0"),
            "3.1",
        )

        def _fake_check_detailed(refresh=False, source=None, timeout=30.0):
            calls.append(refresh)
            if len(calls) == 1:
                return {
                    "updates": [upd],
                    "source_status": {
                        "apt": {"status": "success", "elapsed": 0.1, "count": 1, "error": None},
                        "flatpak": {
                            "status": "failed",
                            "elapsed": 0.2,
                            "count": 0,
                            "error": "Timed out after 30s",
                        },
                    },
                    "is_cached": False,
                }
            return {
                "updates": [],
                "source_status": {
                    "apt": {"status": "success", "elapsed": 0.1, "count": 0, "error": None},
                    "flatpak": {"status": "success", "elapsed": 0.1, "count": 0, "error": None},
                },
                "is_cached": False,
            }

        monkeypatch.setattr(win.orchestrator, "check_updates_detailed", _fake_check_detailed)
        monkeypatch.setattr(
            win.orchestrator,
            "check_updates",
            lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("Must use check_updates_detailed")),
        )
        monkeypatch.setattr(win, "run_in_background", lambda task, done: done(task(), None))
        monkeypatch.setattr(win, "toast", lambda *_a, **_kw: None)
        monkeypatch.setattr(win, "_refresh_home_async", lambda: None)

        win.on_check_updates_clicked()
        assert calls == [True]
        assert win.upd_failure_banner.get_revealed() is True
        banner_title = (win.upd_failure_banner.get_title() or "").lower()
        assert "flatpak" in banner_title
        assert "timed out" in banner_title

        # Subsequent clean check hides the failure banner.
        win.on_check_updates_clicked()
        assert calls == [True, True]
        assert win.upd_failure_banner.get_revealed() is False
    finally:
        win.destroy()


def test_fetch_busy_guards_disable_triggers_and_prevent_duplicate_jobs(monkeypatch):
    _Gtk, _Adw, win = _create_window()
    try:
        pending = []
        monkeypatch.setattr(
            win, "run_in_background", lambda task, done: pending.append((task, done))
        )
        monkeypatch.setattr("ulum.gui.window.show_error_dialog", lambda *_a, **_kw: None)
        monkeypatch.setattr(win, "toast", lambda *_a, **_kw: None)

        # Updates check
        win._select_view("updates", show_content=True)
        win.on_check_updates_clicked()
        win.on_check_updates_clicked()  # duplicate must be ignored
        assert len(pending) == 1
        assert win.btn_check_upd.get_sensitive() is False
        assert win.btn_upd_empty_check.get_sensitive() is False
        assert win.btn_home_check.get_sensitive() is False
        assert win.btn_header_action.get_sensitive() is False
        # Even on Home, contextual header action maps to Check Updates.
        win._select_view("home", show_content=True)
        assert win.btn_header_action.get_sensitive() is False
        assert win.btn_home_check.get_sensitive() is False
        # Completing with error must still re-enable buttons.
        _task, done = pending.pop()
        done(None, RuntimeError("network down"))
        assert win.btn_check_upd.get_sensitive() is True
        assert win.btn_upd_empty_check.get_sensitive() is True
        assert win.btn_home_check.get_sensitive() is True
        assert win.btn_header_action.get_sensitive() is True

        # Installed scan
        win._select_view("installed", show_content=True)
        win.on_scan_clicked()
        win.on_scan_clicked()
        assert len(pending) == 1
        assert win.btn_inst_empty_scan.get_sensitive() is False
        assert win.btn_header_action.get_sensitive() is False
        _task, done = pending.pop()
        done(None, RuntimeError("scan failed"))
        assert win.btn_inst_empty_scan.get_sensitive() is True
        assert win.btn_header_action.get_sensitive() is True

        # Leftovers scan
        win._select_view("leftovers", show_content=True)
        win.on_scan_leftovers_clicked()
        win.on_scan_leftovers_clicked()
        assert len(pending) == 1
        assert win.btn_scan_leftovers.get_sensitive() is False
        assert win.btn_leftover_empty_scan.get_sensitive() is False
        assert win.btn_header_action.get_sensitive() is False
        _task, done = pending.pop()
        done(None, RuntimeError("leftover scan failed"))
        assert win.btn_scan_leftovers.get_sensitive() is True
        assert win.btn_leftover_empty_scan.get_sensitive() is True
        assert win.btn_header_action.get_sensitive() is True

        # Doctor diagnostics
        win._select_view("doctor", show_content=True)
        win.reload_doctor_data()
        win.reload_doctor_data()
        assert len(pending) == 1
        assert win.btn_run_doctor.get_sensitive() is False
        assert win.btn_header_action.get_sensitive() is False
        _task, done = pending.pop()
        done(None, RuntimeError("doctor failed"))
        assert win.btn_run_doctor.get_sensitive() is True
        assert win.btn_header_action.get_sensitive() is True
    finally:
        win.destroy()


def test_startup_doctor_report_populates_diagnostics_immediately():
    from ulum.doctor.health import DoctorReport, HealthCheckResult

    _Gtk, Adw, win = _create_window()
    try:
        rep = DoctorReport(
            timestamp="2026-12-25T10:00:00+00:00",
            overall_status="degraded",
            exit_code=0,
            failing_checks=[],
            checks=[
                HealthCheckResult(name="distro", title="Distro & Architecture", status="ok", message="Ubuntu 24.04"),
                HealthCheckResult(name="boot_health", title="/boot Space", status="warn", message="120 MB free"),
            ],
        )
        win._apply_home_report(rep)
        rows = [w for w in _walk_widgets(win.doctor_group) if isinstance(w, Adw.ActionRow)]
        titles = [r.get_title() or "" for r in rows]
        assert not any("Click 'Run Diagnostics'" in t for t in titles)
        assert any("Distro & Architecture" in t for t in titles)
        assert any("/boot Space" in t for t in titles)
    finally:
        win.destroy()


def test_ignored_leftovers_group_lists_paths_and_restore_calls_unignore(temp_db, monkeypatch):
    Gtk, Adw, win = _create_window()
    try:
        repo, _ = temp_db
        win.repo = repo
        win.orchestrator.repo = repo
        ignored_path = "/tmp/ulum-ignored-test-dir"
        win.config.ignored_leftovers = [ignored_path]
        win.reload_ignored_leftovers()

        assert isinstance(win.ignored_leftovers_group, Adw.PreferencesGroup)
        rows = [
            w for w in _walk_widgets(win.ignored_leftovers_group) if isinstance(w, Adw.ActionRow)
        ]
        assert any((r.get_title() or "") == ignored_path for r in rows)
        target_row = next(r for r in rows if (r.get_title() or "") == ignored_path)
        restore_buttons = [
            w for w in _walk_widgets(target_row) if isinstance(w, Gtk.Button)
        ]
        assert len(restore_buttons) == 1

        unignored = []
        reloaded = []
        monkeypatch.setattr(
            win.orchestrator,
            "unignore_leftover",
            lambda p: unignored.append(p)
            or setattr(win.config, "ignored_leftovers", [x for x in win.config.ignored_leftovers if x != p])
            or True,
        )
        orig_reload_leftovers = win.reload_leftovers_from_db
        orig_reload_ignored = win.reload_ignored_leftovers
        ignored_reload_calls = []
        monkeypatch.setattr(
            win,
            "reload_ignored_leftovers",
            lambda: ignored_reload_calls.append(True) or orig_reload_ignored(),
        )
        monkeypatch.setattr(
            win,
            "reload_leftovers_from_db",
            lambda: reloaded.append("leftovers") or orig_reload_leftovers(),
        )
        monkeypatch.setattr(win, "_refresh_home_async", lambda: reloaded.append("home"))
        monkeypatch.setattr(win, "toast", lambda *_a, **_kw: None)

        restore_buttons[0].emit("clicked")
        assert unignored == [ignored_path]
        assert "leftovers" in reloaded
        assert len(ignored_reload_calls) == 1
        assert win.config.ignored_leftovers == []
        empty_rows = [
            w for w in _walk_widgets(win.ignored_leftovers_group) if isinstance(w, Adw.ActionRow)
        ]
        assert not any((r.get_title() or "") == ignored_path for r in empty_rows)
        assert any("no ignored" in (r.get_title() or "").lower() for r in empty_rows)
    finally:
        win.destroy()


def test_rollback_button_disabled_when_no_rollback_archives(monkeypatch):
    from pathlib import Path
    from ulum.gui import window as window_mod

    _Gtk, _Adw, win = _create_window()
    try:
        monkeypatch.setattr(win, "run_in_background", lambda task, done: done(task(), None))

        monkeypatch.setattr(window_mod.SelfUpdater, "list_rollback_packages", lambda: [])
        win._refresh_rollback_state_async()
        assert win.btn_rollback.get_sensitive() is False
        assert "no rollback" in (win.btn_rollback.get_tooltip_text() or "").lower()
        assert "no rollback" in (win.rollback_row.get_subtitle() or "").lower()

        fake_pkg = Path("/tmp/ulum_0.9.0_all.deb")
        monkeypatch.setattr(window_mod.SelfUpdater, "list_rollback_packages", lambda: [fake_pkg])
        win._refresh_rollback_state_async()
        assert win.btn_rollback.get_sensitive() is True
        assert fake_pkg.name in (win.rollback_row.get_subtitle() or "")
    finally:
        win.destroy()


def test_updates_empty_state_shows_incomplete_when_failure_banner_revealed(temp_db, monkeypatch):
    _Gtk, _Adw, win = _create_window()
    try:
        repo, _ = temp_db
        win.repo = repo
        win.orchestrator.repo = repo
        # Simulate a prior successful check so last_check_at is set.
        repo.set_setting("last_check_at", "2026-12-25T10:00:00+00:00")
        monkeypatch.setattr(
            win.orchestrator,
            "check_updates_detailed",
            lambda refresh=False, source=None, timeout=30.0: {
                "updates": [],
                "source_status": {
                    "apt": {"status": "success", "elapsed": 0.1, "count": 0, "error": None},
                    "flatpak": {
                        "status": "failed",
                        "elapsed": 0.2,
                        "count": 0,
                        "error": "Connection reset",
                    },
                },
                "is_cached": False,
            },
        )
        monkeypatch.setattr(win, "run_in_background", lambda task, done: done(task(), None))
        monkeypatch.setattr(win, "toast", lambda *_a, **_kw: None)
        monkeypatch.setattr(win, "_refresh_home_async", lambda: None)

        win.on_check_updates_clicked()
        assert win.upd_failure_banner.get_revealed() is True
        assert win.upd_stack.get_visible_child_name() == "empty"
        assert (win.upd_empty_page.get_title() or "") == "Check Incomplete"
        assert (win.upd_empty_page.get_icon_name() or "") == "dialog-warning-symbolic"
        assert "all caught up" not in (win.upd_empty_page.get_title() or "").lower()

        # Clearing the failure banner restores "All Caught Up".
        win.upd_failure_banner.set_revealed(False)
        win._sync_updates_stack_state()
        assert (win.upd_empty_page.get_title() or "") == "All Caught Up"
    finally:
        win.destroy()


def test_toast_disables_pango_markup_for_special_chars_in_paths(monkeypatch):
    _Gtk, Adw, win = _create_window()
    try:
        captured = []
        orig_add = Adw.ToastOverlay.add_toast

        def _spy_add(self_overlay, toast_obj):
            captured.append(toast_obj)
            return orig_add(self_overlay, toast_obj)

        monkeypatch.setattr(Adw.ToastOverlay, "add_toast", _spy_add)
        tricky_path = "/tmp/my & app <test> dir"
        win.toast(f"Restored leftover path: {tricky_path}")

        assert len(captured) == 1
        toast_obj = captured[0]
        assert toast_obj.get_use_markup() is False
        assert toast_obj.get_title() == f"Restored leftover path: {tricky_path}"
    finally:
        win.destroy()


def test_home_uses_balanced_2x2_grid_without_nested_boxed_list_and_collapses_on_breakpoint():
    Gtk, Adw, win = _create_window()
    try:
        assert hasattr(win, "home_grid")
        grid = win.home_grid
        assert isinstance(grid, Gtk.Grid)
        assert grid.get_column_homogeneous() is True
        assert grid.get_row_spacing() == 12
        assert grid.get_column_spacing() == 12

        cards = list(win._home_cards)
        assert len(cards) == 4
        for idx, (col, row) in enumerate(((0, 0), (1, 0), (0, 1), (1, 1))):
            c, r, w, h = grid.query_child(cards[idx])
            assert (c, r, w, h) == (col, row, 1, 1)

        # No nested .boxed-list inside any .card.bento-card on Home.
        home_widget = win.view_stack.get_child_by_name("home")
        assert home_widget is not None
        for widget in _walk_widgets(home_widget):
            if widget.has_css_class("card") and widget.has_css_class("bento-card"):
                for desc in _walk_widgets(widget):
                    assert not desc.has_css_class("boxed-list"), (
                        "Must not nest .boxed-list inside .card.bento-card"
                    )

        # Quick Actions rows disable Pango markup so '&' never warns.
        qa_rows = [
            w for w in _walk_widgets(home_widget)
            if isinstance(w, Adw.ActionRow) and "Clean Orphans" in (w.get_title() or "")
        ]
        assert len(qa_rows) == 1
        assert qa_rows[0].get_use_markup() is False

        # Collapsing via breakpoint switches to 1 column; unapplying restores 2×2.
        assert hasattr(win, "home_breakpoint")
        win.home_breakpoint.emit("apply")
        for idx, (col, row) in enumerate(((0, 0), (0, 1), (0, 2), (0, 3))):
            c, r, w, h = grid.query_child(cards[idx])
            assert (c, r, w, h) == (col, row, 1, 1)

        win.home_breakpoint.emit("unapply")
        for idx, (col, row) in enumerate(((0, 0), (1, 0), (0, 1), (1, 1))):
            c, r, w, h = grid.query_child(cards[idx])
            assert (c, r, w, h) == (col, row, 1, 1)
    finally:
        win.destroy()


def test_home_deduction_chips_show_visible_points_and_guard_missing_box(monkeypatch):
    from ulum.gui import window as window_mod

    Gtk, _Adw, win = _create_window()
    try:
        long_factor = "Pending security updates across APT and Flatpak runtime packages"
        monkeypatch.setattr(
            window_mod,
            "calculate_health_score",
            lambda *_a, **_kw: {
                "score": 72,
                "status": "Needs Attention",
                "deductions": [{"factor": long_factor, "points": -28}],
            },
        )
        monkeypatch.setattr(
            window_mod.SystemDoctor,
            "run_all_checks",
            lambda check_online=False: type("Doc", (), {"checks": [], "ok": True})(),
        )
        win.reload_home_data()
        chips = [w for w in _walk_widgets(win.deductions_box) if isinstance(w, Gtk.Button)]
        assert len(chips) == 1
        chip_text = chips[0].get_child().get_text()
        assert "-28" in chip_text
        assert long_factor in chip_text

        # When deductions_box is absent, lbl_health_deductions must remain visible.
        del win.deductions_box
        win.reload_home_data()
        assert win.lbl_health_deductions.get_visible() is True
        assert long_factor in win.lbl_health_deductions.get_text()
    finally:
        win.destroy()


def test_filter_bars_are_wrapping_flowboxes():
    Gtk, _Adw, win = _create_window()
    try:
        for bar_name, expected_children in (
            (
                "upd_filter_bar",
                (win.chk_upd_select_all, win.upd_source_dropdown, win.upd_urgency_dropdown),
            ),
            (
                "inst_filter_bar",
                (win.search_entry, win.source_dropdown, win.kind_dropdown),
            ),
            (
                "leftover_filter_bar",
                (win.chk_leftover_select_all,),
            ),
        ):
            bar = getattr(win, bar_name)
            assert isinstance(bar, Gtk.FlowBox), f"{bar_name} must be a Gtk.FlowBox"
            assert bar.get_selection_mode() == Gtk.SelectionMode.NONE
            assert bar.get_homogeneous() is False
            assert bar.get_row_spacing() == 6
            assert bar.get_column_spacing() == 8
            descendants = set(_walk_widgets(bar))
            for child in expected_children:
                assert child in descendants, f"{child} missing from {bar_name}"
    finally:
        win.destroy()


def test_self_status_row_does_not_pack_two_buttons_in_suffix():
    Gtk, Adw, win = _create_window()
    try:
        assert hasattr(win, "self_status_row")
        assert isinstance(win.self_status_row, Adw.ActionRow)
        suffix_buttons = [
            w for w in _walk_widgets(win.self_status_row) if isinstance(w, Gtk.Button)
        ]
        assert suffix_buttons == [], (
            f"self_status_row must not pack buttons into its narrow suffix; found {suffix_buttons}"
        )

        # Both buttons remain accessible inside a wrapping Gtk.FlowBox in the same PreferencesGroup.
        assert win.btn_check_self.get_ancestor(Adw.PreferencesGroup) is win.self_status_row.get_ancestor(
            Adw.PreferencesGroup
        )
        assert win.btn_upgrade_self.get_ancestor(Adw.PreferencesGroup) is win.self_status_row.get_ancestor(
            Adw.PreferencesGroup
        )
        btn_flow = win.btn_check_self.get_ancestor(Gtk.FlowBox)
        assert btn_flow is not None
        assert win.btn_upgrade_self.get_ancestor(Gtk.FlowBox) is btn_flow
        assert btn_flow.get_selection_mode() == Gtk.SelectionMode.NONE
        assert hasattr(win, "lbl_upgrade_btn")
    finally:
        win.destroy()


def test_narrow_360px_minimum_widths_fit_without_overflow():
    Gtk, _Adw, win = _create_window()
    try:
        max_inner = 360 - 28  # 14px left/right view margins

        for name in ("upd_filter_bar", "inst_filter_bar", "leftover_filter_bar"):
            mn, _nat, _, _ = getattr(win, name).measure(Gtk.Orientation.HORIZONTAL, -1)
            assert mn <= max_inner, f"{name} min width {mn}px exceeds {max_inner}px"

        hist_linked = win.btn_hist_all.get_parent()
        mn_hist, _nat, _, _ = hist_linked.measure(Gtk.Orientation.HORIZONTAL, -1)
        assert mn_hist <= max_inner, f"History linked toggles min width {mn_hist}px exceeds {max_inner}px"

        mn_self, _nat, _, _ = win.self_status_row.measure(Gtk.Orientation.HORIZONTAL, -1)
        assert mn_self <= 320, f"self_status_row min width {mn_self}px crowds title at 360px"

        btn_flow = win.btn_check_self.get_ancestor(Gtk.FlowBox)
        if btn_flow is not None:
            mn_bf, _nat, _, _ = btn_flow.measure(Gtk.Orientation.HORIZONTAL, -1)
            assert mn_bf <= max_inner, f"self update button FlowBox min width {mn_bf}px exceeds {max_inner}px"

        # Revealed SelectionBars must fit cleanly inside 332px without horizontal overflow.
        win.btn_update_selected.get_child().get_last_child().set_text("Update Selected (12)")
        for name in ("upd_selection_bar", "inst_selection_bar", "leftover_selection_bar"):
            bar = getattr(win, name)
            bar.set_count(12)
            mn_bar, _nat, _, _ = bar.measure(Gtk.Orientation.HORIZONTAL, -1)
            assert mn_bar <= max_inner, f"{name} min width {mn_bar}px exceeds {max_inner}px"
    finally:
        win.destroy()


def test_app_registers_accelerators_and_quit_action(monkeypatch):
    _Gtk, _Adw = _load_gtk()
    from gi.repository import Gio
    from ulum.gui.window import UlumApplication

    app = UlumApplication()
    app.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)

    assert set(app.get_accels_for_action("win.refresh")) == {"F5", "<Control>r"}
    assert app.get_accels_for_action("win.search") == ["<Control>f"]
    for idx in range(1, 8):
        assert app.get_accels_for_action(f"win.nav-{idx}") == [f"<Control>{idx}"]
    assert app.get_accels_for_action("win.show-shortcuts") == ["<Control>question"]
    assert app.get_accels_for_action("app.quit") == ["<Control>q"]

    quit_action = app.lookup_action("quit")
    assert quit_action is not None
    quit_called = []
    monkeypatch.setattr(app, "quit", lambda: quit_called.append(True))
    quit_action.activate(None)
    assert quit_called == [True]


def _assert_gtk_shortcuts_window(sw, win, Gtk) -> None:
    assert isinstance(sw, Gtk.ShortcutsWindow)
    assert sw.get_transient_for() is win

    all_widgets = list(_walk_widgets(sw))
    sections = [w for w in all_widgets if isinstance(w, Gtk.ShortcutsSection)]
    groups = [w for w in all_widgets if isinstance(w, Gtk.ShortcutsGroup)]
    shortcuts = [w for w in all_widgets if isinstance(w, Gtk.ShortcutsShortcut)]

    assert sections, "ShortcutsWindow must contain at least one Gtk.ShortcutsSection"
    group_titles = [g.get_property("title") for g in groups]
    assert "General" in group_titles
    assert "Navigation" in group_titles

    accels = {sc.get_property("accelerator") for sc in shortcuts}
    assert "F5 <Control>r" in accels
    assert "<Control>f" in accels
    assert "Escape" in accels
    assert "<Control>question" in accels
    assert "<Control>q" in accels
    for idx in range(1, 8):
        assert f"<Control>{idx}" in accels


def test_build_shortcuts_window_has_grouped_sections_and_shortcuts():
    Gtk, Adw, win = _create_window()
    from gi.repository import GLib
    from ulum.gui.shortcuts import build_shortcuts_window

    try:
        if getattr(Adw, "ShortcutsDialog", None) is not None:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always", DeprecationWarning)
                dlg = build_shortcuts_window(win)
            dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
            assert dep_warnings == [], f"Unexpected DeprecationWarnings: {[str(w.message) for w in dep_warnings]}"

            try:
                assert isinstance(dlg, Adw.ShortcutsDialog)
                assert dlg.get_title() == "ULUM Shortcuts"

                dlg.present(win)
                ctx = GLib.MainContext.default()
                while ctx.pending():
                    ctx.iteration(False)

                root = dlg.get_child() if isinstance(dlg, Adw.Dialog) else dlg
                all_widgets = list(_walk_widgets(root))
                labels = {w.get_text() for w in all_widgets if isinstance(w, Gtk.Label)}
                assert "General" in labels
                assert "Navigation" in labels

                accels = {
                    w.get_accelerator()
                    for w in all_widgets
                    if isinstance(w, Adw.ShortcutLabel)
                }
                assert "F5 <Control>r" in accels
                assert "<Control>f" in accels
                assert "Escape" in accels
                assert "<Control>question" in accels
                assert "<Control>q" in accels
                for idx in range(1, 8):
                    assert f"<Control>{idx}" in accels
            finally:
                dlg.force_close()
        else:
            sw = build_shortcuts_window(win)
            try:
                _assert_gtk_shortcuts_window(sw, win, Gtk)
            finally:
                sw.destroy()
    finally:
        win.destroy()


def test_build_shortcuts_window_falls_back_to_gtk_when_adw_dialog_missing(monkeypatch):
    Gtk, Adw, win = _create_window()
    from ulum.gui.shortcuts import build_shortcuts_window

    monkeypatch.setattr(Adw, "ShortcutsDialog", None, raising=False)

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            sw = build_shortcuts_window(win)
            try:
                _assert_gtk_shortcuts_window(sw, win, Gtk)
            finally:
                sw.destroy()

            presented_sw = []
            monkeypatch.setattr(
                Gtk.ShortcutsWindow,
                "present",
                lambda self_sw: presented_sw.append(self_sw),
            )
            win.lookup_action("show-shortcuts").activate(None)
            assert len(presented_sw) == 1
            assert isinstance(presented_sw[0], Gtk.ShortcutsWindow)
            assert presented_sw[0].get_transient_for() is win
            assert win._shortcuts_window is presented_sw[0]
            presented_sw[0].emit("destroy")
            presented_sw[0].destroy()
            assert win._shortcuts_window is None
    finally:
        win.destroy()


def test_window_shortcut_actions_refresh_search_nav_and_escape(monkeypatch):
    import threading
    from ulum.gui.models import LeftoverItem, UpdateItem
    from ulum.gui.window import HEADER_ACTIONS, NAV_ITEMS

    Gtk, _Adw, win = _create_window()
    try:
        # win.nav-1 .. win.nav-7 switch views in NAV_ITEMS order.
        for idx, (view_id, _label, _icon) in enumerate(NAV_ITEMS, start=1):
            action = win.lookup_action(f"nav-{idx}")
            assert action is not None, f"Action win.nav-{idx} is not registered"
            action.activate(None)
            assert win.view_stack.get_visible_child_name() == view_id
            assert win._current_view_id == view_id

        # win.refresh dispatches to HEADER_ACTIONS on every view and no-ops on settings.
        refresh_action = win.lookup_action("refresh")
        assert refresh_action is not None
        for view_id, (_lbl, _icon, handler_name) in HEADER_ACTIONS.items():
            win._select_view(view_id, show_content=True)
            calls = []
            monkeypatch.setattr(win, handler_name, lambda c=calls, h=handler_name: c.append(h))
            refresh_action.activate(None)
            assert calls == [handler_name], f"win.refresh on {view_id!r} should call {handler_name}"
        win._select_view("settings", show_content=True)
        refresh_action.activate(None)

        # win.search focuses installed search entry and safely no-ops on views without search.
        search_action = win.lookup_action("search")
        assert search_action is not None
        focused = []
        monkeypatch.setattr(win.search_entry, "grab_focus", lambda: focused.append("inst") or True)
        win._select_view("home", show_content=True)
        search_action.activate(None)
        assert focused == []
        win._select_view("installed", show_content=True)
        search_action.activate(None)
        assert focused == ["inst"]

        # Escape controller is attached in BUBBLE phase so dialogs/popovers handle Escape first.
        controllers = win.observe_controllers()
        key_controllers = [
            controllers.get_item(i)
            for i in range(controllers.get_n_items())
            if isinstance(controllers.get_item(i), Gtk.EventControllerKey)
        ]
        assert any(
            ctrl.get_propagation_phase() == Gtk.PropagationPhase.BUBBLE
            for ctrl in key_controllers
        ), "Escape Gtk.EventControllerKey must use BUBBLE phase"

        from gi.repository import Gdk

        # Non-Escape keys are ignored.
        assert win._on_key_pressed(None, Gdk.KEY_Return, 0, 0) is False

        # Escape clears non-empty search text first.
        win._select_view("installed", show_content=True)
        win.search_entry.set_text("firefox")
        assert win._on_key_pressed(None, Gdk.KEY_Escape, 0, 0) is True
        assert win.search_entry.get_text() == ""

        # Escape dismisses revealed idle operation drawer, but NOT an active running operation.
        win.drawer.revealer.set_reveal_child(True)
        win._active_cancel_event = threading.Event()
        assert win._on_key_pressed(None, Gdk.KEY_Escape, 0, 0) is False
        assert win.drawer.revealer.get_reveal_child() is True

        win._active_cancel_event = None
        assert win._on_key_pressed(None, Gdk.KEY_Escape, 0, 0) is True
        assert win.drawer.revealer.get_reveal_child() is False

        # Escape clears checked updates when drawer is hidden.
        upd_item = UpdateItem(
            source="apt",
            source_scope="system",
            package_id="pkg-esc",
            qualified_id="apt:pkg-esc",
            urgency="Standard",
            current_version="1.0",
            available_version="2.0",
            selected=True,
        )
        win.upd_store.splice(0, win.upd_store.get_n_items(), [upd_item])
        win._select_view("updates", show_content=True)
        win._update_selected_count_label()
        assert win.btn_update_selected.get_sensitive() is True
        assert win._on_key_pressed(None, Gdk.KEY_Escape, 0, 0) is True
        assert upd_item.selected is False
        assert win.btn_update_selected.get_sensitive() is False

        # Escape clears checked leftovers when on leftovers view.
        left_item = LeftoverItem(
            path="/tmp/esc-leftover",
            candidate_type="cache",
            confidence="verified",
            estimated_size_bytes=1024,
            size_label="1.0 KB",
            evidence="test",
            selected=True,
        )
        win.leftover_store.splice(0, win.leftover_store.get_n_items(), [left_item])
        win._select_view("leftovers", show_content=True)
        win._update_leftover_selected_count_label()
        assert win._on_key_pressed(None, Gdk.KEY_Escape, 0, 0) is True
        assert left_item.selected is False

        # When nothing is left to clear or dismiss, Escape returns False.
        assert win._on_key_pressed(None, Gdk.KEY_Escape, 0, 0) is False
    finally:
        win.destroy()


def test_operation_drawer_copy_log_error_style_cancel_class_preserve_log_and_scroll_lock(monkeypatch):
    from ulum.gui.drawer import OperationDrawer

    Gtk, _Adw = _load_gtk()
    drawer = OperationDrawer(on_cancel=lambda: None)
    drawer.start("APT Upgrade")

    # Copy Log button is exposed and labelled for screen readers.
    assert hasattr(drawer, "btn_copy_log")
    assert isinstance(drawer.btn_copy_log, Gtk.Button)
    assert drawer.btn_copy_log.get_label() == "Copy Log" or any(
        isinstance(w, Gtk.Label) and w.get_text() == "Copy Log"
        for w in _walk_widgets(drawer.btn_copy_log)
    )

    # Cancel button carries destructive-action only while enabled.
    assert drawer.btn_cancel.get_sensitive() is True
    assert drawer.btn_cancel.has_css_class("destructive-action")
    assert not drawer.progress.has_css_class("error")

    # Smart scroll lock: skip auto-scroll when scrolled up above the bottom threshold.
    scroll_calls = []
    orig_scroll = drawer.log_view.scroll_to_iter
    monkeypatch.setattr(
        drawer.log_view,
        "scroll_to_iter",
        lambda *args: scroll_calls.append(args) or orig_scroll(*args),
    )

    class _FakeAdjustment:
        def __init__(self, value, page_size, upper):
            self._value = value
            self._page_size = page_size
            self._upper = upper

        def get_value(self):
            return self._value

        def get_page_size(self):
            return self._page_size

        def get_upper(self):
            return self._upper

    assert hasattr(drawer, "scroller")
    monkeypatch.setattr(
        drawer.scroller,
        "get_vadjustment",
        lambda: _FakeAdjustment(value=10.0, page_size=100.0, upper=300.0),
    )
    drawer.append_line("Scrolled up line")
    assert scroll_calls == [], "Must not auto-scroll when user scrolled up"

    # Near bottom (within 24px threshold) should auto-scroll.
    monkeypatch.setattr(
        drawer.scroller,
        "get_vadjustment",
        lambda: _FakeAdjustment(value=180.0, page_size=100.0, upper=300.0),
    )
    drawer.append_line("Near bottom line")
    assert len(scroll_calls) == 1, "Must auto-scroll when already near the bottom"

    # Copy Log copies the buffered text safely (handles headless/mocked clipboard).
    copied = []
    from gi.repository import Gdk

    class _FakeClipboard:
        def set(self, text):
            copied.append(text)

    class _FakeDisplay:
        def get_clipboard(self):
            return _FakeClipboard()

    monkeypatch.setattr(Gdk.Display, "get_default", lambda: _FakeDisplay())
    drawer.btn_copy_log.emit("clicked")
    assert len(copied) == 1
    assert "Scrolled up line" in copied[0]
    assert "Near bottom line" in copied[0]

    # Gracefully handles headless None display.
    monkeypatch.setattr(Gdk.Display, "get_default", lambda: None)
    drawer.btn_copy_log.emit("clicked")

    # Failure state adds .error on progress bar and strips .destructive-action from Cancel.
    drawer.finish("error", "Failed")
    assert drawer.progress.has_css_class("error")
    assert drawer.btn_cancel.get_sensitive() is False
    assert not drawer.btn_cancel.has_css_class("destructive-action")

    # Cancelled state also adds .error and strips .destructive-action.
    drawer.start("Retry")
    assert not drawer.progress.has_css_class("error")
    assert drawer.btn_cancel.has_css_class("destructive-action")
    drawer.finish("cancelled", "Cancelled")
    assert drawer.progress.has_css_class("error")
    assert drawer.btn_cancel.get_sensitive() is False
    assert not drawer.btn_cancel.has_css_class("destructive-action")

    # Preserves last log after hide/dismiss and clears only on next start().
    drawer.append_line("Final diagnostic line")
    drawer.finish("ok", "Finished")
    assert not drawer.progress.has_css_class("error")
    drawer.btn_close.emit("clicked")
    assert drawer.revealer.get_reveal_child() is False
    start_it = drawer.log_buffer.get_start_iter()
    end_it = drawer.log_buffer.get_end_iter()
    assert "Final diagnostic line" in drawer.log_buffer.get_text(start_it, end_it, False)

    # New operation clears the previous log.
    drawer.start("Second Op")
    assert drawer.log_buffer.get_char_count() == 0


def test_changelog_dialog_has_copy_button_in_header_bar(monkeypatch):
    from gi.repository import Gdk
    from ulum.gui.dialogs import show_changelog_dialog

    Gtk, Adw, win = _create_window()
    try:
        copied = []

        class _FakeClipboard:
            def set(self, text):
                copied.append(text)

        class _FakeDisplay:
            def get_clipboard(self):
                return _FakeClipboard()

        monkeypatch.setattr(Gdk.Display, "get_default", lambda: _FakeDisplay())
        monkeypatch.setattr(Adw.Dialog, "present", lambda *_a, **_kw: None)

        sample = "1.2.3 - Fixed critical security bug\n- Improved performance"
        dlg = show_changelog_dialog(win, "apt:curl", sample)
        header_bars = [w for w in _walk_widgets(dlg.get_child()) if isinstance(w, Adw.HeaderBar)]
        assert header_bars, "Changelog dialog must contain an Adw.HeaderBar"

        copy_buttons = []
        for hb in header_bars:
            for w in _walk_widgets(hb):
                if isinstance(w, Gtk.Button):
                    tip = (w.get_tooltip_text() or "").lower()
                    lbl = (w.get_label() or "").lower()
                    child_labels = [
                        (c.get_text() or "").lower()
                        for c in _walk_widgets(w)
                        if isinstance(c, Gtk.Label)
                    ]
                    if "copy" in tip or "copy" in lbl or any("copy" in cl for cl in child_labels):
                        copy_buttons.append(w)

        assert copy_buttons, "Changelog Adw.HeaderBar must contain a Copy button"
        copy_buttons[0].emit("clicked")
        assert copied == [sample]
    finally:
        win.destroy()


def test_history_search_refresh_and_failed_row_error_dialog(temp_db, monkeypatch):
    Gtk, Adw, win = _create_window()
    try:
        repo, _ = temp_db
        win.repo = repo

        # Search entry and Refresh button exist in History view.
        assert hasattr(win, "hist_search")
        assert isinstance(win.hist_search, Gtk.SearchEntry)
        assert hasattr(win, "btn_hist_refresh")
        assert isinstance(win.btn_hist_refresh, Gtk.Button)
        assert isinstance(win.hist_filter_model, Gtk.FilterListModel)
        assert win.hist_sort_model.get_model() is win.hist_filter_model

        # Refresh button triggers reload_history_data.
        reloads = []
        orig_reload = win.reload_history_data
        monkeypatch.setattr(win, "reload_history_data", lambda: reloads.append(True) or orig_reload())
        win.btn_hist_refresh.emit("clicked")
        assert reloads == [True]
        monkeypatch.setattr(win, "reload_history_data", orig_reload)

        # Populate one successful row and one failed row with error_summary.
        repo.record_operation_history(
            operation_type="update",
            target_id="apt:vim",
            source="apt",
            status="success",
            exit_code=0,
        )
        repo.record_operation_history(
            operation_type="update",
            target_id="apt:openssl",
            source="apt",
            status="failed",
            exit_code=100,
            error_summary="E: Could not resolve 'deb.example.invalid'",
        )
        win.reload_history_data()
        assert win.hist_sort_model.get_n_items() == 2
        assert win.hist_stack.get_visible_child_name() == "list"

        # Searching filters rows and shows filtered_empty when no row matches.
        win.hist_search.set_text("openssl")
        win.hist_search.emit("search-changed")
        assert win.hist_sort_model.get_n_items() == 1
        assert win.hist_sort_model.get_item(0).target == "apt:openssl"
        assert win.hist_stack.get_visible_child_name() == "list"

        win.hist_search.set_text("no-such-package")
        win.hist_search.emit("search-changed")
        assert win.hist_sort_model.get_n_items() == 0
        assert win.hist_stack.get_visible_child_name() == "filtered_empty"

        # Clear Search button restores full list.
        win.btn_hist_clear_search.emit("clicked")
        win.hist_search.emit("search-changed")
        assert win.hist_search.get_text() == ""
        assert win.hist_sort_model.get_n_items() == 2
        assert win.hist_stack.get_visible_child_name() == "list"

        # Activating a failed row opens an error-detail dialog with the recorded error text and Copy button.
        presented = []
        monkeypatch.setattr(
            Adw.Dialog,
            "present",
            lambda self_dlg, parent=None: presented.append((self_dlg, parent)),
        )
        failed_pos = next(
            i
            for i in range(win.hist_sort_model.get_n_items())
            if win.hist_sort_model.get_item(i).target == "apt:openssl"
        )
        win.hist_view.emit("activate", failed_pos)
        assert len(presented) == 1
        dlg, parent = presented[0]
        assert parent is win
        tv_texts = [
            w.get_buffer().get_text(
                w.get_buffer().get_start_iter(),
                w.get_buffer().get_end_iter(),
                False,
            )
            for w in _walk_widgets(dlg.get_child())
            if isinstance(w, Gtk.TextView)
        ]
        assert any("Could not resolve" in t for t in tv_texts)
        err_headers = [w for w in _walk_widgets(dlg.get_child()) if isinstance(w, Adw.HeaderBar)]
        assert err_headers
        assert any(
            isinstance(w, Gtk.Button) and "copy" in (w.get_tooltip_text() or "").lower()
            for hb in err_headers
            for w in _walk_widgets(hb)
        )

        # Activating a successful row does NOT open an error dialog.
        presented.clear()
        ok_pos = next(
            i
            for i in range(win.hist_sort_model.get_n_items())
            if win.hist_sort_model.get_item(i).target == "apt:vim"
        )
        win.hist_view.emit("activate", ok_pos)
        assert presented == []
    finally:
        win.destroy()


def test_offline_home_refresh_does_not_overwrite_online_doctor_report(monkeypatch):
    _Gtk, Adw, win = _create_window()
    from ulum.doctor.health import DoctorReport, HealthCheckResult

    try:
        offline_rep = DoctorReport(
            timestamp="2026-12-25T10:00:00Z",
            overall_status="healthy",
            exit_code=0,
            failing_checks=[],
            checks=[
                HealthCheckResult(
                    name="version",
                    title="ULUM Version",
                    status="ok",
                    message="v0.8.0 (Up to date)",
                )
            ],
        )
        online_rep = DoctorReport(
            timestamp="2026-12-25T10:01:00Z",
            overall_status="degraded",
            exit_code=0,
            failing_checks=[],
            checks=[
                HealthCheckResult(
                    name="version",
                    title="ULUM Version",
                    status="warn",
                    message="v0.9.0 available online",
                )
            ],
        )
        monkeypatch.setattr(win, "reload_home_data", lambda **_kw: None)
        monkeypatch.setattr(win, "toast", lambda *_a, **_kw: None)

        # Startup offline report populates Diagnostics immediately when no online report ran yet.
        win._apply_home_report(offline_rep, generation=0)
        subtitles = [
            r.get_subtitle() or ""
            for r in _walk_widgets(win.doctor_group)
            if isinstance(r, Adw.ActionRow)
        ]
        assert any("Up to date" in s for s in subtitles)

        # Run online diagnostics synchronously via stubbed run_in_background.
        monkeypatch.setattr(
            win,
            "run_in_background",
            lambda task, done: done(online_rep, None),
        )
        win.reload_doctor_data()
        subtitles = [
            r.get_subtitle() or ""
            for r in _walk_widgets(win.doctor_group)
            if isinstance(r, Adw.ActionRow)
        ]
        assert any("v0.9.0 available online" in s for s in subtitles)

        # Subsequent offline Home refresh (even with matching or None generation) must NOT overwrite it.
        win._apply_home_report(offline_rep, generation=0)
        win._apply_home_report(offline_rep)
        subtitles = [
            r.get_subtitle() or ""
            for r in _walk_widgets(win.doctor_group)
            if isinstance(r, Adw.ActionRow)
        ]
        assert any("v0.9.0 available online" in s for s in subtitles)
        assert not any("Up to date" in s for s in subtitles)
    finally:
        win.destroy()


def test_rollback_row_disables_markup_and_uses_wrapping_action_bar():
    Gtk, Adw, win = _create_window()
    try:
        assert win.rollback_row.get_use_markup() is False
        # Verify markup-like characters are safe and literal in subtitle.
        win.rollback_row.set_subtitle("archive_<beta>&1.deb")
        assert win.rollback_row.get_subtitle() == "archive_<beta>&1.deb"

        # btn_rollback must live in a wrapping Gtk.FlowBox PreferencesRow, NOT inside rollback_row.
        assert win.btn_rollback.get_ancestor(Adw.ActionRow) is not win.rollback_row
        flow = win.btn_rollback.get_ancestor(Gtk.FlowBox)
        assert flow is not None
        assert flow.has_css_class("action-flowbox")
        pref_row = flow.get_ancestor(Adw.PreferencesRow)
        assert pref_row is not None
        assert pref_row.get_activatable() is False
    finally:
        win.destroy()


def test_upd_select_all_syncs_with_filter_and_single_row_toggle():
    _Gtk, _Adw, win = _create_window()
    from ulum.gui.models import UpdateItem

    try:
        items = [
            UpdateItem(
                source="apt",
                source_scope="system",
                package_id="curl",
                qualified_id="apt:curl",
                urgency="Security",
                current_version="1.0",
                available_version="1.1",
            ),
            UpdateItem(
                source="flatpak",
                source_scope="user",
                package_id="org.example.App",
                qualified_id="flatpak:org.example.App",
                urgency="Feature",
                current_version="2.0",
                available_version="2.1",
            ),
        ]
        win.upd_store.splice(0, win.upd_store.get_n_items(), items)

        # Toggle Select all ON -> both items selected.
        win.chk_upd_select_all.set_active(True)
        assert items[0].selected is True
        assert items[1].selected is True

        # Uncheck single row -> Select all must uncheck WITHOUT wiping the other row!
        items[0].selected = False
        win._update_selected_count_label()
        assert win.chk_upd_select_all.get_active() is False
        assert items[1].selected is True

        # Filter down to flatpak (only selected item visible) -> Select all syncs ON.
        win.upd_source_dropdown.set_selected(2)  # "flatpak"
        assert win.upd_filter_model.get_n_items() == 1
        assert win.chk_upd_select_all.get_active() is True
        assert items[1].selected is True

        # Filter to empty source (snap) -> Select all unchecks.
        win.upd_source_dropdown.set_selected(3)  # "snap"
        assert win.upd_filter_model.get_n_items() == 0
        assert win.chk_upd_select_all.get_active() is False
    finally:
        win.destroy()


def test_restore_leftover_false_return_toasts_failure_and_skips_reload(monkeypatch):
    _Gtk, _Adw, win = _create_window()
    try:
        toasts = []
        reloads = []
        monkeypatch.setattr(win.orchestrator, "unignore_leftover", lambda _p: False)
        monkeypatch.setattr(win, "reload_leftovers_from_db", lambda: reloads.append("leftovers"))
        monkeypatch.setattr(win, "reload_ignored_leftovers", lambda: reloads.append("ignored"))
        monkeypatch.setattr(win, "_refresh_home_async", lambda: reloads.append("home"))
        monkeypatch.setattr(win, "toast", lambda msg: toasts.append(msg))

        win._on_restore_leftover_clicked("/tmp/missing-leftover")
        assert reloads == []
        assert len(toasts) == 1
        assert "could not restore" in toasts[0].lower()
    finally:
        win.destroy()


def test_restore_leftover_button_has_per_row_accessible_label_and_tooltip(monkeypatch):
    Gtk, Adw, win = _create_window()
    try:
        recorded = []
        orig_update = Gtk.Widget.update_property

        def _spy(self_w, props, values):
            recorded.append((props, values))
            return orig_update(self_w, props, values)

        monkeypatch.setattr(Gtk.Widget, "update_property", _spy)
        path = "/home/test/.config/stale-app"
        win.config.ignored_leftovers = [path]
        win.reload_ignored_leftovers()

        rows = [
            w for w in _walk_widgets(win.ignored_leftovers_group) if isinstance(w, Adw.ActionRow)
        ]
        target = next(r for r in rows if (r.get_title() or "") == path)
        buttons = [w for w in _walk_widgets(target) if isinstance(w, Gtk.Button)]
        assert len(buttons) == 1
        assert buttons[0].get_tooltip_text() == f"Restore {path}"
        assert any(
            Gtk.AccessibleProperty.LABEL in props and f"Restore {path}" in values
            for props, values in recorded
        )
    finally:
        win.destroy()


def test_update_banner_collapses_truncates_and_exception_marks_incomplete(monkeypatch):
    _Gtk, _Adw, win = _create_window()
    try:
        # Multi-line huge error should collapse whitespace and truncate with ellipsis.
        huge_err = "line1\n   line2\t" + ("x" * 300)
        failed = win._apply_update_source_banner(
            {"apt": {"status": "failed", "error": huge_err}}
        )
        assert failed == ["apt"]
        title = win.upd_failure_banner.get_title()
        assert "\n" not in title
        assert "\t" not in title
        assert "…" in title
        assert len(title) < 230
        assert win.upd_failure_banner.get_revealed() is True

        # With prior last_check_at and empty store, exception path must show Check Incomplete.
        win.repo.set_setting("last_check_at", "2026-12-25T10:00:00Z")
        win.upd_store.remove_all()
        win.upd_failure_banner.set_revealed(False)
        monkeypatch.setattr(
            win,
            "run_in_background",
            lambda task, done: done(None, RuntimeError("apt stderr\n" + "z" * 250)),
        )
        monkeypatch.setattr("ulum.gui.window.show_error_dialog", lambda *_a, **_kw: None)

        win.on_check_updates_clicked()
        assert win.upd_failure_banner.get_revealed() is True
        banner_title = win.upd_failure_banner.get_title()
        assert "\n" not in banner_title
        assert "…" in banner_title
        assert win.upd_empty_page.get_title() == "Check Incomplete"
        assert "updates" not in win._active_fetches
    finally:
        win.destroy()


def test_fetch_done_reloads_before_clearing_busy_flag_in_finally(monkeypatch):
    _Gtk, _Adw, win = _create_window()
    try:
        monkeypatch.setattr(win, "toast", lambda *_a, **_kw: None)
        monkeypatch.setattr(win, "_refresh_home_async", lambda: None)

        # 1. Updates: reload happens BEFORE _set_fetch_busy("updates", False), and clears on error.
        order = []
        monkeypatch.setattr(win, "reload_updates_data", lambda: order.append("reload"))
        orig_set_busy = win._set_fetch_busy

        def _spy_busy(kind, busy):
            if not busy:
                order.append(f"clear:{kind}")
            return orig_set_busy(kind, busy)

        monkeypatch.setattr(win, "_set_fetch_busy", _spy_busy)
        monkeypatch.setattr(
            win,
            "run_in_background",
            lambda task, done: done({"updates": [], "source_status": {}}, None),
        )
        win.on_check_updates_clicked()
        assert order == ["reload", "clear:updates"]

        # Error inside reload_updates_data still clears busy flag.
        def _boom():
            raise RuntimeError("reload boom")

        monkeypatch.setattr(win, "reload_updates_data", _boom)
        with pytest.raises(RuntimeError, match="reload boom"):
            win.on_check_updates_clicked()
        assert "updates" not in win._active_fetches

        # 2. Installed: reload happens before clear.
        order.clear()
        monkeypatch.setattr(win, "reload_installed_data", lambda: order.append("reload_inst"))
        monkeypatch.setattr(
            win,
            "run_in_background",
            lambda task, done: done({"apt": 3}, None),
        )
        win.on_scan_clicked()
        assert order == ["reload_inst", "clear:installed"]

        # 3. Leftovers: reload happens before clear.
        order.clear()
        monkeypatch.setattr(win, "reload_leftovers_from_db", lambda: order.append("reload_left"))
        monkeypatch.setattr(
            win,
            "run_in_background",
            lambda task, done: done([], None),
        )
        win.on_scan_leftovers_clicked()
        assert order == ["reload_left", "clear:leftovers"]
    finally:
        win.destroy()


def test_escape_clears_installed_row_selection():
    _Gtk, _Adw, win = _create_window()
    from ulum.gui.models import InstalledAppItem

    try:
        win._select_view("installed", show_content=True)
        win.inst_store.splice(
            0,
            win.inst_store.get_n_items(),
            [
                InstalledAppItem(
                    qualified_id="apt:vim",
                    source="apt",
                    source_scope="system",
                    display_name="vim",
                    installed_version="9.1",
                    kind_label="App",
                )
            ],
        )
        win.inst_selection.set_selected(0)
        win._update_installed_selected_state()
        assert win.inst_selection.get_selected_item() is not None
        assert win.inst_selection_bar.get_reveal_child() is True

        handled = win._handle_escape()
        assert handled is True
        assert win.inst_selection.get_selected_item() is None
        assert win.inst_selection_bar.get_reveal_child() is False
    finally:
        win.destroy()


def test_history_clear_search_refreshes_immediately():
    _Gtk, _Adw, win = _create_window()
    from ulum.gui.models import HistoryItem

    try:
        win.hist_store.splice(
            0,
            win.hist_store.get_n_items(),
            [
                HistoryItem(
                    row_id="1",
                    kind="UPDATE",
                    target="apt:curl",
                    status="success",
                    date="2026-12-25 10:00:00",
                )
            ],
        )
        win.hist_search.set_text("no-match-xyz")
        win.hist_search.emit("search-changed")
        assert win.hist_sort_model.get_n_items() == 0
        assert win.hist_stack.get_visible_child_name() == "filtered_empty"

        # Click Clear Search WITHOUT manually emitting search-changed afterwards.
        win.btn_hist_clear_search.emit("clicked")
        assert win.hist_search.get_text() == ""
        assert win.hist_sort_model.get_n_items() == 1
        assert win.hist_stack.get_visible_child_name() == "list"
    finally:
        win.destroy()


def test_history_row_activated_opens_dialog_for_failure_status(monkeypatch):
    Gtk, Adw, win = _create_window()
    from ulum.gui.models import HistoryItem

    try:
        win.hist_store.splice(
            0,
            win.hist_store.get_n_items(),
            [
                HistoryItem(
                    row_id="99",
                    kind="UPDATE",
                    target="apt:badpkg",
                    status="failure",
                    date="2026-12-25 10:00:00",
                    error_summary="dpkg exited with error",
                    exit_code=1,
                )
            ],
        )
        win.hist_filter.changed(Gtk.FilterChange.DIFFERENT)
        win._sync_history_stack_state()

        presented = []
        monkeypatch.setattr(
            Adw.Dialog,
            "present",
            lambda self_dlg, parent=None: presented.append((self_dlg, parent)),
        )
        win.hist_view.emit("activate", 0)
        assert len(presented) == 1
    finally:
        win.destroy()
