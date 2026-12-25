"""Unit tests for v1.0.0 pure Gio.DBus StatusNotifierItem tray (ulum-tray)."""
from __future__ import annotations

import logging
import subprocess
import tomllib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_compute_tray_state_idle():
    from ulum.gui.tray import compute_tray_state

    state = compute_tray_state(0, 0, False)
    assert set(state.keys()) == {"status", "icon_name", "tooltip"}
    assert state["status"] == "Passive"
    assert state["icon_name"] == "ulum"
    assert "up to date" in state["tooltip"].lower()


def test_compute_tray_state_updates():
    from ulum.gui.tray import compute_tray_state

    state_plural = compute_tray_state(3, 0, False)
    assert state_plural["status"] == "Active"
    assert state_plural["icon_name"] == "software-update-available"
    assert "3 updates available" in state_plural["tooltip"]

    state_single = compute_tray_state(1, 0, False)
    assert state_single["status"] == "Active"
    assert "1 update available" in state_single["tooltip"]


def test_compute_tray_state_security():
    from ulum.gui.tray import compute_tray_state

    state = compute_tray_state(3, 1, False)
    assert state["status"] == "NeedsAttention"
    assert "urgent" in state["icon_name"]
    assert "3 updates available" in state["tooltip"]
    assert "1 security" in state["tooltip"]

    state_sec_only = compute_tray_state(0, 2, False)
    assert state_sec_only["status"] == "NeedsAttention"
    assert "urgent" in state_sec_only["icon_name"]
    assert "2 security" in state_sec_only["tooltip"]


def test_compute_tray_state_reboot():
    from ulum.gui.tray import compute_tray_state

    state = compute_tray_state(0, 0, True)
    assert state["status"] == "NeedsAttention"
    assert "reboot" in state["icon_name"]
    assert "reboot required" in state["tooltip"].lower()

    state_with_updates = compute_tray_state(3, 0, True)
    assert state_with_updates["status"] == "NeedsAttention"
    assert "reboot" in state_with_updates["icon_name"]
    assert "3 updates available" in state_with_updates["tooltip"]
    assert "reboot required" in state_with_updates["tooltip"].lower()


def test_compute_tray_state_combined_and_clamping():
    from ulum.gui.tray import compute_tray_state

    combined = compute_tray_state(5, 2, True)
    assert combined["status"] == "NeedsAttention"
    assert "urgent" in combined["icon_name"]
    assert "5 updates available" in combined["tooltip"]
    assert "2 security" in combined["tooltip"]
    assert "reboot required" in combined["tooltip"].lower()

    assert compute_tray_state(-3, -1, False) == compute_tray_state(0, 0, False)


def _items_by_label(items: list[dict]) -> dict[str, dict]:
    return {item["label"]: item for item in items if item.get("type") != "separator"}


def test_build_tray_menu_items_and_states():
    from ulum.gui.tray import build_tray_menu, compute_tray_state

    expected_labels = {
        "Check Now",
        "Install Security Updates",
        "Open ULUM",
        "Reboot Required",
        "Quit",
    }

    idle_items = build_tray_menu(
        compute_tray_state(0, 0, False),
        update_count=0,
        security_count=0,
        reboot_required=False,
    )
    assert len({item["id"] for item in idle_items}) == len(idle_items)
    idle_map = _items_by_label(idle_items)
    assert expected_labels.issubset(idle_map.keys())
    assert idle_map["Check Now"]["enabled"] is True
    assert idle_map["Open ULUM"]["enabled"] is True
    assert idle_map["Quit"]["enabled"] is True
    assert idle_map["Install Security Updates"]["enabled"] is False
    assert idle_map["Reboot Required"]["visible"] is False
    assert idle_map["Reboot Required"]["enabled"] is False

    sec_items = build_tray_menu(
        compute_tray_state(3, 1, False),
        update_count=3,
        security_count=1,
        reboot_required=False,
    )
    sec_map = _items_by_label(sec_items)
    assert sec_map["Install Security Updates"]["enabled"] is True
    assert sec_map["Reboot Required"]["visible"] is False
    assert sec_map["Reboot Required"]["enabled"] is False

    reboot_items = build_tray_menu(
        compute_tray_state(0, 0, True),
        update_count=0,
        security_count=0,
        reboot_required=True,
    )
    reboot_map = _items_by_label(reboot_items)
    assert reboot_map["Install Security Updates"]["enabled"] is False
    assert reboot_map["Reboot Required"]["visible"] is True
    assert reboot_map["Reboot Required"]["enabled"] is True

    inferred_map = _items_by_label(build_tray_menu(compute_tray_state(5, 2, True)))
    assert inferred_map["Install Security Updates"]["enabled"] is True
    assert inferred_map["Reboot Required"]["visible"] is True
    assert inferred_map["Reboot Required"]["enabled"] is True


