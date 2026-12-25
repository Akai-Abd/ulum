from unittest.mock import patch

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
        with patch.object(MainWindow, "_refresh_home_async"), patch.object(
            MainWindow, "_auto_check_updates_async"
        ):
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
        assert hasattr(win, "btn_changelog")
        assert hasattr(win, "kind_dropdown")
        assert hasattr(win, "chk_upd_select_all")
        assert hasattr(win, "chk_leftover_select_all")
        assert hasattr(win, "lbl_home_freshness")
        assert hasattr(win, "btn_home_update")
        assert hasattr(win, "upd_stack")
        assert hasattr(win, "inst_stack")
        assert hasattr(win, "leftover_stack")
        assert hasattr(win, "channel_row")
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

    # GTK < 4.18 (e.g. Ubuntu 24.04 / Mint 22 GTK 4.14): legacy 'gl' still exists
    env_414 = {}
    assert (
        _configure_gsk_renderer(environ=env_414, nvidia_version_path=legacy_file, gtk_version=(4, 14))
        == "gl"
    )
    assert env_414["GSK_RENDERER"] == "gl"

    # GTK < 4.18 with Linux Mint 01mint's GSK_RENDERER=ngl: override to legacy 'gl'
    env_414_ngl = {"GSK_RENDERER": "ngl"}
    assert (
        _configure_gsk_renderer(environ=env_414_ngl, nvidia_version_path=legacy_file, gtk_version=(4, 14))
        == "gl"
    )
    assert env_414_ngl["GSK_RENDERER"] == "gl"

    # GTK < 4.18 with GSK_RENDERER=gl already set: no-op
    env_414_gl = {"GSK_RENDERER": "gl"}
    assert (
        _configure_gsk_renderer(environ=env_414_gl, nvidia_version_path=legacy_file, gtk_version=(4, 14))
        is None
    )
    assert env_414_gl["GSK_RENDERER"] == "gl"

    # GTK >= 4.18 (e.g. GTK 4.22): old 'gl' was removed and 'ngl' was renamed to 'gl', so use 'cairo'
    for preset in ({}, {"GSK_RENDERER": "ngl"}, {"GSK_RENDERER": "gl"}, {"GSK_RENDERER": "opengl"}):
        env_422 = dict(preset)
        assert (
            _configure_gsk_renderer(environ=env_422, nvidia_version_path=legacy_file, gtk_version=(4, 22))
            == "cairo"
        )
        assert env_422["GSK_RENDERER"] == "cairo"

    # Respect explicit non-GL user overrides
    for explicit in ("cairo", "vulkan"):
        env_override = {"GSK_RENDERER": explicit}
        assert (
            _configure_gsk_renderer(environ=env_override, nvidia_version_path=legacy_file, gtk_version=(4, 22))
            is None
        )
        assert env_override["GSK_RENDERER"] == explicit

    # Leave newer NVIDIA drivers (>=500) untouched even when ngl is set
    modern_file = tmp_path / "nvidia_modern"
    modern_file.write_text(
        "NVRM version: NVIDIA UNIX x86_64 Kernel Module  550.107.02  Wed Jul 24 23:07:37 UTC 2024\n",
        encoding="utf-8",
    )
    for preset in ({}, {"GSK_RENDERER": "ngl"}):
        env_modern = dict(preset)
        assert (
            _configure_gsk_renderer(environ=env_modern, nvidia_version_path=modern_file, gtk_version=(4, 22))
            is None
        )
        assert env_modern == preset

    # Missing file (non-NVIDIA systems) is a clean no-op
    env_none = {}
    assert (
        _configure_gsk_renderer(environ=env_none, nvidia_version_path=tmp_path / "missing", gtk_version=(4, 22))
        is None
    )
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
        with patch.object(MainWindow, "_refresh_home_async"), patch.object(
            MainWindow, "_auto_check_updates_async"
        ):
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

        # Home bento card headers must wrap so wider distro/CI fonts never overflow 560px
        for card in win._home_cards:
            child_w = card.get_first_child()
            while child_w is not None:
                if isinstance(child_w, Gtk.Label) and child_w.has_css_class("heading"):
                    assert child_w.get_wrap() is True, (
                        f"Home card heading '{child_w.get_label()}' must wrap"
                    )
                child_w = child_w.get_next_sibling()

        # Long operation titles in the bottom drawer must ellipsize instead of pushing Cancel off-screen
        win.drawer.start("Complete Removal: flatpak:org.nickvision.tubeconverter//master " + ("x" * 40))
        drawer_min_w = win.drawer.revealer.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
        assert drawer_min_w <= 560, f"OperationDrawer min width {drawer_min_w}px exceeds 560px budget"
    finally:
        win.destroy()


