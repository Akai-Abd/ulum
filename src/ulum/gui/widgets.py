"""Reusable GTK 4.14 + Libadwaita widget, column, and filter-option helpers."""
from typing import Any, Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango

_URGENCY_RANK = {
    "security": 0,
    "critical": 1,
    "feature": 2,
    "unknown": 3,
}

_CONFIDENCE_RANK = {
    "verified": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
}


def _urgency_rank(value: Any) -> int:
    return _URGENCY_RANK.get(str(value or "").strip().lower(), 99)


def _confidence_rank(value: Any) -> int:
    return _CONFIDENCE_RANK.get(str(value or "").strip().lower(), 99)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _make_sorter(key_fn: Callable[[Any], Any]) -> Gtk.CustomSorter:
    """Create a null- and mixed-type-safe Gtk.CustomSorter backed by key_fn."""

    def _compare(a: Any, b: Any, _data: Any = None) -> int:
        ka = key_fn(a)
        kb = key_fn(b)
        if ka is None and kb is None:
            return 0
        if ka is None:
            return 1
        if kb is None:
            return -1
        if isinstance(ka, str) and isinstance(kb, str):
            ka_cmp, kb_cmp = ka.lower(), kb.lower()
        else:
            ka_cmp, kb_cmp = ka, kb
        try:
            if ka_cmp < kb_cmp:
                return -1
            if ka_cmp > kb_cmp:
                return 1
            return 0
        except TypeError:
            sa, sb = str(ka).lower(), str(kb).lower()
            if sa < sb:
                return -1
            if sa > sb:
                return 1
            return 0

    return Gtk.CustomSorter.new(_compare, None)