def test_dispatch_menu_action_uses_safe_argv_and_ignores_unknown():
    from ulum.gui.tray import (
        MENU_ID_CHECK_NOW,
        MENU_ID_INSTALL_SECURITY,
        MENU_ID_OPEN_ULUM,
        MENU_ID_QUIT,
        MENU_ID_REBOOT_REQUIRED,
        MENU_ID_SEPARATOR_1,
        dispatch_menu_action,
    )

    mock_popen = MagicMock()
    on_quit = MagicMock()

    on_process = MagicMock()

    assert dispatch_menu_action(MENU_ID_CHECK_NOW, popen=mock_popen, on_quit=on_quit, on_process=on_process) is True
    assert mock_popen.call_args.args == (["ulum", "background-run"],)
    assert mock_popen.call_args.kwargs.get("shell") is False
    assert mock_popen.call_args.kwargs.get("start_new_session") is True
    assert mock_popen.call_args.kwargs.get("stdin") is subprocess.DEVNULL
    assert mock_popen.call_args.kwargs.get("stdout") is subprocess.DEVNULL
    assert mock_popen.call_args.kwargs.get("stderr") is subprocess.DEVNULL
    on_process.assert_called_with(mock_popen.return_value, MENU_ID_CHECK_NOW)

    assert dispatch_menu_action(MENU_ID_INSTALL_SECURITY, popen=mock_popen, on_quit=on_quit) is True
    assert mock_popen.call_args.args == (["ulum-gui"],)
    assert "--yes" not in mock_popen.call_args.args[0]
    assert mock_popen.call_args.kwargs.get("shell") is False

    assert dispatch_menu_action(MENU_ID_OPEN_ULUM, popen=mock_popen, on_quit=on_quit) is True
    assert mock_popen.call_args.args == (["ulum-gui"],)
    assert mock_popen.call_args.kwargs.get("shell") is False

    assert dispatch_menu_action(MENU_ID_REBOOT_REQUIRED, popen=mock_popen, on_quit=on_quit) is True
    assert mock_popen.call_args.args == (["ulum-gui"],)
    assert mock_popen.call_args.kwargs.get("shell") is False

    mock_popen.reset_mock()
    assert dispatch_menu_action(MENU_ID_QUIT, popen=mock_popen, on_quit=on_quit) is True
    on_quit.assert_called_once()
    mock_popen.assert_not_called()

    on_quit.reset_mock()
    for bad_id in (-1, 0, MENU_ID_SEPARATOR_1, 999):
        assert dispatch_menu_action(bad_id, popen=mock_popen, on_quit=on_quit) is False
    mock_popen.assert_not_called()
    on_quit.assert_not_called()

    on_check = MagicMock()
    assert dispatch_menu_action(
        MENU_ID_CHECK_NOW,
        popen=mock_popen,
        on_quit=on_quit,
        on_check=on_check,
    ) is True
    on_check.assert_called_once()
    mock_popen.assert_not_called()

    failing_popen = MagicMock(side_effect=OSError("ulum not found"))
    assert dispatch_menu_action(MENU_ID_OPEN_ULUM, popen=failing_popen) is False


def test_run_tray_degrades_gracefully_when_session_bus_errors(caplog):
    from gi.repository import GLib
    from ulum.gui import tray

    fake_gio = MagicMock()
    fake_gio.BusType.SESSION = object()
    fake_gio.bus_get_sync.side_effect = GLib.Error("Cannot spawn a message bus")

    with (
        patch.object(tray, "_import_gio", return_value=(fake_gio, GLib)),
        caplog.at_level(logging.INFO, logger="ulum.tray"),
    ):
        assert tray.run_tray() == 0
    assert any("d-bus" in rec.message.lower() for rec in caplog.records)