def test_selective_cleanup_dialog_checkboxes_and_autoremove_filter_plan(monkeypatch):
    from pathlib import Path
    from ulum.core.models import (
        ApplicationRecord,
        CleanupCandidate,
        ConfidenceLevel,
        RemovalPlan,
        ScopeType,
        SourceType,
    )

    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw
        from ulum.gui.dialogs import show_removal_confirm_dialog
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    try:
        with patch.object(MainWindow, "_refresh_home_async"), patch.object(
            MainWindow, "_auto_check_updates_async"
        ):
            win = MainWindow()
    except Exception as e:
        pytest.skip(f"GTK4 display not available: {e}")

    try:
        app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "obs-studio", "OBS Studio", "30.0")
        cfg_cand = CleanupCandidate(
            path=Path("/home/user/.config/obs-studio"),
            candidate_type="config",
            evidence="match",
            confidence=ConfidenceLevel.VERIFIED,
            estimated_size_bytes=1 * 1024 * 1024,
        )
        cache_cand = CleanupCandidate(
            path=Path("/home/user/.cache/obs-studio"),
            candidate_type="cache",
            evidence="match",
            confidence=ConfidenceLevel.VERIFIED,
            estimated_size_bytes=5 * 1024 * 1024,
        )
        plan = RemovalPlan(
            application=app,
            complete=True,
            native_command=["apt-get", "purge", "-y", "obs-studio"],
            packages_to_remove=["obs-studio"],
            dependencies_to_remove=["libunused0"],
            cleanup_items=[cfg_cand, cache_cand],
            preserved_items=[],
            freed_package_bytes=10 * 1024 * 1024,
            estimated_freed_bytes=16 * 1024 * 1024,
        )

        captured_cb = {}

        def _fake_choose(self_dlg, _parent, _cancellable, cb):
            captured_cb["cb"] = cb

        monkeypatch.setattr(Adw.AlertDialog, "choose", _fake_choose)
        monkeypatch.setattr(Adw.AlertDialog, "choose_finish", lambda _self, _res: "remove")

        confirmed = []
        dlg = show_removal_confirm_dialog(win, plan, on_confirm_plan=lambda p: confirmed.append(p))

        assert len(dlg._cleanup_checks) == 2
        assert dlg._autoremove_check is not None
        assert dlg._autoremove_check.get_active() is False

        # Uncheck ~/.config/obs-studio, keep ~/.cache/obs-studio, opt into orphan autoremove
        cfg_chk = dlg._cleanup_checks[0][1]
        cache_chk = dlg._cleanup_checks[1][1]
        assert cfg_chk.get_active() is True
        assert cache_chk.get_active() is True
        cfg_chk.set_active(False)
        dlg._autoremove_check.set_active(True)

        # Verify live freed-size total in the group title updated to 15.0 MB (10 MB pkg + 5 MB cache)
        paths_group = cfg_chk.get_ancestor(Adw.PreferencesGroup)
        assert paths_group is not None
        assert "15.0 MB" in paths_group.get_title()

        # Simulate clicking "Proceed with Removal"
        captured_cb["cb"](dlg, None)
        assert len(confirmed) == 1
        final_plan = confirmed[0]
        assert [c.path for c in final_plan.cleanup_items] == [cache_cand.path]
        assert final_plan.cleanup_items[0].approved is True
        assert final_plan.estimated_freed_bytes == 15 * 1024 * 1024
        assert final_plan.autoremove_orphans is True
    finally:
        win.destroy()


