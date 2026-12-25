"""Keyboard accelerators and native shortcuts dialog/window builder for ULUM."""
from typing import Dict, List, Optional, Tuple, Union

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

APP_ACCELERATORS: Dict[str, List[str]] = {
    "win.refresh": ["F5", "<Control>r"],
    "win.search": ["<Control>f"],
    "win.nav-1": ["<Control>1"],
    "win.nav-2": ["<Control>2"],
    "win.nav-3": ["<Control>3"],
    "win.nav-4": ["<Control>4"],
    "win.nav-5": ["<Control>5"],
    "win.nav-6": ["<Control>6"],
    "win.nav-7": ["<Control>7"],
    "win.show-shortcuts": ["<Control>question"],
    "app.quit": ["<Control>q"],
}

SHORTCUT_SECTIONS: Tuple[Tuple[str, Tuple[Tuple[str, str], ...]], ...] = (
    (
        "General",
        (
            ("F5 <Control>r", "Refresh active view"),
            ("<Control>f", "Focus search"),
            ("Escape", "Clear search, selection, or close drawer"),
            ("<Control>question", "Show keyboard shortcuts"),
            ("<Control>q", "Quit ULUM"),
        ),
    ),
    (
        "Navigation",
        (
            ("<Control>1", "Home"),
            ("<Control>2", "Updates"),
            ("<Control>3", "Installed Software"),
            ("<Control>4", "Leftovers & Cleanup"),
            ("<Control>5", "Diagnostics"),
            ("<Control>6", "Operation History"),
            ("<Control>7", "Settings & About"),
        ),
    ),
)


def register_app_accelerators(app: Gtk.Application) -> None:
    """Register global keyboard accelerators on the Gtk.Application instance."""
    for action_name, accels in APP_ACCELERATORS.items():
        app.set_accels_for_action(action_name, accels)


def build_shortcuts_window(
    parent: Optional[Gtk.Window] = None,
) -> Union[Adw.Dialog, Gtk.Window]:
    """Build the native shortcuts dialog (Adw.ShortcutsDialog or Gtk.ShortcutsWindow fallback)."""
    shortcuts_dialog_cls = getattr(Adw, "ShortcutsDialog", None)
    if shortcuts_dialog_cls is not None:
        dialog = shortcuts_dialog_cls()
        dialog.set_title("ULUM Shortcuts")
        for group_title, entries in SHORTCUT_SECTIONS:
            section = Adw.ShortcutsSection.new(group_title)
            for accel, title in entries:
                section.add(Adw.ShortcutsItem.new(title, accel))
            dialog.add(section)
        return dialog

    window = Gtk.ShortcutsWindow()
    window.set_modal(True)
    if parent is not None:
        window.set_transient_for(parent)
        window.set_destroy_with_parent(True)

    section = Gtk.ShortcutsSection(section_name="shortcuts", max_height=12)
    section.set_property("title", "ULUM Shortcuts")
    section.set_visible(True)

    for group_title, entries in SHORTCUT_SECTIONS:
        group = Gtk.ShortcutsGroup(title=group_title)
        group.set_visible(True)
        for accel, title in entries:
            shortcut = Gtk.ShortcutsShortcut(title=title, accelerator=accel)
            shortcut.set_visible(True)
            group.add_shortcut(shortcut)
        section.add_group(group)

    window.add_section(section)
    return window
