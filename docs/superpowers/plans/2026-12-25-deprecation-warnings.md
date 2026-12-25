# Resolve v1.0.0 Deprecation Warnings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task.

**Goal:** Eliminate all 4 deprecation warnings reported by `pytest -q` on GTK 4.22 / libadwaita 1.9 / PyGObject 3.56.2 while preserving Tier 1 Ubuntu 24.04 / Linux Mint 22 compatibility (GTK 4.14 / libadwaita 1.5).

**Architecture:**
- Migrate `src/ulum/gui/shortcuts.py` to build `Adw.ShortcutsDialog` (`Adw.ShortcutsSection` + `Adw.ShortcutsItem`) when `getattr(Adw, "ShortcutsDialog", None) is not None` (libadwaita ≥ 1.8), keeping `Gtk.ShortcutsWindow` as a fallback for libadwaita < 1.8.
- Update `MainWindow` in `src/ulum/gui/window.py` to handle both `Adw.Dialog` (`present(self)` + `"closed"` signal) and `Gtk.Window` (`present()` + `"destroy"` signal) cleanly.
- Add a single, surgical `filterwarnings` rule in `pyproject.toml` for the upstream PyGObject 3.56.2 import-time bug where importing `gi.repository.Gtk` triggers `gi/overrides/__init__.py:159` → `GLib.unix_signal_add_full` (ULUM never calls `GLib.unix_signal_add_full`).
- Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` per `AGENTS.md`.

**Spec:** User request addressing the 4 remaining deprecation warnings from v1.0.0 verification (`GLib.unix_signal_add_full` in PyGI and `Gtk.Shortcuts*` in `src/ulum/gui/shortcuts.py`).

## Global Constraints

- Preserve Tier 1 Ubuntu 24.04 / Linux Mint 22 compatibility (GTK 4.14 + Libadwaita 1.5, where `Adw.ShortcutsDialog` does not exist).
- Never monkey-patch PyGObject internals (`gi.overrides`).
- Use `getattr(Adw, "ShortcutsDialog", None) is not None` (not `hasattr`) so tests can simulate libadwaita < 1.8 by monkeypatching `Adw.ShortcutsDialog` to `None`.
- Keep changes minimal and strictly scoped to the 4 deprecation warnings and their docs.
- Do not push to `origin` or alter git tag `v1.0.0`.
- All new/modified tests must pass with zero warnings on the final full `pytest -q` run.
- Always update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` per `AGENTS.md`.

---

### Task 1: Migrate shortcuts UI to `Adw.ShortcutsDialog` with `Gtk.ShortcutsWindow` fallback

**Files:**
- Modify: `src/ulum/gui/shortcuts.py`
- Modify: `src/ulum/gui/window.py` (only `_shortcuts_window` type annotation and `_on_show_shortcuts_action`)
- Modify: `tests/unit/test_ui_ux_overhaul.py`

**Requirements:**
1. In `src/ulum/gui/shortcuts.py`:
   - Add `gi.require_version("Adw", "1")` and import `Adw` alongside `Gtk` and `Union` from `typing`.
   - Keep `APP_ACCELERATORS`, `SHORTCUT_SECTIONS`, and `register_app_accelerators` unchanged.
   - Update `build_shortcuts_window(parent: Optional[Gtk.Window] = None) -> Union[Adw.Dialog, Gtk.Window]`:
     - When `getattr(Adw, "ShortcutsDialog", None) is not None`:
       - Build `Adw.ShortcutsDialog()`, set title `"ULUM Shortcuts"`.
       - For each `(group_title, entries)` in `SHORTCUT_SECTIONS`: create `Adw.ShortcutsSection.new(group_title)`, add `Adw.ShortcutsItem.new(title, accel)` via `section.add(item)`, and add section via `dialog.add(section)`.
       - Return `dialog`. (Do NOT call `set_transient_for`, `set_modal`, or `set_destroy_with_parent` on `Adw.ShortcutsDialog`; `Adw.Dialog` takes `parent` in `present(parent)`.)
     - Otherwise (libadwaita < 1.8 fallback):
       - Build and return `Gtk.ShortcutsWindow` with the exact existing structure (`set_modal(True)`, `set_transient_for(parent)`, `set_destroy_with_parent(True)`, `Gtk.ShortcutsSection`, `Gtk.ShortcutsGroup`, `Gtk.ShortcutsShortcut`).
2. In `src/ulum/gui/window.py`:
   - Update `self._shortcuts_window` annotation to `Optional[Union[Adw.Dialog, Gtk.Window]]` (add `Union` to the existing `typing` import if not already present).
   - Update `_on_show_shortcuts_action`:
     - If `existing is not None`: call `existing.present(self)` if `isinstance(existing, Adw.Dialog)` else `existing.present()`, then return.
     - Otherwise call `dlg = build_shortcuts_window(self)`, assign `self._shortcuts_window = dlg`.
     - If `isinstance(dlg, Adw.Dialog)`: connect `"closed"` to `lambda *_a: setattr(self, "_shortcuts_window", None)` and call `dlg.present(self)`.
     - Else: connect `"destroy"` to `lambda *_a: setattr(self, "_shortcuts_window", None)` and call `dlg.present()`.