def test_gui_multiselect_bulk_updates_leftovers_and_per_row_status(temp_db, monkeypatch):
    from ulum.core.models import (
        ApplicationRecord,
        CleanupCandidate,
        ConfidenceLevel,
        ExecutionResult,
        ScopeType,
        SourceType,
        UpdateRecord,
    )

    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import GLib, Gtk
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    try:
        with patch.object(MainWindow, "_refresh_home_async"), patch.object(
            MainWindow, "_auto_check_updates_async"
        ):
            win = MainWindow()
    except Exception as e:
        pytest.skip(f"GTK4 display not available: {e}")

    try:
        repo, _ = temp_db
        win.repo = repo
        win.orchestrator.repo = repo

        # 1. Multi-select updates + Select all + per-row status transitions
        repo.save_updates([
            UpdateRecord(ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, f"pkg-{i}", f"pkg-{i}", "1.0"), "2.0")
            for i in range(3)
        ])
        win.reload_updates_data(run_home_diagnostics=False)
        assert win.upd_store.get_n_items() == 3

        # Select all toggle checks and unchecks all visible rows
        win.chk_upd_select_all.set_active(True)
        assert all(win.upd_store.get_item(i).selected for i in range(3))
        win.chk_upd_select_all.set_active(False)
        assert not any(win.upd_store.get_item(i).selected for i in range(3))

        # Check only pkg-0 and pkg-2
        win.upd_store.get_item(0).selected = True
        win.upd_store.get_item(2).selected = True
        win._update_selected_count_label()
        lbl_box = win.btn_update_selected.get_child()
        assert isinstance(lbl_box, Gtk.Box)
        assert lbl_box.get_last_child().get_text() == "Update Selected (2)"

        seen_targets = []
        seen_statuses = []

        def _fake_exec(targets=None, **_kw):
            seen_targets.extend(targets or [])
            return [
                (
                    "apt",
                    ExecutionResult(
                        success=(t != "apt:pkg-2"),
                        exit_code=(0 if t != "apt:pkg-2" else 1),
                        error_summary=("boom" if t == "apt:pkg-2" else None),
                    ),
                )
                for t in (targets or [])
            ]

        monkeypatch.setattr(win.orchestrator, "execute_updates", _fake_exec)
        monkeypatch.setattr(win, "_sync_after_update", lambda r: r)
        monkeypatch.setattr(GLib, "idle_add", lambda fn, *a: seen_statuses.append((a[0], a[1])) or fn(*a))
        monkeypatch.setattr(win, "_snapshot_preflight_tool", lambda: None)
        monkeypatch.setattr(
            "ulum.gui.window.show_update_confirm_dialog",
            lambda _p, **kw: kw["on_confirm_options"](False),
        )
        monkeypatch.setattr(win, "run_in_background", lambda task, done: done(task(), None))
        monkeypatch.setattr(
            win,
            "run_operation_stream",
            lambda _title, task, _done: task(lambda _l: None, type("E", (), {"is_set": lambda _s: False})()),
        )

        win.on_update_selected_clicked()
        assert seen_targets == ["apt:pkg-0", "apt:pkg-2"]
        assert (["apt:pkg-0"], "Updating...") in seen_statuses
        assert (["apt:pkg-0"], "Done") in seen_statuses
        assert (["apt:pkg-2"], "Updating...") in seen_statuses
        assert (["apt:pkg-2"], "Failed") in seen_statuses
        assert win.upd_store.get_item(0).status_label == "Done"
        assert win.upd_store.get_item(1).status_label == "Pending"
        assert win.upd_store.get_item(2).status_label == "Failed"

        # 2. Multi-select leftovers deletion targets only checked rows
        repo.save_cleanup_candidates(
            [
                CleanupCandidate(path=f"/tmp/ulum-leftover-{i}", candidate_type="cache", evidence="test", confidence=ConfidenceLevel.VERIFIED, estimated_size_bytes=1024 * (i + 1))
                for i in range(3)
            ],
            source="system",
            package_id="<residual>",
        )
        win.reload_leftovers_from_db()
        assert win.leftover_store.get_n_items() == 3
        win.leftover_store.get_item(0).selected = True
        win.leftover_store.get_item(2).selected = True

        removed_targets = []
        monkeypatch.setattr(
            "ulum.gui.window.remove_cleanup_candidates",
            lambda targets, _repo: removed_targets.extend(t["path"] for t in targets) or ([t["path"] for t in targets], []),
        )
        monkeypatch.setattr(
            "ulum.gui.window.show_confirm_dialog",
            lambda _p, **kw: kw["on_confirm"](),
        )
        monkeypatch.setattr(win, "run_in_background", lambda task, done: done(task(), None))
        monkeypatch.setattr(win, "toast", lambda _m: None)
        monkeypatch.setattr(win, "_refresh_home_async", lambda: None)

        win.on_clean_selected_leftover_clicked()
        assert sorted(removed_targets) == ["/tmp/ulum-leftover-0", "/tmp/ulum-leftover-2"]
    finally:
        win.destroy()


