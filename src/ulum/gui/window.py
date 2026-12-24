"""Native GTK 4.14 + Libadwaita 1.5 desktop GUI for ULUM (Phase 3)."""
import os
import platform
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


def _configure_gsk_renderer(
    environ: Optional[Dict[str, str]] = None,
    nvidia_version_path: Path = Path("/proc/driver/nvidia/version"),
) -> Optional[str]:
    """Use GTK4 legacy GL renderer on proprietary NVIDIA (<500) drivers to prevent blank ngl text."""
    env = os.environ if environ is None else environ
    if env.get("GSK_RENDERER"):
        return None
    try:
        text = nvidia_version_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    match = re.search(r"Kernel Module\s+(\d+)\.", text)
    if match and int(match.group(1)) < 500:
        env["GSK_RENDERER"] = "gl"
        return "gl"
    return None


_configure_gsk_renderer()

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from ulum import __version__
from ulum.adapters.appimage import AppImageAdapter
from ulum.adapters.flatpak import is_flatpak_runtime
from ulum.adapters.snap import is_snap_base
from ulum.cli.display import format_bytes
from ulum.core.config import load_config, save_config
from ulum.core.models import is_security_only
from ulum.core.orchestrator import Orchestrator
from ulum.core.system import get_reboot_status, get_system_info
from ulum.db.database import get_db_path, init_db
from ulum.db.migrations import CURRENT_SCHEMA_VERSION
from ulum.db.repository import Repository
from ulum.doctor.health import DoctorReport, SystemDoctor
from ulum.doctor.repos import AptRepoDoctor
from ulum.gui.dialogs import (
    show_changelog_dialog,
    show_confirm_dialog,
    show_dependencies_dialog,
    show_error_dialog,
    show_info_dialog,
    show_removal_confirm_dialog,
    show_update_confirm_dialog,
)
from ulum.gui.drawer import OperationDrawer
from ulum.gui.health import calculate_health_score
from ulum.gui.models import HistoryItem, InstalledAppItem, LeftoverItem, UpdateItem
from ulum.removal.kernels import KernelCleaner
from ulum.removal.leftovers import LeftoverScanner
from ulum.removal.system_cleanup import SystemCleaner
from ulum.utils.fs import remove_cleanup_candidates
from ulum.utils.self_update import SelfUpdater

APP_ID = "org.ulum.UpdateManager"

NAV_ITEMS: List[tuple[str, str, str]] = [
    ("home", "Home", "go-home-symbolic"),
    ("updates", "Updates", "software-update-available-symbolic"),
    ("installed", "Installed", "system-software-install-symbolic"),
    ("leftovers", "Leftovers", "user-trash-symbolic"),
    ("doctor", "Diagnostics", "dialog-information-symbolic"),
    ("history", "History", "document-open-recent-symbolic"),
    ("settings", "Settings", "emblem-system-symbolic"),
]

VIEW_TITLES: Dict[str, tuple[str, str]] = {
    "home": ("Home", "System health and pending updates"),
    "updates": ("Updates", "Pending packages across all sources"),
    "installed": ("Installed Software", "Search, inspect dependencies, and integrate AppImages"),
    "leftovers": ("Leftovers & Cleanup", "Orphaned residual files and obsolete kernels"),
    "doctor": ("Diagnostics", "8-point System Doctor health checklist"),
    "history": ("Operation History", "Local audit log of updates and removals"),
    "settings": ("Settings & About", "Package sources, self-updater, and environment"),
}

URGENCY_OPTIONS = ["All Urgencies", "Security", "Critical", "Feature", "Unknown"]
SOURCE_OPTIONS = ["All Sources", "apt", "flatpak", "snap", "appimage"]
KIND_OPTIONS = ["All Types", "Apps Only", "Runtimes & Bases"]
ADAPTER_DESCRIPTIONS = {
    "apt": "System Debian packages and security repositories",
    "flatpak": "Sandboxed applications and shared runtimes (system and user)",
    "snap": "Containerized Snap packages managed by snapd",
    "appimage": "Standalone AppImage binaries in ~/Applications and ~/Downloads",
}

__all__ = ["MainWindow", "UlumApplication", "calculate_health_score", "run_gui"]


def format_relative_time(iso_ts: Optional[str]) -> str:
    """Format an ISO-8601 UTC timestamp as a concise human-readable relative label."""
    if not iso_ts:
        return "Never"
    import datetime
    try:
        raw = str(iso_ts).strip().replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        now = datetime.datetime.now(datetime.timezone.utc)
        delta_s = int((now - dt).total_seconds())
        if delta_s < 0:
            return "just now"
        if delta_s < 60:
            return "just now"
        if delta_s < 3600:
            return f"{delta_s // 60}m ago"
        if delta_s < 86400:
            return f"{delta_s // 3600}h ago"
        if delta_s < 7 * 86400:
            return f"{delta_s // 86400}d ago"
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(iso_ts)[:19]


def _init_styles() -> None:
    """Applies minimal Libadwaita-harmonized, light/dark-safe styling."""
    css = """
    .op-drawer-card {
        padding: 12px;
    }
    .metric-pill {
        border-radius: 9999px;
        padding: 6px 12px;
        font-weight: 600;
    }
    .pill-danger {
        background-color: alpha(@error_bg_color, 0.14);
        border: 1px solid alpha(@error_bg_color, 0.45);
        color: @window_fg_color;
    }
    .pill-warning {
        background-color: alpha(@warning_bg_color, 0.16);
        border: 1px solid alpha(@warning_bg_color, 0.50);
        color: @window_fg_color;
    }
    .pill-info {
        background-color: alpha(@accent_bg_color, 0.14);
        border: 1px solid alpha(@accent_bg_color, 0.45);
        color: @window_fg_color;
    }
    .pill-neutral {
        background-color: alpha(@window_fg_color, 0.08);
        border: 1px solid alpha(@window_fg_color, 0.16);
        color: @window_fg_color;
    }
    .sidebar-badge {
        border-radius: 9999px;
        padding: 1px 7px;
        font-size: 11px;
        font-weight: 700;
        background-color: alpha(@window_fg_color, 0.14);
    }
    .sidebar-badge-accent {
        background-color: @accent_bg_color;
        color: @accent_fg_color;
    }
    .health-score-hero {
        font-size: 32px;
        font-weight: 800;
    }
    .status-chip {
        border-radius: 9999px;
        padding: 2px 10px;
        font-size: 12px;
        font-weight: 700;
    }
    .status-healthy { background-color: @success_bg_color; color: @success_fg_color; }
    .status-degraded { background-color: @warning_bg_color; color: @warning_fg_color; }
    .status-critical { background-color: @error_bg_color; color: @error_fg_color; }
    .cell-danger { color: @error_color; font-weight: 600; }
    .cell-warning { color: @warning_color; font-weight: 600; }
    .cell-accent { color: @accent_color; font-weight: 600; }
    .cell-success { color: @success_color; font-weight: 600; }
    .bento-card {
        padding: 16px;
    }
    .deduction-chip {
        border-radius: 8px;
        padding: 3px 10px;
        font-size: 12px;
    }
    .action-flowbox > flowboxchild {
        padding: 0;
    }
    .action-flowbox > flowboxchild:hover {
        background: transparent;
    }
    """
    display = Gdk.Display.get_default()
    if display is None:
        return
    try:
        provider = Gtk.CssProvider()
        provider.load_from_string(css)
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
    except Exception:
        pass


def _setup_app_icon() -> None:
    display = Gdk.Display.get_default()
    if display is None:
        return
    try:
        icon_dir = Path(__file__).resolve().parent.parent.parent.parent / "assets"
        if (icon_dir / "ulum.svg").exists():
            theme = Gtk.IconTheme.get_for_display(display)
            theme.add_search_path(str(icon_dir))
    except Exception:
        pass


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


def _make_check_column(on_toggled: Optional[Callable[[], None]] = None) -> Gtk.ColumnViewColumn:
    """Create a multi-select checkbox column bound to item.selected."""
    factory = Gtk.SignalListItemFactory()

    def _item_a11y_label(item) -> str:
        ident = (
            getattr(item, "qualified_id", None)
            or getattr(item, "path", None)
            or getattr(item, "package_id", None)
            or ""
        )
        return f"Select {ident}" if ident else "Select item"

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