def test_run_tray_degrades_gracefully_when_watcher_missing(caplog):
    from gi.repository import GLib
    from ulum.gui import tray

    fake_conn = MagicMock()
    fake_conn.call_sync.return_value = GLib.Variant("(b)", (False,))
    fake_gio = MagicMock()
    fake_gio.BusType.SESSION = object()
    fake_gio.bus_get_sync.return_value = fake_conn
    fake_gio.DBusCallFlags.NONE = 0

    with (
        patch.object(tray, "_import_gio", return_value=(fake_gio, GLib)),
        caplog.at_level(logging.INFO, logger="ulum.tray"),
    ):
        assert tray.run_tray() == 0
    assert any("statusnotifierwatcher" in rec.message.lower() for rec in caplog.records)
    fake_conn.register_object.assert_not_called()


def test_run_tray_degrades_gracefully_when_register_fails(caplog):
    from gi.repository import GLib
    from ulum.gui import tray

    fake_conn = MagicMock()
    calls: list[str] = []

    def _call_sync(_bus, _path, _iface, method, params, _reply, _flags, _timeout, _cancellable):
        calls.append(method)
        if method == "NameHasOwner":
            bus = params.unpack()[0] if params is not None else ""
            return GLib.Variant("(b)", (bus == tray.SNI_WATCHER_BUS,))
        if method == "RegisterStatusNotifierItem":
            raise GLib.Error("ServiceUnknown: watcher vanished")
        return None

    fake_conn.call_sync.side_effect = _call_sync
    fake_conn.register_object.side_effect = [10, 11]

    fake_gio = MagicMock()
    fake_gio.BusType.SESSION = object()
    fake_gio.bus_get_sync.return_value = fake_conn
    fake_gio.DBusCallFlags.NONE = 0
    fake_gio.BusNameOwnerFlags.NONE = 0

    def _own_name(conn, name, _flags, on_acquired, _on_lost):
        if name == tray.TRAY_SINGLETON_BUS:
            return 41
        # RegisterStatusNotifierItem must NOT be called before name acquisition.
        assert "RegisterStatusNotifierItem" not in calls
        on_acquired(conn, name)
        return 42

    fake_gio.bus_own_name_on_connection.side_effect = _own_name

    with (
        patch.object(tray, "_import_gio", return_value=(fake_gio, GLib)),
        patch.object(tray, "_load_tray_counts", return_value=(1, 0, False)),
        caplog.at_level(logging.INFO, logger="ulum.tray"),
    ):
        assert tray.run_tray() == 0

    assert "RegisterStatusNotifierItem" in calls
    assert any("statusnotifierwatcher" in rec.message.lower() for rec in caplog.records)
    assert fake_conn.unregister_object.call_count == 2
    assert {c.args[0] for c in fake_gio.bus_unown_name.call_args_list} == {41, 42}


def test_run_tray_exits_cleanly_on_name_lost(caplog):
    from gi.repository import GLib
    from ulum.gui import tray

    fake_conn = MagicMock()
    fake_conn.call_sync.side_effect = lambda _b, _p, _i, m, params, *_a: GLib.Variant(
        "(b)", (bool(params is not None and params.unpack()[0] == tray.SNI_WATCHER_BUS),)
    ) if m == "NameHasOwner" else None
    fake_conn.register_object.side_effect = [10, 11]

    fake_gio = MagicMock()
    fake_gio.BusType.SESSION = object()
    fake_gio.bus_get_sync.return_value = fake_conn
    fake_gio.DBusCallFlags.NONE = 0
    fake_gio.BusNameOwnerFlags.NONE = 0

    def _own_name(conn, name, _flags, _on_acquired, on_lost):
        if name == tray.TRAY_SINGLETON_BUS:
            return 98
        on_lost(conn, name)
        return 99

    fake_gio.bus_own_name_on_connection.side_effect = _own_name

    with (
        patch.object(tray, "_import_gio", return_value=(fake_gio, GLib)),
        caplog.at_level(logging.INFO, logger="ulum.tray"),
    ):
        assert tray.run_tray() == 0

    assert all(
        call.args[3] != "RegisterStatusNotifierItem"
        for call in fake_conn.call_sync.call_args_list
    )
    assert any("lost d-bus name" in rec.message.lower() for rec in caplog.records)
    assert fake_conn.unregister_object.call_count == 2
    assert {c.args[0] for c in fake_gio.bus_unown_name.call_args_list} == {98, 99}


