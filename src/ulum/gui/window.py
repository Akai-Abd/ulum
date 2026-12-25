"""Native GTK 4.14 + Libadwaita 1.5 desktop GUI for ULUM (Phase 3)."""
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union


import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango


def _configure_gsk_renderer(
    environ: Optional[Dict[str, str]] = None,
    nvidia_version_path: Path = Path("/proc/driver/nvidia/version"),
    gtk_version: Optional[tuple[int, int]] = None,
) -> Optional[str]:
    """Select a stable GTK4 GSK renderer on legacy proprietary NVIDIA (<500) drivers.

    - On GTK >= 4.18, the legacy GL renderer was removed and ``ngl`` was renamed to ``gl``,
      so only ``cairo`` avoids missing text/progress bars and blinking while scrolling.
    - On GTK < 4.18 (e.g. 4.14), the legacy ``gl`` renderer still exists and is safe.
    - Overrides unset values, ``ngl`` (exported by Linux Mint's ``/etc/X11/Xsession.d/01mint``
      when ``eglinfo -B -p surfaceless`` reports llvmpipe), and ``gl``/``opengl`` on GTK >= 4.18.
    - Respects explicit non-GL user overrides (e.g. ``cairo``, ``vulkan``).
    """
    env = os.environ if environ is None else environ
    current = (env.get("GSK_RENDERER") or "").strip().lower()
    if current and current not in ("ngl", "gl", "opengl"):
        return None
    try:
        text = nvidia_version_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    match = re.search(r"Kernel Module\s+(\d+)\.", text)
    if not match or int(match.group(1)) >= 500:
        return None
    if gtk_version is None:
        gtk_version = (int(Gtk.get_major_version()), int(Gtk.get_minor_version()))
    target = "cairo" if gtk_version >= (4, 18) else "gl"
    if current == target:
        return None
    env["GSK_RENDERER"] = target
    return target


_configure_gsk_renderer()

from ulum import __version__
from ulum.adapters.appimage import AppImageAdapter
from ulum.adapters.flatpak import is_flatpak_runtime
from ulum.adapters.snap import is_snap_base
from ulum.cli.display import format_bytes, format_version_transition
from ulum.core.backend import detect_backend
from ulum.core.config import load_config, save_config
from ulum.core.duplicates import find_duplicate_apps
from ulum.core.models import is_security_only
from ulum.core.orchestrator import Orchestrator, should_prompt_update_confirmation
from ulum.core.system import get_reboot_status, get_system_info
from ulum.db.database import init_db
from ulum.db.repository import Repository
from ulum.doctor.health import DoctorReport, SystemDoctor
from ulum.doctor.repos import AptRepoDoctor
from ulum.gui.dialogs import (
    show_changelog_dialog,
    show_confirm_dialog,
    show_dependencies_dialog,
    show_error_dialog,
    show_history_error_dialog,
    show_info_dialog,
    show_removal_confirm_dialog,
    show_update_confirm_dialog,
)
from ulum.gui.drawer import OperationDrawer
from ulum.gui.health import calculate_health_score
from ulum.gui.models import HistoryItem, InstalledAppItem, LeftoverItem, UpdateItem
from ulum.utils.helper import _COMMIT_SHA_RE
from ulum.gui.shortcuts import build_shortcuts_window, register_app_accelerators
from ulum.gui.views import (
    build_doctor_view,
    build_history_view,
    build_home_view,
    build_installed_view,
    build_leftovers_view,
    build_settings_view,
    build_updates_view,
)
from ulum.gui.widgets import (
    ADAPTER_DESCRIPTIONS,
    KIND_OPTIONS,
    SOURCE_OPTIONS,
    URGENCY_OPTIONS,
    _apply_status_style,
    _item_a11y_label,
    _make_action_bar,
    _make_button,
    _make_check_column,
    _make_history_status_column,
    _make_status_column,
    _make_text_column,
    _make_urgency_column,
    _safe_int,
)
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

HEADER_ACTIONS: Dict[str, tuple[str, str, str]] = {
    "home": ("Check Updates", "view-refresh-symbolic", "on_check_updates_clicked"),
    "updates": ("Check Updates", "view-refresh-symbolic", "on_check_updates_clicked"),
    "installed": ("Scan Apps", "system-search-symbolic", "on_scan_clicked"),
    "leftovers": ("Scan Leftovers", "system-search-symbolic", "on_scan_leftovers_clicked"),
    "doctor": ("Run Diagnostics", "view-refresh-symbolic", "reload_doctor_data"),
    "history": ("Refresh", "view-refresh-symbolic", "reload_history_data"),
}

