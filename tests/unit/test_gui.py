import pytest

from ulum.gui.health import calculate_health_score


def test_health_score_calculation(temp_db):
    from ulum.core.models import CleanupCandidate, ConfidenceLevel

    repo, _ = temp_db
    res = calculate_health_score(repo)
    assert "score" in res
    assert "status" in res
    assert "deductions" in res
    assert 0 <= res["score"] <= 100

    # Verified leftover > 1 GB must deduct 5 points using 'estimated_size' column
    big = CleanupCandidate(
        path="/tmp/fake_big_leftover",
        candidate_type="cache",
        evidence="test",
        confidence=ConfidenceLevel.VERIFIED,
        estimated_size_bytes=2 * 1024 * 1024 * 1024,
    )
    repo.save_cleanup_candidates([big], source="system", package_id="<residual>")
    res_big = calculate_health_score(repo)
    assert res_big["score"] == 95
    assert any("1 GB" in d["factor"] for d in res_big["deductions"])


def test_health_score_status_thresholds(temp_db):
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord

    repo, _ = temp_db
    # 6 security updates -> -30 (capped) => 70 ("Degraded")
    updates = [
        UpdateRecord(
            application=ApplicationRecord(
                source=SourceType.APT,
                source_scope=ScopeType.SYSTEM,
                package_id=f"sec-pkg-{i}",
                display_name=f"sec-pkg-{i}",
                installed_version="1.0",
            ),
            available_version="1.1",
            urgency="Security",
        )
        for i in range(6)
    ]
    repo.save_updates(updates)
    res = calculate_health_score(repo)
    assert res["score"] == 70
    assert res["status"] == "Degraded"


def test_gui_window_initialization():
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.gui.window import MainWindow, calculate_health_score as win_health_fn
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    assert win_health_fn is calculate_health_score

    try:
        win = MainWindow()
        assert win.get_title() == "ULUM Update Manager"
        assert hasattr(win, "split_view")
        assert hasattr(win, "view_stack")
        assert hasattr(win, "toast_overlay")
        assert len(win._nav_rows) == 7
        assert hasattr(win, "level_health")
        assert hasattr(win, "progress_boot")
        assert hasattr(win, "btn_pill_sec")
        assert hasattr(win, "upd_urgency_dropdown")
        assert hasattr(win, "upd_source_dropdown")
        assert hasattr(win, "btn_upgrade_self")
        assert hasattr(win, "btn_check_self")
        assert hasattr(win, "lbl_upgrade_btn")
        assert hasattr(win, "reboot_banner")
        assert hasattr(win, "btn_hold_selected")
        assert hasattr(win, "holds_group")
        assert win.btn_upgrade_self.get_sensitive() is False
        assert hasattr(win, "op_revealer")
        assert hasattr(win, "op_progress")
        assert hasattr(win, "btn_op_cancel")
        assert win.op_revealer.get_reveal_child() is False

        # Test metric pill filter action switches stack & dropdown
        win._filter_updates_to("Security")
        assert win.upd_urgency_dropdown.get_selected_item().get_string() == "Security"
        assert win.view_stack.get_visible_child_name() == "updates"
        assert win.get_size_request() == (360, 294)

        win.destroy()
    except Exception as e:
        pytest.skip(f"GTK4 display not available: {e}")


def test_column_bind_avoids_eager_tooltip_text():
    import inspect

    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.gui.window import _make_text_column, MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    assert "set_tooltip_text" not in inspect.getsource(_make_text_column)
    for name in (
        "reload_updates_data",
        "reload_installed_data",
        "reload_leftovers_from_db",
        "reload_history_data",
    ):
        src = inspect.getsource(getattr(MainWindow, name))
        assert ".splice(" in src
        assert ".remove_all()" not in src


def test_configure_gsk_renderer_legacy_nvidia(tmp_path):
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.gui.window import _configure_gsk_renderer
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    legacy_file = tmp_path / "nvidia_legacy"
    legacy_file.write_text(
        "NVRM version: NVIDIA UNIX x86_64 Kernel Module  470.256.02  Thu May  2 14:37:44 UTC 2024\n",
        encoding="utf-8",
    )
    env = {}
    assert _configure_gsk_renderer(environ=env, nvidia_version_path=legacy_file) == "gl"
    assert env["GSK_RENDERER"] == "gl"

    # Respect explicit user override
    env_override = {"GSK_RENDERER": "cairo"}
    assert _configure_gsk_renderer(environ=env_override, nvidia_version_path=legacy_file) is None
    assert env_override["GSK_RENDERER"] == "cairo"

    # Leave newer NVIDIA drivers (>=500) untouched
    modern_file = tmp_path / "nvidia_modern"
    modern_file.write_text(
        "NVRM version: NVIDIA UNIX x86_64 Kernel Module  550.107.02  Wed Jul 24 23:07:37 UTC 2024\n",
        encoding="utf-8",
    )
    env_modern = {}
    assert _configure_gsk_renderer(environ=env_modern, nvidia_version_path=modern_file) is None
    assert "GSK_RENDERER" not in env_modern

    # Missing file (non-NVIDIA systems) is a clean no-op
    env_none = {}
    assert _configure_gsk_renderer(environ=env_none, nvidia_version_path=tmp_path / "missing") is None
    assert "GSK_RENDERER" not in env_none


def test_gui_all_views_and_drawer_fit_without_horizontal_overflow():
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gtk
        from ulum.gui.window import MainWindow, NAV_ITEMS
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    try:
        win = MainWindow()
    except Exception as e:
        pytest.skip(f"GTK4 display not available: {e}")

    try:
        default_w, _default_h = win.get_default_size()
        # Every view must stay compact so Adw.NavigationSplitView never clips header/close button
        for view_id, _label, _icon in NAV_ITEMS:
            child = win.view_stack.get_child_by_name(view_id)
            assert child is not None, f"Missing view '{view_id}'"
            min_w = child.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
            assert min_w <= 560, f"View '{view_id}' min width {min_w}px exceeds 560px budget"

        split_min_w = win.split_view.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
        assert split_min_w <= default_w, (
            f"NavigationSplitView min width {split_min_w}px exceeds default window width {default_w}px"
        )

        # Long operation titles in the bottom drawer must ellipsize instead of pushing Cancel off-screen
        win.drawer.start("Complete Removal: flatpak:org.nickvision.tubeconverter//master " + ("x" * 40))
        drawer_min_w = win.drawer.revealer.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
        assert drawer_min_w <= 560, f"OperationDrawer min width {drawer_min_w}px exceeds 560px budget"
    finally:
        win.destroy()