def test_gui_doctor_repositories_panel_populates_safely_and_reverts_on_failure(monkeypatch):
    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    toggle_calls = []
    monkeypatch.setattr(
        "ulum.gui.window.AptRepoDoctor.set_repository_enabled",
        lambda repo_id, enabled: toggle_calls.append((repo_id, enabled)) or (False, "Cancelled by user"),
    )

    with patch("ulum.doctor.keyring.inspect_keyrings") as mock_gpg:
        try:
            with patch.object(MainWindow, "_refresh_home_async"), patch.object(
                MainWindow, "_auto_check_updates_async"
            ):
                win = MainWindow()
        except Exception as e:
            pytest.skip(f"GTK4 display not available: {e}")

        # MainWindow.__init__ must stay fast and never invoke gpg synchronously
        mock_gpg.assert_not_called()

    try:
        assert hasattr(win, "repos_group")
        assert hasattr(win, "repos_expander_row")
        assert win.repos_expander_row.get_use_markup() is False

        repos = [
            {
                "id": "repo-en",
                "file": "/etc/apt/sources.list",
                "line": 1,
                "uris": ["https://example.com/apt?a=1&b=<tag>"],
                "suites": ["noble"],
                "components": ["main"],
                "enabled": True,
                "duplicate": False,
                "codename_mismatch": False,
                "signed_by_inline": False,
                "last_failure": None,
            },
            {
                "id": "repo-dis",
                "file": "/etc/apt/sources.list.d/vendor.sources",
                "line": 1,
                "uris": ["https://vendor.example.com/apt"],
                "suites": ["stable"],
                "components": ["main"],
                "enabled": False,
                "duplicate": True,
                "codename_mismatch": False,
                "signed_by_inline": False,
                "last_failure": {"error": "404 Not Found"},
            },
        ]
        keyrings = {
            "deprecated_trusted_gpg": True,
            "expired_keys": [{"key_id": "AAA1", "uid": "Old <key@example.com>", "keyring": "/etc/apt/trusted.gpg"}],
            "expiring_soon_keys": [],
        }

        win._apply_repos_data(repos, keyrings)

        # Programmatic rebuild must NOT trigger set_repository_enabled()
        assert toggle_calls == []
        assert set(win._repo_switches.keys()) == {"repo-en", "repo-dis"}
        assert win._repo_switches["repo-en"].get_active() is True
        assert win._repo_switches["repo-dis"].get_active() is False
        assert win._repo_switches["repo-en"].get_use_markup() is False

        # Simulate user toggling repo-en off when helper/polkit fails or cancels
        error_dialogs = []
        monkeypatch.setattr(win, "run_in_background", lambda task, done: done(task(), None))
        monkeypatch.setattr("ulum.gui.window.show_error_dialog", lambda _p, title, msg: error_dialogs.append((title, msg)))

        win._repo_switches["repo-en"].set_active(False)

        # Should call set_repository_enabled exactly once, show error, and revert without recursive toggle
        assert toggle_calls == [("repo-en", False)]
        assert win._repo_switches["repo-en"].get_active() is True
        assert win._repo_switches["repo-en"].get_sensitive() is True
        assert len(error_dialogs) == 1
    finally:
        win.destroy()


