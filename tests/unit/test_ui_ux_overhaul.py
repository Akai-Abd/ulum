"""Headless GTK4/Libadwaita tests for the ULUM UI/UX Overhaul."""
import re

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
    Gtk, Adw = _load_gtk()
    from ulum.gui.window import MainWindow

    try:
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

        # show-shortcuts fires cleanly and gives user feedback.
        toasts.clear()
        win.lookup_action("show-shortcuts").activate(None)
        assert toasts and "shortcut" in toasts[-1].lower()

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