def test_attention_icon_name_tracks_reboot_and_emits_signal():
    from gi.repository import Gio, GLib
    from ulum.gui.tray import SNI_IFACE, SNI_OBJECT_PATH, _StatusNotifierTray

    fake_conn = MagicMock()
    fake_loop = MagicMock()
    t = _StatusNotifierTray(Gio, GLib, fake_conn, fake_loop)

    assert t.get_sni_property(fake_conn, "", SNI_OBJECT_PATH, SNI_IFACE, "AttentionIconName").unpack() == ""

    t._apply_counts((0, 0, True))
    assert t.get_sni_property(fake_conn, "", SNI_OBJECT_PATH, SNI_IFACE, "AttentionIconName").unpack() == "system-reboot"
    emitted = [c.args[3] for c in fake_conn.emit_signal.call_args_list]
    assert "NewAttentionIcon" in emitted

    fake_conn.emit_signal.reset_mock()
    t._apply_counts((3, 1, False))
    assert t.get_sni_property(fake_conn, "", SNI_OBJECT_PATH, SNI_IFACE, "AttentionIconName").unpack() == "software-update-urgent"
    emitted = [c.args[3] for c in fake_conn.emit_signal.call_args_list]
    assert "NewAttentionIcon" in emitted

    fake_conn.emit_signal.reset_mock()
    t._apply_counts((3, 0, False))
    assert t.get_sni_property(fake_conn, "", SNI_OBJECT_PATH, SNI_IFACE, "AttentionIconName").unpack() == ""
    emitted = [c.args[3] for c in fake_conn.emit_signal.call_args_list]
    assert "NewAttentionIcon" in emitted


def test_child_watch_reaps_process_and_refreshes_on_exit():
    import os
    from gi.repository import Gio, GLib
    from ulum.gui.tray import (
        MENU_ID_CHECK_NOW,
        MENU_ID_INSTALL_SECURITY,
        MENU_ID_OPEN_ULUM,
        _StatusNotifierTray,
    )

    fake_glib = MagicMock()
    fake_glib.PRIORITY_DEFAULT = GLib.PRIORITY_DEFAULT
    fake_glib.Variant = GLib.Variant
    fake_glib.child_watch_add.return_value = 77

    t = _StatusNotifierTray(Gio, fake_glib, MagicMock(), MagicMock())
    proc = MagicMock(pid=12345, returncode=None)

    with patch.object(t, "refresh_async") as mock_refresh:
        t._on_process(proc, MENU_ID_CHECK_NOW)
        fake_glib.child_watch_add.assert_called_once_with(
            GLib.PRIORITY_DEFAULT, 12345, t._on_child_exit, MENU_ID_CHECK_NOW
        )
        t._on_child_exit(12345, os.W_EXITCODE(0, 0) if hasattr(os, "W_EXITCODE") else 0, MENU_ID_CHECK_NOW)
        assert proc.returncode == 0
        assert 12345 not in t._children
        assert 12345 not in t._child_watches
        mock_refresh.assert_called_once()

        mock_refresh.reset_mock()
        proc2 = MagicMock(pid=12346, returncode=None)
        t._on_process(proc2, MENU_ID_INSTALL_SECURITY)
        t._on_child_exit(12346, 0, MENU_ID_INSTALL_SECURITY)
        mock_refresh.assert_called_once()

        mock_refresh.reset_mock()
        proc3 = MagicMock(pid=12347, returncode=None)
        t._on_process(proc3, MENU_ID_OPEN_ULUM)
        t._on_child_exit(12347, 0, MENU_ID_OPEN_ULUM)
        mock_refresh.assert_not_called()

        # close() removes any remaining active child watches.
        proc4 = MagicMock(pid=12348, returncode=None)
        t._on_process(proc4, MENU_ID_OPEN_ULUM)
        t.close()
        fake_glib.source_remove.assert_called_once_with(77)


