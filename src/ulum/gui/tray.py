"""Pure PyGObject Gio.DBus StatusNotifierItem system tray indicator (ulum-tray).

Requires zero extra runtime dependencies (no libayatana-appindicator). When the
desktop session has no D-Bus session bus or no ``org.kde.StatusNotifierWatcher``
owner (e.g., vanilla GNOME without an AppIndicator extension), ``run_tray()``
logs an informative message and returns ``0`` cleanly.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from typing import Any, Callable, Optional

logger = logging.getLogger("ulum.tray")

SNI_WATCHER_BUS = "org.kde.StatusNotifierWatcher"
SNI_WATCHER_PATH = "/StatusNotifierWatcher"
SNI_WATCHER_IFACE = "org.kde.StatusNotifierWatcher"
SNI_OBJECT_PATH = "/StatusNotifierItem"
SNI_IFACE = "org.kde.StatusNotifierItem"

DBUSMENU_OBJECT_PATH = "/MenuBar"
DBUSMENU_IFACE = "com.canonical.dbusmenu"

MENU_ID_ROOT = 0
MENU_ID_CHECK_NOW = 1
MENU_ID_INSTALL_SECURITY = 2
MENU_ID_OPEN_ULUM = 3
MENU_ID_SEPARATOR_1 = 4
MENU_ID_REBOOT_REQUIRED = 5
MENU_ID_SEPARATOR_2 = 6
MENU_ID_QUIT = 7

# Fixed argv lists; never invoked with shell=True.
MENU_COMMANDS: dict[int, tuple[str, ...]] = {
    MENU_ID_CHECK_NOW: ("ulum", "check", "--refresh"),
    MENU_ID_INSTALL_SECURITY: ("ulum", "update", "--security-only", "--yes"),
    MENU_ID_OPEN_ULUM: ("ulum-gui",),
    MENU_ID_REBOOT_REQUIRED: ("ulum-gui",),
}

REFRESH_INTERVAL_SECONDS = 300
_SECURITY_TOOLTIP_RE = re.compile(r"(\d+)\s+security", re.IGNORECASE)

_SNI_INTROSPECTION_XML = f"""
<node>
  <interface name="{SNI_IFACE}">
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewAttentionIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="AttentionIconName" type="s" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="Menu" type="o" access="read"/>
  </interface>
</node>
"""

_DBUSMENU_INTROSPECTION_XML = f"""
<node>
  <interface name="{DBUSMENU_IFACE}">
    <method name="GetLayout">
      <arg name="parentId" type="i" direction="in"/>
      <arg name="recursionDepth" type="i" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="revision" type="u" direction="out"/>
      <arg name="layout" type="(ia{{sv}}av)" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="propertyNames" type="as" direction="in"/>
      <arg name="properties" type="a(ia{{sv}})" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg name="id" type="i" direction="in"/>
      <arg name="name" type="s" direction="in"/>
      <arg name="value" type="v" direction="out"/>
    </method>
    <method name="Event">
      <arg name="id" type="i" direction="in"/>
      <arg name="eventId" type="s" direction="in"/>
      <arg name="data" type="v" direction="in"/>
      <arg name="timestamp" type="u" direction="in"/>
    </method>
    <method name="EventGroup">
      <arg name="events" type="a(isvu)" direction="in"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <method name="AboutToShow">
      <arg name="id" type="i" direction="in"/>
      <arg name="needUpdate" type="b" direction="out"/>
    </method>
    <method name="AboutToShowGroup">
      <arg name="ids" type="ai" direction="in"/>
      <arg name="updatesNeeded" type="ai" direction="out"/>
      <arg name="idErrors" type="ai" direction="out"/>
    </method>
    <signal name="LayoutUpdated">
      <arg name="revision" type="u"/>
      <arg name="parent" type="i"/>
    </signal>
    <property name="Version" type="u" access="read"/>
    <property name="TextDirection" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconThemePath" type="as" access="read"/>
  </interface>