class MainWindow(Adw.ApplicationWindow):
    """Primary GTK4 + Libadwaita 1.5 desktop window for ULUM."""

    def __init__(self, application: Optional[Adw.Application] = None) -> None:
        super().__init__(application=application, title="ULUM Update Manager")
        self.set_default_size(1100, 720)
        self.set_size_request(360, 294)
        self.set_icon_name("ulum")

        _init_styles()
        _setup_app_icon()

        # Backend state
        conn = init_db()
        self.repo = Repository(conn)
        self.config = load_config()
        self.orchestrator = Orchestrator(self.repo, self.config)
        self.latest_release_info: Optional[Dict[str, Any]] = None
        self._active_cancel_event: Optional[threading.Event] = None
        self._pulse_timer_id: Optional[int] = None
        self._bg_jobs = 0
        self._is_destroyed = False
        self._suppress_adapter_saves = True
        self._nav_rows: Dict[str, Gtk.ListBoxRow] = {}
        self._nav_badges: Dict[str, Gtk.Label] = {}
        self._doctor_rows: List[Adw.ActionRow] = []
        self._syncing_nav = False

        # Responsive NavigationSplitView shell
        self.split_view = Adw.NavigationSplitView()
        self.split_view.set_min_sidebar_width(210)
        self.split_view.set_max_sidebar_width(260)
        self.split_view.set_sidebar_width_fraction(0.24)

        sidebar_page = self._build_sidebar()
        content_page = self._build_content_shell()
        self.split_view.set_sidebar(sidebar_page)
        self.split_view.set_content(content_page)

        self.set_content(self.split_view)

        # Collapse sidebar automatically on narrow windows (Libadwaita 1.4+ Breakpoint)
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        bp.add_setter(self.split_view, "collapsed", True)
        self.add_breakpoint(bp)

        # Build the 7 views
        self._build_home_view()
        self._build_updates_view()
        self._build_installed_view()
        self._build_leftovers_view()
        self._build_doctor_view()
        self._build_history_view()
        self._build_settings_view()

        # Select Home initially
        self._select_view("home", show_content=True)

        self.connect("close-request", self._on_close_request)
        self.connect("destroy", self._on_window_destroy)

        # Render cached data immediately, run local doctor + silent update check asynchronously
        self.reload_installed_data()
        self.reload_updates_data(run_home_diagnostics=False)
        self.reload_leftovers_from_db()
        self.reload_history_data()
        self._refresh_home_async()
        self._auto_check_updates_async()

    # ─────────────────────────────────────────────────────────────
    # SHELL: SIDEBAR, HEADERBAR, TOAST OVERLAY & LIVE DRAWER
    # ─────────────────────────────────────────────────────────────
    def _build_sidebar(self) -> Adw.NavigationPage:
        toolbar_view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle.new("ULUM", f"v{__version__}"))
        toolbar_view.add_top_bar(header)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self.sidebar_list = Gtk.ListBox()
        self.sidebar_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.sidebar_list.add_css_class("navigation-sidebar")

        for view_id, label, icon_name in NAV_ITEMS:
            row = Gtk.ListBoxRow()
            row.set_name(view_id)
            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row_box.set_margin_top(8)
            row_box.set_margin_bottom(8)
            row_box.set_margin_start(8)
            row_box.set_margin_end(8)
            row_box.append(Gtk.Image.new_from_icon_name(icon_name))

            lbl = Gtk.Label(label=label)
            lbl.set_xalign(0)
            lbl.set_hexpand(True)
            row_box.append(lbl)

            if view_id in ("updates", "leftovers"):
                badge = Gtk.Label(label="0")
                badge.add_css_class("sidebar-badge")
                if view_id == "updates":
                    badge.add_css_class("sidebar-badge-accent")
                badge.set_visible(False)
                row_box.append(badge)
                self._nav_badges[view_id] = badge

            row.set_child(row_box)
            self.sidebar_list.append(row)
            self._nav_rows[view_id] = row

        self.sidebar_list.connect("row-selected", self._on_sidebar_row_selected)
        scroller.set_child(self.sidebar_list)
        toolbar_view.set_content(scroller)

        # Compact environment footer in sidebar
        info = get_system_info()
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        footer.set_margin_start(14)
        footer.set_margin_end(14)
        footer.set_margin_top(8)
        footer.set_margin_bottom(10)
        distro_lbl = Gtk.Label(label=f"{info.distro_name} {info.distro_version}")
        distro_lbl.add_css_class("caption")
        distro_lbl.add_css_class("dim-label")
        distro_lbl.set_xalign(0)
        distro_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        footer.append(distro_lbl)

        priv_lbl = Gtk.Label(label="Standard user · Admin on demand")
        priv_lbl.add_css_class("caption")
        priv_lbl.add_css_class("dim-label")
        priv_lbl.set_xalign(0)
        priv_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        footer.append(priv_lbl)
        toolbar_view.add_bottom_bar(footer)

        return Adw.NavigationPage.new(toolbar_view, "ULUM")

    def _build_content_shell(self) -> Adw.NavigationPage:
        toolbar_view = Adw.ToolbarView()

        self.header = Adw.HeaderBar()
        self.btn_scan = _make_button("Scan System", "system-search-symbolic")
        self.btn_scan.connect("clicked", lambda _b: self.on_scan_clicked())
        self.header.pack_start(self.btn_scan)

        info = get_system_info()
        self.window_title = Adw.WindowTitle.new(
            "Home", f"{info.distro_name} {info.distro_version} ({info.arch}, Linux {info.kernel})"
        )
        self.header.set_title_widget(self.window_title)

        self.spinner = Gtk.Spinner()
        self.header.pack_end(self.spinner)
        toolbar_view.add_top_bar(self.header)

        # Toast overlay wrapping the ViewStack
        self.toast_overlay = Adw.ToastOverlay()
        self.view_stack = Adw.ViewStack()
        self.view_stack.set_vhomogeneous(False)
        self.view_stack.set_hhomogeneous(False)
        self.toast_overlay.set_child(self.view_stack)
        toolbar_view.set_content(self.toast_overlay)

        # Bottom Live Operation Drawer (Phase 2 streaming + cancellation)
        self.drawer = OperationDrawer(on_cancel=self._on_cancel_operation_clicked)
        self.op_revealer = self.drawer.revealer
        self.op_progress = self.drawer.progress
        self.btn_op_cancel = self.drawer.btn_cancel
        self.btn_op_close = self.drawer.btn_close
        self.lbl_op_title = self.drawer.lbl_title
        self.op_log_buffer = self.drawer.log_buffer
        self.op_log_view = self.drawer.log_view
        self.op_log_expander = self.drawer.log_expander
        toolbar_view.add_bottom_bar(self.drawer.revealer)

        self.content_page = Adw.NavigationPage.new(toolbar_view, "Home")
        return self.content_page

    def _on_sidebar_row_selected(
        self, _listbox: Gtk.ListBox, row: Optional[Gtk.ListBoxRow]
    ) -> None:
        if self._syncing_nav or row is None:
            return
        view_id = row.get_name()
        if view_id in VIEW_TITLES:
            self._select_view(view_id, show_content=True)

    def _select_view(self, view_id: str, show_content: bool = True) -> None:
        self.view_stack.set_visible_child_name(view_id)
        title, subtitle = VIEW_TITLES.get(view_id, ("ULUM", ""))
        self.window_title.set_title(title)
        self.window_title.set_subtitle(subtitle)
        self.content_page.set_title(title)
        row = self._nav_rows.get(view_id)
        if row is not None:
            self._syncing_nav = True
            self.sidebar_list.select_row(row)
            self._syncing_nav = False
        if show_content and self.split_view.get_collapsed():
            self.split_view.set_show_content(True)
        if view_id == "settings" and not getattr(self, "_apt_holds_loaded", False):
            self._refresh_apt_holds_async()
            self._refresh_schedule_status_async()

    def _update_badge(self, view_id: str, count: int) -> None:
        badge = self._nav_badges.get(view_id)
        if badge is None:
            return
        badge.set_text(str(count))
        badge.set_visible(count > 0)

    def toast(self, message: str, timeout: int = 3) -> None:
        if self._is_destroyed:
            return
        t = Adw.Toast.new(message)
        t.set_timeout(timeout)
        self.toast_overlay.add_toast(t)

    # ─────────────────────────────────────────────────────────────
    # ASYNC & STREAMING OPERATION RUNNERS
    # ─────────────────────────────────────────────────────────────
    def _on_cancel_operation_clicked(self) -> None:
        if self._active_cancel_event is not None:
            self._active_cancel_event.set()
            self.drawer.set_cancelling()

    def _append_op_log(self, line: str) -> bool:
        if self._is_destroyed:
            return False
        self.drawer.append_line(line)
        return False

    def _pulse_op_bar(self) -> bool:
        if self._is_destroyed or self._active_cancel_event is None:
            self._pulse_timer_id = None
            return False
        self.op_progress.pulse()
        return True

    def _send_desktop_notification(self, title: str, body: str) -> None:
        """Send a non-blocking desktop notification via Gio.Notification or notify-send."""
        if self._is_destroyed:
            return
        app = self.get_application()
        if app is not None:
            try:
                notif = Gio.Notification.new(title)
                notif.set_body(body)
                notif.set_icon(Gio.ThemedIcon.new("software-update-available"))
                app.send_notification("ulum-updates-available", notif)
                return
            except Exception:
                pass
        import shutil
        import subprocess
        if shutil.which("notify-send"):
            try:
                subprocess.Popen(
                    ["notify-send", title, body, "--icon=software-update-available"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                pass

    def _auto_check_updates_async(self) -> None:
        """Silently check for pending updates on launch (no root prompt) and notify if new ones exist."""
        def worker() -> None:
            if self._is_destroyed:
                return
            try:
                detailed = self.orchestrator.check_updates_detailed(refresh=False)
            except Exception:
                return
            GLib.idle_add(self._apply_auto_check_result, detailed)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_auto_check_result(self, detailed: Optional[Dict[str, Any]]) -> bool:
        if self._is_destroyed or not detailed:
            return False
        updates = detailed.get("updates") or []
        is_cached = bool(detailed.get("is_cached", False))
        self.reload_updates_data(run_home_diagnostics=False)
        if not is_cached and updates:
            sec_count = sum(
                1 for u in updates if is_security_only(getattr(u, "urgency", "Unknown"))
            )
            if sec_count > 0:
                msg = f"{len(updates)} update(s) available ({sec_count} security)."
            else:
                msg = f"{len(updates)} update(s) available."
            self.toast(msg, timeout=5)
            self._send_desktop_notification("ULUM Updates Available", msg)
        return False

    def _is_cancelled_result(self, res: Any) -> bool:
        if isinstance(res, list):
            return any(
                len(entry) >= 2 and getattr(entry[1], "exit_code", None) == 130
                for entry in res
            )
        return getattr(res, "exit_code", None) == 130

    def _is_failed_result(self, res: Any) -> bool:
        if res is None:
            return False
        if isinstance(res, list):
            return (not res) or any(
                len(entry) >= 2 and hasattr(entry[1], "success") and not entry[1].success
                for entry in res
            )
        if hasattr(res, "success"):
            return not res.success
        return False

    def run_operation_stream(
        self, title: str, task_func: Callable, on_complete: Optional[Callable] = None
    ) -> None:
        """Runs a long-running task with live log streaming and cancellation without locking views."""
        if self._active_cancel_event is not None:
            show_info_dialog(
                self,
                "Operation Running",
                "Another operation is already in progress. Wait for it to finish or click Cancel.",
            )
            return

        cancel_event = threading.Event()
        self._active_cancel_event = cancel_event
        self.drawer.start(title)
        self._bg_jobs += 1
        self.spinner.start()

        if self._pulse_timer_id is None:
            self._pulse_timer_id = GLib.timeout_add(140, self._pulse_op_bar)

        def on_line(line: str) -> None:
            GLib.idle_add(self._append_op_log, line)

        def finish(res: Any, err: Optional[Exception]) -> bool:
            self._active_cancel_event = None
            self._bg_jobs = max(0, self._bg_jobs - 1)
            if self._is_destroyed:
                return False
            if self._bg_jobs == 0:
                self.spinner.stop()
            if cancel_event.is_set() or self._is_cancelled_result(res):
                self.drawer.finish("cancelled")
                self.drawer.revealer.set_reveal_child(False)
            elif err or self._is_failed_result(res):
                self.drawer.finish("error")
                self.drawer.log_expander.set_expanded(True)
                self.drawer.revealer.set_reveal_child(True)
            else:
                self.drawer.finish("ok")
                self.drawer.revealer.set_reveal_child(False)
            if on_complete:
                on_complete(res, err)
            return False

        def worker() -> None:
            res = None
            err = None
            try:
                res = task_func(on_line, cancel_event)
            except Exception as e:
                err = e
            GLib.idle_add(finish, res, err)

        threading.Thread(target=worker, daemon=True).start()

    def run_in_background(
        self, task_func: Callable, on_complete: Optional[Callable] = None
    ) -> None:
        """Runs a task on a worker thread without freezing the UI."""
        self._bg_jobs += 1
        self.spinner.start()

        def finish(res: Any, err: Optional[Exception]) -> bool:
            self._bg_jobs = max(0, self._bg_jobs - 1)
            if self._is_destroyed:
                return False
            if self._bg_jobs == 0:
                self.spinner.stop()
            if on_complete:
                on_complete(res, err)
            return False

        def worker() -> None:
            res = None
            err = None
            try:
                res = task_func()
            except Exception as e:
                err = e
            GLib.idle_add(finish, res, err)

        threading.Thread(target=worker, daemon=True).start()

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        self._is_destroyed = True
        if self._active_cancel_event is not None:
            self._active_cancel_event.set()
        return False

    def _on_window_destroy(self, *_args: Any) -> None:
        self._is_destroyed = True
        if self._active_cancel_event is not None:
            self._active_cancel_event.set()

    def _refresh_home_async(self) -> None:
        def worker() -> None:
            try:
                rep = SystemDoctor.run_all_checks(check_online=False)
            except Exception:
                rep = None
            GLib.idle_add(self._apply_home_report, rep)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_home_report(self, rep: Optional[DoctorReport]) -> bool:
        if self._is_destroyed:
            return False
        if rep is not None:
            self.reload_home_data(doctor_rep=rep)
        return False

    def _filter_updates_to(self, urgency_name: str) -> None:
        mapping = {"Security": 1, "Critical": 2, "Feature": 3, "Unknown": 4}
        if hasattr(self, "upd_urgency_dropdown"):
            self.upd_urgency_dropdown.set_selected(mapping.get(urgency_name, 0))
        self._select_view("updates", show_content=True)

    # ─────────────────────────────────────────────────────────────
    # VIEW 0: HOME / BENTO DASHBOARD
    # ─────────────────────────────────────────────────────────────
    def _build_home_view(self) -> None:
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(960)
        clamp.set_margin_top(20)
        clamp.set_margin_bottom(24)
        clamp.set_margin_start(16)
        clamp.set_margin_end(16)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

        # Reboot Required Banner (shown when /var/run/reboot-required exists)
        self.reboot_banner = Adw.Banner(title="System reboot required to finish applying updates")
        self.reboot_banner.set_revealed(False)
        self.reboot_banner.set_button_label("Dismiss")
        self.reboot_banner.connect("button-clicked", lambda _b: self.reboot_banner.set_revealed(False))
        root.append(self.reboot_banner)

        # Hero Health Score Card
        hero_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        hero_card.add_css_class("card")
        hero_card.add_css_class("bento-card")

        hero_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        hero_meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hero_meta.set_hexpand(True)

        eyebrow = Gtk.Label(label="SYSTEM HEALTH SCORE")
        eyebrow.add_css_class("caption")
        eyebrow.add_css_class("dim-label")
        eyebrow.set_xalign(0)
        hero_meta.append(eyebrow)

        self.lbl_home_freshness = Gtk.Label(label="Last check: Not yet")
        self.lbl_home_freshness.add_css_class("caption")
        self.lbl_home_freshness.add_css_class("dim-label")
        self.lbl_home_freshness.set_xalign(0)
        self.lbl_home_freshness.set_ellipsize(Pango.EllipsizeMode.END)
        hero_meta.append(self.lbl_home_freshness)
        hero_top.append(hero_meta)

        self.lbl_snapshot_badge = Gtk.Label(label="")
        self.lbl_snapshot_badge.add_css_class("sidebar-badge")
        self.lbl_snapshot_badge.set_valign(Gtk.Align.CENTER)
        self.lbl_snapshot_badge.set_visible(False)
        hero_top.append(self.lbl_snapshot_badge)
        hero_card.append(hero_top)

        score_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.lbl_health_score = Gtk.Label(label="100")
        self.lbl_health_score.add_css_class("health-score-hero")
        score_row.append(self.lbl_health_score)

        denom = Gtk.Label(label="/ 100")
        denom.add_css_class("dim-label")
        denom.set_valign(Gtk.Align.END)
        denom.set_margin_bottom(6)
        score_row.append(denom)

        self.lbl_health_badge = Gtk.Label(label="Calculating...")
        self.lbl_health_badge.add_css_class("status-chip")
        self.lbl_health_badge.add_css_class("status-healthy")
        self.lbl_health_badge.set_valign(Gtk.Align.CENTER)
        score_row.append(self.lbl_health_badge)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        score_row.append(spacer)

        hero_card.append(score_row)

        hero_actions = _make_action_bar()
        self.btn_home_check = _make_button("Check Updates", "view-refresh-symbolic")
        self.btn_home_check.connect("clicked", lambda _b: self.on_check_updates_clicked())
        hero_actions.append(self.btn_home_check)

        self.btn_home_update = _make_button(
            "Update All", "software-update-available-symbolic", suggested=True
        )
        self.btn_home_update.connect("clicked", lambda _b: self.on_update_all_clicked())
        hero_actions.append(self.btn_home_update)
        hero_card.append(hero_actions)

        self.level_health = Gtk.LevelBar()
        self.level_health.set_min_value(0)
        self.level_health.set_max_value(100)
        self.level_health.add_offset_value(Gtk.LEVEL_BAR_OFFSET_LOW, 60.0)
        self.level_health.add_offset_value(Gtk.LEVEL_BAR_OFFSET_HIGH, 85.0)
        self.level_health.set_value(100)
        hero_card.append(self.level_health)

        self.lbl_health_deductions = Gtk.Label(label="Checking local system health...")
        self.lbl_health_deductions.add_css_class("caption")
        self.lbl_health_deductions.add_css_class("dim-label")
        self.lbl_health_deductions.set_xalign(0)
        self.lbl_health_deductions.set_wrap(True)
        hero_card.append(self.lbl_health_deductions)

        self.deductions_box = _make_action_bar()
        self.deductions_box.set_visible(False)
        hero_card.append(self.deductions_box)

        # Interactive Urgency Metric Pills
        pills = Gtk.FlowBox()
        pills.set_selection_mode(Gtk.SelectionMode.NONE)
        pills.set_homogeneous(True)
        pills.set_column_spacing(8)
        pills.set_row_spacing(8)
        pills.set_max_children_per_line(4)
        pills.set_min_children_per_line(2)

        def _make_pill(text: str, css_class: str, target: str) -> Gtk.Button:
            btn = Gtk.Button(label=text)
            btn.add_css_class("metric-pill")
            btn.add_css_class(css_class)
            btn.connect("clicked", lambda _b: self._filter_updates_to(target))
            return btn

        self.btn_pill_sec = _make_pill("Security: 0", "pill-danger", "Security")
        self.btn_pill_crit = _make_pill("Critical: 0", "pill-warning", "Critical")
        self.btn_pill_feat = _make_pill("Feature: 0", "pill-info", "Feature")
        self.btn_pill_unk = _make_pill("Other: 0", "pill-neutral", "Unknown")
        for btn in (self.btn_pill_sec, self.btn_pill_crit, self.btn_pill_feat, self.btn_pill_unk):
            pills.append(btn)
        hero_card.append(pills)
        root.append(hero_card)

        # Responsive 2-column Bento FlowBox (non-homogeneous so short cards never stretch awkwardly)
        grid = Gtk.FlowBox()
        grid.add_css_class("action-flowbox")
        grid.set_selection_mode(Gtk.SelectionMode.NONE)
        grid.set_homogeneous(False)
        grid.set_column_spacing(14)
        grid.set_row_spacing(14)
        grid.set_min_children_per_line(1)
        grid.set_max_children_per_line(2)

        # Card: /boot & Kernels
        boot_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        boot_card.add_css_class("card")
        boot_card.add_css_class("bento-card")
        boot_hdr = Gtk.Label(label="/boot Partition & Kernels")
        boot_hdr.add_css_class("heading")
        boot_hdr.set_xalign(0)
        boot_card.append(boot_hdr)

        self.lbl_boot_status = Gtk.Label(label="Inspecting kernels...")
        self.lbl_boot_status.set_xalign(0)
        self.lbl_boot_status.set_wrap(True)
        boot_card.append(self.lbl_boot_status)

        self.progress_boot = Gtk.ProgressBar()
        self.progress_boot.set_show_text(True)
        self.progress_boot.set_ellipsize(Pango.EllipsizeMode.END)
        self.progress_boot.set_text("Inspecting storage...")
        boot_card.append(self.progress_boot)

        boot_btns = _make_action_bar()
        self.btn_clean_kernels = _make_button("Clean Old Kernels", "edit-clear-symbolic")
        self.btn_clean_kernels.connect("clicked", lambda _b: self.on_clean_kernels_clicked())
        boot_btns.append(self.btn_clean_kernels)
        boot_card.append(boot_btns)
        grid.append(boot_card)

        # Card: Quick Actions (consistent bento card chrome, no duplicate Leftovers row)
        qa_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        qa_card.add_css_class("card")
        qa_card.add_css_class("bento-card")
        qa_hdr = Gtk.Label(label="Quick Actions")
        qa_hdr.add_css_class("heading")
        qa_hdr.set_xalign(0)
        qa_card.append(qa_hdr)

        qa_list = Gtk.ListBox()
        qa_list.set_selection_mode(Gtk.SelectionMode.NONE)
        qa_list.add_css_class("boxed-list")

        self.row_qa_sec = Adw.ActionRow(title="Update Security Only", subtitle="Apply APT security fixes first")
        self.row_qa_sec.set_activatable(True)
        self.row_qa_sec.add_prefix(Gtk.Image.new_from_icon_name("security-high-symbolic"))
        self.row_qa_sec.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        self.row_qa_sec.connect("activated", lambda _r: self.on_update_security_only_clicked())
        qa_list.append(self.row_qa_sec)

        row_qa_repos = Adw.ActionRow(title="Fix 404 Repos", subtitle="Comment out broken PPAs with backup")
        row_qa_repos.set_activatable(True)
        row_qa_repos.add_prefix(Gtk.Image.new_from_icon_name("tools-check-symbolic"))
        row_qa_repos.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        row_qa_repos.connect("activated", lambda _r: self.on_fix_repos_clicked())
        qa_list.append(row_qa_repos)

        row_qa_orphans = Adw.ActionRow(title="Clean Orphans & Cache", subtitle="Remove unused runtimes and old APT caches")
        row_qa_orphans.set_activatable(True)
        row_qa_orphans.add_prefix(Gtk.Image.new_from_icon_name("edit-clear-all-symbolic"))
        row_qa_orphans.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
        row_qa_orphans.connect("activated", lambda _r: self.on_clean_system_clicked())
        qa_list.append(row_qa_orphans)

        qa_card.append(qa_list)
        grid.append(qa_card)

        # Card: Repository Health
        repo_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        repo_card.add_css_class("card")
        repo_card.add_css_class("bento-card")
        repo_hdr = Gtk.Label(label="Repository Health")
        repo_hdr.add_css_class("heading")
        repo_hdr.set_xalign(0)
        repo_card.append(repo_hdr)

        self.lbl_repo_status = Gtk.Label(label="Checking repository sources...")
        self.lbl_repo_status.set_xalign(0)
        self.lbl_repo_status.set_wrap(True)
        repo_card.append(self.lbl_repo_status)

        repo_btns = _make_action_bar()
        btn_open_doc = _make_button("Open Diagnostics", "dialog-information-symbolic")
        btn_open_doc.connect("clicked", lambda _b: self._select_view("doctor"))
        repo_btns.append(btn_open_doc)
        btn_restore = _make_button("Restore Backups", "edit-undo-symbolic")
        btn_restore.connect("clicked", lambda _b: self.on_restore_repos_clicked())
        repo_btns.append(btn_restore)
        repo_card.append(repo_btns)
        grid.append(repo_card)

        # Card: Residual Storage
        left_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        left_card.add_css_class("card")
        left_card.add_css_class("bento-card")
        left_hdr = Gtk.Label(label="Residual Storage & Leftovers")
        left_hdr.add_css_class("heading")
        left_hdr.set_xalign(0)
        left_card.append(left_hdr)

        self.lbl_leftover_status = Gtk.Label(label="Verified Leftovers: 0 B")
        self.lbl_leftover_status.set_xalign(0)
        self.lbl_leftover_status.set_wrap(True)
        left_card.append(self.lbl_leftover_status)

        left_btns = _make_action_bar()
        btn_rev_left = _make_button("Open Leftovers", "go-next-symbolic")
        btn_rev_left.connect("clicked", lambda _b: self._select_view("leftovers"))
        left_btns.append(btn_rev_left)
        btn_scan_left = _make_button("Scan Now", "system-search-symbolic")
        btn_scan_left.connect("clicked", lambda _b: self.on_scan_leftovers_clicked())
        left_btns.append(btn_scan_left)
        left_card.append(left_btns)
        grid.append(left_card)

        root.append(grid)

        # Recent Operations Group
        self.recent_ops_group = Adw.PreferencesGroup(title="Recent System Operations")
        btn_view_hist = Gtk.Button(label="View all")
        btn_view_hist.add_css_class("flat")
        btn_view_hist.connect("clicked", lambda _b: self._select_view("history"))
        self.recent_ops_group.set_header_suffix(btn_view_hist)
        self._recent_ops_rows: List[Adw.ActionRow] = []
        root.append(self.recent_ops_group)

        clamp.set_child(root)
        scroller.set_child(clamp)
        self.view_stack.add_named(scroller, "home")

    def reload_home_data(self, doctor_rep: Optional[DoctorReport] = None) -> None:
        if doctor_rep is None:
            doctor_rep = SystemDoctor.run_all_checks(check_online=False)
        excluded = set(self.config.excluded_packages)
        health = calculate_health_score(self.repo, doctor_rep, excluded_packages=excluded)
        score = health["score"]
        status = str(health["status"])

        self.lbl_health_score.set_text(str(score))
        self.lbl_health_badge.set_text(status)
        for cls in ("status-healthy", "status-degraded", "status-critical"):
            self.lbl_health_badge.remove_css_class(cls)
        if score >= 85:
            self.lbl_health_badge.add_css_class("status-healthy")
        elif score >= 60:
            self.lbl_health_badge.add_css_class("status-degraded")
        else:
            self.lbl_health_badge.add_css_class("status-critical")
        self.level_health.set_value(score)

        if health["deductions"]:
            self.lbl_health_deductions.set_text("")
            self.lbl_health_deductions.set_visible(False)
        else:
            self.lbl_health_deductions.set_text(
                "No deductions active. System is operating at peak health."
            )
            self.lbl_health_deductions.set_visible(True)

        # Clear and rebuild clickable deduction shortcut chips
        if hasattr(self, "deductions_box"):
            while True:
                child = self.deductions_box.get_first_child()
                if child is None:
                    break
                self.deductions_box.remove(child)
            if health["deductions"]:
                for d in health["deductions"]:
                    factor = str(d.get("factor", ""))
                    points = d.get("points")
                    low = factor.lower()
                    if "security" in low or "update" in low:
                        target_view = "updates"
                    elif "leftover" in low or "gb" in low or "kernel" in low or "boot" in low:
                        target_view = "leftovers"
                    else:
                        target_view = "doctor"
                    full_text = f"{factor} ({points} pts)" if points is not None else factor
                    chip = Gtk.Button()
                    chip_label = Gtk.Label(label=f"Fix: {factor}")
                    chip_label.set_ellipsize(Pango.EllipsizeMode.END)
                    chip_label.set_max_width_chars(38)
                    chip.set_child(chip_label)
                    chip.set_tooltip_text(full_text)
                    chip.add_css_class("deduction-chip")
                    chip.add_css_class("flat")
                    chip.connect("clicked", lambda _b, tv=target_view: self._select_view(tv))
                    self.deductions_box.append(chip)
                self.deductions_box.set_visible(True)
            else:
                self.deductions_box.set_visible(False)

        # Freshness & snapshot readiness badges
        last_check = self.repo.get_setting("last_check_at")
        last_scan = self.repo.get_setting("last_scan_at")
        self.lbl_home_freshness.set_text(
            f"Checked {format_relative_time(last_check)} · Scanned {format_relative_time(last_scan)}"
        )
        snap_tool = self._snapshot_preflight_tool()
        if snap_tool:
            self.lbl_snapshot_badge.set_text(f"Snapshots: {snap_tool.capitalize()}")
            self.lbl_snapshot_badge.set_visible(True)
        else:
            self.lbl_snapshot_badge.set_visible(False)

        updates = [
            u for u in self.repo.get_updates()
            if f"{u['source']}:{u['package_id']}" not in excluded
        ]
        if hasattr(self, "btn_home_update"):
            upd_lbl_box = self.btn_home_update.get_child()
            if isinstance(upd_lbl_box, Gtk.Box) and isinstance(upd_lbl_box.get_last_child(), Gtk.Label):
                upd_lbl_box.get_last_child().set_text(
                    f"Update All ({len(updates)})" if updates else "Up to Date"
                )
            self.btn_home_update.set_sensitive(len(updates) > 0)
        sec = sum(1 for u in updates if str(u.get("urgency", "")).strip().capitalize() == "Security")
        crit = sum(1 for u in updates if str(u.get("urgency", "")).strip().capitalize() == "Critical")
        feat = sum(1 for u in updates if str(u.get("urgency", "")).strip().capitalize() == "Feature")
        unk = sum(
            1 for u in updates
            if str(u.get("urgency", "")).strip().capitalize() not in ("Security", "Critical", "Feature")
        )

        self.btn_pill_sec.set_label(f"Security: {sec}")
        self.btn_pill_crit.set_label(f"Critical: {crit}")
        self.btn_pill_feat.set_label(f"Feature: {feat}")
        self.btn_pill_unk.set_label(f"Other: {unk}")
        self.row_qa_sec.set_subtitle(
            f"{sec + crit} security/critical package(s) pending"
            if (sec + crit) > 0
            else "No security updates pending (APT-only tagging)"
        )
        self._update_badge("updates", len(updates))

        checks_by_name = {c.name: c for c in doctor_rep.checks}

        boot_res = checks_by_name.get("boot_health") or SystemDoctor.check_boot_health()
        reboot_req = bool(boot_res.details.get("reboot_required", False))
        reboot_pkgs = list(boot_res.details.get("reboot_packages") or [])
        if reboot_req:
            pkg_suffix = f" ({', '.join(reboot_pkgs[:4])})" if reboot_pkgs else ""
            self.reboot_banner.set_title(f"Reboot required to apply pending updates{pkg_suffix}")
            self.reboot_banner.set_revealed(True)
        else:
            self.reboot_banner.set_revealed(False)

        free_mb = float(boot_res.details.get("free_mb", 0.0))
        total_mb = float(boot_res.details.get("total_mb", 0.0))
        k_count = boot_res.details.get("installed_kernels_count", 0)
        b_kernel = str(boot_res.details.get("booted_kernel", "unknown"))
        self.lbl_boot_status.set_text(f"{k_count} kernels installed · Booted: {b_kernel}")
        if total_mb > 0:
            used_mb = max(0.0, total_mb - free_mb)
            frac = min(1.0, max(0.0, used_mb / total_mb))
            self.progress_boot.set_fraction(frac)
            self.progress_boot.set_text(
                f"{used_mb:.0f} MB / {total_mb:.0f} MB ({frac * 100:.0f}% used) — {free_mb:.0f} MB free"
            )
        else:
            self.progress_boot.set_fraction(0.0)
            self.progress_boot.set_text(f"{free_mb:.0f} MB free")

        if 0 < free_mb < 100:
            self.btn_clean_kernels.add_css_class("destructive-action")
        else:
            self.btn_clean_kernels.remove_css_class("destructive-action")

        repo_res = checks_by_name.get("repositories") or SystemDoctor.check_repositories()
        act_cnt = repo_res.details.get("active_entries_count", 0)
        dis_cnt = repo_res.details.get("disabled_by_ulum", 0)
        self.lbl_repo_status.set_text(
            f"Active sources: {act_cnt} · Disabled by ULUM: {dis_cnt}"
        )

        leftovers = self.repo.get_cleanup_candidates(confidence="verified")
        left_bytes = sum(c.get("estimated_size", 0) for c in leftovers)
        self.lbl_leftover_status.set_text(
            f"Verified leftovers: {format_bytes(left_bytes)} ({len(leftovers)} candidates)"
        )
        self._update_badge("leftovers", len(leftovers))

        for old_row in self._recent_ops_rows:
            self.recent_ops_group.remove(old_row)
        self._recent_ops_rows.clear()

        ops = self.repo.get_operation_history(limit=5)
        if ops:
            for op in ops:
                rel_ts = format_relative_time(op.get("started_at"))
                st = str(op.get("status", "unknown")).lower()
                target = str(op.get("target_id") or "all")
                op_type = str(op.get("operation_type", "op")).upper()
                row = Adw.ActionRow(
                    use_markup=False, title=f"{op_type}: {target}", subtitle=f"{st} · {rel_ts}"
                )
                if st == "success":
                    icon = Gtk.Image.new_from_icon_name("emblem-ok-symbolic")
                    icon.add_css_class("cell-success")
                elif st in ("failed", "error"):
                    icon = Gtk.Image.new_from_icon_name("dialog-error-symbolic")
                    icon.add_css_class("cell-danger")
                else:
                    icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
                    icon.add_css_class("cell-warning")
                row.add_prefix(icon)
                self.recent_ops_group.add(row)
                self._recent_ops_rows.append(row)
        else:
            empty_row = Adw.ActionRow(
                title="No recent operations",
                subtitle="Updates, removals, and repairs will appear here.",
            )
            empty_row.set_use_markup(False)
            self.recent_ops_group.add(empty_row)
            self._recent_ops_rows.append(empty_row)

    # ─────────────────────────────────────────────────────────────
    # VIEW 1: UPDATES
    # ─────────────────────────────────────────────────────────────
    def _build_updates_view(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        tbar = _make_action_bar()
        self.btn_check_upd = _make_button("Check Updates", "view-refresh-symbolic")
        self.btn_check_upd.connect("clicked", lambda _b: self.on_check_updates_clicked())
        tbar.append(self.btn_check_upd)

        self.btn_sec_only = _make_button("Security Only", "security-high-symbolic")
        self.btn_sec_only.connect("clicked", lambda _b: self.on_update_security_only_clicked())
        tbar.append(self.btn_sec_only)

        self.btn_update_selected = _make_button("Update Selected", "emblem-default-symbolic")
        self.btn_update_selected.set_sensitive(False)
        self.btn_update_selected.connect("clicked", lambda _b: self.on_update_selected_clicked())
        tbar.append(self.btn_update_selected)

        self.btn_hold_selected = _make_button("Hold", "changes-prevent-symbolic")
        self.btn_hold_selected.connect("clicked", lambda _b: self.on_hold_selected_clicked())
        tbar.append(self.btn_hold_selected)

        self.btn_changelog = _make_button("Inspect Changelog", "text-x-generic-symbolic")
        self.btn_changelog.connect("clicked", lambda _b: self.on_inspect_changelog_clicked())
        tbar.append(self.btn_changelog)

        self.btn_update_all = _make_button(
            "Update All", "software-update-available-symbolic", suggested=True
        )
        self.btn_update_all.connect("clicked", lambda _b: self.on_update_all_clicked())
        tbar.append(self.btn_update_all)
        box.append(tbar)

        upd_filter_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.chk_upd_select_all = Gtk.CheckButton(label="Select all")
        self.chk_upd_select_all.connect("toggled", self._on_upd_select_all_toggled)
        upd_filter_bar.append(self.chk_upd_select_all)

        self.upd_source_dropdown = Gtk.DropDown.new(Gtk.StringList.new(SOURCE_OPTIONS), None)
        self.upd_source_dropdown.connect(
            "notify::selected", lambda *_a: self.upd_filter.changed(Gtk.FilterChange.DIFFERENT)
        )
        upd_filter_bar.append(self.upd_source_dropdown)

        self.upd_urgency_dropdown = Gtk.DropDown.new(Gtk.StringList.new(URGENCY_OPTIONS), None)
        self.upd_urgency_dropdown.connect(
            "notify::selected", lambda *_a: self.upd_filter.changed(Gtk.FilterChange.DIFFERENT)
        )
        upd_filter_bar.append(self.upd_urgency_dropdown)
        box.append(upd_filter_bar)

        self.upd_store = Gio.ListStore.new(UpdateItem)
        self.upd_filter = Gtk.CustomFilter.new(self._upd_filter_func)
        self.upd_filter_model = Gtk.FilterListModel.new(self.upd_store, self.upd_filter)
        self.upd_selection = Gtk.SingleSelection.new(self.upd_filter_model)

        self.upd_view = Gtk.ColumnView.new(self.upd_selection)
        self.upd_view.set_show_column_separators(False)
        self.upd_view.set_show_row_separators(True)
        self.upd_view.append_column(_make_check_column(self._update_selected_count_label))
        self.upd_view.append_column(_make_text_column("Source", "source"))
        self.upd_view.append_column(_make_text_column("Scope", "source_scope"))
        self.upd_view.append_column(
            _make_text_column("Package ID", "qualified_id", expand=True)
        )
        self.upd_view.append_column(_make_urgency_column("Urgency"))
        self.upd_view.append_column(
            _make_text_column("Current", "current_version", monospace=True)
        )
        self.upd_view.append_column(
            _make_text_column("Available", "available_version", monospace=True)
        )
        self.upd_view.append_column(_make_text_column("Size", "download_size_label"))
        self.upd_view.append_column(_make_status_column("Status"))

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.add_css_class("card")
        scroller.set_child(self.upd_view)

        self.upd_stack = Gtk.Stack()
        self.upd_stack.set_vexpand(True)
        self.upd_stack.add_named(scroller, "list")
        upd_empty = Adw.StatusPage(
            icon_name="emblem-ok-symbolic",
            title="All Caught Up",
            description="No pending updates match your current filters.",
        )
        btn_empty_check = _make_button("Check Updates", "view-refresh-symbolic", suggested=True)
        btn_empty_check.set_halign(Gtk.Align.CENTER)
        btn_empty_check.connect("clicked", lambda _b: self.on_check_updates_clicked())
        upd_empty.set_child(btn_empty_check)
        self.upd_stack.add_named(upd_empty, "empty")
        self.upd_filter_model.connect(
            "items-changed",
            lambda m, *_: self.upd_stack.set_visible_child_name("list" if m.get_n_items() > 0 else "empty"),
        )
        self.upd_stack.set_visible_child_name("empty")
        box.append(self.upd_stack)

        self.lbl_upd_summary = Gtk.Label(label="0 pending updates")
        self.lbl_upd_summary.add_css_class("caption")
        self.lbl_upd_summary.add_css_class("dim-label")
        self.lbl_upd_summary.set_xalign(0)
        box.append(self.lbl_upd_summary)

        self.view_stack.add_named(box, "updates")

    def _dropdown_text(self, dropdown: Gtk.DropDown) -> str:
        item = dropdown.get_selected_item()
        return item.get_string() if item is not None else ""

    def _upd_filter_func(self, item: UpdateItem) -> bool:
        urgency = self._dropdown_text(self.upd_urgency_dropdown)
        source = self._dropdown_text(self.upd_source_dropdown)
        if urgency and urgency != "All Urgencies" and item.urgency != urgency:
            return False
        if source and source != "All Sources" and item.source.lower() != source.lower():
            return False
        return True

    def reload_updates_data(self, run_home_diagnostics: bool = True) -> None:
        excluded = set(self.config.excluded_packages)
        raw_updates = self.repo.get_updates()
        updates = [u for u in raw_updates if f"{u['source']}:{u['package_id']}" not in excluded]
        held_count = len(raw_updates) - len(updates)
        total_bytes = 0
        items: List[UpdateItem] = []
        for u in updates:
            size_b = int(u.get("download_size_bytes") or 0)
            total_bytes += size_b
            items.append(
                UpdateItem(
                    source=str(u["source"]),
                    source_scope=str(u.get("source_scope") or "system"),
                    package_id=str(u["package_id"]),
                    qualified_id=f"{u['source']}:{u['package_id']}",
                    urgency=str(u.get("urgency", "Unknown")),
                    current_version=str(u.get("current_version", "")),
                    available_version=str(u.get("available_version", "")),
                    download_size_bytes=size_b,
                    download_size_label=format_bytes(size_b) if size_b > 0 else "-",
                )
            )
        self.upd_store.splice(0, self.upd_store.get_n_items(), items)
        if hasattr(self, "_update_selected_count_label"):
            self._update_selected_count_label()
        if hasattr(self, "chk_upd_select_all") and self.chk_upd_select_all.get_active():
            self.chk_upd_select_all.set_active(False)
        self._update_badge("updates", len(updates))
        summary = f"{len(updates)} pending update(s)"
        if held_count > 0:
            summary += f" ({held_count} held)"
        if total_bytes > 0:
            summary += f" · Estimated download: {format_bytes(total_bytes)}"
            if total_bytes > 1024 * 1024 * 1024:
                summary += " (Large download > 1 GB)"
        self.lbl_upd_summary.set_text(summary)
        if run_home_diagnostics:
            self._refresh_home_async()

    def on_check_updates_clicked(self) -> None:
        def task():
            return self.orchestrator.check_updates(refresh=True)

        def done(result, error):
            if error:
                show_error_dialog(self, "Update Check Error", str(error))
            else:
                self.reload_updates_data()
                count = len(result or [])
                msg = (
                    f"{count} update(s) available."
                    if count
                    else "System is fully up to date."
                )
                self.toast(msg)

        self.run_in_background(task, done)

    def _sync_after_update(self, results):
        succeeded_sources = [r[0] for r in (results or []) if r[1].success]
        if succeeded_sources:
            try:
                self.orchestrator.check_updates_detailed(refresh=False)
                self.orchestrator.scan_all(sources=succeeded_sources)
            except Exception:
                pass
        return results

    def _preflight_info(
        self,
        package_ids: List[str],
        row_sizes: Optional[List[int]] = None,
        use_cached_summary: bool = False,
    ) -> tuple[int, bool, bool]:
        total_bytes = 0
        if row_sizes is not None:
            total_bytes = sum(int(s or 0) for s in row_sizes)
        if total_bytes == 0 and use_cached_summary:
            cached = getattr(self.orchestrator, "_last_download_summary", None)
            if cached:
                total_bytes = int(cached.get("total_bytes", 0) or 0)
        is_large = total_bytes > 1024 * 1024 * 1024
        includes_kernel = any(
            any(tok in pid.lower() for tok in ("linux-image-", "linux-headers-", "linux-generic", "linux-hwe"))
            for pid in package_ids
        )
        return total_bytes, is_large, includes_kernel

    def _get_checked_update_items(self) -> List[UpdateItem]:
        checked = [
            self.upd_filter_model.get_item(i)
            for i in range(self.upd_filter_model.get_n_items())
            if getattr(self.upd_filter_model.get_item(i), "selected", False)
        ]
        return checked

    def _get_target_update_items(self) -> List[UpdateItem]:
        checked = self._get_checked_update_items()
        if checked:
            return checked
        sel = self.upd_selection.get_selected_item()
        return [sel] if sel is not None else []

    def _on_upd_select_all_toggled(self, btn: Gtk.CheckButton) -> None:
        state = bool(btn.get_active())
        for i in range(self.upd_filter_model.get_n_items()):
            it = self.upd_filter_model.get_item(i)
            if it is not None:
                it.selected = state
        self._update_selected_count_label()

    def _update_selected_count_label(self) -> None:
        checked = self._get_checked_update_items()
        if checked:
            self.btn_update_selected.set_sensitive(True)
            label_widget = self.btn_update_selected.get_child()
            if isinstance(label_widget, Gtk.Box):
                child = label_widget.get_last_child()
                if isinstance(child, Gtk.Label):
                    child.set_text(f"Update Selected ({len(checked)})")
        else:
            self.btn_update_selected.set_sensitive(False)
            label_widget = self.btn_update_selected.get_child()
            if isinstance(label_widget, Gtk.Box):
                child = label_widget.get_last_child()
                if isinstance(child, Gtk.Label):
                    child.set_text("Update Selected")

    def _set_update_row_status(self, qualified_ids: List[str], status: str) -> bool:
        wanted = set(qualified_ids)
        for i in range(self.upd_store.get_n_items()):
            it = self.upd_store.get_item(i)
            if it is not None and it.qualified_id in wanted:
                it.status_label = status
        return False

    def _snapshot_preflight_tool(self) -> Optional[str]:
        tool = KernelCleaner.detect_snapshot_tool()
        return tool if tool in ("timeshift", "snapper") else None

    def on_inspect_changelog_clicked(self) -> None:
        items = self._get_target_update_items()
        if not items:
            self.toast("Select an update to inspect its changelog.")
            return
        item = items[0]
        qid = item.qualified_id
        scope = item.source_scope

        def task():
            return self.orchestrator.get_changelog(qid, scope=scope)

        def done(text, error):
            if error:
                show_error_dialog(self, "Changelog Error", str(error))
            else:
                show_changelog_dialog(self, qid, str(text or "No changelog available."))

        self.run_in_background(task, done)

    def on_hold_selected_clicked(self) -> None:
        items = self._get_target_update_items()
        if not items:
            self.toast("Select an update from the list first.")
            return
        try:
            qids = [self.orchestrator.add_exclusion(it.qualified_id) for it in items]
        except Exception as e:
            show_error_dialog(self, "Hold Failed", str(e))
            return
        self.reload_updates_data(run_home_diagnostics=True)
        self._reload_holds_group()
        self.toast(f"Excluded {len(qids)} package(s) from updates.")

    def on_update_security_only_clicked(self) -> None:
        excluded = set(self.config.excluded_packages)
        updates = self.repo.get_updates()
        sec_rows = [
            u for u in updates
            if is_security_only(u.get("urgency", "Unknown"))
            and f"{u['source']}:{u['package_id']}" not in excluded
        ]
        sec_targets: List[str] = []
        seen_qids: set[str] = set()
        scopes_by_qid: Dict[str, set[str]] = {}
        row_sizes: List[int] = []
        for u in sec_rows:
            qid = f"{u['source']}:{u['package_id']}"
            row_sizes.append(int(u.get("download_size_bytes") or 0))
            if u.get("source_scope"):
                scopes_by_qid.setdefault(qid, set()).add(u["source_scope"])
            if qid not in seen_qids:
                seen_qids.add(qid)
                sec_targets.append(qid)
        sec_scopes = {
            qid: next(iter(qscopes))
            for qid, qscopes in scopes_by_qid.items()
            if len(qscopes) == 1
        }
        if not sec_targets:
            show_info_dialog(
                self,
                "No Security Updates",
                "No pending Security or Critical updates detected.",
            )
            return

        total_bytes, is_large, includes_kernel = self._preflight_info(
            sec_targets, row_sizes=row_sizes, use_cached_summary=False
        )

        def proceed() -> None:
            def task(on_line, cancel_event):
                return self._sync_after_update(
                    self.orchestrator.execute_updates(
                        targets=sec_targets,
                        dry_run=False,
                        on_line=on_line,
                        cancel_event=cancel_event,
                        target_scopes=sec_scopes,
                    )
                )

            def done(results, error):
                self.reload_updates_data()
                self.reload_installed_data()
                self.reload_history_data()
                if self._is_cancelled_result(results):
                    self.toast("Security update cancelled.")
                elif error:
                    show_error_dialog(self, "Update Failed", str(error))
                elif not results or not all(r[1].success for r in results):
                    failed = [r for r in (results or []) if not r[1].success]
                    err_msg = "\n".join(
                        f"[{r[0].upper()}] {r[1].error_summary or r[1].stderr or 'Update command failed'}"
                        for r in failed
                    )
                    show_error_dialog(
                        self, "Update Failed", err_msg or "No security updates were applied."
                    )
                else:
                    msg = f"Processed {len(sec_targets)} security update(s)."
                    if get_reboot_status()["required"]:
                        msg += "\n\nReboot required to finish applying system updates."
                    show_info_dialog(self, "Security Updates Complete", msg)

            self.run_operation_stream(f"Security Updates ({len(sec_targets)})", task, done)

        show_update_confirm_dialog(
            self,
            heading="Install Security Updates?",
            target_count=len(sec_targets),
            download_size_bytes=total_bytes,
            is_large_download=is_large,
            includes_kernel=includes_kernel,
            sample_packages=sec_targets,
            on_confirm=proceed,
        )

    def on_update_selected_clicked(self) -> None:
        items = self._get_target_update_items()
        if not items:
            self.toast("Select one or more updates from the list first.")
            return
        target_ids = [it.qualified_id for it in items]
        target_scopes = {it.qualified_id: it.source_scope for it in items}
        row_sizes = [int(it.download_size_bytes or 0) for it in items]
        total_bytes, is_large, includes_kernel = self._preflight_info(
            target_ids, row_sizes=row_sizes, use_cached_summary=False
        )
        snap_tool = self._snapshot_preflight_tool()

        def proceed(take_snapshot: bool = False) -> None:
            def task(on_line, cancel_event):
                if take_snapshot and snap_tool:
                    snap_res = KernelCleaner.create_snapshot(
                        tool=snap_tool,
                        comment=f"ULUM pre-update ({len(target_ids)} pkgs)",
                        on_line=on_line,
                        cancel_event=cancel_event,
                    )
                    if not snap_res.success:
                        return [("snapshot", snap_res)]

                all_results = []
                for it in items:
                    if cancel_event.is_set():
                        break
                    qid = it.qualified_id
                    GLib.idle_add(self._set_update_row_status, [qid], "Updating...")
                    res_list = self.orchestrator.execute_updates(
                        targets=[qid],
                        dry_run=False,
                        on_line=on_line,
                        cancel_event=cancel_event,
                        target_scopes={qid: it.source_scope},
                    )
                    ok = bool(res_list) and all(r[1].success for r in res_list)
                    GLib.idle_add(
                        self._set_update_row_status,
                        [qid],
                        "Done" if ok else "Failed",
                    )
                    all_results.extend(res_list)
                return self._sync_after_update(all_results)

            def done(results, error):
                self.reload_updates_data()
                self.reload_installed_data()
                self.reload_history_data()
                if self._is_cancelled_result(results):
                    self.toast("Update cancelled.")
                elif error:
                    show_error_dialog(self, "Update Failed", str(error))
                elif not results or not all(r[1].success for r in results):
                    failed = [r for r in (results or []) if not r[1].success]
                    err_msg = "\n".join(
                        f"[{r[0].upper()}] {r[1].error_summary or r[1].stderr or 'Update command failed'}"
                        for r in failed
                    )
                    show_error_dialog(self, "Update Failed", err_msg or "No updates were applied.")
                else:
                    msg = f"Successfully updated {len(target_ids)} package(s)."
                    if get_reboot_status()["required"]:
                        msg += "\n\nReboot required to finish applying system updates."
                    show_info_dialog(self, "Update Complete", msg)

            label = (
                f"Updating {target_ids[0]}"
                if len(target_ids) == 1
                else f"Updating {len(target_ids)} Selected Packages"
            )
            self.run_operation_stream(label, task, done)

        heading = (
            f"Update {target_ids[0]}?"
            if len(target_ids) == 1
            else f"Install {len(target_ids)} Selected Updates?"
        )
        show_update_confirm_dialog(
            self,
            heading=heading,
            target_count=len(target_ids),
            download_size_bytes=total_bytes,
            is_large_download=is_large,
            includes_kernel=includes_kernel,
            sample_packages=target_ids,
            snapshot_tool=snap_tool,
            on_confirm_options=proceed,
        )

    def on_update_all_clicked(self) -> None:
        count = self.upd_store.get_n_items()
        if count == 0:
            self.toast("No pending updates to install.")
            return
        all_items = [self.upd_store.get_item(i) for i in range(count)]
        all_ids = [it.qualified_id for it in all_items]
        row_sizes = [int(it.download_size_bytes or 0) for it in all_items]
        total_bytes, is_large, includes_kernel = self._preflight_info(
            all_ids, row_sizes=row_sizes, use_cached_summary=True
        )
        snap_tool = self._snapshot_preflight_tool()

        def proceed(take_snapshot: bool = False) -> None:
            def task(on_line, cancel_event):
                if take_snapshot and snap_tool:
                    snap_res = KernelCleaner.create_snapshot(
                        tool=snap_tool,
                        comment=f"ULUM pre-bulk-update ({count} pkgs)",
                        on_line=on_line,
                        cancel_event=cancel_event,
                    )
                    if not snap_res.success:
                        return [("snapshot", snap_res)]
                GLib.idle_add(self._set_update_row_status, all_ids, "Updating...")
                results = self._sync_after_update(
                    self.orchestrator.execute_updates(
                        dry_run=False, on_line=on_line, cancel_event=cancel_event
                    )
                )
                return results

            def done(results, error):
                self.reload_updates_data()
                self.reload_installed_data()
                self.reload_history_data()
                if self._is_cancelled_result(results):
                    self.toast("Update cancelled.")
                elif error:
                    show_error_dialog(self, "Update Failed", str(error))
                elif not results or not all(r[1].success for r in results):
                    failed = [r for r in (results or []) if not r[1].success]
                    err_msg = "\n".join(
                        f"[{r[0].upper()}] {r[1].error_summary or r[1].stderr or 'Update failed'}"
                        for r in failed
                    )
                    show_error_dialog(
                        self, "Update Failed", err_msg or "No updates were processed."
                    )
                else:
                    msg = "All pending updates finished successfully."
                    if get_reboot_status()["required"]:
                        msg += "\n\nReboot required to finish applying system updates."
                    show_info_dialog(self, "Updates Complete", msg)

            self.run_operation_stream("Updating All Software", task, done)

        show_update_confirm_dialog(
            self,
            heading="Install All Pending Updates?",
            target_count=count,
            download_size_bytes=total_bytes,
            is_large_download=is_large,
            includes_kernel=includes_kernel,
            sample_packages=all_ids,
            snapshot_tool=snap_tool,
            on_confirm_options=proceed,
        )

    # ─────────────────────────────────────────────────────────────
    # VIEW 2: INSTALLED SOFTWARE
    # ─────────────────────────────────────────────────────────────
    def _build_installed_view(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        filter_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text("Search installed software...")
        self.search_entry.set_hexpand(True)
        self.search_entry.connect(
            "search-changed", lambda _e: self.inst_filter.changed(Gtk.FilterChange.DIFFERENT)
        )
        filter_bar.append(self.search_entry)

        self.source_dropdown = Gtk.DropDown.new(Gtk.StringList.new(SOURCE_OPTIONS), None)
        self.source_dropdown.connect(
            "notify::selected", lambda *_a: self.inst_filter.changed(Gtk.FilterChange.DIFFERENT)
        )
        filter_bar.append(self.source_dropdown)

        self.kind_dropdown = Gtk.DropDown.new(Gtk.StringList.new(KIND_OPTIONS), None)
        self.kind_dropdown.connect(
            "notify::selected", lambda *_a: self.inst_filter.changed(Gtk.FilterChange.DIFFERENT)
        )
        filter_bar.append(self.kind_dropdown)
        box.append(filter_bar)

        self.inst_store = Gio.ListStore.new(InstalledAppItem)
        self.inst_filter = Gtk.CustomFilter.new(self._inst_filter_func)
        self.inst_filter_model = Gtk.FilterListModel.new(self.inst_store, self.inst_filter)
        self.inst_selection = Gtk.SingleSelection.new(self.inst_filter_model)

        self.inst_view = Gtk.ColumnView.new(self.inst_selection)
        self.inst_view.set_show_column_separators(False)
        self.inst_view.set_show_row_separators(True)
        self.inst_view.append_column(
            _make_text_column("Qualified ID", "qualified_id", expand=True, monospace=True)
        )
        self.inst_view.append_column(_make_text_column("Name", "display_name", expand=True))
        self.inst_view.append_column(_make_text_column("Type", "kind_label"))
        self.inst_view.append_column(_make_text_column("Source", "source"))
        self.inst_view.append_column(_make_text_column("Scope", "source_scope"))
        self.inst_view.append_column(
            _make_text_column("Version", "installed_version", monospace=True)
        )

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.add_css_class("card")
        scroller.set_child(self.inst_view)

        self.inst_stack = Gtk.Stack()
        self.inst_stack.set_vexpand(True)
        self.inst_stack.add_named(scroller, "list")
        inst_empty = Adw.StatusPage(
            icon_name="system-search-symbolic",
            title="No Matching Software",
            description="Try clearing the search query or changing the source/type filters.",
        )
        self.inst_stack.add_named(inst_empty, "empty")
        self.inst_filter_model.connect(
            "items-changed",
            lambda m, *_: self.inst_stack.set_visible_child_name("list" if m.get_n_items() > 0 else "empty"),
        )
        self.inst_stack.set_visible_child_name("empty")
        box.append(self.inst_stack)

        act_bar = _make_action_bar()
        btn_uninstall = _make_button("Standard Uninstall", "user-trash-symbolic")
        btn_uninstall.connect("clicked", lambda _b: self.on_remove_clicked(complete=False))
        act_bar.append(btn_uninstall)

        btn_complete = _make_button(
            "Complete Uninstall", "edit-delete-symbolic", destructive=True
        )
        btn_complete.connect("clicked", lambda _b: self.on_remove_clicked(complete=True))
        act_bar.append(btn_complete)

        btn_deps = _make_button("Inspect Dependencies", "dialog-information-symbolic")
        btn_deps.connect("clicked", lambda _b: self.on_inspect_deps_clicked())
        act_bar.append(btn_deps)

        btn_integrate = _make_button("Integrate AppImages", "list-add-symbolic", suggested=True)
        btn_integrate.connect("clicked", lambda _b: self.on_integrate_appimages_clicked())
        act_bar.append(btn_integrate)
        box.append(act_bar)

        self.view_stack.add_named(box, "installed")

    def _inst_filter_func(self, item: InstalledAppItem) -> bool:
        query = self.search_entry.get_text().lower().strip()
        selected_source = self._dropdown_text(self.source_dropdown)
        if (
            selected_source
            and selected_source != "All Sources"
            and item.source.lower() != selected_source.lower()
        ):
            return False
        selected_kind = self._dropdown_text(self.kind_dropdown) if hasattr(self, "kind_dropdown") else ""
        if selected_kind == "Apps Only" and item.is_runtime:
            return False
        if selected_kind == "Runtimes & Bases" and not item.is_runtime:
            return False
        if not query:
            return True
        return query in item.qualified_id.lower() or query in item.display_name.lower()

    def reload_installed_data(self) -> None:
        items: List[InstalledAppItem] = []
        for app in self.repo.get_applications():
            is_rt = False
            kind_lbl = "App"
            if app.source.value == "flatpak" and is_flatpak_runtime(app):
                is_rt = True
                kind_lbl = "Runtime"
            elif app.source.value == "snap" and is_snap_base(app.package_id):
                is_rt = True
                kind_lbl = "Base"
            items.append(
                InstalledAppItem(
                    qualified_id=app.qualified_id,
                    display_name=app.display_name,
                    source=app.source.value,
                    source_scope=app.source_scope.value,
                    installed_version=app.installed_version,
                    is_runtime=is_rt,
                    kind_label=kind_lbl,
                )
            )
        self.inst_store.splice(0, self.inst_store.get_n_items(), items)

    def on_scan_clicked(self) -> None:
        def task():
            return self.orchestrator.scan_all()

        def done(counts, error):
            if error:
                show_error_dialog(self, "Scan Error", str(error))
            else:
                self.reload_installed_data()
                self._refresh_home_async()
                total = sum(counts.values()) if counts else 0
                self.toast(f"Indexed {total} installed applications.")

        self.run_in_background(task, done)

    def on_remove_clicked(self, complete: bool = False) -> None:
        item = self.inst_selection.get_selected_item()
        if item is None:
            self.toast("Select an application to uninstall first.")
            return
        qualified_id = item.qualified_id
        target_scope = item.source_scope

        def plan_task():
            return self.orchestrator.plan_removal(
                qualified_id, complete=complete, scope=target_scope
            )

        def on_plan_ready(result, error):
            if error or result is None:
                show_error_dialog(self, "Plan Error", str(error or "Could not build removal plan."))
                return
            _app_rec, plan = result
            if not plan.is_safe:
                details = "\n".join(plan.safety_warnings) or "Critical reverse dependencies or unsafe paths detected."
                show_error_dialog(
                    self,
                    f"Removal Blocked — {qualified_id}",
                    f"ULUM blocked this removal for safety:\n\n{details}",
                )
                return

            def execute_removal(confirmed_plan=None) -> None:
                active_plan = confirmed_plan if confirmed_plan is not None else plan

                def task(on_line, _cancel_event):
                    on_line(f"Executing: {' '.join(active_plan.native_command)}")
                    res = self.orchestrator.execute_removal(active_plan, dry_run=False)
                    if res.stdout:
                        for line in res.stdout.splitlines():
                            on_line(line)
                    if res.stderr:
                        for line in res.stderr.splitlines():
                            on_line(line)
                    return res

                def done(res, err):
                    if err or (res and not res.success):
                        msg = err or (res.error_summary if res else "Unknown removal failure")
                        show_error_dialog(self, "Removal Failed", str(msg))
                    else:
                        self.reload_installed_data()
                        self.reload_updates_data(run_home_diagnostics=False)
                        self.reload_history_data()
                        self._refresh_home_async()
                        mode_txt = "complete removal" if complete else "uninstallation"
                        show_info_dialog(
                            self,
                            "Removal Complete",
                            f"Successfully finished {mode_txt} of {qualified_id}.",
                        )

                mode_label = "Complete Removal" if complete else "Uninstall"
                self.run_operation_stream(f"{mode_label}: {qualified_id}", task, done)

            show_removal_confirm_dialog(
                self,
                plan,
                on_confirm_plan=execute_removal,
            )

        self.run_in_background(plan_task, on_plan_ready)

    def on_inspect_deps_clicked(self) -> None:
        item = self.inst_selection.get_selected_item()
        if item is None:
            self.toast("Select an application to inspect first.")
            return
        qualified_id = item.qualified_id
        src, pkg = qualified_id.split(":", 1) if ":" in qualified_id else ("apt", qualified_id)
        adapter = self.orchestrator.adapters.get(src)
        if not adapter:
            return

        def task():
            return adapter.get_dependencies(pkg)

        def done(deps, error):
            if error:
                show_error_dialog(self, "Dependency Lookup Failed", str(error))
                return
            show_dependencies_dialog(self, qualified_id, deps)

        self.run_in_background(task, done)

    def on_integrate_appimages_clicked(self) -> None:
        def task():
            return AppImageAdapter.integrate_all_unintegrated()

        def done(res, error):
            if error:
                show_error_dialog(self, "Integration Failed", str(error))
                return
            results = res or []
            succeeded = [r for r in results if r.get("success")]
            failed = [r for r in results if not r.get("success")]
            self.reload_installed_data()
            if failed and not succeeded:
                err_msg = "\n".join(r.get("message", "Integration failed") for r in failed)
                show_error_dialog(self, "Integration Failed", err_msg)
            elif not results:
                self.toast("No unintegrated AppImages found.")
            else:
                self.toast(f"Registered {len(succeeded)} AppImage launcher(s).")

        self.run_in_background(task, done)

    # ─────────────────────────────────────────────────────────────
    # VIEW 3: LEFTOVERS & CLEANUP
    # ─────────────────────────────────────────────────────────────
    def _build_leftovers_view(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        tbar = _make_action_bar()
        btn_scan = _make_button("Find Residual Files", "system-search-symbolic")
        btn_scan.connect("clicked", lambda _b: self.on_scan_leftovers_clicked())
        tbar.append(btn_scan)

        btn_clean = _make_button(
            "Clean Verified Leftovers", "user-trash-symbolic", destructive=True
        )
        btn_clean.connect("clicked", lambda _b: self.on_clean_leftovers_clicked())
        tbar.append(btn_clean)

        btn_clean_sel = _make_button("Delete Selected", "edit-delete-symbolic")
        btn_clean_sel.connect("clicked", lambda _b: self.on_clean_selected_leftover_clicked())
        tbar.append(btn_clean_sel)

        btn_ignore_sel = _make_button("Ignore Selected", "action-unavailable-symbolic")
        btn_ignore_sel.connect("clicked", lambda _b: self.on_ignore_selected_leftover_clicked())
        tbar.append(btn_ignore_sel)

        btn_orphans = _make_button("Clean Orphans & Cache", "edit-clear-all-symbolic")
        btn_orphans.connect("clicked", lambda _b: self.on_clean_system_clicked())
        tbar.append(btn_orphans)

        btn_kernels = _make_button("Clean Old Kernels", "edit-clear-symbolic")
        btn_kernels.connect("clicked", lambda _b: self.on_clean_kernels_clicked())
        tbar.append(btn_kernels)
        box.append(tbar)

        self.leftover_store = Gio.ListStore.new(LeftoverItem)
        self.leftover_selection = Gtk.SingleSelection.new(self.leftover_store)

        self.leftover_view = Gtk.ColumnView.new(self.leftover_selection)
        self.leftover_view.set_show_column_separators(False)
        self.leftover_view.set_show_row_separators(True)
        self.leftover_view.append_column(_make_check_column())
        self.leftover_view.append_column(
            _make_text_column("Residual Path", "path", expand=True, monospace=True)
        )
        self.leftover_view.append_column(_make_text_column("Type", "candidate_type"))
        self.leftover_view.append_column(_make_text_column("Confidence", "confidence"))
        self.leftover_view.append_column(_make_text_column("Est. Size", "size_label"))
        self.leftover_view.append_column(_make_text_column("Evidence", "evidence", expand=True))

        self.chk_leftover_select_all = Gtk.CheckButton(label="Select all leftovers")
        self.chk_leftover_select_all.connect("toggled", self._on_leftover_select_all_toggled)
        box.append(self.chk_leftover_select_all)

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.add_css_class("card")
        scroller.set_child(self.leftover_view)

        self.leftover_stack = Gtk.Stack()
        self.leftover_stack.set_vexpand(True)
        self.leftover_stack.add_named(scroller, "list")
        left_empty = Adw.StatusPage(
            icon_name="user-trash-symbolic",
            title="No Leftovers Found",
            description="Scan your system to discover orphaned config, cache, and data folders.",
        )
        btn_empty_scan = _make_button("Find Residual Files", "system-search-symbolic", suggested=True)
        btn_empty_scan.set_halign(Gtk.Align.CENTER)
        btn_empty_scan.connect("clicked", lambda _b: self.on_scan_leftovers_clicked())
        left_empty.set_child(btn_empty_scan)
        self.leftover_stack.add_named(left_empty, "empty")
        self.leftover_store.connect(
            "items-changed",
            lambda m, *_: self.leftover_stack.set_visible_child_name("list" if m.get_n_items() > 0 else "empty"),
        )
        self.leftover_stack.set_visible_child_name("empty")
        box.append(self.leftover_stack)

        self.view_stack.add_named(box, "leftovers")

    def reload_leftovers_from_db(self) -> None:
        rows = self.repo.get_cleanup_candidates()
        verified_count = 0
        items: List[LeftoverItem] = []
        for row in rows:
            conf = str(row.get("confidence", "")).upper()
            if conf == "VERIFIED":
                verified_count += 1
            size_b = int(row.get("estimated_size", 0) or 0)
            items.append(
                LeftoverItem(
                    path=str(row["path"]),
                    candidate_type=str(row.get("candidate_type", "")),
                    confidence=conf,
                    estimated_size_bytes=size_b,
                    size_label=format_bytes(size_b),
                    evidence=str(row.get("evidence", "")),
                )
            )
        self.leftover_store.splice(0, self.leftover_store.get_n_items(), items)
        if hasattr(self, "chk_leftover_select_all") and self.chk_leftover_select_all.get_active():
            self.chk_leftover_select_all.set_active(False)
        self._update_badge("leftovers", verified_count)

    def on_scan_leftovers_clicked(self) -> None:
        scanner = LeftoverScanner(
            self.repo,
            adapters=self.orchestrator.adapters,
            ignored_paths=self.config.ignored_leftovers,
        )

        def task():
            cands = scanner.scan_leftovers()
            self.repo.save_cleanup_candidates(cands, source="system", package_id="<residual>")
            return cands

        def done(cands, error):
            if error:
                show_error_dialog(self, "Leftover Scan Error", str(error))
            else:
                self.reload_leftovers_from_db()
                self._refresh_home_async()
                self.toast(f"Discovered {len(cands or [])} residual candidate(s).")

        self.run_in_background(task, done)

    def _get_target_leftover_items(self) -> List[LeftoverItem]:
        checked = [
            self.leftover_store.get_item(i)
            for i in range(self.leftover_store.get_n_items())
            if getattr(self.leftover_store.get_item(i), "selected", False)
        ]
        if checked:
            return checked
        sel = self.leftover_selection.get_selected_item()
        return [sel] if sel is not None else []

    def _on_leftover_select_all_toggled(self, btn: Gtk.CheckButton) -> None:
        state = bool(btn.get_active())
        for i in range(self.leftover_store.get_n_items()):
            it = self.leftover_store.get_item(i)
            if it is not None:
                it.selected = state

    def on_ignore_selected_leftover_clicked(self) -> None:
        items = self._get_target_leftover_items()
        if not items:
            self.toast("Select one or more leftover candidates first.")
            return
        saved_paths: List[str] = []
        try:
            for item in items:
                saved = self.orchestrator.ignore_leftover(item.path)
                self.repo.mark_candidate_removed(saved)
                saved_paths.append(saved)
        except Exception as e:
            show_error_dialog(self, "Ignore Failed", str(e))
            return
        self.reload_leftovers_from_db()
        self._refresh_home_async()
        self.toast(f"Ignored {len(saved_paths)} leftover path(s).")

    def on_clean_selected_leftover_clicked(self) -> None:
        items = self._get_target_leftover_items()
        if not items:
            self.toast("Select one or more leftover candidates first.")
            return
        targets = [
            {
                "path": item.path,
                "candidate_type": item.candidate_type,
                "confidence": item.confidence,
                "estimated_size": item.estimated_size_bytes,
            }
            for item in items
        ]
        total_bytes = sum(int(t["estimated_size"] or 0) for t in targets)

        def execute_selected() -> None:
            def task():
                return remove_cleanup_candidates(targets, self.repo)

            def done(result, error):
                if error:
                    show_error_dialog(self, "Cleanup Failed", str(error))
                    return
                deleted, errors = result
                self.reload_leftovers_from_db()
                self._refresh_home_async()
                if errors:
                    show_error_dialog(self, "Cleanup Error", "\n".join(errors))
                elif deleted:
                    self.toast(f"Deleted {len(deleted)} leftover path(s).")
                else:
                    self.toast("Selected path(s) skipped by safety checks or already removed.")

            self.run_in_background(task, done)

        preview = "\n".join(t["path"] for t in targets[:8])
        if len(targets) > 8:
            preview += f"\n... (+{len(targets) - 8} more)"
        show_confirm_dialog(
            self,
            title=f"Delete {len(targets)} Selected Leftover(s)?",
            message=f"Permanently delete {len(targets)} path(s) (~{format_bytes(total_bytes)}):\n{preview}",
            confirm_label="Delete Path" if len(targets) == 1 else "Delete Selected",
            destructive=True,
            on_confirm=execute_selected,
        )

    def on_clean_system_clicked(self) -> None:
        def plan_task():
            return SystemCleaner.plan_cleanup(include_orphans=True, include_cache=True)

        def on_plan_ready(plan, error):
            if error:
                show_error_dialog(self, "System Cleanup Error", str(error))
                return
            if not plan or not plan.get("has_actions"):
                show_info_dialog(
                    self,
                    "System Clean",
                    "No orphaned APT packages, unused Flatpak runtimes, disabled Snap revisions, or obsolete APT caches found.",
                )
                return
            lines = []
            if plan.get("apt_orphans"):
                lines.append(f"• APT orphans: {len(plan['apt_orphans'])} package(s)")
            if plan.get("apt_cache_bytes", 0) > 0:
                lines.append(f"• APT cache (total .deb files; autoclean removes obsolete only): {plan['apt_cache_formatted']}")
            if plan.get("flatpak_unused"):
                lines.append(f"• Unused Flatpak runtimes: {len(plan['flatpak_unused'])}")
            if plan.get("snap_disabled"):
                lines.append(f"• Disabled Snap revisions: {len(plan['snap_disabled'])}")

            def execute_sys() -> None:
                def task(on_line, cancel_event):
                    exec_res = SystemCleaner.execute_cleanup(
                        plan, on_line=on_line, cancel_event=cancel_event
                    )
                    modified: List[str] = []
                    for item in exec_res.removed_items:
                        if item.startswith("apt-autoremove") and "apt" not in modified:
                            modified.append("apt")
                        elif item.startswith("flatpak-unused") and "flatpak" not in modified:
                            modified.append("flatpak")
                        elif item.startswith("snap:") and "snap" not in modified:
                            modified.append("snap")
                    if modified and not (cancel_event is not None and cancel_event.is_set()):
                        try:
                            self.orchestrator.scan_all(sources=modified)
                        except Exception:
                            pass
                    return exec_res

                def done(exec_res, err):
                    if self._is_cancelled_result(exec_res):
                        self.toast("System cleanup cancelled.")
                    elif err:
                        show_error_dialog(self, "System Cleanup Failed", str(err))
                    elif exec_res and not exec_res.success:
                        self.reload_installed_data()
                        self._refresh_home_async()
                        show_error_dialog(
                            self,
                            "System Cleanup Issues",
                            exec_res.error_summary or exec_res.stderr or "Some cleanup steps failed.",
                        )
                    else:
                        self.reload_installed_data()
                        self._refresh_home_async()
                        actions = ", ".join(exec_res.removed_items) if exec_res and exec_res.removed_items else "No changes required"
                        show_info_dialog(
                            self,
                            "System Cleanup Complete",
                            f"Finished orphan and cache cleanup.\n\nCompleted: {actions}",
                        )

                self.run_operation_stream("System & Runtime Cleanup", task, done)

            show_confirm_dialog(
                self,
                title="Clean Orphans & Cache?",
                message="Proposed safe cleanup operations:\n" + "\n".join(lines),
                confirm_label="Run Cleanup",
                destructive=True,
                on_confirm=execute_sys,
            )

        self.run_in_background(plan_task, on_plan_ready)

    def on_clean_leftovers_clicked(self) -> None:
        cands = self.repo.get_cleanup_candidates(confidence="verified")
        if not cands:
            self.toast("No verified leftovers pending deletion.")
            return

        def execute_cleanup() -> None:
            def task():
                deleted, errors = remove_cleanup_candidates(cands, self.repo)
                return deleted, len(errors)

            def done(result, error):
                if error:
                    show_error_dialog(self, "Cleanup Failed", str(error))
                    return
                deleted, failed = result
                self.reload_leftovers_from_db()
                self._refresh_home_async()
                if failed:
                    show_error_dialog(
                        self,
                        "Cleanup Partially Completed",
                        f"Removed {deleted} item(s), but {failed} failed to delete.",
                    )
                else:
                    self.toast(f"Removed {deleted} verified residual item(s).")

            self.run_in_background(task, done)

        show_confirm_dialog(
            self,
            "Confirm Leftover Deletion",
            f"Permanently delete {len(cands)} verified leftover item(s)?",
            confirm_label="Delete Leftovers",
            destructive=True,
            on_confirm=execute_cleanup,
        )

    def on_clean_kernels_clicked(self) -> None:
        def plan_task():
            return KernelCleaner.plan_cleanup()

        def on_plan_ready(plan, error):
            if error:
                show_error_dialog(self, "Kernel Plan Error", str(error))
                return
            self._confirm_and_clean_kernels(plan)

        self.run_in_background(plan_task, on_plan_ready)

    def _confirm_and_clean_kernels(self, plan: Dict[str, Any]) -> None:
        if not plan.get("is_safe", True) and plan.get("safety_error"):
            show_error_dialog(self, "Kernel Cleanup Blocked", plan["safety_error"])
            return

        pkgs = plan.get("packages_to_remove", [])
        if not pkgs:
            self.toast("No obsolete kernels found to remove.")
            return

        space = format_bytes(plan.get("estimated_freed_bytes", 0))
        dkms_notes = ""
        if plan.get("dkms_warnings"):
            dkms_notes = "\n\nDKMS Warnings:\n" + "\n".join(
                f"• {w}" for w in plan["dkms_warnings"]
            )
        msg = (
            f"Purge {len(pkgs)} obsolete kernel package(s) freeing ~{space}?\n\n"
            f"Active kernel ({plan.get('running_kernel', 'unknown')}) is strictly protected."
            f"{dkms_notes}"
        )

        snap_tool = plan.get("snapshot_tool")
        if snap_tool not in ("timeshift", "snapper"):
            snap_tool = None

        def execute_purge(take_snapshot: bool = False) -> None:
            def task(on_line, cancel_event):
                if take_snapshot and snap_tool:
                    snap_res = KernelCleaner.create_snapshot(
                        tool=snap_tool,
                        comment=f"ULUM pre-kernel-purge ({len(pkgs)} pkgs)",
                        on_line=on_line,
                        cancel_event=cancel_event,
                    )
                    if not snap_res.success:
                        return snap_res
                return KernelCleaner.execute_cleanup(
                    plan, dry_run=False, on_line=on_line, cancel_event=cancel_event
                )

            def done(exec_res, error):
                self._refresh_home_async()
                self.reload_history_data()
                if self._is_cancelled_result(exec_res):
                    self.toast("Kernel cleanup cancelled.")
                elif error or (exec_res and not exec_res.success):
                    err = error or (
                        exec_res.error_summary if exec_res else "Kernel cleanup failed"
                    )
                    show_error_dialog(
                        self,
                        "Kernel Cleanup Failed",
                        f"{err}\n\nDo NOT reboot until fixed: run 'sudo apt --fix-broken install'",
                    )
                else:
                    show_info_dialog(
                        self,
                        "Kernel Cleanup Complete",
                        f"Successfully purged {len(pkgs)} obsolete kernel package(s) (~{space}).",
                    )

            self.run_operation_stream(
                f"Purging {len(pkgs)} Obsolete Kernel Packages", task, done
            )

        checkbox_label = (
            f"Create {snap_tool.capitalize()} snapshot before purging"
            if snap_tool
            else None
        )
        show_confirm_dialog(
            self,
            "Confirm Kernel Cleanup",
            msg,
            confirm_label="Purge Kernels",
            destructive=True,
            checkbox_label=checkbox_label,
            on_confirm_checked=execute_purge,
        )

    # ─────────────────────────────────────────────────────────────
    # VIEW 4: DIAGNOSTICS (SYSTEM DOCTOR)
    # ─────────────────────────────────────────────────────────────
    def _build_doctor_view(self) -> None:
        page = Adw.PreferencesPage()

        actions_group = Adw.PreferencesGroup(title="Repair Actions")
        act_bar = _make_action_bar()
        btn_run = _make_button("Run Diagnostics", "view-refresh-symbolic", suggested=True)
        btn_run.connect("clicked", lambda _b: self.reload_doctor_data())
        act_bar.append(btn_run)

        btn_fix = _make_button("Fix 404 Repos", "tools-check-symbolic")
        btn_fix.connect("clicked", lambda _b: self.on_fix_repos_clicked())
        act_bar.append(btn_fix)

        btn_restore = _make_button("Restore Repo Backups", "edit-undo-symbolic")
        btn_restore.connect("clicked", lambda _b: self.on_restore_repos_clicked())
        act_bar.append(btn_restore)

        btn_locks = _make_button("Repair Stale Locks", "system-lock-screen-symbolic")
        btn_locks.connect("clicked", lambda _b: self.on_repair_locks_clicked())
        act_bar.append(btn_locks)
        actions_group.add(act_bar)
        page.add(actions_group)

        self.doctor_group = Adw.PreferencesGroup(title="8-Point System Health Checklist")
        placeholder = Adw.ActionRow(
            use_markup=False,
            title="Click 'Run Diagnostics' to inspect system health",
            subtitle=f"Checks distro, package managers, repos, /boot, SQLite v{CURRENT_SCHEMA_VERSION}, locks, freshness, and updates.",
        )
        self.doctor_group.add(placeholder)
        self._doctor_rows.append(placeholder)
        page.add(self.doctor_group)

        self.view_stack.add_named(page, "doctor")

    def reload_doctor_data(self) -> None:
        def task():
            return SystemDoctor.run_all_checks()

        def done(report, error):
            if error:
                show_error_dialog(self, "Diagnostics Failed", str(error))
                return
            for old in self._doctor_rows:
                self.doctor_group.remove(old)
            self._doctor_rows.clear()
            for i, c in enumerate(report.checks, 1):
                icon_name = (
                    "emblem-ok-symbolic"
                    if c.status == "ok"
                    else ("dialog-warning-symbolic" if c.status == "warn" else "dialog-error-symbolic")
                )
                row = Adw.ActionRow(use_markup=False, title=f"{i}. {c.title}", subtitle=c.message)
                row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
                status_lbl = Gtk.Label(label=c.status.upper())
                status_lbl.add_css_class("caption")
                status_lbl.add_css_class("dim-label")
                row.add_suffix(status_lbl)
                self.doctor_group.add(row)
                self._doctor_rows.append(row)
            self.reload_home_data(doctor_rep=report)
            self.toast("System diagnostics completed.")

        self.run_in_background(task, done)

    def on_fix_repos_clicked(self) -> None:
        def task():
            return AptRepoDoctor.fix_all_broken(dry_run=False)

        def done(res, error):
            if error:
                show_error_dialog(self, "Fix Repos Failed", str(error))
                return
            errs = (res or {}).get("errors") or []
            cnt = (res or {}).get("disabled_count", 0)
            if errs:
                show_error_dialog(
                    self,
                    "Fix Repos Completed With Errors",
                    f"Disabled {cnt} source(s), but encountered error(s):\n" + "\n".join(str(e) for e in errs),
                )
            else:
                msg = (
                    f"Disabled {cnt} broken repository source(s)."
                    if cnt
                    else "All APT repositories are healthy."
                )
                show_info_dialog(self, "Repository Check Complete", msg)
            self.reload_doctor_data()

        self.run_in_background(task, done)

    def on_restore_repos_clicked(self) -> None:
        def task():
            return AptRepoDoctor.restore_all_backups()

        def done(res, error):
            if error:
                show_error_dialog(self, "Restore Failed", str(error))
                return
            errs = (res or {}).get("errors") or []
            cnt = (res or {}).get("restored_count", 0)
            if errs:
                show_error_dialog(
                    self,
                    "Restore Completed With Errors",
                    f"Restored {cnt} file(s), but encountered error(s):\n" + "\n".join(str(e) for e in errs),
                )
            else:
                msg = (
                    f"Restored {cnt} repository source file(s) from backups."
                    if cnt
                    else "No repository backups found."
                )
                show_info_dialog(self, "Restore Backups Complete", msg)
            self.reload_doctor_data()

        self.run_in_background(task, done)

    def on_repair_locks_clicked(self) -> None:
        def task():
            return SystemDoctor.repair_stale_locks()

        def done(res, error):
            if error:
                show_error_dialog(self, "Lock Repair Failed", str(error))
                return
            rem = len((res or {}).get("removed_stale_locks", []))
            if not (res or {}).get("success", True):
                show_error_dialog(
                    self,
                    "Lock Repair Issues",
                    f"Removed {rem} stale lock(s), but dpkg --configure or apt-get install -f reported an error.",
                )
            else:
                show_info_dialog(
                    self,
                    "Lock Repair Complete",
                    f"Removed {rem} stale lock(s) and verified dpkg/apt state.",
                )
            self.reload_doctor_data()

        self.run_in_background(task, done)

    # ─────────────────────────────────────────────────────────────
    # VIEW 5: HISTORY
    # ─────────────────────────────────────────────────────────────
    def _build_history_view(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(14)
        box.set_margin_end(14)

        linked = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        linked.add_css_class("linked")
        linked.set_halign(Gtk.Align.START)

        self.btn_hist_all = Gtk.ToggleButton(label="All")
        self.btn_hist_all.set_active(True)
        self.btn_hist_upd = Gtk.ToggleButton(label="Updates")
        self.btn_hist_upd.set_group(self.btn_hist_all)
        self.btn_hist_rem = Gtk.ToggleButton(label="Removals")
        self.btn_hist_rem.set_group(self.btn_hist_all)

        for btn in (self.btn_hist_all, self.btn_hist_upd, self.btn_hist_rem):
            btn.connect("toggled", lambda b: b.get_active() and self.reload_history_data())
            linked.append(btn)
        box.append(linked)

        self.hist_store = Gio.ListStore.new(HistoryItem)
        self.hist_selection = Gtk.SingleSelection.new(self.hist_store)
        self.hist_view = Gtk.ColumnView.new(self.hist_selection)
        self.hist_view.set_show_column_separators(False)
        self.hist_view.set_show_row_separators(True)
        self.hist_view.append_column(_make_text_column("ID", "row_id"))
        self.hist_view.append_column(_make_text_column("Operation / Source", "kind"))
        self.hist_view.append_column(
            _make_text_column("Target / Package", "target", expand=True, monospace=True)
        )
        self.hist_view.append_column(_make_history_status_column("Status"))
        self.hist_view.append_column(_make_text_column("Date", "date", monospace=True))

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.add_css_class("card")
        scroller.set_child(self.hist_view)

        self.hist_stack = Gtk.Stack()
        self.hist_stack.set_vexpand(True)
        self.hist_stack.add_named(scroller, "list")
        hist_empty = Adw.StatusPage(
            icon_name="document-open-recent-symbolic",
            title="No History Recorded",
            description="Completed updates, removals, and maintenance operations will appear here.",
        )
        self.hist_stack.add_named(hist_empty, "empty")
        box.append(self.hist_stack)

        self.view_stack.add_named(box, "history")

    def reload_history_data(self) -> None:
        items: List[HistoryItem] = []
        if self.btn_hist_all.get_active():
            for row in self.repo.get_operation_history(limit=50):
                items.append(
                    HistoryItem(
                        row_id=str(row["id"]),
                        kind=str(row.get("operation_type", "op")).upper(),
                        target=str(row.get("target_id") or "-"),
                        status=str(row.get("status", "unknown")),
                        date=str(row.get("started_at", ""))[:19],
                    )
                )
        elif self.btn_hist_upd.get_active():
            for row in self.repo.get_update_history(limit=50):
                items.append(
                    HistoryItem(
                        row_id=str(row["id"]),
                        kind=str(row["source"]),
                        target=str(row["package_id"]),
                        status=str(row["status"]),
                        date=str(row["started_at"])[:19],
                    )
                )
        else:
            for row in self.repo.get_removal_history(limit=50):
                items.append(
                    HistoryItem(
                        row_id=str(row["id"]),
                        kind=str(row["source"]),
                        target=str(row["package_id"]),
                        status=str(row["status"]),
                        date=str(row["started_at"])[:19],
                    )
                )
        self.hist_store.splice(0, self.hist_store.get_n_items(), items)
        self.hist_stack.set_visible_child_name("list" if items else "empty")

    # ─────────────────────────────────────────────────────────────
    # VIEW 6: SETTINGS & ABOUT (Adw.PreferencesPage)
    # ─────────────────────────────────────────────────────────────
    def _build_settings_view(self) -> None:
        page = Adw.PreferencesPage()

        # Package Sources Group (persisted via save_config)
        sources_group = Adw.PreferencesGroup(
            title="Package Sources",
            description="Choose which package managers are included in scans and updates.",
        )
        enabled = set(self.config.enabled_adapters)
        self._adapter_switches: Dict[str, Adw.SwitchRow] = {}
        for key in ("apt", "flatpak", "snap", "appimage"):
            row = Adw.SwitchRow(
                use_markup=False,
                title=key.upper() if key != "appimage" else "AppImage",
                subtitle=ADAPTER_DESCRIPTIONS[key],
            )
            row.set_active(key in enabled)
            row.connect("notify::active", self._on_adapter_toggled, key)
            sources_group.add(row)
            self._adapter_switches[key] = row
        self._suppress_adapter_saves = False
        page.add(sources_group)

        # Background Update Notifications Group (systemd user timer)
        notif_group = Adw.PreferencesGroup(
            title="Update Notifications",
            description="Automatically check for updates in the background and show desktop alerts.",
        )
        self._suppress_schedule_toggle = True
        self.switch_schedule = Adw.SwitchRow(
            use_markup=False,
            title="Daily Background Update Check",
            subtitle="Uses systemd user timer (ulum-check.timer) without asking for your password",
        )
        self.switch_schedule.connect("notify::active", self._on_schedule_toggled)
        self._suppress_schedule_toggle = False
        notif_group.add(self.switch_schedule)
        page.add(notif_group)

        # Self-Updater Group
        self_group = Adw.PreferencesGroup(
            title="ULUM Application Updates",
            description="Verified downloads from GitHub with automatic rollback backups.",
        )
        self.self_status_row = Adw.ActionRow(
            use_markup=False,
            title=f"Current Version: v{__version__}",
            subtitle="Checksum verification enabled",
        )
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_valign(Gtk.Align.CENTER)

        self.btn_check_self = _make_button("Check Releases", "view-refresh-symbolic")
        self.btn_check_self.connect("clicked", lambda _b: self.on_check_self_clicked())
        btn_box.append(self.btn_check_self)

        self.btn_upgrade_self = Gtk.Button()
        upg_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        upg_box.append(Gtk.Image.new_from_icon_name("software-update-available-symbolic"))
        self.lbl_upgrade_btn = Gtk.Label(label="Upgrade Application")
        upg_box.append(self.lbl_upgrade_btn)
        self.btn_upgrade_self.set_child(upg_box)
        self.btn_upgrade_self.add_css_class("suggested-action")
        self.btn_upgrade_self.set_sensitive(False)
        self.btn_upgrade_self.connect("clicked", lambda _b: self.on_upgrade_self_clicked())
        btn_box.append(self.btn_upgrade_self)
        self.self_status_row.add_suffix(btn_box)
        self_group.add(self.self_status_row)

        self.channel_row = Adw.ComboRow(
            title="Update Channel",
            subtitle="Stable uses tagged releases; Nightly tracks rolling builds from main",
            model=Gtk.StringList.new(["Stable Releases", "Nightly Builds"]),
        )
        self._suppress_channel_save = True
        self.channel_row.set_selected(1 if getattr(self.config, "update_channel", "stable") == "nightly" else 0)
        self.channel_row.connect("notify::selected", self._on_update_channel_changed)
        self._suppress_channel_save = False
        self_group.add(self.channel_row)

        rollback_row = Adw.ActionRow(
            title="Rollback Archive",
            subtitle="Restore a previous ULUM .deb created automatically before upgrades.",
        )
        self.btn_rollback = _make_button("Restore Previous Rollback", "edit-undo-symbolic")
        self.btn_rollback.set_valign(Gtk.Align.CENTER)
        self.btn_rollback.connect("clicked", lambda _b: self.on_rollback_clicked())
        rollback_row.add_suffix(self.btn_rollback)
        self_group.add(rollback_row)
        page.add(self_group)

        # Held & Excluded Packages Group
        self.holds_group = Adw.PreferencesGroup(
            title="Held &amp; Excluded Packages",
            description="Packages skipped during ULUM checks and bulk upgrades (plus read-only APT holds).",
        )
        self._hold_rows: List[Gtk.Widget] = []
        self._apt_holds_cache: List[str] = []
        self._apt_holds_loaded = False
        self._reload_holds_group(apt_holds=[])
        page.add(self.holds_group)

        # Environment & Security Group
        env_group = Adw.PreferencesGroup(title="Environment &amp; Security")
        info = get_system_info()
        for title, value in (
            ("Privilege Model", "Standard user; requests administrator permission only for changes"),
            ("Database Storage", str(get_db_path())),
            ("Schema Version", f"v{CURRENT_SCHEMA_VERSION}"),
            ("Platform Base", f"{info.distro_name} {info.distro_version}"),
            ("Architecture", f"{info.arch} ({platform.machine()})"),
            ("Kernel", info.kernel),
        ):
            row = Adw.ActionRow(use_markup=False, title=title, subtitle=value)
            env_group.add(row)
        page.add(env_group)

        self.view_stack.add_named(page, "settings")

    def _refresh_schedule_status_async(self) -> None:
        import subprocess

        def task():
            try:
                res = subprocess.run(
                    ["systemctl", "--user", "is-active", "ulum-check.timer"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                return res.stdout.strip() == "active"
            except Exception:
                return False

        def done(is_active, error):
            if error is None and hasattr(self, "switch_schedule"):
                self._suppress_schedule_toggle = True
                self.switch_schedule.set_active(bool(is_active))
                self._suppress_schedule_toggle = False

        self.run_in_background(task, done)

    def _on_schedule_toggled(self, switch_row: Adw.SwitchRow, _param: Any) -> None:
        if getattr(self, "_suppress_schedule_toggle", False):
            return
        import shutil
        import subprocess

        enable = switch_row.get_active()
        ulum_bin = shutil.which("ulum") or f"{Path.home()}/.local/bin/ulum"
        flag = "--install" if enable else "--uninstall"

        def task():
            return subprocess.run(
                [ulum_bin, "schedule", flag],
                capture_output=True,
                text=True,
                timeout=15,
            )

        def done(res, error):
            if error or (res and res.returncode != 0):
                self._suppress_schedule_toggle = True
                switch_row.set_active(not enable)
                self._suppress_schedule_toggle = False
                err_txt = str(error) if error else ((res.stderr or res.stdout or "Failed updating timer").strip())
                show_error_dialog(self, "Background Timer Error", err_txt)
            else:
                self.toast(
                    "Daily background update checks enabled."
                    if enable
                    else "Daily background update checks disabled."
                )

        self.run_in_background(task, done)

    def _refresh_apt_holds_async(self) -> None:
        def task():
            return self.orchestrator.get_apt_holds()

        def done(holds, error):
            if error is None:
                self._apt_holds_cache = list(holds or [])
                self._apt_holds_loaded = True
                self._reload_holds_group(apt_holds=self._apt_holds_cache)

        self.run_in_background(task, done)

    def _reload_holds_group(self, apt_holds: Optional[List[str]] = None) -> None:
        if not hasattr(self, "holds_group"):
            return
        for row in self._hold_rows:
            self.holds_group.remove(row)
        self._hold_rows.clear()

        exclusions = list(self.config.excluded_packages)
        holds_list = self._apt_holds_cache if apt_holds is None else apt_holds

        if not exclusions and not holds_list:
            empty = Adw.ActionRow(use_markup=False)
            empty.set_title("No packages held or excluded")
            empty.set_subtitle("Select a package in Updates and click Hold, or run 'ulum hold --add <id>'.")
            self.holds_group.add(empty)
            self._hold_rows.append(empty)
            return

        for pkg_id in exclusions:
            row = Adw.ActionRow(use_markup=False)
            row.set_title(pkg_id)
            row.set_subtitle("ULUM exclusion (config.toml)")
            btn_unhold = _make_button("Remove", "list-remove-symbolic")
            btn_unhold.set_valign(Gtk.Align.CENTER)
            btn_unhold.connect("clicked", lambda _b, pid=pkg_id: self._on_remove_hold_clicked(pid))
            row.add_suffix(btn_unhold)
            self.holds_group.add(row)
            self._hold_rows.append(row)

        for apt_pkg in holds_list:
            row = Adw.ActionRow(use_markup=False)
            row.set_title(f"apt:{apt_pkg}")
            row.set_subtitle("Native APT hold (apt-mark showhold · read-only)")
            self.holds_group.add(row)
            self._hold_rows.append(row)

    def _on_remove_hold_clicked(self, pkg_id: str) -> None:
        try:
            self.orchestrator.remove_exclusion(pkg_id)
        except Exception as e:
            show_error_dialog(self, "Remove Hold Failed", str(e))
            return
        self._reload_holds_group()
        self.reload_updates_data(run_home_diagnostics=True)
        self.toast(f"Removed hold on {pkg_id}.")

    def _on_adapter_toggled(self, switch_row: Adw.SwitchRow, _param: Any, key: str) -> None:
        if self._suppress_adapter_saves:
            return
        active_adapters = [k for k, sw in self._adapter_switches.items() if sw.get_active()]
        self.config.enabled_adapters = active_adapters
        try:
            save_config(self.config)
            self.toast(f"{key} {'enabled' if switch_row.get_active() else 'disabled'}.")
        except Exception as e:
            show_error_dialog(self, "Config Save Error", str(e))

    def _on_update_channel_changed(self, combo_row: Adw.ComboRow, _param: Any) -> None:
        if getattr(self, "_suppress_channel_save", False):
            return
        channel = "nightly" if combo_row.get_selected() == 1 else "stable"
        self.config.update_channel = channel
        try:
            save_config(self.config)
            self.toast(f"Update channel set to {channel}.")
        except Exception as e:
            show_error_dialog(self, "Config Save Error", str(e))

    def on_check_self_clicked(self) -> None:
        channel = getattr(self.config, "update_channel", "stable")

        def task():
            return SelfUpdater.check_latest_release(
                current_version=__version__, timeout=5, channel=channel
            )

        def done(rel, error):
            if error:
                show_error_dialog(self, "Update Check Failed", str(error))
                return
            if not rel or not rel.get("success"):
                show_error_dialog(
                    self,
                    "Update Check Failed",
                    (rel or {}).get("error", "Unable to check GitHub releases."),
                )
                return
            if rel.get("update_available"):
                self.latest_release_info = rel
                latest_ver = str(rel["latest_version"])
                notes = str(rel.get("release_notes", "N/A"))[:220]
                self.lbl_upgrade_btn.set_text(f"Upgrade to v{latest_ver}")
                self.btn_upgrade_self.set_sensitive(True)
                self.self_status_row.set_title(
                    f"Current: v{__version__} · Available: v{latest_ver}"
                )
                self.self_status_row.set_subtitle(notes)
                show_confirm_dialog(
                    self,
                    "Update Available!",
                    f"A newer release v{latest_ver} is available on GitHub.\n\nUpgrade now?",
                    confirm_label=f"Upgrade to v{latest_ver}",
                    suggested=True,
                    on_confirm=self.on_upgrade_self_clicked,
                )
            else:
                self.btn_upgrade_self.set_sensitive(False)
                self.lbl_upgrade_btn.set_text("Up to Date")
                self.toast(f"ULUM v{__version__} is up to date.")

        self.run_in_background(task, done)

    def on_upgrade_self_clicked(self) -> None:
        rel = self.latest_release_info
        if not rel or not rel.get("download_url"):
            show_error_dialog(
                self,
                "No Package Available",
                "Click 'Check Releases' first to discover the download package.",
            )
            return

        ver = str(rel.get("latest_version", "latest"))
        sha = str(rel.get("sha256", "N/A"))
        msg = (
            f"Download and install ULUM v{ver}?\n\n"
            f"Cryptographic SHA256: {sha}\n\n"
            f"The currently installed package will be archived via dpkg-repack first."
        )

        def execute_upgrade() -> None:
            def task(on_line, cancel_event):
                return SelfUpdater.apply_update(
                    download_url=rel["download_url"],
                    expected_sha256=rel.get("sha256"),
                    require_sha256=True,
                    on_line=on_line,
                    cancel_event=cancel_event,
                )

            def done(exec_res, error):
                if error or (exec_res and not exec_res.success):
                    err = error or (exec_res.error_summary if exec_res else "Self-update failed")
                    show_error_dialog(self, "Upgrade Failed", str(err))
                else:
                    self.self_status_row.set_title(f"Upgraded to v{ver}")
                    self.self_status_row.set_subtitle(
                        "Restart ULUM to run the upgraded application."
                    )
                    self.btn_upgrade_self.set_sensitive(False)
                    show_info_dialog(
                        self,
                        "Upgrade Complete",
                        f"Successfully upgraded ULUM to v{ver}!\n\nPlease restart the application.",
                    )

            self.run_operation_stream(f"Upgrading ULUM to v{ver}", task, done)

        show_confirm_dialog(
            self,
            f"Confirm Upgrade to v{ver}",
            msg,
            confirm_label="Upgrade Now",
            suggested=True,
            on_confirm=execute_upgrade,
        )

    def on_rollback_clicked(self) -> None:
        artifacts = SelfUpdater.list_rollback_packages()
        if not artifacts:
            show_info_dialog(
                self,
                "Rollback Unavailable",
                "No archived .deb rollback package is available yet. "
                "Rollback packages are created automatically via dpkg-repack before self-updates.",
            )
            return

        latest_artifact = artifacts[0]

        def execute_rollback() -> None:
            def task(on_line, cancel_event):
                return SelfUpdater.rollback_to_package(
                    latest_artifact,
                    on_line=on_line,
                    cancel_event=cancel_event,
                )

            def done(exec_res, error):
                if error or (exec_res and not exec_res.success):
                    err = error or (exec_res.error_summary if exec_res else "Rollback failed")
                    show_error_dialog(self, "Rollback Failed", str(err))
                else:
                    show_info_dialog(
                        self,
                        "Rollback Complete",
                        f"Successfully restored {latest_artifact.name}.\n\nPlease restart ULUM.",
                    )

            self.run_operation_stream(
                f"Rolling Back to {latest_artifact.name}", task, done
            )

        show_confirm_dialog(
            self,
            "Confirm Rollback",
            f"Roll back ULUM using the archived package:\n{latest_artifact.name}?",
            confirm_label="Restore Rollback",
            destructive=True,
            on_confirm=execute_rollback,
        )


class UlumApplication(Adw.Application):
    """Libadwaita application lifecycle wrapper."""

    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self._window: Optional[MainWindow] = None

    def do_activate(self) -> None:
        if self._window is None:
            self._window = MainWindow(application=self)
        self._window.present()


def run_gui() -> None:
    """Launches the native GTK4 + Libadwaita desktop application."""
    app = UlumApplication()
    app.run(None)
