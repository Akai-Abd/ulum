# ULUM v0.11.0 (Automation & Portability) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver ULUM v0.11.0 with real AppImage `.upd_info`/GitHub updates and atomic swaps, a Python-backed `ulum background-run` automation engine with download pre-staging and HTTPS webhooks, and portable manifest export/import with redaction.

**Architecture:** Isolate ELF `.upd_info` parsing and GitHub release comparison in `src/ulum/adapters/appimage_update.py`, background scheduling/notification/webhook logic in `src/ulum/core/automation.py`, and manifest serialization/diffing in `src/ulum/core/manifest.py`. Reuse `v0.9.0` `preflight.check_metered_connection()` and `SelfUpdater` URL-pinning rules so security invariants are never duplicated.

**Tech Stack:** Python 3.12+ stdlib (`struct`, `tomllib`, `urllib`, `json`), systemd user timers, Typer, Rich, GTK4 + Libadwaita 1.5, pytest.

**Spec:** `docs/superpowers/specs/2026-12-25-v0110-automation-and-portability-design.md`

## Global Constraints

- Python `>=3.12`; zero new runtime Python dependencies.
- AppImage & webhook URLs must enforce `https://`; AppImage downloads must check ELF magic `\x7fELF`, host allow-list, and size cap (`250 MB`).
- Pre-staging never executes on metered connections and never installs packages unattended.
- Redacted exports must strip username, home dir path, hostname, and `webhook_url`.
- Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` in Task 7.

## Review Focus

1. **Corrupted, truncated, or non-ELF AppImage file:** `read_upd_info()` must return `None` cleanly without raising `struct.error` or reading past EOF. (Pinned in Task 1.)
2. **Downloaded AppImage replacement fails mid-way or checksum mismatches:** Never overwrite the existing working binary; delete temp file and keep original `.desktop` launcher untouched. (Pinned in Task 2.)
3. **Quiet hours crossing midnight (e.g. `22:00-07:00`) vs same-day (`13:00-17:00`):** `is_in_quiet_hours()` must handle wrap-around correctly, and security updates must still bypass quiet hours. (Pinned in Task 3.)
4. **Importing a manifest containing invalid/flag-like package names (e.g. `--force`):** `ulum import` and `ulum-helper` must reject unsafe tokens before running any command. (Pinned in Task 5.)
5. **`--redact` leaking `/home/<user>` inside `ignored_leftovers` or AppImage paths:** Redaction must recursively sanitize strings across lists and nested dicts, not just top-level fields. (Pinned in Task 5.)

---

## File Structure

| Phase | Action | File | Responsibility |
| :--- | :--- | :--- | :--- |
| P1 | Create | `src/ulum/adapters/appimage_update.py` | ELF64 `.upd_info` parser, GitHub release check, verified atomic swap + rollback |
| P1 | Modify | `src/ulum/core/config.py` | Add `appimage_sources: dict[str, str]` and `[automation]` config dataclass |
| P1 | Modify | `src/ulum/adapters/appimage.py` | Delegate `check_updates()` / `execute_update()` to `appimage_update.py` |
| P2 | Modify | `src/ulum/utils/helper.py` | Add `apt-prestage`, `apt-install`, `flatpak-system-install`, `snap-install` |
| P2 | Create | `src/ulum/core/automation.py` | `is_in_quiet_hours()`, `send_webhook()`, `run_background_cycle()`, systemd unit renderer |
| P2 | Modify | `src/ulum/cli/app.py` | Add `ulum background-run`; refactor `ulum schedule` to invoke it |
| P3 | Create | `src/ulum/core/manifest.py` | `export_manifest()`, `redact_manifest()`, `diff_manifest()`, `apply_manifest()` |
| P3 | Modify | `src/ulum/cli/app.py`, `src/ulum/gui/views/settings.py` | Add `ulum export` / `ulum import`, Automation prefs & Export button in Settings |
| P4 | Modify | `pyproject.toml`, `src/ulum/__init__.py`, `README.md`, `Universal Linux Update Manager.md`, `CHANGELOG.md` | Release v0.11.0 |
| Tests | Create | `tests/unit/test_v0110_{appimage_update,automation,manifest}.py` | Unit tests per subsystem |

---

### Task 1: ELF `.upd_info` Parser & AppImage Source Config

**Files:**
- Create: `src/ulum/adapters/appimage_update.py`
- Modify: `src/ulum/core/config.py`
- Test: `tests/unit/test_v0110_appimage_update.py`

**Interfaces:**
- Produces:
  - `read_upd_info(appimage_path: Path) -> Optional[str]`
  - `parse_upd_info(raw: str) -> Optional[dict]` (`{"kind": "gh-releases-zsync" | "zsync", "owner": ..., "repo": ..., "pattern": ...}`)
  - `UlumConfig.appimage_sources: dict[str, str]` (default `{}`).

- [ ] **Step 1: Write failing tests** for synthetic ELF64 with `.upd_info` section, truncated/non-ELF files returning `None`, `parse_upd_info("gh-releases-zsync|owner|repo|latest|App-*.AppImage.zsync")`, and config TOML round-trip of `[appimage_sources]`.
- [ ] **Step 2: Run tests to verify failure** (`pytest tests/unit/test_v0110_appimage_update.py -v`).
- [ ] **Step 3: Implement pure-Python ELF64 section header reader (`struct`) in `appimage_update.py` and extend `UlumConfig` load/save in `config.py`.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v0110_appimage_update.py tests/unit/test_system_and_config.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add AppImage ELF upd_info parser and source config"`).