3. In `tests/unit/test_ui_ux_overhaul.py`:
   - Update `test_primary_menu_items_a11y_and_window_actions` (lines 574-585): when `getattr(Adw, "ShortcutsDialog", None) is not None`, monkeypatch `Adw.ShortcutsDialog.present` and verify `win.lookup_action("show-shortcuts")` presents an `Adw.ShortcutsDialog` with `parent is win`, that re-activating while open reuses the same instance without constructing a second one, and that emitting `"closed"` clears `win._shortcuts_window`. Otherwise keep the `Gtk.ShortcutsWindow` assertions.
   - Update `test_build_shortcuts_window_has_grouped_sections_and_shortcuts` (lines 1777-1809):
     - Note: on `Adw.Dialog`, `get_first_child()` does not traverse into content — walk `w.get_child()` for `Adw.Dialog`.
     - Note: `Adw.ShortcutLabel` binds its accelerator lazily after `dlg.present(win)` + draining `GLib.MainContext.default()`.
     - Verify `isinstance(dlg, Adw.ShortcutsDialog)`, `dlg.get_title() == "ULUM Shortcuts"`, labels contain `"General"` and `"Navigation"`, and `Adw.ShortcutLabel` accelerators contain `"F5 <Control>r"`, `"<Control>f"`, `"Escape"`, `"<Control>question"`, `"<Control>q"`, and `"<Control>1"`..`"<Control>7"`. Always call `dlg.force_close()` in `finally`.
     - Also assert zero `DeprecationWarning`s are emitted by `build_shortcuts_window(win)` on libadwaita ≥ 1.8 (using `warnings.catch_warnings(record=True)` with `warnings.simplefilter("always", DeprecationWarning)`).
   - Add a new test `test_build_shortcuts_window_falls_back_to_gtk_when_adw_dialog_missing(monkeypatch)`:
     - Use `monkeypatch.setattr(Adw, "ShortcutsDialog", None)` (only testing when `Adw` lacks `ShortcutsDialog`).
     - Assert `build_shortcuts_window(win)` returns a `Gtk.ShortcutsWindow` transient for `win` containing `"General"` and `"Navigation"` `Gtk.ShortcutsGroup`s and all 12 expected accelerator strings (ignoring expected GTK 4.18+ deprecation warnings inside this fallback test via `pytest.mark.filterwarnings` or `warnings.catch_warnings`).
     - Also test `win.lookup_action("show-shortcuts")` with `Adw.ShortcutsDialog` set to `None` presents `Gtk.ShortcutsWindow` and clears `win._shortcuts_window` on `destroy`.
4. Commit the changes on the current branch (`fix/deprecation-warnings`).

**Verification (TDD):**
- RED: Run `pytest -q tests/unit/test_ui_ux_overhaul.py -k "shortcuts or primary_menu"` after writing/updating tests and before changing `shortcuts.py`/`window.py`, confirming failure for the expected reason.
- GREEN: Implement `shortcuts.py` and `window.py`, re-run `pytest -q tests/unit/test_ui_ux_overhaul.py` and confirm all tests pass with only the single upstream PyGI `GLib.unix_signal_add_full` warning remaining (0 `Gtk.Shortcuts*` warnings).

---

### Task 2: Filter upstream PyGObject 3.56.2 import warning in pytest and update documentation

**Files:**
- Modify: `pyproject.toml`
- Modify: `README.md`
- Modify: `Universal Linux Update Manager.md`
- Modify: `CHANGELOG.md`

**Requirements:**
1. In `pyproject.toml`, under `[tool.pytest.ini_options]`, add a narrow `filterwarnings` entry that ignores ONLY the exact upstream PyGObject 3.56.2 import-time warning:
   ```toml
   filterwarnings = [
       # Upstream PyGObject 3.56.2 bug: importing gi.repository.Gtk triggers
       # gi/overrides/__init__.py:159 getattr(proxy, "unix_signal_add_full").
       # ULUM does not call GLib.unix_signal_add_full.
       "ignore:GLib\\.unix_signal_add_full is deprecated; use GLibUnix\\.signal_add_full instead:gi\\.PyGIDeprecationWarning:gi\\.overrides\\.__init__",
   ]
   ```
2. Verify with the FULL test suite: run `pytest -q` and record the exact passed count and warning count (expected: `0 warnings`).
3. Update documentation per `AGENTS.md`:
   - `README.md`: update shortcuts mention (`Adw.ShortcutsDialog` on libadwaita ≥ 1.8 with `Gtk.ShortcutsWindow` fallback on libadwaita < 1.8) and updated test suite pass count (matching the verified `pytest -q` output, e.g., `630 passed`, 0 warnings).
   - `Universal Linux Update Manager.md`: document `Adw.ShortcutsDialog` with `Gtk.ShortcutsWindow` fallback in the relevant GUI/shortcuts specification and update test count comments.
   - `CHANGELOG.md`: add an `## [Unreleased]` section documenting the `Adw.ShortcutsDialog` migration (with libadwaita < 1.8 fallback), the narrow `pyproject.toml` filter for the upstream PyGObject 3.56.2 import-time warning, and the updated test count.
4. Commit the changes on the current branch (`fix/deprecation-warnings`).

**Verification:**
- Run `pytest -q` (full suite) and verify exit code `0` and `0 warnings` (no `warnings summary` section).
- Verify that a real `PyGIDeprecationWarning` or `DeprecationWarning` from ULUM code is NOT suppressed by running a quick `python3 -m pytest` or inline check proving the filter only matches `gi.overrides.__init__`.
