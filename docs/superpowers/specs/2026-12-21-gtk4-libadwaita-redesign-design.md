# Phase 3 — GTK4 + Libadwaita 1.5 Redesign (Option A: Clean Cutover)

**Date:** 2026-12-21  
**Target Version:** `0.6.0`  
**Decision:** Option A — Clean cutover (replace GTK3 outright; remove `WebDashboardWindow`, `src/ulum/gui/server.py`, `src/ulum/gui/web/index.html`, `tests/unit/test_server.py`, and `gir1.2-webkit2-4.1`).

## Intent & Goals

- Modernize ULUM's desktop GUI to native **GTK 4.14 + Libadwaita 1.5** (`gir1.2-gtk-4.0`, `gir1.2-adw-1`), matching Ubuntu 24.04+ and Linux Mint 22+ default packages.
- Preserve every Phase 1–2 workflow: async startup scans, transparent Health Score (0–100), clickable urgency pills, `/boot` storage gauge, source/urgency filtering, dependency inspection, AppImage integration, leftover & kernel cleanup, 8-point System Doctor with repo repair/restore and lock repair, operation history, self-update with SHA256 verification and real `.deb` rollback, unprivileged GUI + `pkexec /usr/bin/ulum-helper`, and live streaming **Operation Drawer** with cancellation.
- Split the 1,658-line monolithic `window.py` into focused modules (`health.py`, `models.py`, `dialogs.py`, `drawer.py`, `window.py`).
- Eliminate legacy WebKit2 browser-engine dependency and unused local HTTP server attack/maintenance surface.

## Constraints

- **API Floor:** GTK `>= 4.14` and Libadwaita `>= 1.5` (avoid 1.6-only APIs such as `Adw.Spinner` or `Adw.BottomSheet`; use `Gtk.Spinner` and `Gtk.Revealer`).
- **Markup Safety:** Escape dynamic strings or disable markup (`set_use_markup(False)`) on `Adw.ActionRow` / `Gtk.Label`.
- **No Blocking Dialogs:** Replace GTK3 `dialog.run()` with callback-based `Adw.AlertDialog.choose(...)` and `Adw.Dialog.present(...)`.
- **No Root GUI:** Launch directly as desktop user; privileged actions continue routing through `pkexec /usr/bin/ulum-helper`.
- **Backward-Compatible Entrypoints:** Keep `ulum.gui.window.MainWindow`, `calculate_health_score`, and `run_gui`.
- **Docs Rule:** Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` for `0.6.0`.

## Approaches Considered

- **Option A (Chosen):** Clean cutover to GTK4 + Libadwaita 1.5; drop GTK3, `WebDashboardWindow`, `gir1.2-webkit2-4.1`, `server.py`, `web/index.html`, and `test_server.py`. Zero dead web surface, lightest `.deb` dependency set, single UI stack to maintain.
- **Option B:** Replace GTK3 and drop WebKit2, but keep `server.py` / `web/index.html`. Rejected because nothing in `src/` launches `create_server`.
- **Option C:** Maintain dual GTK4 + GTK3 runtime fallback. Rejected because it doubles UI code and test surface for targets outside our supported OS floor.

## Architecture & Module Map

- `src/ulum/gui/health.py`: Pure-Python `calculate_health_score(repo, doctor_report=None)` (no GTK import).
- `src/ulum/gui/models.py`: `GObject.Object` list-item models for `Gio.ListStore` / `Gtk.ColumnView`.
- `src/ulum/gui/dialogs.py`: Async `Adw.AlertDialog` / `Adw.Dialog` helpers (info, error, confirm, removal plan, dependencies).
- `src/ulum/gui/drawer.py`: Collapsible `OperationDrawer` (`Gtk.Revealer`, pulsing `Gtk.ProgressBar`, monospace `Gtk.TextView`, Cancel/Dismiss).
- `src/ulum/gui/window.py`: `UlumApplication(Adw.Application)` + `MainWindow(Adw.ApplicationWindow)` with `Adw.NavigationSplitView`, responsive `Adw.Breakpoint` (`max-width: 720sp`), `Adw.ViewStack` (7 views), `Adw.ToastOverlay`, `Adw.PreferencesGroup`/`ActionRow`/`SwitchRow`, `Gtk.ColumnView` + `Gtk.FilterListModel` + `Gtk.DropDown`, and `run_gui()`.
