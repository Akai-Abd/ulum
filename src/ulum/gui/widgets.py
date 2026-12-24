"""Reusable GTK 4.14 + Libadwaita widget, column, and filter-option helpers."""
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango

URGENCY_OPTIONS = ["All Urgencies", "Security", "Critical", "Feature", "Unknown"]
SOURCE_OPTIONS = ["All Sources", "apt", "flatpak", "snap", "appimage"]
KIND_OPTIONS = ["All Types", "Apps Only", "Runtimes & Bases"]
ADAPTER_DESCRIPTIONS = {
    "apt": "System Debian packages and security repositories",
    "flatpak": "Sandboxed applications and shared runtimes (system and user)",
    "snap": "Containerized Snap packages managed by snapd",
    "appimage": "Standalone AppImage binaries in ~/Applications and ~/Downloads",
}


def _make_button(
    label: str,
    icon_name: Optional[str] = None,
    suggested: bool = False,
    destructive: bool = False,
) -> Gtk.Button:
    btn = Gtk.Button()
    if icon_name:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.set_halign(Gtk.Align.CENTER)
        box.append(Gtk.Image.new_from_icon_name(icon_name))
        box.append(Gtk.Label(label=label))
        btn.set_child(box)
    else:
        btn.set_label(label)
    if suggested:
        btn.add_css_class("suggested-action")
    if destructive:
        btn.add_css_class("destructive-action")
    return btn


def _make_action_bar() -> Gtk.FlowBox:
    """Responsive button bar that wraps cleanly instead of clipping the window/close button."""
    bar = Gtk.FlowBox()
    bar.add_css_class("action-flowbox")
    bar.set_selection_mode(Gtk.SelectionMode.NONE)
    bar.set_homogeneous(False)
    bar.set_column_spacing(8)
    bar.set_row_spacing(6)
    bar.set_min_children_per_line(1)
    bar.set_max_children_per_line(8)
    bar.set_valign(Gtk.Align.START)
    bar.set_halign(Gtk.Align.FILL)
    return bar


def _make_text_column(
    title: str,
    attr: str,
    *,
    expand: bool = False,
    monospace: bool = False,
    ellipsize: bool = True,
) -> Gtk.ColumnViewColumn:
    factory = Gtk.SignalListItemFactory()

    def on_setup(_factory, list_item: Gtk.ListItem) -> None:
        lbl = Gtk.Label()
        lbl.set_xalign(0)
        lbl.set_margin_start(6)
        lbl.set_margin_end(6)
        lbl.set_margin_top(6)
        lbl.set_margin_bottom(6)
        if monospace:
            lbl.add_css_class("monospace")
        if ellipsize:
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
        list_item.set_child(lbl)

    def on_bind(_factory, list_item: Gtk.ListItem) -> None:
        item = list_item.get_item()
        lbl = list_item.get_child()
        if item is not None and lbl is not None:
            lbl.set_text(str(getattr(item, attr, "")))

    factory.connect("setup", on_setup)
    factory.connect("bind", on_bind)
    col = Gtk.ColumnViewColumn.new(title, factory)
    col.set_resizable(True)
    col.set_expand(expand)
    return col


def _item_a11y_label(item) -> str:
    ident = (
        getattr(item, "qualified_id", None)
        or getattr(item, "path", None)
        or getattr(item, "package_id", None)
        or ""
    )
    return f"Select {ident}" if ident else "Select item"