</node>
"""


def compute_tray_state(
    update_count: int,
    security_count: int,
    reboot_required: bool,
) -> dict[str, str]:
    """Compute StatusNotifierItem status, icon name, and tooltip text."""
    updates = max(0, int(update_count))
    security = max(0, int(security_count))
    reboot = bool(reboot_required)

    parts: list[str] = []
    if updates > 0:
        word = "update" if updates == 1 else "updates"
        segment = f"{updates} {word} available"
        if security > 0:
            segment += f" ({security} security)"
        parts.append(segment)
    elif security > 0:
        word = "update" if security == 1 else "updates"
        parts.append(f"{security} security {word} available")

    if reboot:
        parts.append("Reboot required")

    if not parts:
        return {
            "status": "Passive",
            "icon_name": "ulum",
            "tooltip": "ULUM — Up to date",
        }

    if security > 0:
        status = "NeedsAttention"
        icon_name = "software-update-urgent"
    elif reboot:
        status = "NeedsAttention"
        icon_name = "system-reboot"
    else:
        status = "Active"
        icon_name = "software-update-available"

    return {
        "status": status,
        "icon_name": icon_name,
        "tooltip": f"ULUM — {' • '.join(parts)}",
    }


def build_tray_menu(
    state: dict[str, Any],
    *,
    update_count: Optional[int] = None,
    security_count: Optional[int] = None,
    reboot_required: Optional[bool] = None,
) -> list[dict[str, Any]]:
    """Build pure-Python DBusMenu item definitions matching the current tray state."""
    del update_count  # Reserved for callers passing the full count tuple.
    tooltip = str(state.get("tooltip", ""))

    if security_count is None:
        match = _SECURITY_TOOLTIP_RE.search(tooltip)
        has_security = bool(match and int(match.group(1)) > 0)
    else:
        has_security = max(0, int(security_count)) > 0

    if reboot_required is None:
        needs_reboot = "reboot required" in tooltip.lower()
    else:
        needs_reboot = bool(reboot_required)

    return [
        {
            "id": MENU_ID_CHECK_NOW,
            "label": "Check Now",
            "type": "standard",
            "enabled": True,
            "visible": True,
        },
        {
            "id": MENU_ID_INSTALL_SECURITY,
            "label": "Install Security Updates",
            "type": "standard",
            "enabled": has_security,
            "visible": True,
        },
        {
            "id": MENU_ID_OPEN_ULUM,
            "label": "Open ULUM",
            "type": "standard",
            "enabled": True,
            "visible": True,
        },
        {
            "id": MENU_ID_SEPARATOR_1,
            "label": "",
            "type": "separator",
            "enabled": False,
            "visible": True,
        },
        {
            "id": MENU_ID_REBOOT_REQUIRED,
            "label": "Reboot Required",
            "type": "standard",
            "enabled": needs_reboot,
            "visible": needs_reboot,
        },
        {
            "id": MENU_ID_SEPARATOR_2,
            "label": "",
            "type": "separator",
            "enabled": False,
            "visible": True,
        },
        {
            "id": MENU_ID_QUIT,
            "label": "Quit",
            "type": "standard",
            "enabled": True,
            "visible": True,
        },
    ]


def dispatch_menu_action(
    menu_id: int,
    *,
    popen: Callable[..., Any] = subprocess.Popen,
    on_quit: Optional[Callable[[], None]] = None,
    on_check: Optional[Callable[[], None]] = None,
) -> bool:
    """Execute a tray menu action using fixed argv lists (never shell=True)."""
    if menu_id == MENU_ID_QUIT:
        if on_quit is not None:
            on_quit()
        return True

    if menu_id == MENU_ID_CHECK_NOW and on_check is not None:
        on_check()
        return True

    argv = MENU_COMMANDS.get(menu_id)
    if argv is None:
        return False

    try:
        popen(list(argv), shell=False, start_new_session=True)
    except OSError as exc:
        logger.warning("Failed to launch tray action %s: %s", argv[0], exc)
        return False
    return True


def _item_to_dbus_props(glib: Any, item: dict[str, Any]) -> dict[str, Any]:
    if item.get("type") == "separator":
        return {
            "type": glib.Variant("s", "separator"),
            "visible": glib.Variant("b", bool(item.get("visible", True))),
        }
    return {
        "label": glib.Variant("s", str(item["label"])),
        "enabled": glib.Variant("b", bool(item.get("enabled", True))),
        "visible": glib.Variant("b", bool(item.get("visible", True))),
    }


def build_dbusmenu_layout_variant(
    glib: Any,
    revision: int,
    items: list[dict[str, Any]],
    *,
    parent_id: int = MENU_ID_ROOT,
    recursion_depth: int = -1,
) -> Any:
    """Encode menu items into a com.canonical.dbusmenu GetLayout GLib.Variant."""
    if parent_id == MENU_ID_ROOT:
        children = (
            []
            if recursion_depth == 0
            else [
                glib.Variant(
                    "(ia{sv}av)",
                    (item["id"], _item_to_dbus_props(glib, item), []),
                )
                for item in items
            ]
        )
        root = (
            MENU_ID_ROOT,
            {"children-display": glib.Variant("s", "submenu")},
            children,
        )
    else:
        match = next((item for item in items if item["id"] == parent_id), None)
        props = _item_to_dbus_props(glib, match) if match is not None else {}
        root = (parent_id, props, [])
    return glib.Variant("(u(ia{sv}av))", (max(0, int(revision)), root))


def _import_gio() -> tuple[Any, Any]:
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    return Gio, GLib


def _load_tray_counts() -> tuple[int, int, bool]:
    """Read cached pending updates and reboot flag without blocking or failing."""
    update_count = 0
    security_count = 0
    reboot_required = False

    try:
        from ulum.core.models import is_security_only
        from ulum.db.database import init_db
        from ulum.db.repository import Repository

        conn = init_db()
        try:
            updates = Repository(conn).get_updates()
            update_count = len(updates)
            security_count = sum(
                1 for row in updates if is_security_only(str(row.get("urgency", "Unknown")))
            )
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("Could not load cached update counts for tray: %s", exc)

    try:
        from ulum.core.backend import detect_backend

        reboot_required = bool(detect_backend().get_reboot_status().get("required"))
    except Exception as exc:
        logger.debug("Could not detect reboot status for tray: %s", exc)

    return update_count, security_count, reboot_required


class _StatusNotifierTray:
    """Minimal pure-Gio.DBus StatusNotifierItem + DBusMenu host."""

    def __init__(self, gio: Any, glib: Any, connection: Any, loop: Any) -> None:
        self._gio = gio
        self._glib = glib
        self._conn = connection
        self._loop = loop
        self._revision = 1
        self._update_count, self._security_count, self._reboot_required = _load_tray_counts()
        self._state = compute_tray_state(
            self._update_count, self._security_count, self._reboot_required
        )
        self._menu_items = build_tray_menu(
            self._state,
            update_count=self._update_count,
            security_count=self._security_count,
            reboot_required=self._reboot_required,
        )

    def refresh(self) -> bool:
        """Reload counts and emit SNI/DBusMenu signals if state changed."""
        new_counts = _load_tray_counts()
        new_state = compute_tray_state(*new_counts)
        if new_state == self._state and new_counts == (
            self._update_count,
            self._security_count,
            self._reboot_required,
        ):
            return True

        old_status = self._state["status"]
        old_icon = self._state["icon_name"]
        old_tooltip = self._state["tooltip"]

        self._update_count, self._security_count, self._reboot_required = new_counts
        self._state = new_state
        self._menu_items = build_tray_menu(
            self._state,
            update_count=self._update_count,
            security_count=self._security_count,
            reboot_required=self._reboot_required,
        )
        self._revision += 1

        if self._state["icon_name"] != old_icon:
            self._emit(SNI_OBJECT_PATH, SNI_IFACE, "NewIcon", None)
        if self._state["tooltip"] != old_tooltip:
            self._emit(SNI_OBJECT_PATH, SNI_IFACE, "NewToolTip", None)
        if self._state["status"] != old_status:
            self._emit(
                SNI_OBJECT_PATH,
                SNI_IFACE,
                "NewStatus",
                self._glib.Variant("(s)", (self._state["status"],)),
            )
        self._emit(
            DBUSMENU_OBJECT_PATH,
            DBUSMENU_IFACE,
            "LayoutUpdated",
            self._glib.Variant("(ui)", (self._revision, MENU_ID_ROOT)),
        )
        return True

    def _emit(self, path: str, iface: str, signal_name: str, params: Any) -> None:
        try:
            self._conn.emit_signal(None, path, iface, signal_name, params)
        except Exception as exc:
            logger.debug("Failed to emit %s.%s: %s", iface, signal_name, exc)

    def _dispatch(self, menu_id: int) -> None:
        item = next((entry for entry in self._menu_items if entry["id"] == menu_id), None)
        if item is None or not item.get("enabled", False):
            return
        dispatch_menu_action(menu_id, on_quit=self._loop.quit)
        if menu_id == MENU_ID_CHECK_NOW:
            self._glib.timeout_add_seconds(5, self._one_shot_refresh)

    def _one_shot_refresh(self) -> bool:
        self.refresh()
        return False

    def handle_sni_method(
        self,
        _conn: Any,
        _sender: str,
        _path: str,
        _iface: str,
        method_name: str,
        _params: Any,
        invocation: Any,
    ) -> None:
        if method_name == "Activate":
            dispatch_menu_action(MENU_ID_OPEN_ULUM)
        invocation.return_value(None)

    def get_sni_property(
        self,
        _conn: Any,
        _sender: str,
        _path: str,
        _iface: str,
        prop_name: str,
    ) -> Any:
        props = {
            "Category": self._glib.Variant("s", "SystemServices"),
            "Id": self._glib.Variant("s", "ulum-tray"),
            "Title": self._glib.Variant("s", "ULUM"),
            "Status": self._glib.Variant("s", self._state["status"]),
            "IconName": self._glib.Variant("s", self._state["icon_name"]),
            "AttentionIconName": self._glib.Variant("s", "software-update-urgent"),
            "ToolTip": self._glib.Variant(
                "(sa(iiay)ss)",
                (self._state["icon_name"], [], "ULUM", self._state["tooltip"]),
            ),
            "ItemIsMenu": self._glib.Variant("b", False),
            "Menu": self._glib.Variant("o", DBUSMENU_OBJECT_PATH),
        }
        return props.get(prop_name)

    def handle_menu_method(
        self,
        _conn: Any,
        _sender: str,
        _path: str,
        _iface: str,
        method_name: str,
        params: Any,
        invocation: Any,
    ) -> None:
        if method_name == "GetLayout":
            parent_id, depth, _prop_names = params.unpack()
            variant = build_dbusmenu_layout_variant(
                self._glib,
                self._revision,
                self._menu_items,
                parent_id=parent_id,
                recursion_depth=depth,
            )
            invocation.return_value(variant)
            return

        if method_name == "GetGroupProperties":
            ids, _prop_names = params.unpack()
            wanted = set(ids) if ids else None
            entries = [
                (item["id"], _item_to_dbus_props(self._glib, item))
                for item in self._menu_items
                if wanted is None or item["id"] in wanted
            ]
            invocation.return_value(self._glib.Variant("(a(ia{sv}))", (entries,)))
            return

        if method_name == "GetProperty":
            item_id, prop_name = params.unpack()
            match = next((item for item in self._menu_items if item["id"] == item_id), None)
            props = _item_to_dbus_props(self._glib, match) if match is not None else {}
            if prop_name not in props:
                invocation.return_dbus_error(
                    "org.freedesktop.DBus.Error.InvalidArgs",
                    f"Property {prop_name!r} not found on menu item {item_id}",
                )
                return
            invocation.return_value(self._glib.Variant("(v)", (props[prop_name],)))
            return

        if method_name == "Event":
            item_id, event_id, _data, _ts = params.unpack()
            if event_id == "clicked":
                self._dispatch(int(item_id))
            invocation.return_value(None)
            return

        if method_name == "EventGroup":
            events = params.unpack()[0]
            for item_id, event_id, _data, _ts in events:
                if event_id == "clicked":
                    self._dispatch(int(item_id))
            invocation.return_value(self._glib.Variant("(ai)", ([],)))
            return

        if method_name == "AboutToShow":
            self.refresh()
            invocation.return_value(self._glib.Variant("(b)", (True,)))
            return

        if method_name == "AboutToShowGroup":
            self.refresh()
            invocation.return_value(self._glib.Variant("(aiai)", ([], [])))
            return

        invocation.return_dbus_error(
            "org.freedesktop.DBus.Error.UnknownMethod",
            f"Unknown DBusMenu method: {method_name}",
        )

    def get_menu_property(
        self,
        _conn: Any,
        _sender: str,
        _path: str,
        _iface: str,
        prop_name: str,
    ) -> Any:
        props = {
            "Version": self._glib.Variant("u", 3),
            "TextDirection": self._glib.Variant("s", "ltr"),
            "Status": self._glib.Variant("s", "normal"),
            "IconThemePath": self._glib.Variant("as", []),
        }
        return props.get(prop_name)


def run_tray() -> int:
    """Start the StatusNotifierItem system tray, degrading gracefully if unavailable."""
    try:
        gio, glib = _import_gio()
    except (ImportError, ValueError) as exc:
        logger.info("PyGObject Gio is unavailable; exiting ulum-tray gracefully (%s).", exc)
        return 0

    try:
        connection = gio.bus_get_sync(gio.BusType.SESSION, None)
    except (glib.Error, OSError) as exc:
        logger.info("Session D-Bus is unavailable; exiting ulum-tray gracefully (%s).", exc)
        return 0

    try:
        has_owner_variant = connection.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            glib.Variant("(s)", (SNI_WATCHER_BUS,)),
            glib.VariantType.new("(b)"),
            gio.DBusCallFlags.NONE,
            -1,
            None,
        )
        has_owner = bool(has_owner_variant.unpack()[0]) if has_owner_variant is not None else False
    except (glib.Error, OSError) as exc:
        logger.info(
            "Unable to query %s on session D-Bus; exiting ulum-tray gracefully (%s).",
            SNI_WATCHER_BUS,
            exc,
        )
        return 0

    if not has_owner:
        logger.info(
            "%s D-Bus service is unavailable on this desktop session; "
            "exiting ulum-tray gracefully.",
            SNI_WATCHER_BUS,
        )
        return 0

    loop = glib.MainLoop()
    tray = _StatusNotifierTray(gio, glib, connection, loop)
    bus_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"

    owner_id = 0
    sni_reg_id = 0
    menu_reg_id = 0
    timer_id = 0

    try:
        sni_node = gio.DBusNodeInfo.new_for_xml(_SNI_INTROSPECTION_XML)
        menu_node = gio.DBusNodeInfo.new_for_xml(_DBUSMENU_INTROSPECTION_XML)

        sni_reg_id = connection.register_object(
            SNI_OBJECT_PATH,
            sni_node.interfaces[0],
            tray.handle_sni_method,
            tray.get_sni_property,
            None,
        )
        menu_reg_id = connection.register_object(
            DBUSMENU_OBJECT_PATH,
            menu_node.interfaces[0],
            tray.handle_menu_method,
            tray.get_menu_property,
            None,
        )
        owner_id = gio.bus_own_name_on_connection(
            connection,
            bus_name,
            gio.BusNameOwnerFlags.NONE,
            None,
            None,
        )
        connection.call_sync(
            SNI_WATCHER_BUS,
            SNI_WATCHER_PATH,
            SNI_WATCHER_IFACE,
            "RegisterStatusNotifierItem",
            glib.Variant("(s)", (bus_name,)),
            None,
            gio.DBusCallFlags.NONE,
            -1,
            None,
        )
        timer_id = glib.timeout_add_seconds(REFRESH_INTERVAL_SECONDS, tray.refresh)
        loop.run()
    except KeyboardInterrupt:
        logger.info("ulum-tray interrupted; exiting cleanly.")
    except (glib.Error, OSError) as exc:
        logger.info(
            "Could not register with %s; exiting ulum-tray gracefully (%s).",
            SNI_WATCHER_BUS,
            exc,
        )
    finally:
        if timer_id:
            glib.source_remove(timer_id)
        if owner_id:
            gio.bus_unown_name(owner_id)
        if sni_reg_id:
            connection.unregister_object(sni_reg_id)
        if menu_reg_id:
            connection.unregister_object(menu_reg_id)

    return 0