URGENCY_OPTIONS = ["All Urgencies", "Security", "Critical", "Feature", "Unknown"]
SOURCE_OPTIONS = ["All Sources", "apt", "flatpak", "snap", "appimage", "fwupd"]
KIND_OPTIONS = ["All Types", "Apps Only", "Runtimes & Bases"]
ADAPTER_DESCRIPTIONS = {
    "apt": "System Debian packages and security repositories",
    "flatpak": "Sandboxed applications and shared runtimes (system and user)",
    "snap": "Containerized Snap packages managed by snapd",
    "appimage": "Standalone AppImage binaries in ~/Applications and ~/Downloads",
    "fwupd": "System and peripheral firmware via LVFS/fwupd (AC power and reboot required)",
    "pipx": "Isolated Python CLI applications installed via pipx (user-space)",
    "uv": "Python CLI tools installed via uv tool (user-space)",
    "npm": "Global Node.js packages installed via npm -g (user-space)",
    "cargo": "Rust binaries installed via cargo install (read-only without cargo-update)",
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


def _make_filter_bar() -> Gtk.FlowBox:
    """Responsive wrapping filter strip shared across list views."""
    bar = Gtk.FlowBox()
    bar.add_css_class("action-flowbox")
    bar.set_selection_mode(Gtk.SelectionMode.NONE)
    bar.set_homogeneous(False)
    bar.set_row_spacing(6)
    bar.set_column_spacing(8)
    bar.set_min_children_per_line(1)
    bar.set_max_children_per_line(8)
    bar.set_valign(Gtk.Align.CENTER)
    bar.set_halign(Gtk.Align.FILL)
    return bar


class SelectionBar(Gtk.Revealer):
    """Contextual bottom bar showing selection count and selection-dependent actions."""

    def __init__(self) -> None:
        super().__init__()
        self.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.set_reveal_child(False)
        self.update_property([Gtk.AccessibleProperty.LABEL], ["Selection actions"])
        self._actions: list[Gtk.Widget] = []
        self._count = 0

        container = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        container.add_css_class("selection-bar")
        container.add_css_class("card")
        container.set_valign(Gtk.Align.CENTER)

        self.count_label = Gtk.Label(label="0 selected")
        self.count_label.add_css_class("heading")
        self.count_label.set_xalign(0)
        self.count_label.set_valign(Gtk.Align.CENTER)
        container.append(self.count_label)

        self.actions_box = _make_action_bar()
        self.actions_box.set_hexpand(True)
        self.actions_box.set_valign(Gtk.Align.CENTER)
        self.actions_box.set_halign(Gtk.Align.END)
        container.append(self.actions_box)

        self.set_child(container)

    def add_action(self, widget: Gtk.Widget) -> None:
        """Register a selection-dependent action widget and pack it into the bar."""
        self._actions.append(widget)
        widget.set_sensitive(self._count > 0)
        self.actions_box.append(widget)

    def set_count(self, count: int) -> None:
        """Update the displayed count, revealer visibility, and action sensitivity."""
        self._count = max(0, int(count))
        self.count_label.set_text(f"{self._count} selected")
        has_selection = self._count > 0
        for widget in self._actions:
            widget.set_sensitive(has_selection)
        self.set_reveal_child(has_selection)

    def get_count(self) -> int:
        return self._count


def _make_text_column(
    title: str,
    attr: str,
    *,
    expand: bool = False,
    fixed_width: Optional[int] = None,
    monospace: bool = False,
    ellipsize: bool = True,
    sorter: Optional[Gtk.Sorter] = None,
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
    if fixed_width is not None:
        col.set_fixed_width(fixed_width)
    if sorter is not None:
        col.set_sorter(sorter)
    return col


def _attach_lazy_tooltip(widget: Gtk.Widget) -> None:
    """Serve tooltips lazily via query-tooltip to avoid eager tooltip allocation on bind."""
    widget._lazy_tooltip = ""  # type: ignore[attr-defined]
    widget.set_has_tooltip(True)

    def _on_query_tooltip(w, _x, _y, _keyboard, tooltip) -> bool:
        text = getattr(w, "_lazy_tooltip", "")
        if not text:
            return False
        tooltip.set_text(text)
        return True

    widget.connect("query-tooltip", _on_query_tooltip)


def _make_two_line_column(
    title: str,
    primary_fn: Callable[[Any], str],
    subtitle_fn: Callable[[Any], str],
    *,
    expand: bool = False,
    fixed_width: Optional[int] = None,
    monospace_subtitle: bool = False,
    sorter: Optional[Gtk.Sorter] = None,
    tooltip_fn: Optional[Callable[[Any], str]] = None,
) -> Gtk.ColumnViewColumn:
    """Create a compact two-line cell column with safe plain-text labels and tooltip."""
    factory = Gtk.SignalListItemFactory()

    def on_setup(_factory, list_item: Gtk.ListItem) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_start(6)
        box.set_margin_end(6)
        box.set_margin_top(5)
        box.set_margin_bottom(5)

        primary_lbl = Gtk.Label()
        primary_lbl.set_use_markup(False)
        primary_lbl.set_xalign(0)
        primary_lbl.set_ellipsize(Pango.EllipsizeMode.END)

        subtitle_lbl = Gtk.Label()
        subtitle_lbl.set_use_markup(False)
        subtitle_lbl.set_xalign(0)
        subtitle_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        subtitle_lbl.add_css_class("caption")
        subtitle_lbl.add_css_class("dim-label")
        if monospace_subtitle:
            subtitle_lbl.add_css_class("monospace")

        box.append(primary_lbl)
        box.append(subtitle_lbl)
        _attach_lazy_tooltip(box)
        list_item.set_child(box)

    def on_bind(_factory, list_item: Gtk.ListItem) -> None:
        item = list_item.get_item()
        box = list_item.get_child()
        if item is None or box is None:
            return
        primary_lbl = box.get_first_child()
        subtitle_lbl = box.get_last_child()
        primary = str(primary_fn(item) or "")
        subtitle = str(subtitle_fn(item) or "")
        if primary_lbl is not None:
            primary_lbl.set_text(primary)
        if subtitle_lbl is not None:
            subtitle_lbl.set_text(subtitle)
            subtitle_lbl.set_visible(bool(subtitle))
        extra_tip = str(tooltip_fn(item) or "") if tooltip_fn is not None else ""
        base_tip = f"{primary}\n{subtitle}" if subtitle else primary
        box._lazy_tooltip = f"{base_tip}\n{extra_tip}" if extra_tip else base_tip  # type: ignore[attr-defined]

    def on_unbind(_factory, list_item: Gtk.ListItem) -> None:
        box = list_item.get_child()
        if box is not None:
            box._lazy_tooltip = ""  # type: ignore[attr-defined]

    factory.connect("setup", on_setup)
    factory.connect("bind", on_bind)
    factory.connect("unbind", on_unbind)
    col = Gtk.ColumnViewColumn.new(title, factory)
    col.set_resizable(True)
    col.set_expand(expand)
    if fixed_width is not None:
        col.set_fixed_width(fixed_width)
    if sorter is not None:
        col.set_sorter(sorter)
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
            if it is None:
                return
            if str(getattr(it, "update_status", "available") or "available") != "available":
                if btn.get_active():
                    btn.set_active(False)
                return
            if bool(it.selected) != bool(btn.get_active()):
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
        is_deferred = str(getattr(item, "update_status", "available") or "available") != "available"
        chk.set_sensitive(not is_deferred)
        chk.set_active(False if is_deferred else bool(item.selected))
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
        chk.set_sensitive(True)
        chk.reset_property(Gtk.AccessibleProperty.LABEL)

    factory.connect("setup", on_setup)
    factory.connect("bind", on_bind)
    factory.connect("unbind", on_unbind)
    col = Gtk.ColumnViewColumn.new("", factory)
    col.set_resizable(False)
    col.set_fixed_width(40)
    return col


def _make_urgency_column(
    title: str = "Urgency",
    *,
    fixed_width: Optional[int] = None,
    sorter: Optional[Gtk.Sorter] = None,
) -> Gtk.ColumnViewColumn:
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
    if fixed_width is not None:
        col.set_fixed_width(fixed_width)
    if sorter is not None:
        col.set_sorter(sorter)
    return col


def _apply_status_style(lbl: Gtk.Label, text: str) -> None:
    for cls in ("cell-danger", "cell-warning", "cell-success", "cell-accent", "dim-label"):
        lbl.remove_css_class(cls)
    low = text.strip().lower()
    if low in ("done", "success", "succeeded", "completed", "ok", "restored"):
        lbl.add_css_class("cell-success")
    elif low in ("failed", "failure", "error"):
        lbl.add_css_class("cell-danger")
    elif low in ("partial", "cancelled", "canceled", "warning", "skipped", "phased", "kept back", "kept_back"):
        lbl.add_css_class("cell-warning")
    elif "updating" in low or low in ("running", "in_progress"):
        lbl.add_css_class("cell-accent")
    else:
        lbl.add_css_class("dim-label")


def _make_history_status_column(
    title: str = "Status",
    *,
    sorter: Optional[Gtk.Sorter] = None,
) -> Gtk.ColumnViewColumn:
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
    if sorter is not None:
        col.set_sorter(sorter)
    return col


def _make_size_status_column(
    title: str = "Size & Status",
    *,
    fixed_width: Optional[int] = 120,
    sorter: Optional[Gtk.Sorter] = None,
) -> Gtk.ColumnViewColumn:
    """Create a two-line download size + live-updating status column for UpdateItem rows."""
    factory = Gtk.SignalListItemFactory()

    def on_setup(_factory, list_item: Gtk.ListItem) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_start(6)
        box.set_margin_end(6)
        box.set_margin_top(5)
        box.set_margin_bottom(5)

        size_lbl = Gtk.Label()
        size_lbl.set_use_markup(False)
        size_lbl.set_xalign(0)
        size_lbl.set_ellipsize(Pango.EllipsizeMode.END)

        status_lbl = Gtk.Label()
        status_lbl.set_use_markup(False)
        status_lbl.set_xalign(0)
        status_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        status_lbl.add_css_class("caption")

        box.append(size_lbl)
        box.append(status_lbl)
        box._item_ref = None  # type: ignore[attr-defined]
        box._prop_handler = None  # type: ignore[attr-defined]
        _attach_lazy_tooltip(box)
        list_item.set_child(box)

    def _disconnect(box: Gtk.Box) -> None:
        old_item = getattr(box, "_item_ref", None)
        old_hid = getattr(box, "_prop_handler", None)
        if old_item is not None and old_hid is not None:
            try:
                old_item.disconnect(old_hid)
            except Exception:
                pass
        box._item_ref = None  # type: ignore[attr-defined]
        box._prop_handler = None  # type: ignore[attr-defined]

    def on_bind(_factory, list_item: Gtk.ListItem) -> None:
        item = list_item.get_item()
        box = list_item.get_child()
        if box is None or item is None:
            return
        _disconnect(box)
        size_lbl = box.get_first_child()
        status_lbl = box.get_last_child()
        size_text = str(getattr(item, "download_size_label", "-") or "-")
        status_text = str(getattr(item, "status_label", "Pending") or "Pending")
        if size_lbl is not None:
            size_lbl.set_text(size_text)
        if status_lbl is not None:
            status_lbl.set_text(status_text)
            _apply_status_style(status_lbl, status_text)
        note = str(getattr(item, "deferral_note", "") or "")
        base_tip = f"{size_text} · {status_text}"
        box._lazy_tooltip = f"{base_tip}\n{note}" if note else base_tip  # type: ignore[attr-defined]
        box._item_ref = item  # type: ignore[attr-defined]

        def _on_status(obj, _p) -> None:
            cur = str(obj.status_label)
            if status_lbl is not None:
                status_lbl.set_text(cur)
                _apply_status_style(status_lbl, cur)
            cur_note = str(getattr(obj, "deferral_note", "") or "")
            cur_base = f"{size_text} · {cur}"
            box._lazy_tooltip = f"{cur_base}\n{cur_note}" if cur_note else cur_base  # type: ignore[attr-defined]

        box._prop_handler = item.connect("notify::status-label", _on_status)  # type: ignore[attr-defined]

    def on_unbind(_factory, list_item: Gtk.ListItem) -> None:
        box = list_item.get_child()
        if box is None:
            return
        _disconnect(box)
        box._lazy_tooltip = ""  # type: ignore[attr-defined]

    factory.connect("setup", on_setup)
    factory.connect("bind", on_bind)
    factory.connect("unbind", on_unbind)
    col = Gtk.ColumnViewColumn.new(title, factory)
    col.set_resizable(True)
    if fixed_width is not None:
        col.set_fixed_width(fixed_width)
    if sorter is not None:
        col.set_sorter(sorter)
    return col


def _make_status_column(
    title: str = "Status",
    *,
    sorter: Optional[Gtk.Sorter] = None,
) -> Gtk.ColumnViewColumn:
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
    if sorter is not None:
        col.set_sorter(sorter)
    return col