def _make_check_column(on_toggled: Optional[Callable[[], None]] = None) -> Gtk.ColumnViewColumn:
    """Create a multi-select checkbox column bound to item.selected."""
    factory = Gtk.SignalListItemFactory()

    def on_setup(_factory, list_item: Gtk.ListItem) -> None:
        chk = Gtk.CheckButton()
        chk.set_halign(Gtk.Align.CENTER)
        chk.set_valign(Gtk.Align.CENTER)
        chk.set_margin_start(4)
        chk.set_margin_end(4)
        chk._item_ref = None  # type: ignore[attr-defined]
        chk._prop_handler = None  # type: ignore[attr-defined]

        def _toggled(btn: Gtk.CheckButton) -> None:
            it = getattr(btn, "_item_ref", None)
            if it is not None and bool(it.selected) != bool(btn.get_active()):
                it.selected = bool(btn.get_active())
                if on_toggled is not None:
                    on_toggled()

        chk.connect("toggled", _toggled)
        list_item.set_child(chk)

    def on_bind(_factory, list_item: Gtk.ListItem) -> None:
        item = list_item.get_item()
        chk = list_item.get_child()
        if chk is None or item is None:
            return
        old_item = getattr(chk, "_item_ref", None)
        old_hid = getattr(chk, "_prop_handler", None)
        if old_item is not None and old_hid is not None:
            try:
                old_item.disconnect(old_hid)
            except Exception:
                pass
        chk._item_ref = None  # type: ignore[attr-defined]
        chk.set_active(bool(item.selected))
        chk.update_property([Gtk.AccessibleProperty.LABEL], [_item_a11y_label(item)])
        chk._item_ref = item  # type: ignore[attr-defined]

        def _on_prop(obj, _pspec) -> None:
            if chk.get_active() != bool(obj.selected):
                chk.set_active(bool(obj.selected))

        chk._prop_handler = item.connect("notify::selected", _on_prop)  # type: ignore[attr-defined]

    def on_unbind(_factory, list_item: Gtk.ListItem) -> None:
        chk = list_item.get_child()
        if chk is None:
            return
        old_item = getattr(chk, "_item_ref", None)
        old_hid = getattr(chk, "_prop_handler", None)
        if old_item is not None and old_hid is not None:
            try:
                old_item.disconnect(old_hid)
            except Exception:
                pass
        chk._item_ref = None  # type: ignore[attr-defined]
        chk._prop_handler = None  # type: ignore[attr-defined]
        chk.reset_property(Gtk.AccessibleProperty.LABEL)

    factory.connect("setup", on_setup)
    factory.connect("bind", on_bind)
    factory.connect("unbind", on_unbind)
    col = Gtk.ColumnViewColumn.new("", factory)
    col.set_resizable(False)
    col.set_fixed_width(40)
    return col


def _make_urgency_column(title: str = "Urgency") -> Gtk.ColumnViewColumn:
    """Create a color-coded urgency column for UpdateItem rows."""
    factory = Gtk.SignalListItemFactory()

    def on_setup(_factory, list_item: Gtk.ListItem) -> None:
        lbl = Gtk.Label()
        lbl.set_xalign(0)
        lbl.set_margin_start(6)
        lbl.set_margin_end(6)
        lbl.set_margin_top(6)
        lbl.set_margin_bottom(6)
        list_item.set_child(lbl)

    def on_bind(_factory, list_item: Gtk.ListItem) -> None:
        item = list_item.get_item()
        lbl = list_item.get_child()
        if item is None or lbl is None:
            return
        urg = str(getattr(item, "urgency", "Unknown"))
        lbl.set_text(urg)
        for cls in ("cell-danger", "cell-warning", "cell-accent", "dim-label"):
            lbl.remove_css_class(cls)
        low = urg.strip().lower()
        if low == "security":
            lbl.add_css_class("cell-danger")
        elif low == "critical":
            lbl.add_css_class("cell-warning")
        elif low == "feature":
            lbl.add_css_class("cell-accent")
        else:
            lbl.add_css_class("dim-label")

    factory.connect("setup", on_setup)
    factory.connect("bind", on_bind)
    col = Gtk.ColumnViewColumn.new(title, factory)
    col.set_resizable(True)
    return col