HEADER_FETCH_MAP: Dict[str, str] = {
    "home": "updates",
    "updates": "updates",
    "installed": "installed",
    "leftovers": "leftovers",
    "doctor": "doctor",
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
    .flat-list {
        background-color: transparent;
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
    .selection-bar {
        padding: 8px 12px;
    }
    progressbar.error progress {
        background-color: @error_bg_color;
    }
    progressbar.error trough {
        border: 1px solid alpha(@error_bg_color, 0.55);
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
        self._doctor_has_online_report = False
        self._doctor_generation = 0
        self._repo_rows: List[Gtk.Widget] = []
        self._repo_switches: Dict[str, Any] = {}
        self._repo_states: Dict[str, bool] = {}
        self._suppress_repo_toggles = False
        self._repos_loaded = False
        self._syncing_upd_select_all = False
        self._ignored_leftover_rows: List[Gtk.Widget] = []
        self._active_fetches: set[str] = set()
        self._syncing_nav = False
        self._revert_in_progress = False
        self._current_view_id = "home"
        self._home_grid_cols = 0
        self._shortcuts_window: Optional[Union[Adw.Dialog, Gtk.Window]] = None
        self._register_window_actions()

        key_controller = Gtk.EventControllerKey.new()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
        key_controller.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_controller)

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

        # Collapse sidebar and home bento grid automatically on narrow windows
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720sp"))
        bp.add_setter(self.split_view, "collapsed", True)
        bp.connect("apply", lambda _bp: self._set_home_grid_columns(1))
        bp.connect("unapply", lambda _bp: self._set_home_grid_columns(2))
        self.home_breakpoint = bp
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
        self.btn_header_action = _make_button("Check Updates", "view-refresh-symbolic")
        action_box = self.btn_header_action.get_child()
        self._header_action_icon = action_box.get_first_child()
        self._header_action_label = action_box.get_last_child()
        self.btn_header_action.connect("clicked", lambda _b: self._on_header_action_clicked())
        self.header.pack_start(self.btn_header_action)

        info = get_system_info()
        self.window_title = Adw.WindowTitle.new(
            "Home", f"{info.distro_name} {info.distro_version} ({info.arch}, Linux {info.kernel})"
        )
        self.header.set_title_widget(self.window_title)

        menu_section_log = Gio.Menu()
        menu_section_log.append("View Last Log", "win.view-last-log")
        menu_section_app = Gio.Menu()
        menu_section_app.append("Keyboard Shortcuts", "win.show-shortcuts")
        menu_section_app.append("About ULUM", "win.about")
        primary_menu = Gio.Menu()
        primary_menu.append_section(None, menu_section_log)
        primary_menu.append_section(None, menu_section_app)

        self.btn_menu = Gtk.MenuButton()
        self.btn_menu.set_icon_name("open-menu-symbolic")
        self.btn_menu.set_tooltip_text("Main Menu")
        self.btn_menu.update_property([Gtk.AccessibleProperty.LABEL], ["Main Menu"])
        self.btn_menu.set_menu_model(primary_menu)
        self.header.pack_end(self.btn_menu)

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

    def _register_window_actions(self) -> None:
        for name, callback in (
            ("view-last-log", self._on_view_last_log_action),
            ("show-shortcuts", self._on_show_shortcuts_action),
            ("about", self._on_about_action),
            ("refresh", self._on_refresh_action),
            ("search", self._on_search_action),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)

        for idx, (view_id, _label, _icon) in enumerate(NAV_ITEMS, start=1):
            nav_action = Gio.SimpleAction.new(f"nav-{idx}", None)
            nav_action.connect(
                "activate",
                lambda *_a, vid=view_id: self._select_view(vid, show_content=True),
            )
            self.add_action(nav_action)

    def _on_refresh_action(self, *_args: Any) -> None:
        self._on_header_action_clicked()

    def _get_active_search_entry(self) -> Optional[Gtk.SearchEntry]:
        attr = {
            "installed": "search_entry",
            "updates": "upd_search",
            "history": "hist_search",
        }.get(self._current_view_id)
        if not attr:
            return None
        entry = getattr(self, attr, None)
        if entry is not None and entry.get_visible():
            return entry
        return None

    def _on_search_action(self, *_args: Any) -> None:
        entry = self._get_active_search_entry()
        if entry is not None:
            entry.grab_focus()

    def _on_key_pressed(
        self,
        _controller: Optional[Gtk.EventControllerKey],
        keyval: int,
        _keycode: int,
        _state: Any,
    ) -> bool:
        if keyval != Gdk.KEY_Escape:
            return False
        return self._handle_escape()

    def _handle_escape(self) -> bool:
        entry = self._get_active_search_entry()
        if entry is not None and entry.get_text():
            entry.set_text("")
            return True
        if self.drawer.revealer.get_reveal_child() and self._active_cancel_event is None:
            self.drawer.revealer.set_reveal_child(False)
            return True
        if self._current_view_id == "updates" and hasattr(self, "upd_store"):
            changed = False
            for i in range(self.upd_store.get_n_items()):
                item = self.upd_store.get_item(i)
                if item is not None and getattr(item, "selected", False):
                    item.selected = False
                    changed = True
            if hasattr(self, "chk_upd_select_all") and self.chk_upd_select_all.get_active():
                self.chk_upd_select_all.set_active(False)
                changed = True
            if changed:
                self._update_selected_count_label()
                return True
        if self._current_view_id == "installed" and hasattr(self, "inst_selection"):
            if self.inst_selection.get_selected_item() is not None:
                self.inst_selection.unselect_all()
                self._update_installed_selected_state()
                return True
        if self._current_view_id == "leftovers" and hasattr(self, "leftover_store"):
            changed = False
            for i in range(self.leftover_store.get_n_items()):
                item = self.leftover_store.get_item(i)
                if item is not None and getattr(item, "selected", False):
                    item.selected = False
                    changed = True
            if hasattr(self, "chk_leftover_select_all") and self.chk_leftover_select_all.get_active():
                self.chk_leftover_select_all.set_active(False)
                changed = True
            if changed:
                self._update_leftover_selected_count_label()
                return True
        return False

    def _on_view_last_log_action(self, *_args: Any) -> None:
        if self.drawer.log_buffer.get_char_count() == 0:
            self.toast("No operation log yet.")
            return
        self.drawer.log_expander.set_expanded(True)
        self.drawer.revealer.set_reveal_child(True)

    def _on_show_shortcuts_action(self, *_args: Any) -> None:
        existing = self._shortcuts_window
        if existing is not None:
            if isinstance(existing, Adw.Dialog):
                existing.present(self)
            else:
                existing.present()
            return
        dlg = build_shortcuts_window(self)
        self._shortcuts_window = dlg
        if isinstance(dlg, Adw.Dialog):
            dlg.connect("closed", lambda *_a: setattr(self, "_shortcuts_window", None))
            dlg.present(self)
        else:
            dlg.connect("destroy", lambda *_a: setattr(self, "_shortcuts_window", None))
            dlg.present()

    def _on_about_action(self, *_args: Any) -> None:
        dlg = Adw.AboutDialog(
            application_name="ULUM",
            application_icon="ulum",
            version=__version__,
            developer_name="Abdurrahman",
            website="https://github.com/Akai-Abd/ulum",
            issue_url="https://github.com/Akai-Abd/ulum/issues",
            license_type=Gtk.License.MIT_X11,
            comments=(
                "Universal Linux Update Manager — unified updates and safe removal "
                "for APT, Flatpak, Snap, and AppImage."
            ),
            copyright="© 2026 Abdurrahman",
        )
        dlg.present(self)

    def _sync_header_action_sensitivity(self) -> None:
        if not hasattr(self, "btn_header_action"):
            return
        fetch_kind = HEADER_FETCH_MAP.get(self._current_view_id)
        self.btn_header_action.set_sensitive(
            fetch_kind is None or fetch_kind not in self._active_fetches
        )

    def _set_fetch_busy(self, kind: str, busy: bool) -> None:
        if busy:
            self._active_fetches.add(kind)
        else:
            self._active_fetches.discard(kind)
        sensitive = not busy
        if kind == "updates":
            for attr in ("btn_check_upd", "btn_upd_empty_check", "btn_home_check"):
                if hasattr(self, attr):
                    getattr(self, attr).set_sensitive(sensitive)
            if hasattr(self, "upd_stack"):
                self._sync_updates_stack_state()
        elif kind == "installed":
            if hasattr(self, "btn_inst_empty_scan"):
                self.btn_inst_empty_scan.set_sensitive(sensitive)
            if hasattr(self, "inst_stack"):
                self._sync_installed_stack_state()
        elif kind == "leftovers":
            for attr in ("btn_scan_leftovers", "btn_leftover_empty_scan"):
                if hasattr(self, attr):
                    getattr(self, attr).set_sensitive(sensitive)
            if hasattr(self, "leftover_stack"):
                self._sync_leftovers_stack_state()
        elif kind == "doctor":
            if hasattr(self, "btn_run_doctor"):
                self.btn_run_doctor.set_sensitive(sensitive)
        self._sync_header_action_sensitivity()

    def _update_header_action(self, view_id: str) -> None:
        self._current_view_id = view_id
        action = HEADER_ACTIONS.get(view_id)
        if action is None:
            self.btn_header_action.set_visible(False)
            return
        label, icon_name, _handler_name = action
        self._header_action_icon.set_from_icon_name(icon_name)
        self._header_action_label.set_text(label)
        self.btn_header_action.set_tooltip_text(label)
        self.btn_header_action.update_property([Gtk.AccessibleProperty.LABEL], [label])
        self._sync_header_action_sensitivity()
        self.btn_header_action.set_visible(True)

    def _on_header_action_clicked(self) -> None:
        action = HEADER_ACTIONS.get(self._current_view_id)
        if action is None:
            return
        _label, _icon_name, handler_name = action
        handler = getattr(self, handler_name, None)
        if callable(handler):
            handler()

    def _select_view(self, view_id: str, show_content: bool = True) -> None:
        self.view_stack.set_visible_child_name(view_id)
        title, subtitle = VIEW_TITLES.get(view_id, ("ULUM", ""))
        self.window_title.set_title(title)
        self.window_title.set_subtitle(subtitle)
        self.content_page.set_title(title)
        self._update_header_action(view_id)
        row = self._nav_rows.get(view_id)
        if row is not None:
            self._syncing_nav = True
            self.sidebar_list.select_row(row)
            self._syncing_nav = False
        if show_content and self.split_view.get_collapsed():
            self.split_view.set_show_content(True)
        if view_id == "doctor" and not getattr(self, "_repos_loaded", False):
            self.reload_repos_data()
        if view_id == "settings":
            self._refresh_rollback_state_async()
            if not getattr(self, "_apt_holds_loaded", False):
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
        t.set_use_markup(False)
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
        if not is_cached:
            self._apply_update_source_banner(detailed.get("source_status"))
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
        generation = self._doctor_generation

        def worker() -> None:
            if self._is_destroyed:
                return
            try:
                rep = SystemDoctor.run_all_checks(check_online=False)
            except Exception:
                rep = None
            metered = None
            power = None
            try:
                from ulum.core import preflight as preflight_mod
                metered = preflight_mod.check_metered_connection()
                power = preflight_mod.check_power_state()
            except Exception:
                pass
            GLib.idle_add(self._apply_home_report, rep, generation, metered, power)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_home_report(
        self,
        rep: Optional[DoctorReport],
        generation: Optional[int] = None,
        metered: Optional[Dict[str, Any]] = None,
        power: Optional[Dict[str, Any]] = None,
    ) -> bool:
        if self._is_destroyed:
            return False
        if rep is not None:
            is_stale = generation is not None and generation != self._doctor_generation
            if not self._doctor_has_online_report and not is_stale:
                self._apply_doctor_report(rep)
            self.reload_home_data(doctor_rep=rep)
        if metered is not None or power is not None:
            self._update_preflight_chips(metered or {}, power or {})
        return False

    def _update_preflight_chips(
        self,
        metered: Dict[str, Any],
        power: Dict[str, Any],
    ) -> None:
        """Render active network/power pre-flight status chips on the Home dashboard."""
        if not hasattr(self, "preflight_chips_box"):
            return
        while True:
            child = self.preflight_chips_box.get_first_child()
            if child is None:
                break
            self.preflight_chips_box.remove(child)

        chips: List[tuple[str, str, str]] = []
        if metered.get("metered") is True:
            detail = str(metered.get("detail") or "Active network connection is metered")
            chips.append(("Metered", "status-degraded", detail))

        on_ac = power.get("on_ac")
        battery_percent = power.get("battery_percent")
        if on_ac is False and battery_percent is not None:
            pct = int(battery_percent)
            if pct < 30:
                css_cls = "status-critical" if pct < 15 else "status-degraded"
                chips.append((f"Battery {pct}%", css_cls, f"Running on battery power ({pct}%)"))

        for label_text, css_cls, tooltip in chips:
            lbl = Gtk.Label(label=label_text)
            lbl.add_css_class("status-chip")
            lbl.add_css_class(css_cls)
            lbl.set_tooltip_text(tooltip)
            self.preflight_chips_box.append(lbl)

        self.preflight_chips_box.set_visible(bool(chips))

    def _filter_updates_to(self, urgency_name: str) -> None:
        mapping = {"Security": 1, "Critical": 2, "Feature": 3, "Unknown": 4}
        if hasattr(self, "upd_urgency_dropdown"):
            self.upd_urgency_dropdown.set_selected(mapping.get(urgency_name, 0))
        self._select_view("updates", show_content=True)

    # ─────────────────────────────────────────────────────────────
    # VIEW 0: HOME / BENTO DASHBOARD
    # ─────────────────────────────────────────────────────────────
    def _set_home_grid_columns(self, cols: int) -> None:
        """Arrange the 4 Home bento cards into 2×2 (wide) or 1×4 (narrow) grid columns."""
        if not hasattr(self, "home_grid") or not hasattr(self, "_home_cards"):
            return
        cols = 1 if cols <= 1 else 2
        if self._home_grid_cols == cols:
            return
        for card in self._home_cards:
            if card.get_parent() is self.home_grid:
                self.home_grid.remove(card)
        for idx, card in enumerate(self._home_cards):
            self.home_grid.attach(card, idx % cols, idx // cols, 1, 1)
        self._home_grid_cols = cols

    def _build_home_view(self) -> None:
        build_home_view(self)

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

        # Clear and rebuild clickable deduction shortcut chips (guard hiding summary label)
        if hasattr(self, "deductions_box"):
            if health["deductions"]:
                self.lbl_health_deductions.set_text("")
                self.lbl_health_deductions.set_visible(False)
            else:
                self.lbl_health_deductions.set_text(
                    "No deductions active. System is operating at peak health."
                )
                self.lbl_health_deductions.set_visible(True)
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
                    chip_text = f"Fix ({points} pts): {factor}" if points is not None else f"Fix: {factor}"
                    chip = Gtk.Button()
                    chip_label = Gtk.Label(label=chip_text)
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
        else:
            if health["deductions"]:
                summary = " · ".join(
                    f"{d.get('factor', '')} ({d.get('points')} pts)"
                    if d.get("points") is not None
                    else str(d.get("factor", ""))
                    for d in health["deductions"]
                )
                self.lbl_health_deductions.set_text(summary)
            else:
                self.lbl_health_deductions.set_text(
                    "No deductions active. System is operating at peak health."
                )
            self.lbl_health_deductions.set_visible(True)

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
        build_updates_view(self)

    def _dropdown_text(self, dropdown: Gtk.DropDown) -> str:
        item = dropdown.get_selected_item()
        return item.get_string() if item is not None else ""

    def _upd_filter_func(self, item: UpdateItem) -> bool:
        show_deferred = hasattr(self, "chk_show_deferred") and bool(
            self.chk_show_deferred.get_active()
        )
        if (getattr(item, "update_status", "available") or "available") != "available" and not show_deferred:
            return False
        urgency = self._dropdown_text(self.upd_urgency_dropdown)
        source = self._dropdown_text(self.upd_source_dropdown)
        if urgency and urgency != "All Urgencies" and item.urgency != urgency:
            return False
        if source and source != "All Sources" and item.source.lower() != source.lower():
            return False
        return True

    def _sync_updates_stack_state(self) -> None:
        if not hasattr(self, "upd_stack"):
            return
        if "updates" in self._active_fetches:
            if hasattr(self, "upd_loading_spinner"):
                self.upd_loading_spinner.start()
            self.upd_stack.set_visible_child_name("loading")
            return
        if hasattr(self, "upd_loading_spinner"):
            self.upd_loading_spinner.stop()
        if self.upd_filter_model.get_n_items() > 0:
            self.upd_stack.set_visible_child_name("list")
            return
        actionable_count = sum(
            1
            for i in range(self.upd_store.get_n_items())
            if getattr(self.upd_store.get_item(i), "update_status", "available") == "available"
        )
        if actionable_count > 0:
            self.upd_stack.set_visible_child_name("filtered_empty")
            return
        if hasattr(self, "upd_empty_page"):
            has_failure = (
                hasattr(self, "upd_failure_banner")
                and self.upd_failure_banner.get_revealed()
            )
            last_check = self.repo.get_setting("last_check_at")
            if has_failure:
                self.upd_empty_page.set_icon_name("dialog-warning-symbolic")
                self.upd_empty_page.set_title("Check Incomplete")
                self.upd_empty_page.set_description(
                    "Some update sources failed to respond. Retry to verify your system is up to date."
                )
            elif last_check:
                self.upd_empty_page.set_icon_name("emblem-ok-symbolic")
                self.upd_empty_page.set_title("All Caught Up")
                self.upd_empty_page.set_description(
                    "Your system is up to date across all checked sources."
                )
            else:
                self.upd_empty_page.set_icon_name("software-update-available-symbolic")
                self.upd_empty_page.set_title("No Update Check Yet")
                self.upd_empty_page.set_description(
                    "Run a check to see available updates across your enabled package sources."
                )
        self.upd_stack.set_visible_child_name("empty")

    def _clear_updates_filters(self) -> None:
        if hasattr(self, "upd_source_dropdown"):
            self.upd_source_dropdown.set_selected(0)
        if hasattr(self, "upd_urgency_dropdown"):
            self.upd_urgency_dropdown.set_selected(0)
        if hasattr(self, "chk_show_deferred"):
            self.chk_show_deferred.set_active(False)
        self.upd_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._update_selected_count_label()
        self._sync_updates_stack_state()

    def _truncate_banner_text(self, text: str, max_len: int = 180) -> str:
        collapsed = " ".join(str(text).split())
        if len(collapsed) > max_len:
            return collapsed[: max_len - 1].rstrip() + "…"
        return collapsed

    def _apply_update_source_banner(self, source_status: Optional[Dict[str, Any]]) -> List[str]:
        failed: List[str] = []
        parts: List[str] = []
        for name, st in (source_status or {}).items():
            if isinstance(st, dict) and st.get("status") == "failed":
                failed.append(str(name))
                err = self._truncate_banner_text(st.get("error") or "check failed")
                parts.append(f"{str(name).upper()} ({err})")
        if hasattr(self, "upd_failure_banner"):
            if failed:
                self.upd_failure_banner.set_title(
                    f"Failed to check source(s): {', '.join(parts)}"
                )
                self.upd_failure_banner.set_revealed(True)
            else:
                self.upd_failure_banner.set_revealed(False)
        return failed

    def reload_updates_data(self, run_home_diagnostics: bool = True) -> None:
        excluded = set(self.config.excluded_packages)
        all_rows = self.repo.get_updates(include_deferred=True)
        raw_actionable = [u for u in all_rows if (u.get("update_status") or "available") == "available"]
        updates = [u for u in raw_actionable if f"{u['source']}:{u['package_id']}" not in excluded]
        deferred_rows = [
            u for u in all_rows
            if (u.get("update_status") or "available") != "available"
            and f"{u['source']}:{u['package_id']}" not in excluded
        ]
        held_count = len(raw_actionable) - len(updates)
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
                    update_status="available",
                    deferral_note="",
                )
            )
        for u in deferred_rows:
            status_val = str(u.get("update_status") or "phased")
            status_lbl = "Phased" if status_val == "phased" else (
                "Kept back" if status_val == "kept_back" else status_val.replace("_", " ").capitalize()
            )
            items.append(
                UpdateItem(
                    source=str(u["source"]),
                    source_scope=str(u.get("source_scope") or "system"),
                    package_id=str(u["package_id"]),
                    qualified_id=f"{u['source']}:{u['package_id']}",
                    urgency=str(u.get("urgency", "Unknown")),
                    current_version=str(u.get("current_version", "")),
                    available_version=str(u.get("available_version", "")),
                    download_size_bytes=0,
                    download_size_label="-",
                    selected=False,
                    status_label=status_lbl,
                    update_status=status_val,
                    deferral_note=str(u.get("deferral_note") or ""),
                )
            )
        self.upd_store.splice(0, self.upd_store.get_n_items(), items)
        if hasattr(self, "lbl_upd_deferred_banner"):
            def_count = len(deferred_rows)
            if def_count > 0:
                word = "update" if def_count == 1 else "updates"
                self.lbl_upd_deferred_banner.set_text(
                    f"{def_count} deferred/phased {word} hidden from Update All"
                )
                self.lbl_upd_deferred_banner.set_visible(True)
            else:
                self.lbl_upd_deferred_banner.set_visible(False)
        if hasattr(self, "_update_selected_count_label"):
            self._update_selected_count_label()
        if hasattr(self, "chk_upd_select_all") and self.chk_upd_select_all.get_active():
            self.chk_upd_select_all.set_active(False)
        self._sync_updates_stack_state()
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
        if "updates" in self._active_fetches:
            return
        self._set_fetch_busy("updates", True)

        def task():
            return self.orchestrator.check_updates_detailed(refresh=True)

        def done(detailed, error):
            if error:
                try:
                    if hasattr(self, "upd_failure_banner"):
                        err_text = self._truncate_banner_text(str(error))
                        self.upd_failure_banner.set_title(f"Update check failed: {err_text}")
                        self.upd_failure_banner.set_revealed(True)
                finally:
                    self._set_fetch_busy("updates", False)
                show_error_dialog(self, "Update Check Error", str(error))
                return
            updates = (detailed or {}).get("updates") or []
            failed: List[str] = []
            try:
                failed = self._apply_update_source_banner((detailed or {}).get("source_status"))
                self.reload_updates_data()
            finally:
                self._set_fetch_busy("updates", False)
            count = len(updates)
            if failed:
                msg = f"{count} update(s) found; {len(failed)} source(s) failed ({', '.join(failed)})."
            elif count:
                msg = f"{count} update(s) available."
            else:
                msg = "System is fully up to date."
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

    def _evaluate_preflight_safe(
        self,
        targets: List[str],
        total_bytes: int,
        includes_kernel: bool = False,
    ) -> Dict[str, Any]:
        try:
            from ulum.core import preflight as preflight_mod
            return preflight_mod.evaluate_preflight(
                targets,
                total_download_bytes=total_bytes,
                includes_kernel=includes_kernel,
            )
        except Exception:
            return {
                "metered": {"metered": False, "source": "unknown", "detail": "error"},
                "power": {"on_ac": None, "battery_percent": None, "source": "unknown"},
                "running_apps": [],
                "warnings": [],
                "has_critical_warning": False,
            }

    def _confirm_or_proceed_update(
        self,
        *,
        heading: str,
        targets: List[str],
        total_bytes: int,
        is_large: bool,
        includes_kernel: bool,
        on_proceed: Callable[[], None],
        snapshot_tool: Optional[str] = None,
        on_confirm_options: Optional[Callable[[bool], None]] = None,
    ) -> None:
        """Evaluate pre-flight guards off the GTK main thread, then prompt or proceed."""

        def task() -> Dict[str, Any]:
            return self._evaluate_preflight_safe(targets, total_bytes, includes_kernel)

        def done(pf: Optional[Dict[str, Any]], _error: Optional[Exception]) -> None:
            if getattr(self, "_is_destroyed", False):
                return
            report = pf if isinstance(pf, dict) else {}
            has_critical_warning = bool(
                is_large or includes_kernel or report.get("has_critical_warning")
            )
            if not should_prompt_update_confirmation(
                self.config.require_confirmation,
                has_critical_warning,
            ):
                on_proceed()
                return
            dialog_kwargs: Dict[str, Any] = {
                "heading": heading,
                "target_count": len(targets),
                "download_size_bytes": total_bytes,
                "is_large_download": is_large,
                "includes_kernel": includes_kernel,
                "sample_packages": targets,
                "preflight_warnings": list(report.get("warnings") or []),
            }
            if snapshot_tool is not None:
                dialog_kwargs["snapshot_tool"] = snapshot_tool
            if on_confirm_options is not None:
                dialog_kwargs["on_confirm_options"] = on_confirm_options
            else:
                dialog_kwargs["on_confirm"] = on_proceed
            show_update_confirm_dialog(self, **dialog_kwargs)

        self.run_in_background(task, done)

    def _get_checked_update_items(self) -> List[UpdateItem]:
        checked = []
        for i in range(self.upd_filter_model.get_n_items()):
            it = self.upd_filter_model.get_item(i)
            if (
                it is not None
                and getattr(it, "selected", False)
                and (getattr(it, "update_status", "available") or "available") == "available"
            ):
                checked.append(it)
        return checked

    def _get_target_update_items(self) -> List[UpdateItem]:
        checked = self._get_checked_update_items()
        if checked:
            return checked
        sel = self.upd_selection.get_selected_item()
        return [sel] if sel is not None else []

    def _on_upd_select_all_toggled(self, btn: Gtk.CheckButton) -> None:
        if self._syncing_upd_select_all:
            return
        state = bool(btn.get_active())
        for i in range(self.upd_filter_model.get_n_items()):
            it = self.upd_filter_model.get_item(i)
            if (
                it is not None
                and (getattr(it, "update_status", "available") or "available") == "available"
            ):
                it.selected = state
        self._update_selected_count_label()

    def _sync_upd_select_all_state(self) -> None:
        if not hasattr(self, "chk_upd_select_all") or not hasattr(self, "upd_filter_model"):
            return
        actionable = [
            self.upd_filter_model.get_item(i)
            for i in range(self.upd_filter_model.get_n_items())
            if (getattr(self.upd_filter_model.get_item(i), "update_status", "available") or "available") == "available"
        ]
        all_selected = bool(actionable) and all(
            bool(getattr(it, "selected", False)) for it in actionable
        )
        if self.chk_upd_select_all.get_active() != all_selected:
            self._syncing_upd_select_all = True
            try:
                self.chk_upd_select_all.set_active(all_selected)
            finally:
                self._syncing_upd_select_all = False

    def _update_selected_count_label(self) -> None:
        checked = self._get_checked_update_items()
        count = len(checked)
        self._sync_upd_select_all_state()
        if hasattr(self, "upd_selection_bar"):
            self.upd_selection_bar.set_count(count)
        self.btn_update_selected.set_sensitive(count > 0)
        label_widget = self.btn_update_selected.get_child()
        if isinstance(label_widget, Gtk.Box):
            child = label_widget.get_last_child()
            if isinstance(child, Gtk.Label):
                child.set_text(f"Update Selected ({count})" if count else "Update Selected")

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
        pkg_id = getattr(item, "package_id", "") or qid
        scope = item.source_scope

        def task():
            return self.orchestrator.get_changelog(qid, scope=scope)

        def done(text, error):
            if error:
                show_error_dialog(self, "Changelog Error", str(error))
            else:
                show_changelog_dialog(
                    self,
                    qid,
                    str(text or "No changelog available."),
                    package_id=pkg_id,
                )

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
            run_health_diff: List[Optional[Dict[str, Any]]] = [None]

            def task(on_line, cancel_event):
                self.orchestrator._last_health_diff = None
                try:
                    return self._sync_after_update(
                        self.orchestrator.execute_updates(
                            targets=sec_targets,
                            dry_run=False,
                            on_line=on_line,
                            cancel_event=cancel_event,
                            target_scopes=sec_scopes,
                        )
                    )
                finally:
                    run_health_diff[0] = self._consume_health_diff()

            def done(results, error):
                self.reload_updates_data()
                self.reload_installed_data()
                self.reload_history_data()
                health_diff = self._consume_health_diff(run_health_diff[0])
                health_warning = self._format_health_diff_warning(health_diff)
                if self._is_cancelled_result(results):
                    self.toast("Security update cancelled.")
                    if health_warning:
                        show_info_dialog(self, "Update Cancelled", f"Update cancelled.\n\n{health_warning}")
                    return
                if health_warning:
                    self.toast("New failed systemd unit(s) detected after update.")
                if error:
                    body = str(error)
                    if health_warning:
                        body = f"{body}\n\n{health_warning}"
                    show_error_dialog(self, "Update Failed", body)
                elif not results or not all(r[1].success for r in results):
                    failed = [r for r in (results or []) if not r[1].success]
                    err_msg = "\n".join(
                        f"[{r[0].upper()}] {r[1].error_summary or r[1].stderr or 'Update command failed'}"
                        for r in failed
                    )
                    body = err_msg or "No security updates were applied."
                    if health_warning:
                        body = f"{body}\n\n{health_warning}"
                    show_error_dialog(self, "Update Failed", body)
                else:
                    msg = f"Processed {len(sec_targets)} security update(s)."
                    if get_reboot_status()["required"]:
                        msg += "\n\nReboot required to finish applying system updates."
                    if health_warning:
                        msg = f"{msg}\n\n{health_warning}"
                    show_info_dialog(self, "Security Updates Complete", msg)

            self.run_operation_stream(f"Security Updates ({len(sec_targets)})", task, done)

        self._confirm_or_proceed_update(
            heading="Install Security Updates?",
            targets=sec_targets,
            total_bytes=total_bytes,
            is_large=is_large,
            includes_kernel=includes_kernel,
            on_proceed=proceed,
        )

    def on_update_selected_clicked(self) -> None:
        raw_items = self._get_target_update_items()
        if not raw_items:
            self.toast("Select one or more updates from the list first.")
            return
        items = [
            it for it in raw_items
            if (getattr(it, "update_status", "available") or "available") == "available"
        ]
        if not items:
            self.toast("Deferred/phased updates cannot be installed via bulk selection.")
            return
        target_ids = [it.qualified_id for it in items]
        target_scopes = {it.qualified_id: it.source_scope for it in items}
        row_sizes = [int(it.download_size_bytes or 0) for it in items]
        total_bytes, is_large, includes_kernel = self._preflight_info(
            target_ids, row_sizes=row_sizes, use_cached_summary=False
        )
        snap_tool = self._snapshot_preflight_tool()

        def proceed(take_snapshot: bool = False) -> None:
            run_health_diff: List[Optional[Dict[str, Any]]] = [None]

            def task(on_line, cancel_event):
                self.orchestrator._last_health_diff = None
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
                aggregated_failed_units: set[str] = set()
                had_regression = False
                try:
                    for it in items:
                        if cancel_event.is_set():
                            break
                        qid = it.qualified_id
                        GLib.idle_add(self._set_update_row_status, [qid], "Updating...")
                        self.orchestrator._last_health_diff = None
                        try:
                            res_list = self.orchestrator.execute_updates(
                                targets=[qid],
                                dry_run=False,
                                on_line=on_line,
                                cancel_event=cancel_event,
                                target_scopes={qid: it.source_scope},
                            )
                        finally:
                            iter_diff = self._consume_health_diff()
                            if isinstance(iter_diff, dict) and iter_diff.get("has_regression"):
                                had_regression = True
                                aggregated_failed_units.update(
                                    str(u) for u in (iter_diff.get("new_failed_units") or [])
                                )
                        ok = bool(res_list) and all(r[1].success for r in res_list)
                        GLib.idle_add(
                            self._set_update_row_status,
                            [qid],
                            "Done" if ok else "Failed",
                        )
                        all_results.extend(res_list)
                finally:
                    if had_regression:
                        run_health_diff[0] = {
                            "has_regression": True,
                            "new_failed_units": sorted(aggregated_failed_units),
                        }
                return self._sync_after_update(all_results)

            def done(results, error):
                self.reload_updates_data()
                self.reload_installed_data()
                self.reload_history_data()
                health_diff = self._consume_health_diff(run_health_diff[0])
                health_warning = self._format_health_diff_warning(health_diff)
                if self._is_cancelled_result(results):
                    self.toast("Update cancelled.")
                    if health_warning:
                        show_info_dialog(self, "Update Cancelled", f"Update cancelled.\n\n{health_warning}")
                    return
                if health_warning:
                    self.toast("New failed systemd unit(s) detected after update.")
                if error:
                    body = str(error)
                    if health_warning:
                        body = f"{body}\n\n{health_warning}"
                    show_error_dialog(self, "Update Failed", body)
                elif not results or not all(r[1].success for r in results):
                    failed = [r for r in (results or []) if not r[1].success]
                    err_msg = "\n".join(
                        f"[{r[0].upper()}] {r[1].error_summary or r[1].stderr or 'Update command failed'}"
                        for r in failed
                    )
                    body = err_msg or "No updates were applied."
                    if health_warning:
                        body = f"{body}\n\n{health_warning}"
                    show_error_dialog(self, "Update Failed", body)
                else:
                    msg = f"Successfully updated {len(target_ids)} package(s)."
                    if get_reboot_status()["required"]:
                        msg += "\n\nReboot required to finish applying system updates."
                    if health_warning:
                        msg = f"{msg}\n\n{health_warning}"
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
        self._confirm_or_proceed_update(
            heading=heading,
            targets=target_ids,
            total_bytes=total_bytes,
            is_large=is_large,
            includes_kernel=includes_kernel,
            on_proceed=lambda: proceed(False),
            snapshot_tool=snap_tool,
            on_confirm_options=proceed,
        )

    def on_update_all_clicked(self) -> None:
        all_items = [
            self.upd_store.get_item(i)
            for i in range(self.upd_store.get_n_items())
            if (getattr(self.upd_store.get_item(i), "update_status", "available") or "available") == "available"
        ]
        count = len(all_items)
        if count == 0:
            self.toast("No pending updates to install.")
            return
        all_ids = [it.qualified_id for it in all_items]
        row_sizes = [int(it.download_size_bytes or 0) for it in all_items]
        total_bytes, is_large, includes_kernel = self._preflight_info(
            all_ids, row_sizes=row_sizes, use_cached_summary=True
        )
        snap_tool = self._snapshot_preflight_tool()

        def proceed(take_snapshot: bool = False) -> None:
            run_health_diff: List[Optional[Dict[str, Any]]] = [None]

            def task(on_line, cancel_event):
                self.orchestrator._last_health_diff = None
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
                try:
                    results = self._sync_after_update(
                        self.orchestrator.execute_updates(
                            dry_run=False, on_line=on_line, cancel_event=cancel_event
                        )
                    )
                finally:
                    run_health_diff[0] = self._consume_health_diff()
                return results

            def done(results, error):
                self.reload_updates_data()
                self.reload_installed_data()
                self.reload_history_data()
                health_diff = self._consume_health_diff(run_health_diff[0])
                health_warning = self._format_health_diff_warning(health_diff)
                if self._is_cancelled_result(results):
                    self.toast("Update cancelled.")
                    if health_warning:
                        show_info_dialog(self, "Update Cancelled", f"Update cancelled.\n\n{health_warning}")
                    return
                if health_warning:
                    self.toast("New failed systemd unit(s) detected after update.")
                if error:
                    body = str(error)
                    if health_warning:
                        body = f"{body}\n\n{health_warning}"
                    show_error_dialog(self, "Update Failed", body)
                elif not results or not all(r[1].success for r in results):
                    failed = [r for r in (results or []) if not r[1].success]
                    err_msg = "\n".join(
                        f"[{r[0].upper()}] {r[1].error_summary or r[1].stderr or 'Update failed'}"
                        for r in failed
                    )
                    body = err_msg or "No updates were processed."
                    if health_warning:
                        body = f"{body}\n\n{health_warning}"
                    show_error_dialog(self, "Update Failed", body)
                else:
                    msg = "All pending updates finished successfully."
                    if get_reboot_status()["required"]:
                        msg += "\n\nReboot required to finish applying system updates."
                    if health_warning:
                        msg = f"{msg}\n\n{health_warning}"
                    show_info_dialog(self, "Updates Complete", msg)

            self.run_operation_stream("Updating All Software", task, done)

        self._confirm_or_proceed_update(
            heading="Install All Pending Updates?",
            targets=all_ids,
            total_bytes=total_bytes,
            is_large=is_large,
            includes_kernel=includes_kernel,
            on_proceed=lambda: proceed(False),
            snapshot_tool=snap_tool,
            on_confirm_options=proceed,
        )

    # ─────────────────────────────────────────────────────────────
    # VIEW 2: INSTALLED SOFTWARE
    # ─────────────────────────────────────────────────────────────
    def _build_installed_view(self) -> None:
        build_installed_view(self)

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
        if (
            hasattr(self, "duplicates_only_btn")
            and self.duplicates_only_btn.get_active()
            and not getattr(item, "is_duplicate", False)
        ):
            return False
        if not query:
            return True
        return query in item.qualified_id.lower() or query in item.display_name.lower()

    def _sync_installed_stack_state(self) -> None:
        if not hasattr(self, "inst_stack"):
            return
        if "installed" in self._active_fetches:
            if hasattr(self, "inst_loading_spinner"):
                self.inst_loading_spinner.start()
            self.inst_stack.set_visible_child_name("loading")
            return
        if hasattr(self, "inst_loading_spinner"):
            self.inst_loading_spinner.stop()
        if self.inst_filter_model.get_n_items() > 0:
            self.inst_stack.set_visible_child_name("list")
            return
        if self.inst_store.get_n_items() > 0:
            self.inst_stack.set_visible_child_name("filtered_empty")
            return
        self.inst_stack.set_visible_child_name("empty")

    def _clear_installed_filters(self) -> None:
        if hasattr(self, "search_entry"):
            self.search_entry.set_text("")
        if hasattr(self, "source_dropdown"):
            self.source_dropdown.set_selected(0)
        if hasattr(self, "kind_dropdown"):
            self.kind_dropdown.set_selected(0)
        if hasattr(self, "duplicates_only_btn"):
            self.duplicates_only_btn.set_active(False)
        self.inst_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._sync_installed_stack_state()

    def _open_duplicates_view(self) -> None:
        if hasattr(self, "duplicates_only_btn"):
            self.duplicates_only_btn.set_active(True)
        self._select_view("installed", show_content=True)

    def _refresh_duplicate_summaries(self, groups: List[Dict[str, Any]]) -> None:
        count = len(groups)
        total_records = sum(len(g.get("records") or []) for g in groups)
        if hasattr(self, "duplicates_only_btn"):
            self.duplicates_only_btn.set_label(
                f"Duplicates Only ({count})" if count else "Duplicates Only"
            )
            self.duplicates_only_btn.set_tooltip_text(
                f"{count} app(s) ({total_records} installs) found across multiple sources or scopes"
                if count
                else "Show apps installed from multiple sources or scopes"
            )
        if hasattr(self, "doctor_duplicates_row"):
            if count:
                names = ", ".join(g["canonical_name"] for g in groups[:5])
                if count > 5:
                    names += f" (+{count - 5} more)"
                self.doctor_duplicates_row.set_title(f"{count} duplicate app group(s) detected")
                self.doctor_duplicates_row.set_subtitle(f"{total_records} installations: {names}")
            else:
                self.doctor_duplicates_row.set_title("No duplicate apps detected")
                self.doctor_duplicates_row.set_subtitle(
                    "All indexed applications are unique across sources and scopes."
                )
        if hasattr(self, "btn_doctor_view_duplicates"):
            self.btn_doctor_view_duplicates.set_sensitive(count > 0)
        if hasattr(self, "btn_leftover_duplicates"):
            if count:
                self.btn_leftover_duplicates.set_label(f"Duplicates: {count}")
                self.btn_leftover_duplicates.set_tooltip_text(
                    f"{count} app(s) ({total_records} installs) appear in multiple sources or scopes — click to review in Installed"
                )
                self.btn_leftover_duplicates.set_sensitive(True)
            else:
                self.btn_leftover_duplicates.set_label("Duplicates: 0")
                self.btn_leftover_duplicates.set_tooltip_text("No duplicate apps in cached inventory")
                self.btn_leftover_duplicates.set_sensitive(False)

    def reload_installed_data(self) -> None:
        apps = self.repo.get_applications()
        dup_groups = find_duplicate_apps(apps)
        dup_lookup: Dict[tuple[str, str, str], str] = {}
        for group in dup_groups:
            canon = group["canonical_name"]
            for rec in group["records"]:
                dup_lookup[(rec.source.value, rec.source_scope.value, rec.package_id)] = canon

        items: List[InstalledAppItem] = []
        for app in apps:
            is_rt = False
            kind_lbl = "App"
            if app.source.value == "flatpak" and is_flatpak_runtime(app):
                is_rt = True
                kind_lbl = "Runtime"
            elif app.source.value == "snap" and is_snap_base(app.package_id):
                is_rt = True
                kind_lbl = "Base"
            dup_name = dup_lookup.get(
                (app.source.value, app.source_scope.value, app.package_id), ""
            )
            items.append(
                InstalledAppItem(
                    qualified_id=app.qualified_id,
                    display_name=app.display_name,
                    source=app.source.value,
                    source_scope=app.source_scope.value,
                    installed_version=app.installed_version,
                    is_runtime=is_rt,
                    kind_label=kind_lbl,
                    is_duplicate=bool(dup_name),
                    duplicate_group=dup_name,
                )
            )
        self.inst_store.splice(0, self.inst_store.get_n_items(), items)
        self._refresh_duplicate_summaries(dup_groups)
        self._sync_installed_stack_state()
        self._update_installed_selected_state()

    def _update_installed_selected_state(self) -> None:
        item = self.inst_selection.get_selected_item() if hasattr(self, "inst_selection") else None
        count = 1 if item is not None else 0
        if hasattr(self, "inst_selection_bar"):
            self.inst_selection_bar.set_count(count)

    def on_scan_clicked(self) -> None:
        if "installed" in self._active_fetches:
            return
        self._set_fetch_busy("installed", True)

        def task():
            return self.orchestrator.scan_all()

        def done(counts, error):
            try:
                if not error:
                    self.reload_installed_data()
            finally:
                self._set_fetch_busy("installed", False)
            if error:
                show_error_dialog(self, "Scan Error", str(error))
            else:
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
            app_rec, plan = self.orchestrator.plan_removal(
                qualified_id, complete=complete, scope=target_scope
            )
            try:
                from ulum.core import preflight as preflight_mod
                running = preflight_mod.find_running_apps([app_rec.qualified_id])
                if running:
                    pids = ", ".join(str(r["pid"]) for r in running)
                    plan.safety_warnings.append(
                        f"Application {app_rec.qualified_id} is currently running (PID {pids}); close it before removing."
                    )
            except Exception:
                pass
            return app_rec, plan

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
        scope = getattr(item, "source_scope", "system") or "system"
        adapter = self.orchestrator.adapters.get(src)
        if not adapter:
            return

        def task():
            deps = adapter.get_dependencies(pkg)
            perms = None
            if src == "flatpak" and hasattr(adapter, "get_permissions"):
                perms = adapter.get_permissions(pkg, scope=scope)
            return deps, perms

        def done(result, error):
            if error:
                show_error_dialog(self, "Dependency Lookup Failed", str(error))
                return
            deps, perms = result
            if perms is not None:
                show_dependencies_dialog(self, qualified_id, deps, permissions=perms)
            else:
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
        build_leftovers_view(self)

    def _sync_leftovers_stack_state(self) -> None:
        if not hasattr(self, "leftover_stack"):
            return
        if "leftovers" in self._active_fetches:
            if hasattr(self, "leftover_loading_spinner"):
                self.leftover_loading_spinner.start()
            self.leftover_stack.set_visible_child_name("loading")
            return
        if hasattr(self, "leftover_loading_spinner"):
            self.leftover_loading_spinner.stop()
        self.leftover_stack.set_visible_child_name(
            "list" if self.leftover_store.get_n_items() > 0 else "empty"
        )

    def reload_ignored_leftovers(self) -> None:
        if not hasattr(self, "ignored_leftovers_group"):
            return
        for row in self._ignored_leftover_rows:
            self.ignored_leftovers_group.remove(row)
        self._ignored_leftover_rows.clear()

        ignored = list(getattr(self.config, "ignored_leftovers", []) or [])
        if not ignored:
            empty_row = Adw.ActionRow(
                use_markup=False,
                title="No ignored leftover paths",
                subtitle="Select a candidate and click Ignore Selected to skip it in future scans.",
            )
            self.ignored_leftovers_group.add(empty_row)
            self._ignored_leftover_rows.append(empty_row)
            return

        for path_str in ignored:
            row = Adw.ActionRow(
                use_markup=False,
                title=path_str,
                subtitle="Skipped during residual scans",
            )
            btn_restore = _make_button("Restore", "edit-undo-symbolic")
            btn_restore.set_valign(Gtk.Align.CENTER)
            btn_restore.set_tooltip_text(f"Restore {path_str}")
            btn_restore.update_property(
                [Gtk.AccessibleProperty.LABEL], [f"Restore {path_str}"]
            )
            btn_restore.connect(
                "clicked", lambda _b, p=path_str: self._on_restore_leftover_clicked(p)
            )
            row.add_suffix(btn_restore)
            self.ignored_leftovers_group.add(row)
            self._ignored_leftover_rows.append(row)

    def _on_restore_leftover_clicked(self, path_str: str) -> None:
        try:
            restored = bool(self.orchestrator.unignore_leftover(path_str))
        except Exception as e:
            show_error_dialog(self, "Restore Failed", str(e))
            return
        if not restored:
            self.toast(f"Could not restore leftover path: {path_str}")
            return
        self.reload_leftovers_from_db()
        self._refresh_home_async()
        self.toast(f"Restored leftover path: {path_str}")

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
        if hasattr(self, "_update_leftover_selected_count_label"):
            self._update_leftover_selected_count_label()
        if hasattr(self, "chk_leftover_select_all") and self.chk_leftover_select_all.get_active():
            self.chk_leftover_select_all.set_active(False)
        self._sync_leftovers_stack_state()
        self.reload_ignored_leftovers()
        self._update_badge("leftovers", verified_count)

    def on_scan_leftovers_clicked(self) -> None:
        if "leftovers" in self._active_fetches:
            return
        self._set_fetch_busy("leftovers", True)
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
            try:
                if not error:
                    self.reload_leftovers_from_db()
            finally:
                self._set_fetch_busy("leftovers", False)
            if error:
                show_error_dialog(self, "Leftover Scan Error", str(error))
            else:
                self._refresh_home_async()
                self.toast(f"Discovered {len(cands or [])} residual candidate(s).")

        self.run_in_background(task, done)

    def _get_checked_leftover_items(self) -> List[LeftoverItem]:
        return [
            self.leftover_store.get_item(i)
            for i in range(self.leftover_store.get_n_items())
            if getattr(self.leftover_store.get_item(i), "selected", False)
        ]

    def _get_target_leftover_items(self) -> List[LeftoverItem]:
        checked = self._get_checked_leftover_items()
        if checked:
            return checked
        sel = self.leftover_selection.get_selected_item()
        return [sel] if sel is not None else []

    def _update_leftover_selected_count_label(self) -> None:
        checked = self._get_checked_leftover_items()
        if hasattr(self, "leftover_selection_bar"):
            self.leftover_selection_bar.set_count(len(checked))

    def _on_leftover_select_all_toggled(self, btn: Gtk.CheckButton) -> None:
        state = bool(btn.get_active())
        for i in range(self.leftover_store.get_n_items()):
            it = self.leftover_store.get_item(i)
            if it is not None:
                it.selected = state
        self._update_leftover_selected_count_label()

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
        build_doctor_view(self)

    def _apply_doctor_report(self, report: DoctorReport) -> None:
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

    def reload_doctor_data(self) -> None:
        if "doctor" in self._active_fetches:
            return
        self._set_fetch_busy("doctor", True)
        self.reload_repos_data()

        def task():
            return SystemDoctor.run_all_checks()

        def done(report, error):
            self._set_fetch_busy("doctor", False)
            if error:
                show_error_dialog(self, "Diagnostics Failed", str(error))
                return
            self._doctor_has_online_report = True
            self._doctor_generation += 1
            self._apply_doctor_report(report)
            self.reload_home_data(doctor_rep=report)
            self.toast("System diagnostics completed.")

        self.run_in_background(task, done)

    def reload_repos_data(self) -> None:
        if "repos" in self._active_fetches:
            return
        self._set_fetch_busy("repos", True)
        if hasattr(self, "btn_refresh_repos"):
            self.btn_refresh_repos.set_sensitive(False)

        def task():
            from ulum.doctor import keyring as keyring_mod

            repos = AptRepoDoctor.list_repositories()
            keyring_report: Dict[str, Any] = {
                "deprecated_trusted_gpg": False,
                "expired_keys": [],
                "expiring_soon_keys": [],
            }
            keyring_error: Optional[str] = None
            try:
                extra_keyrings = keyring_mod.collect_signed_by_keyrings()
                keyring_report = keyring_mod.inspect_keyrings(extra_keyrings=extra_keyrings)
            except Exception as exc:
                keyring_error = str(exc)
            return {
                "repos": repos,
                "keyrings": keyring_report,
                "keyring_error": keyring_error,
            }

        def done(data, error):
            self._bg_jobs = max(0, self._bg_jobs - 1)
            self._set_fetch_busy("repos", False)
            if self._is_destroyed:
                return False
            if self._bg_jobs == 0:
                self.spinner.stop()
            if hasattr(self, "btn_refresh_repos"):
                self.btn_refresh_repos.set_sensitive(True)
            if error:
                if hasattr(self, "repos_expander_row"):
                    self.repos_expander_row.set_subtitle(f"Failed to load repositories: {error}")
                show_error_dialog(self, "Repository Scan Failed", str(error))
                return False
            payload = data or {}
            self._repos_loaded = True
            self._apply_repos_data(
                payload.get("repos") or [],
                payload.get("keyrings") or {},
                keyring_error=payload.get("keyring_error"),
            )
            return False

        self._bg_jobs += 1
        self.spinner.start()

        def worker() -> None:
            res = None
            err = None
            try:
                res = task()
            except Exception as e:
                err = e
            GLib.idle_add(done, res, err)

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _make_plain_row(row_cls: Any, title: str, subtitle: str = "") -> Any:
        row = row_cls()
        row.set_use_markup(False)
        row.set_title(title)
        if subtitle:
            row.set_subtitle(subtitle)
        return row

    def _apply_repos_data(
        self,
        repos: List[Dict[str, Any]],
        keyring_report: Dict[str, Any],
        keyring_error: Optional[str] = None,
    ) -> None:
        if self._is_destroyed or not hasattr(self, "repos_expander_row"):
            return

        self._suppress_repo_toggles = True
        try:
            for old_row in self._repo_rows:
                self.repos_expander_row.remove(old_row)
            self._repo_rows.clear()
            self._repo_switches.clear()
            self._repo_states.clear()

            expired_keys = list(keyring_report.get("expired_keys") or [])
            expiring_soon_keys = list(keyring_report.get("expiring_soon_keys") or [])
            deprecated_trusted = bool(keyring_report.get("deprecated_trusted_gpg", False))

            enabled_count = sum(1 for r in repos if r.get("enabled", True))
            summary_parts = [f"{len(repos)} source(s) ({enabled_count} enabled)"]
            if expired_keys:
                summary_parts.append(f"{len(expired_keys)} expired key(s)")
            if expiring_soon_keys:
                summary_parts.append(f"{len(expiring_soon_keys)} expiring key(s)")
            if deprecated_trusted:
                summary_parts.append("deprecated trusted.gpg")
            if keyring_error:
                summary_parts.append("keyring warning")

            self.repos_expander_row.set_use_markup(False)
            self.repos_expander_row.set_title("Repositories & Keyrings")
            self.repos_expander_row.set_subtitle(" · ".join(summary_parts))

            if keyring_error:
                warn_row = self._make_plain_row(
                    Adw.ActionRow,
                    "Keyring inspection warning",
                    str(keyring_error),
                )
                warn_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
                self.repos_expander_row.add_row(warn_row)
                self._repo_rows.append(warn_row)

            if deprecated_trusted:
                dep_row = self._make_plain_row(
                    Adw.ActionRow,
                    "Deprecated /etc/apt/trusted.gpg detected",
                    "Migrate keys to /etc/apt/trusted.gpg.d or per-repo Signed-By keyrings.",
                )
                dep_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
                self.repos_expander_row.add_row(dep_row)
                self._repo_rows.append(dep_row)

            for key in expired_keys:
                label = str(key.get("uid") or key.get("key_id") or "Unknown key")
                kr_path = str(key.get("keyring") or "")
                exp_row = self._make_plain_row(
                    Adw.ActionRow,
                    f"Expired GPG key: {label}",
                    f"Key {key.get('key_id', '?')} · {kr_path}",
                )
                exp_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-error-symbolic"))
                self.repos_expander_row.add_row(exp_row)
                self._repo_rows.append(exp_row)

            for key in expiring_soon_keys:
                label = str(key.get("uid") or key.get("key_id") or "Unknown key")
                days = key.get("days_remaining")
                days_txt = f"{days}d" if days is not None else "soon"
                kr_path = str(key.get("keyring") or "")
                soon_row = self._make_plain_row(
                    Adw.ActionRow,
                    f"Expiring GPG key ({days_txt}): {label}",
                    f"Key {key.get('key_id', '?')} · {kr_path}",
                )
                soon_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
                self.repos_expander_row.add_row(soon_row)
                self._repo_rows.append(soon_row)

            if not repos:
                empty_row = self._make_plain_row(
                    Adw.ActionRow,
                    "No APT repositories found",
                    "No .list or .sources entries detected in /etc/apt.",
                )
                self.repos_expander_row.add_row(empty_row)
                self._repo_rows.append(empty_row)
                return

            for repo in repos:
                repo_id = str(repo.get("id") or "")
                uris = repo.get("uris") or ([repo["uri"]] if repo.get("uri") else [])
                title = ", ".join(str(u) for u in uris) if uris else "Unknown URI"

                file_name = Path(str(repo.get("file") or "sources")).name
                line_no = repo.get("line")
                loc = f"{file_name}:{line_no}" if line_no else file_name
                suites = " ".join(str(s) for s in (repo.get("suites") or []))
                comps = " ".join(str(c) for c in (repo.get("components") or []))
                meta_bits = [loc]
                if suites:
                    meta_bits.append(suites)
                if comps:
                    meta_bits.append(comps)
                if repo.get("duplicate"):
                    meta_bits.append("duplicate")
                if repo.get("codename_mismatch"):
                    meta_bits.append("codename mismatch")
                if repo.get("signed_by_inline"):
                    meta_bits.append("inline Signed-By")
                last_fail = repo.get("last_failure")
                if isinstance(last_fail, dict) and last_fail.get("error"):
                    meta_bits.append(f"last failure: {last_fail['error']}")

                is_enabled = bool(repo.get("enabled", True))
                has_warn = bool(
                    repo.get("duplicate")
                    or repo.get("codename_mismatch")
                    or (isinstance(last_fail, dict) and last_fail.get("error"))
                )

                row = self._make_plain_row(Adw.SwitchRow, title, " · ".join(meta_bits))
                icon_name = (
                    "dialog-warning-symbolic"
                    if has_warn
                    else ("emblem-ok-symbolic" if is_enabled else "action-unavailable-symbolic")
                )
                row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))
                row.set_active(is_enabled)
                if repo_id:
                    self._repo_states[repo_id] = is_enabled
                    row.connect("notify::active", self._on_repo_toggled, repo_id)
                    self._repo_switches[repo_id] = row
                else:
                    row.set_sensitive(False)
                self.repos_expander_row.add_row(row)
                self._repo_rows.append(row)
        finally:
            self._suppress_repo_toggles = False

    def _on_repo_toggled(self, switch_row: Adw.SwitchRow, _param: Any, repo_id: str) -> None:
        if getattr(self, "_suppress_repo_toggles", False):
            return

        target_enabled = bool(switch_row.get_active())
        if repo_id in self._repo_states and self._repo_states[repo_id] == target_enabled:
            return
        switch_row.set_sensitive(False)

        def task():
            return AptRepoDoctor.set_repository_enabled(repo_id, target_enabled)

        def done(res, error):
            if self._is_destroyed:
                return
            switch_row.set_sensitive(True)
            ok, msg = (
                res
                if isinstance(res, tuple) and len(res) == 2
                else (False, str(error or "Repository update failed."))
            )
            if error is not None or not ok:
                err_msg = str(error) if error is not None else str(msg)
                self._suppress_repo_toggles = True
                try:
                    switch_row.set_active(not target_enabled)
                finally:
                    self._suppress_repo_toggles = False
                show_error_dialog(self, "Repository Update Failed", err_msg)
                return
            self._repo_states[repo_id] = target_enabled
            self.toast(str(msg))
            self.reload_repos_data()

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
            backend = detect_backend()
            is_debian = backend.primary_source == "apt"
            if not (res or {}).get("success", True):
                err_msg = (
                    f"Removed {rem} stale lock(s), but dpkg --configure or apt-get install -f reported an error."
                    if is_debian
                    else f"Removed {rem} stale lock(s), but stale lock repair reported an error on {backend.name}."
                )
                show_error_dialog(self, "Lock Repair Issues", err_msg)
            else:
                ok_msg = (
                    f"Removed {rem} stale lock(s) and verified dpkg/apt state."
                    if is_debian
                    else f"Removed {rem} stale lock(s) for {backend.name}."
                )
                show_info_dialog(self, "Lock Repair Complete", ok_msg)
            self.reload_doctor_data()

        self.run_in_background(task, done)

    # ─────────────────────────────────────────────────────────────
    # VIEW 5: HISTORY
    # ─────────────────────────────────────────────────────────────
    def _build_history_view(self) -> None:
        build_history_view(self)

    @staticmethod
    def _is_update_row_revertible(row: Dict[str, Any]) -> bool:
        if str(row.get("status") or "") != "success":
            return False
        pkg = str(row.get("package_id") or "")
        if not pkg or pkg == "<bulk>":
            return False
        source = str(row.get("source") or "")
        if source == "snap":
            return True
        if source == "flatpak":
            raw_meta = row.get("metadata_json")
            if not raw_meta:
                return False
            try:
                meta = json.loads(raw_meta)
            except (TypeError, ValueError):
                return False
            if not isinstance(meta, dict):
                return False
            prev_commit = meta.get("prev_commit")
            return isinstance(prev_commit, str) and bool(_COMMIT_SHA_RE.fullmatch(prev_commit))
        return False

    def _consume_health_diff(
        self, override: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        diff = override if override is not None else getattr(self.orchestrator, "_last_health_diff", None)
        self.orchestrator._last_health_diff = None
        return diff if isinstance(diff, dict) else None

    @staticmethod
    def _format_health_diff_warning(health_diff: Optional[Dict[str, Any]]) -> str:
        if not (isinstance(health_diff, dict) and health_diff.get("has_regression")):
            return ""
        units = [str(u) for u in (health_diff.get("new_failed_units") or [])]
        units_txt = "\n".join(f"• {u}" for u in units) if units else "• Unknown unit"
        return (
            "Post-Update Health Warning:\n"
            "Systemd reported new failed unit(s) after updating:\n"
            f"{units_txt}\n\n"
            "Check History to revert supported Snap/Flatpak updates if needed."
        )

    def _sync_history_revert_button(self) -> None:
        if not hasattr(self, "btn_hist_revert"):
            return
        if getattr(self, "_revert_in_progress", False):
            self.btn_hist_revert.set_sensitive(False)
            return
        if not (hasattr(self, "btn_hist_upd") and self.btn_hist_upd.get_active()):
            self.btn_hist_revert.set_sensitive(False)
            return
        item = self.hist_selection.get_selected_item() if hasattr(self, "hist_selection") else None
        self.btn_hist_revert.set_sensitive(
            bool(item is not None and getattr(item, "can_revert", False))
        )

    def _on_history_revert_clicked(self, _btn: Any = None) -> None:
        if getattr(self, "_revert_in_progress", False):
            return
        if not (hasattr(self, "btn_hist_upd") and self.btn_hist_upd.get_active()):
            return
        item = self.hist_selection.get_selected_item() if hasattr(self, "hist_selection") else None
        if item is None or not getattr(item, "can_revert", False):
            return
        history_id = _safe_int(item.row_id)
        if history_id <= 0:
            return

        def on_confirm() -> None:
            if getattr(self, "_revert_in_progress", False):
                return

            def task():
                return self.orchestrator.revert_update(history_id, dry_run=False)

            def done(res, error):
                try:
                    self.reload_history_data()
                    if error:
                        show_error_dialog(self, "Revert Failed", str(error))
                    elif res is None:
                        show_error_dialog(
                            self, "Revert Failed", "No result returned from revert operation."
                        )
                    elif res.success:
                        self.toast(f"Reverted {item.kind}:{item.target} (history #{history_id}).")
                    elif res.exit_code == 0 and res.stdout:
                        show_info_dialog(self, "Manual Downgrade Required", res.stdout)
                    else:
                        err_msg = res.error_summary or res.stderr or "Revert failed."
                        show_error_dialog(self, "Revert Failed", err_msg)
                finally:
                    self._revert_in_progress = False
                    self._sync_history_revert_button()

            self._revert_in_progress = True
            self._sync_history_revert_button()
            self.run_in_background(task, done)

        show_confirm_dialog(
            self,
            title=f"Revert {item.kind}:{item.target}?",
            message=(
                f"This will revert update history record #{history_id} "
                f"({item.version_transition})."
            ),
            confirm_label="Revert",
            destructive=True,
            on_confirm=on_confirm,
        )

    def _hist_filter_func(self, item: HistoryItem) -> bool:
        query = (self.hist_search.get_text() or "").strip().lower() if hasattr(self, "hist_search") else ""
        if not query:
            return True
        haystack = " ".join(
            (
                str(item.row_id or ""),
                str(item.kind or ""),
                str(item.target or ""),
                str(getattr(item, "version_transition", "") or ""),
                str(item.status or ""),
                str(item.date or ""),
                str(getattr(item, "error_summary", "") or ""),
            )
        ).lower()
        return query in haystack

    def _sync_history_stack_state(self) -> None:
        if not hasattr(self, "hist_stack"):
            return
        if hasattr(self, "hist_filter_model") and self.hist_filter_model.get_n_items() > 0:
            self.hist_stack.set_visible_child_name("list")
        elif self.hist_store.get_n_items() > 0:
            self.hist_stack.set_visible_child_name("filtered_empty")
        else:
            self.hist_stack.set_visible_child_name("empty")
        self._sync_history_revert_button()

    def _on_history_row_activated(self, _view: Gtk.ColumnView, position: int) -> None:
        item = self.hist_sort_model.get_item(position)
        if item is None:
            return
        status = str(getattr(item, "status", "") or "").strip().lower()
        if status not in ("failed", "failure", "error", "partial"):
            return
        error_text = str(getattr(item, "error_summary", "") or "").strip()
        exit_code = int(getattr(item, "exit_code", 0) or 0)
        subtitle_parts = [f"{item.kind} · {item.target}", f"Status: {item.status}"]
        if exit_code:
            subtitle_parts.append(f"Exit code: {exit_code}")
        if item.date:
            subtitle_parts.append(item.date)
        show_history_error_dialog(
            self,
            heading=f"Error Details — {item.target}",
            details=error_text or "No error details were recorded for this operation.",
            subtitle=" · ".join(subtitle_parts),
        )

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
                        error_summary=str(row.get("error_summary") or ""),
                        exit_code=int(row.get("exit_code") or 0),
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
                        error_summary=str(row.get("error_summary") or ""),
                        exit_code=int(row.get("exit_code") or 0),
                        version_transition=format_version_transition(
                            row.get("previous_version"), row.get("new_version")
                        ),
                        can_revert=self._is_update_row_revertible(row),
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
                        error_summary=str(row.get("error_summary") or ""),
                        exit_code=int(row.get("exit_code") or 0),
                    )
                )
        self.hist_store.splice(0, self.hist_store.get_n_items(), items)
        if hasattr(self, "hist_filter"):
            self.hist_filter.changed(Gtk.FilterChange.DIFFERENT)
        self._sync_history_stack_state()

    # ─────────────────────────────────────────────────────────────
    # VIEW 6: SETTINGS & ABOUT (Adw.PreferencesPage)
    # ─────────────────────────────────────────────────────────────
    def _build_settings_view(self) -> None:
        build_settings_view(self)

    def _apply_rollback_state(self, artifacts: Optional[List[Any]]) -> None:
        if not hasattr(self, "btn_rollback"):
            return
        has_rollback = bool(artifacts)
        self.btn_rollback.set_sensitive(has_rollback)
        if has_rollback:
            latest = artifacts[0]
            name = getattr(latest, "name", str(latest))
            self.btn_rollback.set_tooltip_text(f"Restore archived package: {name}")
            if hasattr(self, "rollback_row"):
                self.rollback_row.set_subtitle(f"Latest archive available: {name}")
        else:
            msg = "No rollback archive available yet. Created automatically before upgrades."
            self.btn_rollback.set_tooltip_text(msg)
            if hasattr(self, "rollback_row"):
                self.rollback_row.set_subtitle(msg)

    def _refresh_rollback_state_async(self) -> None:
        def task():
            return SelfUpdater.list_rollback_packages()

        def done(artifacts, error):
            if error is not None:
                self._apply_rollback_state([])
                return
            self._apply_rollback_state(artifacts)

        self.run_in_background(task, done)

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
                cadence_label = (
                    getattr(getattr(self.config, "automation", None), "cadence", "daily") or "daily"
                ).capitalize()
                self.toast(
                    f"{cadence_label} background update checks enabled."
                    if enable
                    else "Background update checks disabled."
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
                    signature_url=rel.get("signature_url"),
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
                    self._refresh_rollback_state_async()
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

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        if self.lookup_action("quit") is None:
            quit_action = Gio.SimpleAction.new("quit", None)
            quit_action.connect("activate", lambda *_a: self.quit())
            self.add_action(quit_action)
        register_app_accelerators(self)

    def do_activate(self) -> None:
        if self._window is None:
            self._window = MainWindow(application=self)
        self._window.present()


def run_gui() -> None:
    """Launches the native GTK4 + Libadwaita desktop application."""
    app = UlumApplication()
    app.run(None)