def test_about_to_show_refreshes_async_and_deduplicates(caplog):
    import threading
    from gi.repository import Gio, GLib
    from ulum.gui import tray

    started = threading.Event()
    release = threading.Event()
    done = threading.Event()
    calls = 0

    def _slow_load():
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=2)
        return (4, 1, False)

    idle_callbacks: list[tuple] = []
    fake_glib = MagicMock()
    fake_glib.Variant = GLib.Variant

    def _idle_add(fn, *args):
        idle_callbacks.append((fn, args))
        done.set()
        return 1

    fake_glib.idle_add.side_effect = _idle_add
    t = tray._StatusNotifierTray(Gio, fake_glib, MagicMock(), MagicMock())
    invocation = MagicMock()

    with patch.object(tray, "_load_tray_counts", side_effect=_slow_load):
        t.handle_menu_method(None, "", tray.DBUSMENU_OBJECT_PATH, tray.DBUSMENU_IFACE, "AboutToShow", GLib.Variant("(i)", (0,)), invocation)
        invocation.return_value.assert_called_once()
        assert started.wait(timeout=1)

        # Concurrent call while in-flight must deduplicate without spawning a second worker.
        invocation2 = MagicMock()
        t.handle_menu_method(None, "", tray.DBUSMENU_OBJECT_PATH, tray.DBUSMENU_IFACE, "AboutToShowGroup", GLib.Variant("(ai)", ([0],)), invocation2)
        invocation2.return_value.assert_called_once()

        release.set()
        assert done.wait(timeout=1)

    assert calls == 1
    assert len(idle_callbacks) == 1
    fn, args = idle_callbacks[0]
    fn(*args)
    assert t._state == tray.compute_tray_state(4, 1, False)

    with (
        patch.object(tray, "_load_tray_counts", side_effect=RuntimeError("boom")),
        caplog.at_level(logging.ERROR, logger="ulum.tray"),
    ):
        err_done = threading.Event()
        t._refresh_worker()
        err_done.set()
        assert err_done.is_set()
    assert any("background tray refresh failed" in rec.message.lower() for rec in caplog.records)


def test_dbus_callbacks_handle_unknowns_and_exceptions():
    from gi.repository import Gio, GLib
    from ulum.gui.tray import (
        DBUSMENU_IFACE,
        DBUSMENU_OBJECT_PATH,
        SNI_IFACE,
        SNI_OBJECT_PATH,
        _StatusNotifierTray,
    )

    t = _StatusNotifierTray(Gio, GLib, MagicMock(), MagicMock())

    # Unknown SNI method returns UnknownMethod.
    inv_unknown = MagicMock()
    t.handle_sni_method(None, "", SNI_OBJECT_PATH, SNI_IFACE, "NoSuchMethod", None, inv_unknown)
    inv_unknown.return_dbus_error.assert_called_once()
    assert inv_unknown.return_dbus_error.call_args.args[0] == "org.freedesktop.DBus.Error.UnknownMethod"

    # Unexpected exception inside SNI method replies with DBus error instead of escaping.
    inv_err = MagicMock()
    with patch("ulum.gui.tray.dispatch_menu_action", side_effect=RuntimeError("sni crash")):
        t.handle_sni_method(None, "", SNI_OBJECT_PATH, SNI_IFACE, "Activate", None, inv_err)
    inv_err.return_dbus_error.assert_called_once()
    assert inv_err.return_dbus_error.call_args.args[0] == "org.freedesktop.DBus.Error.Failed"

    # Unexpected exception inside DBusMenu method replies with DBus error.
    menu_err = MagicMock()
    with patch("ulum.gui.tray.build_dbusmenu_layout_variant", side_effect=RuntimeError("menu crash")):
        t.handle_menu_method(
            None,
            "",
            DBUSMENU_OBJECT_PATH,
            DBUSMENU_IFACE,
            "GetLayout",
            GLib.Variant("(iias)", (0, -1, [])),
            menu_err,
        )
    menu_err.return_dbus_error.assert_called_once()
    assert menu_err.return_dbus_error.call_args.args[0] == "org.freedesktop.DBus.Error.Failed"

    # Unknown properties raise GLib.Error(UNKNOWN_PROPERTY), never return None.
    with pytest.raises(GLib.Error) as sni_exc:
        t.get_sni_property(None, "", SNI_OBJECT_PATH, SNI_IFACE, "BogusProp")
    assert sni_exc.value.code == int(Gio.DBusError.UNKNOWN_PROPERTY)

    with pytest.raises(GLib.Error) as menu_exc:
        t.get_menu_property(None, "", DBUSMENU_OBJECT_PATH, DBUSMENU_IFACE, "BogusProp")
    assert menu_exc.value.code == int(Gio.DBusError.UNKNOWN_PROPERTY)


