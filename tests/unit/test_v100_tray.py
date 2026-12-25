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

    assert dispatch_menu_action(MENU_ID_CHECK_NOW, popen=mock_popen, on_quit=on_quit) is True
    assert mock_popen.call_args.args == (["ulum", "check", "--refresh"],)
    assert mock_popen.call_args.kwargs.get("shell") is False

    assert dispatch_menu_action(MENU_ID_INSTALL_SECURITY, popen=mock_popen, on_quit=on_quit) is True
    assert mock_popen.call_args.args == (["ulum", "update", "--security-only", "--yes"],)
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

    def _call_sync(_bus, _path, _iface, method, _params, _reply, _flags, _timeout, _cancellable):
        if method == "NameHasOwner":
            return GLib.Variant("(b)", (True,))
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
    fake_gio.bus_own_name_on_connection.return_value = 42

    with (
        patch.object(tray, "_import_gio", return_value=(fake_gio, GLib)),
        patch.object(tray, "_load_tray_counts", return_value=(1, 0, False)),
        caplog.at_level(logging.INFO, logger="ulum.tray"),
    ):
        assert tray.run_tray() == 0

    assert any("statusnotifierwatcher" in rec.message.lower() for rec in caplog.records)
    assert fake_conn.unregister_object.call_count == 2
    fake_gio.bus_unown_name.assert_called_once_with(42)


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
    assert pyproject["project"]["version"] == "0.10.0"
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