def _apply_status_style(lbl: Gtk.Label, text: str) -> None:
    for cls in ("cell-danger", "cell-warning", "cell-success", "cell-accent", "dim-label"):
        lbl.remove_css_class(cls)
    low = text.strip().lower()
    if low in ("done", "success", "succeeded", "completed", "ok", "restored"):
        lbl.add_css_class("cell-success")
    elif low in ("failed", "failure", "error"):
        lbl.add_css_class("cell-danger")
    elif low in ("partial", "cancelled", "canceled", "warning", "skipped"):
        lbl.add_css_class("cell-warning")
    elif "updating" in low or low in ("running", "in_progress"):
        lbl.add_css_class("cell-accent")
    else:
        lbl.add_css_class("dim-label")


def _make_history_status_column(title: str = "Status") -> Gtk.ColumnViewColumn:
    """Create a color-coded status column bound to HistoryItem.status."""
    factory = Gtk.SignalListItemFactory()

    def on_setup(_factory, list_item: Gtk.ListItem) -> None:
        lbl = Gtk.Label()
        lbl.set_xalign(0)
        lbl.set_margin_start(6)
        lbl.set_margin_end(6)
        lbl.set_margin_top(6)
        lbl.set_margin_bottom(6)
        list_item.set_child(lbl)

    def on_bind(_factory, list_item: Gtk.ListItem) -> None:
        item = list_item.get_item()
        lbl = list_item.get_child()
        if lbl is None or item is None:
            return
        val = str(getattr(item, "status", ""))
        lbl.set_text(val)
        _apply_status_style(lbl, val)

    factory.connect("setup", on_setup)
    factory.connect("bind", on_bind)
    col = Gtk.ColumnViewColumn.new(title, factory)
    col.set_resizable(True)
    return col


def _make_status_column(title: str = "Status") -> Gtk.ColumnViewColumn:
    """Create a live-updating, color-coded status column bound to UpdateItem.status_label."""
    factory = Gtk.SignalListItemFactory()

    def on_setup(_factory, list_item: Gtk.ListItem) -> None:
        lbl = Gtk.Label()
        lbl.set_xalign(0)
        lbl.set_margin_start(6)
        lbl.set_margin_end(6)
        lbl.set_margin_top(6)
        lbl.set_margin_bottom(6)
        lbl._item_ref = None  # type: ignore[attr-defined]
        lbl._prop_handler = None  # type: ignore[attr-defined]
        list_item.set_child(lbl)

    def on_bind(_factory, list_item: Gtk.ListItem) -> None:
        item = list_item.get_item()
        lbl = list_item.get_child()
        if lbl is None or item is None:
            return
        old_item = getattr(lbl, "_item_ref", None)
        old_hid = getattr(lbl, "_prop_handler", None)
        if old_item is not None and old_hid is not None:
            try:
                old_item.disconnect(old_hid)
            except Exception:
                pass
        val = str(item.status_label)
        lbl.set_text(val)
        _apply_status_style(lbl, val)
        lbl._item_ref = item  # type: ignore[attr-defined]

        def _on_status(obj, _p) -> None:
            cur = str(obj.status_label)
            lbl.set_text(cur)
            _apply_status_style(lbl, cur)

        lbl._prop_handler = item.connect("notify::status-label", _on_status)  # type: ignore[attr-defined]

    def on_unbind(_factory, list_item: Gtk.ListItem) -> None:
        lbl = list_item.get_child()
        if lbl is None:
            return
        old_item = getattr(lbl, "_item_ref", None)
        old_hid = getattr(lbl, "_prop_handler", None)
        if old_item is not None and old_hid is not None:
            try:
                old_item.disconnect(old_hid)
            except Exception:
                pass
        lbl._item_ref = None  # type: ignore[attr-defined]
        lbl._prop_handler = None  # type: ignore[attr-defined]

    factory.connect("setup", on_setup)
    factory.connect("bind", on_bind)
    factory.connect("unbind", on_unbind)
    col = Gtk.ColumnViewColumn.new(title, factory)
    col.set_resizable(True)
    col.set_fixed_width(105)
    return col
