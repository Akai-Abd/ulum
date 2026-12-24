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
