# ULUM Native GTK4 + Libadwaita UI/UX Overhaul Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Polish ULUM's GTK4 + Libadwaita 1.5 interface to a consistent, accessible, responsive, GNOME-native standard across all 7 views, dialogs, and the Live Operation Drawer.

**Architecture:** Deliver in three independent priority tiers: **Priority 1 (Quick Wins)** lands directly on existing code with zero structural risk; **Priority 2 (Unified View Grammar, States & Two-Line Sortable Tables)** executes right after `v0.10.0` Task 1 splits `window.py` into `gui/views/*`; **Priority 3 (Home Grid, Shortcuts, Drawer & Responsive Polish)** completes keyboard ergonomics, layout balance, and drawer/dialog UX.

**Tech Stack:** Python 3.12+, PyGObject, GTK 4.14+, Libadwaita 1.5, pytest (`xvfb-run`).

**Spec:** `docs/superpowers/specs/2026-12-25-ui-ux-overhaul-design.md`

## Global Constraints

- GTK `4.0` (4.14+) + Libadwaita `1.5` compatible; zero new dependencies.
- Preserve `MainWindow`, `UlumApplication`, `calculate_health_score`, `run_gui` exports.
- Every view uses `Gtk.Stack` states (`loading`, `empty`, `filtered_empty`, `list`) where applicable.
- Keep `window.py` / `gui/views/*` tests running under `xvfb-run -a pytest`.
- Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` whenever shipping a release containing these changes.

## Review Focus

1. **Unchecking the last checked update row:** `btn_update_selected` (and contextual selection bar) must immediately disable/hide instead of staying sensitive. (Pinned in Task 2 & Task 5.)
2. **Screen-reader labels on recycled `Gtk.ColumnView` checkbox cells:** `on_bind()` must update `Gtk.AccessibleProperty.LABEL` to the *newly bound* item's ID/path (never leaking the previously recycled row's name). (Pinned in Task 2.)
3. **Filtered-empty vs never-scanned states on `Updates` and `Installed`:** Showing `"All Caught Up"` while checking or when a filter hides rows is misleading; test all three state transitions explicitly. (Pinned in Task 6.)
4. **Drawer auto-scroll while user scrolls up:** Streaming lines must only auto-scroll when the scrollbar adjustment is already near the bottom (`value + page_size >= upper - 24`). (Pinned in Task 9.)
5. **Narrow `360px` window layout:** Filter bars, `self_status_row`, and History linked toggles must not overflow horizontally or crush row titles into single-character columns. (Pinned in Task 7.)

---

## File Structure

| Tier | Action | File | Responsibility |
| :--- | :--- | :--- | :--- |
| P1 | Modify | `src/ulum/gui/dialogs.py` | Fix `Adw.ActionRow.set_child()`, `.monospace` scoping, Copy button on Changelog |
| P1 | Modify | `src/ulum/gui/window.py` (or `gui/views/*` after v0.10.0 T1) | CSS contrast fixes, copy/jargon cleanup, stale `"SQLite v3"` fix, `btn_update_selected` sensitivity bug, accessible checkbox labels, deduplicate Home deductions, `History` empty state + status colors + short labels |
| P2 | Modify | `src/ulum/gui/widgets.py` | Shared two-line row cell builders, sortable column helpers, `SelectionBar` widget, accessible icon/button helpers |
| P2 | Modify | `src/ulum/gui/window.py` | Contextual HeaderBar primary action, Primary Menu (`Last Log`, `Shortcuts`, `About`), unified state helpers, source-failure `Adw.Banner`, startup Doctor reuse |
| P2 | Modify | `src/ulum/gui/views/{updates,installed,leftovers,doctor,history,settings}.py` | 2-line 4–5 col tables + `Gtk.SortListModel`, `SelectionBar`, Loading/Empty/Filtered-Empty states, Ignored Leftovers UI, Rollback sensitivity |
| P3 | Modify | `src/ulum/gui/views/home.py`, `settings.py`, `history.py` | Balanced 2×2 `Gtk.Grid` (no nested cards), responsive wrapping filter bars, `self_status_row` layout fix, History search + error details dialog |
| P3 | Modify | `src/ulum/gui/drawer.py` | Keep last log, error progress styling, **Copy Log** button, neutral disabled Cancel button, smart scroll lock |
| P3 | Create | `src/ulum/gui/shortcuts.py` | `Gio.SimpleAction` accelerators + `Gtk.ShortcutsWindow` builder |
| Tests | Create | `tests/unit/test_ui_ux_overhaul.py` | Automated GTK4 headless tests covering all 3 priority tiers |

---

## Phase 1 — Priority 1: Quick Wins & Accessibility Bug Fixes

### Task 1: CSS Contrast, Copy/Jargon Cleanup, Stale String & Dialog Anti-Patterns

**Files:**
- Modify: `src/ulum/gui/dialogs.py`
- Modify: `src/ulum/gui/window.py`
- Test: `tests/unit/test_ui_ux_overhaul.py`

- [ ] **Step 1: Write failing tests in `tests/unit/test_ui_ux_overhaul.py`** verifying:
  - Diagnostics placeholder uses `CURRENT_SCHEMA_VERSION` (no hardcoded `"SQLite v3"`).
  - `.status-chip` CSS has no hardcoded `color: #ffffff;` and warning/danger pills use WCAG AA–safe contrast styling.
  - `show_removal_confirm_dialog()` does not call `auto_row.set_child(chk_autoremove)` and applies `.monospace` to a label/subtitle, not the full `Adw.ActionRow`.
  - Sidebar footer & Settings copy contain plain user-facing descriptions (no `"ulum-helper"` or `"GitHub-host-pinned"` jargon in primary subtitle).
- [ ] **Step 2: Run tests to verify failure** (`xvfb-run -a pytest tests/unit/test_ui_ux_overhaul.py -v`).
- [ ] **Step 3: Apply CSS, copy, and `dialogs.py` fixes** (replace `auto_row.set_child(...)` with `add_prefix`/`set_activatable_widget` or `Adw.SwitchRow`; move `.monospace` to subtitle widget only; replace stale `"SQLite v3"` with `f"SQLite v{CURRENT_SCHEMA_VERSION}"`).
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_ui_ux_overhaul.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "fix(gui): polish contrast, stale schema copy, and ActionRow layout in dialogs"`).

---

### Task 2: Sensitivity Bug, Accessible Checkboxes, Home Deductions & History Empty/Status States

**Files:**
- Modify: `src/ulum/gui/window.py`
- Test: `tests/unit/test_ui_ux_overhaul.py`

- [ ] **Step 1: Write failing tests** asserting:
  - `_update_selected_count_label()` sets `btn_update_selected.set_sensitive(False)` when 0 items are checked.
  - `_make_check_column()` sets `Gtk.AccessibleProperty.LABEL` to the current bound item's identifier and updates it on re-bind.
  - Home hero removes duplicate bullet text (`lbl_health_deductions`) and shows full deduction tooltip on chips (never bare `factor[:36]`).
  - `History` wraps its table in a `Gtk.Stack` with an `Adw.StatusPage` empty state, color-coded status column, and short toggle labels (`"All"`, `"Updates"`, `"Removals"`).
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement fixes in `src/ulum/gui/window.py`.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_ui_ux_overhaul.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "fix(gui): fix selection sensitivity, checkbox a11y, home deductions, and history empty state"`).

---

## Phase 2 — Priority 2: Unified View Grammar, States & Sortable Tables

*(Execute after `v0.10.0` Task 1 extracts `src/ulum/gui/views/*`.)*

### Task 3: Contextual HeaderBar Action & Primary Menu

**Files:**
- Modify: `src/ulum/gui/window.py`
- Test: `tests/unit/test_ui_ux_overhaul.py`

- [ ] **Step 1: Write failing test** verifying switching views updates the HeaderBar primary action (`Check Updates` on `home`/`updates`, `Scan Apps` on `installed`, `Scan Leftovers` on `leftovers`, `Run Diagnostics` on `doctor`, `Refresh` on `history`, hidden on `settings`) and Primary Menu exposes `View Last Log`, `Keyboard Shortcuts`, and `About ULUM`.
- [ ] **Step 2: Run test to verify failure.**
- [ ] **Step 3: Replace permanent `"Scan System"` button with contextual HeaderBar button + `Gtk.MenuButton` (`Gio.Menu`) and `Adw.AboutDialog`.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_ui_ux_overhaul.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat(gui): add contextual header action and primary app menu"`).

---

### Task 4: Two-Line Compact `Gtk.ColumnView` Layouts & `Gtk.SortListModel`

**Files:**
- Modify: `src/ulum/gui/widgets.py`
- Modify: `src/ulum/gui/views/{updates,installed,leftovers,history}.py`
- Test: `tests/unit/test_ui_ux_overhaul.py`

- [ ] **Step 1: Write failing tests** asserting:
  - `Updates` has `<= 5` columns (merging Name + `source · scope`, `current → available`).
  - `Installed` has `<= 4` columns.
  - All 4 views wrap their list model in `Gtk.SortListModel` with clickable column sorters (`Size`, `Urgency`, `Name`, `Date`).
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Add two-line cell factory and `Gtk.CustomSorter` builders in `gui/widgets.py`; update all 4 views.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_ui_ux_overhaul.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat(gui): adopt two-line compact tables and sortable columns"`).

---

### Task 5: Unified Filter Strip & Contextual Bottom Selection Bar

**Files:**
- Modify: `src/ulum/gui/widgets.py` (`SelectionBar` `Gtk.Revealer`)
- Modify: `src/ulum/gui/views/{updates,installed,leftovers}.py`
- Test: `tests/unit/test_ui_ux_overhaul.py`

- [ ] **Step 1: Write failing test** verifying `Select all` sits inside the top filter strip on both `Updates` and `Leftovers`, and the bottom `SelectionBar` reveals only when `>= 1` item is checked (hiding when 0) with disabled fallback for single-row actions when nothing is selected.
- [ ] **Step 2: Run test to verify failure.**
- [ ] **Step 3: Create `SelectionBar` in `gui/widgets.py`, move crowded selection-dependent actions out of top toolbars into `SelectionBar` (and trailing row popover menus where appropriate).**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_ui_ux_overhaul.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat(gui): unify filter bars and add contextual bottom selection bar"`).

---

### Task 6: Complete View States, Source-Failure Banner, Ignored Leftovers & Rollback Guard

**Files:**
- Modify: `src/ulum/gui/window.py`
- Modify: `src/ulum/gui/views/{updates,installed,leftovers,doctor,settings}.py`
- Test: `tests/unit/test_ui_ux_overhaul.py`

- [ ] **Step 1: Write failing tests** covering:
  - `Updates` distinguishes `loading`, `empty` (up to date / never checked), `filtered_empty` (with **Clear Filters** button), and `list`.
  - `on_check_updates_clicked()` uses `check_updates_detailed()` and reveals a source-failure `Adw.Banner` when any source fails.
  - Trigger buttons disable during active fetches to prevent duplicate concurrent jobs.
  - Startup `DoctorReport` populates `Diagnostics` immediately (no stale placeholder).
  - **Ignored Leftovers** group displays ignored paths with working **Restore** (calls `unignore_leftover`).
  - `btn_rollback` is disabled when `SelfUpdater.list_rollback_packages()` returns `[]`.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement complete state stacks, busy guards, banner, Diagnostics pre-population, Ignored Leftovers UI, and Rollback sensitivity check.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_ui_ux_overhaul.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat(gui): add loading/filtered states, failure banners, ignored leftovers UI, and rollback guard"`).

---

## Phase 3 — Priority 3: Polish, Keyboard Shortcuts, Drawer & Responsive Layouts

### Task 7: Balanced 2×2 Home Grid, Wrapping Filter Bars & Narrow Settings Layout

**Files:**
- Modify: `src/ulum/gui/views/{home,updates,installed,settings}.py`
- Modify: `src/ulum/gui/window.py`
- Test: `tests/unit/test_ui_ux_overhaul.py`

- [ ] **Step 1: Write failing tests** asserting:
  - `Home` uses a 2×2 `Gtk.Grid` with homogeneous columns (no nested `.boxed-list` inside `.card.bento-card`) collapsing to 1 column at `max-width: 720sp`.
  - `Updates` and `Installed` filter bars use wrapping `Gtk.FlowBox` (not fixed horizontal `Gtk.Box`).
  - `self_status_row` never packs two labeled buttons horizontally into its narrow suffix.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Refactor Home grid, filter bars, and `self_status_row` layout.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_ui_ux_overhaul.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat(gui): balance home bento grid and harden narrow-screen responsive layouts"`).

---

### Task 8: Keyboard Shortcuts & `Gtk.ShortcutsWindow`

**Files:**
- Create: `src/ulum/gui/shortcuts.py`
- Modify: `src/ulum/gui/window.py`
- Test: `tests/unit/test_ui_ux_overhaul.py`

- [ ] **Step 1: Write failing test** verifying `UlumApplication` registers accelerators for `F5`/`<Control>r`, `<Control>f`, `<Control>1..7`, `<Control>q`, and `build_shortcuts_window()` constructs a valid `Gtk.ShortcutsWindow`.
- [ ] **Step 2: Run test to verify failure.**
- [ ] **Step 3: Implement `shortcuts.py` and wire `win.*` / `app.*` actions + `Escape` dismiss/clear behavior.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_ui_ux_overhaul.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat(gui): add keyboard accelerators and Shortcuts window"`).

---

### Task 9: Drawer Ergonomics, Changelog Copy & History Search / Error Details

**Files:**
- Modify: `src/ulum/gui/drawer.py`
- Modify: `src/ulum/gui/dialogs.py`
- Modify: `src/ulum/gui/views/history.py`
- Test: `tests/unit/test_ui_ux_overhaul.py`

- [ ] **Step 1: Write failing tests** verifying:
  - `OperationDrawer` exposes **Copy Log**, applies `.error` CSS class on failure, clears `.destructive-action` when Cancel is disabled, preserves last log after auto-hide, and skips auto-scroll when the user scrolled up.
  - `show_changelog_dialog()` includes a **Copy** button in its `Adw.HeaderBar`.
  - `History` includes a `Gtk.SearchEntry`, Refresh button, and click/double-click error-detail dialog for failed rows.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement drawer, changelog dialog, and History search/details polish.**
- [ ] **Step 4: Run full GUI & project test suite:**
  Run: `source .venv/bin/activate && xvfb-run -a pytest -v`
  Expected: All tests pass with 0 failures.
- [ ] **Step 5: Commit** (`git commit -m "feat(gui): polish operation drawer, changelog copy, and history search/details"`).
