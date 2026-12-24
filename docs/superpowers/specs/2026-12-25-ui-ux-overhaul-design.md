# Design Spec: Native GTK4 + Libadwaita UI/UX Overhaul

**Date:** 2026-12-25  
**Status:** Draft — awaiting execution approval  
**Applies To:** `v0.9.0` (Priority 1 Quick Wins) and `v0.10.0` (Priorities 2–3, paired with `gui/views/*` split)

## Goals

Elevate ULUM's existing GTK 4.14 + Libadwaita 1.5 desktop UI to GNOME/Circle-grade polish **without** rewriting the stack or adding dependencies, resolving every verified defect from the UI/UX audit:

1. **One Unified View Grammar across all 7 views:**
   - **HeaderBar:** Contextual primary action per view (*Check Updates* on Home/Updates, *Scan Apps* on Installed, *Scan Leftovers* on Leftovers, *Run Diagnostics* on Diagnostics, *Refresh* on History, none on Settings) — **replacing** the permanent global `"Scan System"` button. Add a `Gtk.MenuButton` primary menu containing **View Last Operation Log**, **Keyboard Shortcuts**, and **About ULUM**.
   - **Filter Strip:** Always at top, responsive wrapping (`Gtk.FlowBox` / breakpoint-safe layout), keeping `Select all` aligned with filters on both Updates and Leftovers.
   - **Main Surface:** Consistent `16px` outer margin, `12px` spacing, `Gtk.Stack` supporting **Loading**, **Never Scanned / Fresh Empty**, **Filtered Empty** (with one-click **Clear Filters** CTA), and **Data** states on every data view.
   - **Contextual Selection Bar:** Bottom `Gtk.Revealer` (above `OperationDrawer`) showing `"N selected"` + selection-dependent actions (`Update Selected`, `Hold`, `Inspect Changelog`, `Delete Selected`, `Ignore Selected`), replacing permanently visible 6-button top toolbars. Disable selection-dependent buttons whenever nothing is selected.
2. **Modern Two-Line Tables & Sorting:**
   - Wrap `Updates`, `Installed`, `Leftovers`, and `History` in `Gtk.SortListModel`.
   - Collapse cramped columns into scannable two-line rows:
     - **Updates (9 → 5 cols):** `[✓] | Package (name + source · scope) | Version (prev → new) | Urgency | Size & Status`
     - **Installed (6 → 4 cols):** `Package (name + qualified_id) | Type | Source & Scope | Version`
     - **Leftovers (6 → 4–5 cols):** `[✓] | Path & Evidence | Type | Confidence | Size`
     - **History:** Status icon + color coding, `ID`, `Source`, `Target`, `Versions`, `Status`, `Date`, plus search entry, Refresh button, and click-to-inspect error details.
3. **Calm, Balanced Home Dashboard:**
   - Remove the duplicate bullet list of health deductions (keep each deduction once as a full-text ellipsized actionable chip with tooltip + point badge, never `factor[:36]`).
   - Remove nested `.boxed-list` inside `.card` on `Quick Actions`; use flat Libadwaita rows directly.
   - Replace non-homogeneous `Gtk.FlowBox` bento layout with a balanced 2×2 `Gtk.Grid` (matched row heights, collapsing to 1 column under `720sp`).
   - Show active pre-flight status chips (`Metered`, `On Battery`, `Reboot Needed`) in the Hero header when triggered.
4. **Complete Feedback & Recovery States:**
   - In-view loading states (disable fetch triggers while running so duplicate concurrent jobs cannot fire; never display `"All Caught Up"` while checking).
   - Partial source-failure `Adw.Banner` (switch `on_check_updates_clicked()` to `check_updates_detailed()`).
   - Populate `Diagnostics` immediately from the startup `SystemDoctor` run.
   - Add **Ignored Leftovers** recovery group (view + 1-click Restore/Unignore) in Leftovers or Settings.
   - Check rollback archive count asynchronously; disable **Rollback** button when 0 archives exist.
   - `OperationDrawer`: retain last log for reopening, error CSS class on failed/cancelled progress bar, **Copy Log** button, neutral disabled Cancel button, smart scroll lock (do not yank user back to bottom if scrolled up).
   - `Changelog` dialog: add **Copy** button in header bar.
5. **Accessibility, Keyboard Shortcuts, Copy & Contrast:**
   - Register `Gio.SimpleAction` accelerators: `F5` / `<Control>r` (refresh active view), `<Control>f` (focus search), `<Control>1..7` (switch sidebar views), `<Control>q` (quit), `Escape` (clear search / dismiss), plus `Gtk.ShortcutsWindow`.
   - Set `Gtk.AccessibleProperty.LABEL` on every row checkbox, icon-only button, and busy spinner.
   - Ensure WCAG AA (`≥ 4.5:1`) light/dark pill contrast (avoid pale yellow/red text on light alpha tints); remove redundant `color: #ffffff;` from `.status-chip`.
   - Fix `Adw.ActionRow.set_child()` misuse in `dialogs.py:139-140` and apply `.monospace` only to subtitles, not full `ActionRow` titles.
   - Fix stale copy (`"SQLite v3"` → dynamic `f"SQLite v{CURRENT_SCHEMA_VERSION}"`), replace internal jargon (`"Unprivileged · ulum-helper"`, `"GitHub-host-pinned SHA256 verification"`, `"Scope-Aware Updates Active"`) with clear user-facing language, and shorten History toggle labels (`"All" / "Updates" / "Removals"`).
6. **Responsive Breakpoint Hardening (`360px–720px`):**
   - Wrap filter bars cleanly on narrow widths.
   - Move `self_status_row`'s two labeled buttons (`Check Releases`, `Upgrade Application`) out of the cramped horizontal suffix or stack cleanly at narrow widths.

## Constraints

- GTK `4.0` (4.14+) + Libadwaita `1.5` compatible; zero new Python or C dependencies.
- Keep `MainWindow`, `UlumApplication`, `calculate_health_score`, and `run_gui` public exports unchanged.
- Preserve existing `config.toml` and SQLite schema compatibility.
- Maintain `xvfb-run -a pytest` green on every task.

## Non-Goals

- Custom non-Adwaita themes or custom window decorations.
- Rewriting ULUM in Rust/C/QML or reintroducing WebKit2.
- Changing backend package-management safety rules (governed by `v0.9.0`–`v1.0.0` specs).