def test_gui_settings_automation_controls_and_validation(tmp_path, monkeypatch):
    from ulum.core.config import AutomationConfig, ConfigCorruptError, UlumConfig, load_config

    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    cfg_dir = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg_dir))
    monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "test_gui.db"))

    initial_cfg = UlumConfig(
        automation=AutomationConfig(
            cadence="daily",
            quiet_hours="22:00-07:00",
            prestage_downloads=False,
            webhook_url="https://ntfy.sh/initial-topic",
        )
    )
    saved_snapshots = []

    def _fake_save(cfg):
        from ulum.core.config import save_config as real_save

        real_save(cfg, cfg_dir / "ulum" / "config.toml")
        saved_snapshots.append(
            (
                cfg.automation.cadence,
                cfg.automation.prestage_downloads,
                cfg.automation.quiet_hours,
                cfg.automation.webhook_url,
            )
        )

    monkeypatch.setattr("ulum.gui.window.load_config", lambda: initial_cfg)
    monkeypatch.setattr("ulum.gui.views.settings.save_config", _fake_save, raising=False)

    toasts = []
    errors = []
    try:
        with patch.object(MainWindow, "_refresh_home_async"), patch.object(
            MainWindow, "_auto_check_updates_async"
        ):
            win = MainWindow()
    except Exception as e:
        pytest.skip(f"GTK4 display not available: {e}")

    try:
        monkeypatch.setattr(win, "toast", lambda msg: toasts.append(msg))
        monkeypatch.setattr(
            "ulum.gui.views.settings.show_error_dialog",
            lambda _p, title, msg: errors.append((title, msg)),
            raising=False,
        )

        # Group and controls exist with initial config values (no save triggered during build)
        assert hasattr(win, "automation_group")
        assert hasattr(win, "automation_cadence_row")
        assert hasattr(win, "automation_prestage_row")
        assert hasattr(win, "quiet_hours_entry_row")
        assert hasattr(win, "webhook_entry_row")
        assert hasattr(win, "webhook_warning_row")
        assert hasattr(win, "quiet_hours_warning_row")
        assert saved_snapshots == []

        cadence_model = win.automation_cadence_row.get_model()
        assert [cadence_model.get_string(i) for i in range(cadence_model.get_n_items())] == [
            "Hourly",
            "Daily",
            "Weekly",
        ]
        assert win.automation_cadence_row.get_selected() == 1
        assert win.automation_prestage_row.get_active() is False
        prestage_sub = win.automation_prestage_row.get_subtitle().lower()
        assert "metered" in prestage_sub
        assert "unattended" in prestage_sub
        assert win.quiet_hours_entry_row.get_text() == "22:00-07:00"
        assert win.webhook_entry_row.get_text() == "https://ntfy.sh/initial-topic"
        assert win.webhook_warning_row.get_visible() is False
        assert win.quiet_hours_warning_row.get_visible() is False

        # Cadence change persists immediately
        win.automation_cadence_row.set_selected(2)
        assert win.config.automation.cadence == "weekly"
        assert saved_snapshots[-1][0] == "weekly"

        # Pre-stage toggle persists immediately
        win.automation_prestage_row.set_active(True)
        assert win.config.automation.prestage_downloads is True
        assert saved_snapshots[-1][1] is True

        # Invalid quiet hours rejected with error CSS class and warning, not saved
        save_count = len(saved_snapshots)
        for bad_window in ("25:00-07:00", "22:99-07:00", "bad", "08:00-08:00", "8:00-17:00"):
            win.quiet_hours_entry_row.set_text(bad_window)
            win.quiet_hours_entry_row.emit("apply")
            assert win.quiet_hours_entry_row.has_css_class("error") is True
            assert win.quiet_hours_warning_row.get_visible() is True
            assert len(saved_snapshots) == save_count
            assert win.config.automation.quiet_hours == "22:00-07:00"

        # Valid quiet hours saved; clearing sets None
        win.quiet_hours_entry_row.set_text("13:00-17:00")
        win.quiet_hours_entry_row.emit("apply")
        assert win.quiet_hours_entry_row.has_css_class("error") is False
        assert win.quiet_hours_warning_row.get_visible() is False
        assert win.config.automation.quiet_hours == "13:00-17:00"
        assert saved_snapshots[-1][2] == "13:00-17:00"

        win.quiet_hours_entry_row.set_text("   ")
        win.quiet_hours_entry_row.emit("apply")
        assert win.config.automation.quiet_hours is None
        assert saved_snapshots[-1][2] is None

        # Invalid webhook URLs rejected with error CSS class & warning, not saved
        save_count = len(saved_snapshots)
        for bad_url in (
            "http://example.com/hook",
            "https://127.0.0.1/hook",
            "https://localhost/hook",
            "https://user:pass@example.com/hook",
            "ftp://example.com/hook",
        ):
            win.webhook_entry_row.set_text(bad_url)
            win.webhook_entry_row.emit("apply")
            assert win.webhook_entry_row.has_css_class("error") is True
            assert win.webhook_warning_row.get_visible() is True
            assert "https" in win.webhook_warning_row.get_subtitle().lower()
            assert len(saved_snapshots) == save_count
            assert win.config.automation.webhook_url == "https://ntfy.sh/initial-topic"

        # Valid HTTPS webhook URL saved; clearing sets None
        win.webhook_entry_row.set_text("https://hooks.example.com/ulum")
        win.webhook_entry_row.emit("apply")
        assert win.webhook_entry_row.has_css_class("error") is False
        assert win.webhook_warning_row.get_visible() is False
        assert win.config.automation.webhook_url == "https://hooks.example.com/ulum"
        assert saved_snapshots[-1][3] == "https://hooks.example.com/ulum"

        win.webhook_entry_row.set_text("")
        win.webhook_entry_row.emit("apply")
        assert win.config.automation.webhook_url is None
        assert saved_snapshots[-1][3] is None
        assert win.webhook_entry_row.has_css_class("error") is False

        # Config round-tripped cleanly on disk
        reloaded = load_config(cfg_dir / "ulum" / "config.toml")
        assert reloaded.automation.cadence == "weekly"
        assert reloaded.automation.prestage_downloads is True
        assert reloaded.automation.quiet_hours is None
        assert reloaded.automation.webhook_url is None

        # ConfigCorruptError shows error dialog and reverts cadence/pre-stage controls
        def _raise_corrupt(_cfg):
            raise ConfigCorruptError("config.toml is corrupt")

        monkeypatch.setattr("ulum.gui.views.settings.save_config", _raise_corrupt)
        win.automation_cadence_row.set_selected(0)
        assert len(errors) == 1
        assert win.config.automation.cadence == "weekly"
        assert win.automation_cadence_row.get_selected() == 2

        win.automation_prestage_row.set_active(False)
        assert len(errors) == 2
        assert win.config.automation.prestage_downloads is True
        assert win.automation_prestage_row.get_active() is True
    finally:
        win.destroy()