def test_run_tray_degrades_gracefully_when_gi_missing(caplog):
    from ulum.gui import tray

    with (
        patch.object(tray, "_import_gio", side_effect=ImportError("No module named 'gi'")),
        caplog.at_level(logging.INFO, logger="ulum.tray"),
    ):
        assert tray.run_tray() == 0
    assert any("pygobject" in rec.message.lower() or "gio" in rec.message.lower() for rec in caplog.records)


def test_run_tray_degrades_gracefully_on_oserror(caplog):
    from gi.repository import GLib
    from ulum.gui import tray

    fake_gio = MagicMock()
    fake_gio.BusType.SESSION = object()
    fake_gio.bus_get_sync.side_effect = OSError("DBUS socket missing")

    with (
        patch.object(tray, "_import_gio", return_value=(fake_gio, GLib)),
        caplog.at_level(logging.INFO, logger="ulum.tray"),
    ):
        assert tray.run_tray() == 0


def test_build_dbusmenu_layout_variant_structure():
    from gi.repository import GLib
    from ulum.gui.tray import build_dbusmenu_layout_variant, build_tray_menu, compute_tray_state

    items = build_tray_menu(
        compute_tray_state(3, 1, True),
        update_count=3,
        security_count=1,
        reboot_required=True,
    )
    variant = build_dbusmenu_layout_variant(GLib, revision=2, items=items)
    assert variant.get_type_string() == "(u(ia{sv}av))"
    revision, root = variant.unpack()
    assert revision == 2
    root_id, root_props, children = root
    assert root_id == 0
    assert root_props["children-display"] == "submenu"
    labels = [props["label"] for _cid, props, _sub in children if "label" in props]
    assert labels == [
        "Check Now",
        "Install Security Updates",
        "Open ULUM",
        "Reboot Required",
        "Quit",
    ]


def test_packaging_and_zero_appindicator_dependency():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == "1.1.0"
    assert pyproject["project"]["scripts"]["ulum-tray"] == "ulum.gui.tray:run_tray"
    deps_text = " ".join(pyproject["project"]["dependencies"]).lower()
    assert "appindicator" not in deps_text
    assert "ayatana" not in deps_text

    build_script = (REPO_ROOT / "scripts" / "build_deb.sh").read_text(encoding="utf-8")
    assert "$PKG_DIR/usr/bin/ulum-tray" in build_script
    assert "from ulum.gui.tray import run_tray" in build_script
    assert 'chmod 0755 "$PKG_DIR/usr/bin/ulum" "$PKG_DIR/usr/bin/ulum-helper" "$PKG_DIR/usr/bin/ulum-gui" "$PKG_DIR/usr/bin/ulum-tray"' in build_script
    depends_line = next(line for line in build_script.splitlines() if line.startswith("Depends:"))
    assert "appindicator" not in depends_line.lower()
    assert "ayatana" not in depends_line.lower()

    import ast

    tray_tree = ast.parse((REPO_ROOT / "src" / "ulum" / "gui" / "tray.py").read_text(encoding="utf-8"))
    imported_names: list[str] = []
    required_versions: list[str] = []
    for node in ast.walk(tray_tree):
        if isinstance(node, ast.Import):
            imported_names.extend(alias.name.lower() for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_names.append(node.module.lower())
            imported_names.extend(alias.name.lower() for alias in node.names)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "require_version"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            required_versions.append(node.args[0].value.lower())
    assert not any("appindicator" in name or "ayatana" in name for name in imported_names)
    assert not any("appindicator" in ver or "ayatana" in ver for ver in required_versions)