---

### Task 2: AppImage GitHub Update Check & Atomic Binary Swap

**Files:**
- Modify: `src/ulum/adapters/appimage_update.py`
- Modify: `src/ulum/adapters/appimage.py`
- Test: `tests/unit/test_v0110_appimage_update.py`

**Interfaces:**
- Consumes: `ALLOWED_DOWNLOAD_HOSTS` & `parse_version_tuple` from `src/ulum/utils/self_update.py`.
- Produces: `check_appimage_update(app: ApplicationRecord, source_spec: str) -> Optional[UpdateRecord]`, `atomic_replace_appimage(target_path: Path, download_url: str, expected_sha256: Optional[str] = None) -> ExecutionResult`.

- [ ] **Step 1: Write failing tests** mocking GitHub API release JSON + download bytes: host-allowlist rejection, non-ELF payload rejection, checksum mismatch leaves original file intact, valid ELF performs atomic swap, creates `.bak` rollback, updates `.desktop` `Exec=`.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement `check_appimage_update` (reporting a clear unsupported-delta message for `zsync|<url>` when `zsync2` is absent), `atomic_replace_appimage` (250 MB cap, ELF magic check, `os.replace`, prune superseded versioned binary after swap, `.desktop` `Exec=` update), and wire `AppImageAdapter.check_updates()` / `execute_update()`.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v0110_appimage_update.py tests/unit/test_adapters.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: support AppImage GitHub update checks and atomic swap"`).

---

### Task 3: `automation.py`, `apt-prestage` Helper & `ulum background-run`

**Files:**
- Modify: `src/ulum/utils/helper.py` (add `apt-prestage`)
- Modify: `src/ulum/core/config.py` (add `AutomationConfig`: `cadence`, `quiet_hours`, `prestage_downloads`, `webhook_url`)
- Create: `src/ulum/core/automation.py`
- Modify: `src/ulum/cli/app.py` (add `ulum background-run`, simplify `ulum schedule` unit file)
- Test: `tests/unit/test_v0110_automation.py`

**Interfaces:**
- Consumes: `check_metered_connection()` (`v0.9.0`), `get_reboot_status()`.
- Produces: `is_in_quiet_hours(window: Optional[str], now_time: datetime.time) -> bool`, `send_webhook(url: str, payload: dict) -> bool`, `run_background_cycle(orc: Orchestrator) -> dict`, `render_systemd_units(ulum_bin: str, cadence: str) -> tuple[str, str]`.

- [ ] **Step 1: Write failing tests** for quiet-hours midnight wrap-around (`22:00-07:00`), webhook rejects `http://`, webhook payload shaping for generic JSON / `ntfy` / Gotify, pre-staging skipped on metered connections, security updates bypass quiet hours, reboot and **failed-check** notifications emitted, `helper.py` allows `apt-prestage` with no args.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement `apt-prestage` in `helper.py`, `AutomationConfig` in `config.py`, `core/automation.py`, and update `schedule_cmd()` + add `background_run_cmd()` in `cli/app.py`.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v0110_automation.py tests/unit/test_process_and_helper.py tests/integration/test_cli.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: replace inline systemd script with ulum background-run and pre-staging"`).

---

### Task 4: Settings GUI for Automation & Webhook Configuration

