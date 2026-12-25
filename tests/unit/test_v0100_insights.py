"""Unit tests for v0.10.0 Task 8: Update Insights (CVE/USN links, change badges, Flatpak permissions)."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


# ---------------------------------------------------------------------------
# Security reference extraction (CVE / USN)
# ---------------------------------------------------------------------------


def test_extract_security_refs_dedup_order_and_urls():
    from ulum.gui.dialogs import extract_security_refs

    text = (
        "Security update fixing CVE-2026-1234 and USN-7012-1.\n"
        "Also addresses CVE-2025-99999 and duplicate CVE-2026-1234 / USN-7012-1."
    )
    refs = extract_security_refs(text)
    assert refs == [
        {"id": "CVE-2026-1234", "url": "https://ubuntu.com/security/CVE-2026-1234"},
        {"id": "USN-7012-1", "url": "https://ubuntu.com/security/notices/USN-7012-1"},
        {"id": "CVE-2025-99999", "url": "https://ubuntu.com/security/CVE-2025-99999"},
    ]


def test_extract_security_refs_empty_and_no_matches():
    from ulum.gui.dialogs import extract_security_refs

    assert extract_security_refs("") == []
    assert extract_security_refs("Routine bugfix release with no advisory IDs.") == []


# ---------------------------------------------------------------------------
# "What changed" badge classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pkg_id", "changelog", "expected"),
    [
        ("linux-image-6.8.0-45-generic", "Security update", ["Kernel"]),
        ("apt:linux-headers-6.8.0-45", "", ["Kernel"]),
        ("mesa-vulkan-drivers", "Fix shader crash", ["Mesa/GPU"]),
        ("apt:libgl1-mesa-dri", "", ["Mesa/GPU"]),
        ("firefox", "Fix tab crash", ["Browser"]),
        ("flatpak:org.mozilla.firefox", "", ["Browser"]),
        ("libc6", "Fix locale ABI regression", ["ABI/Runtime"]),
        ("flatpak:org.gnome.Platform//46", "Updated runtime libraries", ["ABI/Runtime"]),
        (
            "custom-meta-pkg",
            "Bumps kernel DRM module and Mesa Vulkan GPU driver; browser WebKit runtime ABI update",
            ["Kernel", "Mesa/GPU", "Browser", "ABI/Runtime"],
        ),
        ("nano", "Minor translation updates", []),
        ("libva2", "", ["Mesa/GPU"]),
        ("microsoft-edge-stable", "", ["Browser"]),
        ("com.microsoft.Edge", "", ["Browser"]),
        ("libglib2.0-0", "Minor memory leak fix", ["ABI/Runtime"]),
        ("libglade2-0", "", []),
        ("bridge-utils", "", []),
        ("qemu-bridge-helper", "", []),
        ("ledger", "", []),
        ("libvala-0.56-0", "", []),
    ],
)
def test_classify_change_badges(pkg_id, changelog, expected):
    from ulum.gui.dialogs import classify_change_badges

    assert classify_change_badges(pkg_id, changelog) == expected


def test_classify_change_badges_avoids_substring_false_positives():
    from ulum.gui.dialogs import classify_change_badges

    assert "Mesa/GPU" not in classify_change_badges("libglib2.0-0", "")
    assert "Mesa/GPU" not in classify_change_badges("libvala-0.56-0", "")
    assert "Browser" not in classify_change_badges("bridge-utils", "")
    assert "Browser" not in classify_change_badges("ledger", "")
    assert classify_change_badges("mesa-vulkan-drivers", "") == ["Mesa/GPU"]
    assert classify_change_badges("libgl1-mesa-dri", "") == ["Mesa/GPU"]
    assert classify_change_badges("libva2", "") == ["Mesa/GPU"]
    assert classify_change_badges("microsoft-edge-stable", "") == ["Browser"]


def test_classify_change_badges_strips_flatpak_arch_branch():
    from ulum.gui.dialogs import classify_change_badges

    assert classify_change_badges("flatpak:org.freedesktop.Platform/x86_64/24.08", "") == ["ABI/Runtime"]
    assert classify_change_badges("flatpak:org.freedesktop.Platform//24.08", "") == ["ABI/Runtime"]
    assert classify_change_badges("flatpak:org.gnome.Platform/aarch64/47", "") == ["ABI/Runtime"]
    assert classify_change_badges("flatpak:org.mozilla.firefox/x86_64/stable", "") == ["Browser"]
    assert classify_change_badges("flatpak:org.example.App/x86_64/mesa-test", "") == []


# ---------------------------------------------------------------------------
# FlatpakAdapter.get_permissions()
# ---------------------------------------------------------------------------


def test_flatpak_get_permissions_parses_ini_and_flags_broad_grants(monkeypatch):
    from ulum.adapters.flatpak import FlatpakAdapter

    sample_ini = (
        "[Context]\n"
        "shared=network;ipc;\n"
        "sockets=x11;wayland;pulseaudio;\n"
        "devices=all;\n"
        "filesystems=xdg-download;home;host:ro;\n"
        "\n"
        "[Session Bus Policy]\n"
        "org.freedesktop.Notifications=talk\n"
        "\n"
        "[Environment]\n"
        "QT_QPA_PLATFORM=wayland\n"
    )
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    seen_cmds = []

    def fake_run_cmd(cmd, **kwargs):
        seen_cmds.append(cmd)
        return SimpleNamespace(returncode=0, stdout=sample_ini, stderr="")

    monkeypatch.setattr("ulum.adapters.flatpak.run_cmd", fake_run_cmd)

    perms = adapter.get_permissions("org.example.App", scope="system")
    assert seen_cmds == [["flatpak", "info", "--system", "--show-permissions", "org.example.App"]]
    assert perms["broad"] == ["network", "socket=x11", "devices=all", "home", "host"] or set(
        perms["broad"]
    ) == {"home", "host", "socket=x11", "network", "devices=all"}
    assert set(["home", "host", "socket=x11", "network", "devices=all"]).issubset(set(perms["broad"]))
    assert perms["sections"]["Context"]["shared"] == "network;ipc;"
    assert perms["sections"]["Session Bus Policy"]["org.freedesktop.Notifications"] == "talk"
    assert perms["sections"]["Environment"]["QT_QPA_PLATFORM"] == "wayland"


def test_flatpak_get_permissions_user_scope_and_negated_grants(monkeypatch):
    from ulum.adapters.flatpak import FlatpakAdapter

    sample_ini = (
        "[Context]\n"
        "shared=!network;ipc;\n"
        "sockets=!x11;wayland;\n"
        "devices=dri;\n"
        "filesystems=!home;!host;xdg-pictures:ro;\n"
    )
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    seen_user_cmds = []

    def fake_user_run(cmd, **kwargs):
        seen_user_cmds.append(cmd)
        return SimpleNamespace(returncode=0, stdout=sample_ini, stderr="")

    monkeypatch.setattr(adapter, "_run_user_flatpak", fake_user_run)

    perms = adapter.get_permissions("org.example.SafeApp", scope="user")
    assert seen_user_cmds == [["flatpak", "info", "--user", "--show-permissions", "org.example.SafeApp"]]
    assert perms["broad"] == []
    assert perms["sections"]["Context"]["devices"] == "dri;"


@pytest.mark.parametrize(
    "bad_id",
    ["", "   ", "-rf", "--show-permissions", "org.bad..id", "org.bad\nid", "org.bad\x00id"],
)
def test_flatpak_get_permissions_rejects_invalid_package_id(monkeypatch, bad_id):
    from ulum.adapters.flatpak import FlatpakAdapter

    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    called = []
    monkeypatch.setattr("ulum.adapters.flatpak.run_cmd", lambda *a, **kw: called.append(a))

    assert adapter.get_permissions(bad_id) == {"broad": [], "sections": {}}
    assert called == []


def test_flatpak_get_permissions_handles_missing_binary_and_errors(monkeypatch):
    from ulum.adapters.flatpak import FlatpakAdapter

    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: False)
    assert adapter.get_permissions("org.example.App") == {"broad": [], "sections": {}}

    monkeypatch.setattr(adapter, "is_available", lambda: True)
    monkeypatch.setattr(
        "ulum.adapters.flatpak.run_cmd",
        lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr="not installed"),
    )
    assert adapter.get_permissions("org.example.App") == {"broad": [], "sections": {}}

    def boom(*_a, **_kw):
        raise OSError("spawn failed")

    monkeypatch.setattr("ulum.adapters.flatpak.run_cmd", boom)
    assert adapter.get_permissions("org.example.App") == {"broad": [], "sections": {}}


# ---------------------------------------------------------------------------
# GUI dialog smoke tests
# ---------------------------------------------------------------------------


def _walk_widgets(root):
    if root is None:
        return
    yield root
    child = root.get_first_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


def test_changelog_dialog_renders_links_badges_and_escapes_markup(monkeypatch):
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk
    from ulum.gui.dialogs import show_changelog_dialog

    Adw.init()
    monkeypatch.setattr(Adw.Dialog, "present", lambda *_a, **_kw: None)
    win = Gtk.Window()
    try:
        changelog = (
            "linux-image-6.8.0 (6.8.0-45.45) noble; urgency=high\n"
            "  * Fix <unescaped> & dangerous markup in CVE-2026-1234\n"
            "  * USN-7012-1 advisory\n"
        )
        dlg = show_changelog_dialog(win, "apt:linux-image-6.8.0", changelog)
        widgets = list(_walk_widgets(dlg.get_child()))

        link_buttons = [w for w in widgets if isinstance(w, Gtk.LinkButton)]
        uris = {b.get_label(): b.get_uri() for b in link_buttons}
        assert uris == {
            "CVE-2026-1234": "https://ubuntu.com/security/CVE-2026-1234",
            "USN-7012-1": "https://ubuntu.com/security/notices/USN-7012-1",
        }

        labels = [w.get_text() for w in widgets if isinstance(w, Gtk.Label)]
        assert "Kernel" in labels

        text_views = [w for w in widgets if isinstance(w, Gtk.TextView)]
        assert text_views
        buf = text_views[0].get_buffer()
        start, end = buf.get_bounds()
        assert "<unescaped> & dangerous" in buf.get_text(start, end, True)
    finally:
        win.destroy()


def test_dependencies_dialog_adds_permissions_tab_for_flatpak(monkeypatch):
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gtk
    from ulum.gui.dialogs import show_dependencies_dialog

    Adw.init()
    monkeypatch.setattr(Adw.Dialog, "present", lambda *_a, **_kw: None)
    win = Gtk.Window()
    try:
        # Backward-compatible call without permissions
        plain_dlg = show_dependencies_dialog(win, "apt:curl", {"depends": ["libc6"]})
        assert not [w for w in _walk_widgets(plain_dlg.get_child()) if isinstance(w, Adw.ViewStack)]

        perms = {
            "broad": ["home", "socket=x11"],
            "sections": {
                "Context": {"filesystems": "home;", "sockets": "x11;"},
                "Environment": {"BAD_VAL": "<script>&value"},
            },
        }
        fp_dlg = show_dependencies_dialog(
            win,
            "flatpak:org.example.App",
            {"runtime": ["org.gnome.Platform//46"]},
            permissions=perms,
        )
        widgets = list(_walk_widgets(fp_dlg.get_child()))
        stacks = [w for w in widgets if isinstance(w, Adw.ViewStack)]
        assert stacks, "Flatpak dependencies dialog should use Adw.ViewStack with Permissions tab"
        perm_child = stacks[0].get_child_by_name("permissions")
        assert perm_child is not None
        assert stacks[0].get_page(perm_child).get_title() == "Permissions"

        action_rows = [w for w in _walk_widgets(perm_child) if isinstance(w, Adw.ActionRow)]
        assert all(not r.get_use_markup() for r in action_rows)
        subtitles = {r.get_subtitle() for r in action_rows}
        assert "<script>&value" in subtitles
    finally:
        win.destroy()


def test_window_inspect_deps_fetches_flatpak_permissions(temp_db, monkeypatch):
    from unittest.mock import patch
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw
    from ulum.core.config import UlumConfig
    from ulum.gui.models import InstalledAppItem
    from ulum.gui.window import MainWindow

    Adw.init()
    repo, _conn = temp_db
    monkeypatch.setattr("ulum.gui.window.init_db", lambda: _conn)
    monkeypatch.setattr("ulum.gui.window.Repository", lambda _c: repo)
    monkeypatch.setattr("ulum.gui.window.load_config", lambda: UlumConfig())
    with patch.object(MainWindow, "_refresh_home_async"), patch.object(
        MainWindow, "_auto_check_updates_async"
    ):
        win = MainWindow()
    try:
        fp_adapter = win.orchestrator.adapters["flatpak"]
        monkeypatch.setattr(fp_adapter, "get_dependencies", lambda pkg: {"runtime": ["org.gnome.Platform//46"]})
        perm_calls = []

        def fake_get_perms(pkg, scope="system"):
            perm_calls.append((pkg, scope))
            return {"broad": ["network"], "sections": {"Context": {"shared": "network;"}}}

        monkeypatch.setattr(fp_adapter, "get_permissions", fake_get_perms)

        shown = []
        monkeypatch.setattr(
            "ulum.gui.window.show_dependencies_dialog",
            lambda _p, qid, deps, **kw: shown.append((qid, deps, kw)),
        )
        # Run background task synchronously on test thread
        monkeypatch.setattr(win, "run_in_background", lambda task, done: done(task(), None))

        item = InstalledAppItem(
            qualified_id="flatpak:org.example.App",
            display_name="Example App",
            source="flatpak",
            source_scope="user",
            installed_version="1.0",
        )
        win.inst_store.append(item)
        win.inst_selection.set_selected(0)

        win.on_inspect_deps_clicked()
        assert perm_calls == [("org.example.App", "user")]
        assert len(shown) == 1
        assert shown[0][0] == "flatpak:org.example.App"
        assert shown[0][2]["permissions"]["broad"] == ["network"]
    finally:
        win.destroy()