def test_settings_export_manifest_controls_and_redacted_bundle(tmp_path, monkeypatch):
    import json
    import time
    from pathlib import Path
    from ulum.core.config import AutomationConfig, UlumConfig
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType, SystemInfo

    gi = pytest.importorskip("gi")
    try:
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Gio, GLib
        from ulum.gui.window import MainWindow
    except Exception:
        pytest.skip("GTK 4.0 / Libadwaita 1.x environment not available")

    monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "gui_export.db"))
    cfg_dir = tmp_path / "xdg_config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg_dir))

    initial_cfg = UlumConfig(
        enabled_adapters=["apt", "flatpak", "snap", "appimage"],
        ignored_leftovers=["/home/alice/.config/old-app"],
        automation=AutomationConfig(
            cadence="daily",
            quiet_hours="22:00-07:00",
            prestage_downloads=False,
            webhook_url="https://hooks.example.com/private-gui-hook",
        ),
    )
    monkeypatch.setattr("ulum.gui.window.load_config", lambda: initial_cfg)

    try:
        with patch.object(MainWindow, "_refresh_home_async"), patch.object(
            MainWindow, "_auto_check_updates_async"
        ):
            win = MainWindow()
    except Exception as e:
        pytest.skip(f"GTK4 display not available: {e}")

    try:
        assert hasattr(win, "export_group")
        assert hasattr(win, "export_redact_row")
        assert hasattr(win, "btn_export_manifest")
        assert win.export_redact_row.get_active() is True

        win.repo.save_applications(
            [
                ApplicationRecord(
                    source=SourceType.APPIMAGE,
                    source_scope=ScopeType.USER,
                    package_id="obsidian",
                    display_name="Obsidian",
                    installed_version="1.6.7",
                    install_location="/home/alice/Applications/Obsidian.AppImage",
                )
            ],
            prune_source="appimage",
        )

        out_path = tmp_path / "ulum-manifest.json"
        toasts = []
        errors = []
        monkeypatch.setattr(win, "toast", lambda msg: toasts.append(msg))
        monkeypatch.setattr(
            "ulum.gui.views.settings.show_error_dialog",
            lambda _p, title, msg: errors.append((title, msg)),
            raising=False,
        )

        class _FakeFileDialog:
            def __init__(self, **_kwargs):
                self.initial_name = None

            def set_initial_name(self, name):
                self.initial_name = name

            def set_filters(self, _filters):
                pass

            def set_default_filter(self, _flt):
                pass

            def save(self, _parent, _cancellable, callback):
                callback(self, None)

            def save_finish(self, _result):
                return Gio.File.new_for_path(str(out_path))

        fake_sys = SystemInfo(
            distro_id="linuxmint",
            distro_name="Linux Mint",
            distro_version="22",
            arch="x86_64",
            kernel="6.8.0-50-generic",
            is_supported=True,
        )

        monkeypatch.setattr("ulum.gui.views.settings.Gtk.FileDialog", _FakeFileDialog)
        fake_doctor = type(
            "_FakeReport",
            (),
            {"to_dict": lambda self: {"overall_status": "healthy", "checks": []}},
        )()

        with (
            patch("ulum.core.manifest.get_system_info", return_value=fake_sys),
            patch("ulum.core.manifest.get_user_home", return_value=Path("/home/alice")),
            patch("ulum.core.manifest._detect_username", return_value="alice"),
            patch("ulum.core.manifest.socket.gethostname", return_value="alice-box"),
            patch("ulum.core.manifest.command_exists", return_value=False),
            patch("ulum.doctor.health.SystemDoctor.run_all_checks", return_value=fake_doctor),
        ):
            win.btn_export_manifest.emit("clicked")
            ctx = GLib.MainContext.default()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not toasts and not errors:
                while ctx.pending():
                    ctx.iteration(False)
                time.sleep(0.02)

        assert errors == []
        assert toasts
        assert out_path.is_file()
        raw = out_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        assert data["host"]["home_dir"] == "~"
        assert data["host"]["username"] == "<user>"
        assert data["host"]["hostname"] == "<hostname>"
        assert not data["automation"].get("webhook_url")
        assert "/home/alice" not in raw
        assert "alice-box" not in raw
        assert "private-gui-hook" not in raw
        assert data["ignored_leftovers"] == ["~/.config/old-app"]
        assert data["packages"]["appimage"][0]["install_location"] == "~/Applications/Obsidian.AppImage"
    finally:
        win.destroy()