**Files:**
- Modify: `src/ulum/gui/views/settings.py`
- Test: `tests/unit/test_gui.py`

- [ ] **Step 1: Add failing test verifying Automation preferences group renders cadence dropdown, pre-stage switch, quiet-hours entry, and HTTPS-validated webhook entry.**
- [ ] **Step 2: Run test to verify failure.**
- [ ] **Step 3: Add Automation `Adw.PreferencesGroup` inside `gui/views/settings.py`, persisting immediately via `save_config()`.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add automation cadence, pre-stage, and webhook controls to Settings"`).

---

### Task 5: Manifest Engine (`export`, `--redact`, `diff`, `import`) & Helper Install Actions

**Files:**
- Modify: `src/ulum/utils/helper.py` (add `apt-install`, `flatpak-system-install`, `snap-install`)
- Create: `src/ulum/core/manifest.py`
- Test: `tests/unit/test_v0110_manifest.py`

**Interfaces:**
- Produces: `build_manifest(orc: Orchestrator, include_doctor: bool = False, include_history: bool = False) -> dict`, `redact_manifest(manifest: dict, username: str, home_dir: str, hostname: str) -> dict`, `diff_manifest(manifest: dict, installed: Sequence[ApplicationRecord]) -> dict`, `format_manifest(manifest: dict, fmt: str) -> str` (supports `"json" | "toml" | "md" | "csv"`).

- [ ] **Step 1: Write failing tests** for JSON/TOML/Markdown/CSV formatting (including `--include-history` audit rows), recursive `--redact` stripping `/home/alice`, username, hostname, and `webhook_url`, `diff_manifest()` identifying missing apps only, and `helper.py` rejecting flag-like tokens in `apt-install` / `flatpak-system-install` / `snap-install`.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement `core/manifest.py` and the 3 install actions in `utils/helper.py`.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v0110_manifest.py tests/unit/test_process_and_helper.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add manifest builder, recursive redaction, diffing, and install helper actions"`).

---

### Task 6: CLI `ulum export` / `ulum import` & GUI Export Action

**Files:**
- Modify: `src/ulum/cli/app.py` (`export`, `import`)
- Modify: `src/ulum/gui/views/settings.py` (**Export Manifest / Diagnostic Bundle** row)
- Test: `tests/unit/test_v0110_manifest.py`

- [ ] **Step 1: Write failing CLI tests** for `ulum export --format json --redact` (valid JSON, no home path leakage) and `ulum import <file> --dry-run` (prints missing apps without executing installs).
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement `export_cmd()` and `import_cmd()` in `cli/app.py` and wire an **Export Manifest** button (with redaction toggle) in `gui/views/settings.py`.**
- [ ] **Step 4: Run tests** (`xvfb-run -a pytest tests/unit/test_v0110_manifest.py tests/integration/test_cli.py tests/unit/test_gui.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat: add ulum export/import CLI and GUI manifest export"`).

---

### Task 6b: Detached Ed25519 / Sigstore Signed Self-Update Verification

**Files:**
- Modify: `src/ulum/utils/self_update.py` (verify detached release signature against bundled `/usr/share/ulum/release.pub` when present; fail closed when signature asset is expected)
- Modify: `.github/workflows/release.yml`, `scripts/build_deb.sh` (bundle `release.pub` and sign `.deb` checksums)
- Test: `tests/unit/test_v0110_signed_updates.py`

- [ ] **Step 1: Write failing tests** verifying valid signature passes, tampered `.deb` or missing/wrong-key signature is refused.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Add `verify_release_signature()` using `openssl pkeyutl` / `cosign` (no new Python deps) and bundle public key in `.deb`.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v0110_signed_updates.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "feat(security): add signed release verification for self-updates"`).

---

### Task 7: Release `v0.11.0` Bump, Docs & Verification

**Files:**
- Modify: `pyproject.toml`, `src/ulum/__init__.py`, `README.md`, `Universal Linux Update Manager.md`, `CHANGELOG.md`

- [ ] **Step 1: Bump version to `0.11.0`.**
- [ ] **Step 2: Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` per `AGENTS.md`.**
- [ ] **Step 3: Run full suite & build `.deb`:**
  Run: `source .venv/bin/activate && xvfb-run -a pytest -v && ./scripts/build_deb.sh`
  Expected: All tests pass; `dist/ulum_0.11.0_all.deb` built cleanly.
- [ ] **Step 4: Commit** (`git commit -m "chore: release v0.11.0"`).
