# ULUM v0.8.1 (Security & Data-Safety Hotfix) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close every critical Polkit/helper, self-update, path-safety, config, SQLite concurrency, and leftover false-positive defect discovered in the v0.8.0 adversarial review before starting `v0.9.0`.

**Architecture:** Harden `utils/helper.py`, `utils/process.py`, `utils/self_update.py`, `removal/safety.py`, `removal/leftovers.py`, `core/config.py`, `db/database.py`, `utils/logging.py`, and add a minimal `utils/oplock.py` (`fcntl.flock`). Update `scripts/build_deb.sh` (`python3 -I`, `prerm`/`postinst`) and add a real `.deb` smoke test in `.github/workflows/release.yml`.

**Tech Stack:** Python 3.12+ stdlib (`fcntl`, `re`, `tempfile`, `urllib`, `logging.handlers`), SQLite, Polkit, pytest, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-25-v081-security-hotfix-design.md`

## Global Constraints

- Zero new runtime Python dependencies.
- Security checks must **fail closed** on unexpected exceptions.
- Do not break any existing passing unit/integration test (`pytest -v`).
- Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` in Task 6.

## Review Focus

1. **Passing `/etc/shadow` to `ulum-helper repo-copy` or `/tmp/evil.deb` (`Package: evil`) to `deb-install`:** Both must be rejected with exit code 2 inside `resolve_helper_command()` / validation helpers. (Pinned in Task 1.)
2. **Passing `curl-` or `curl/experimental` to `ulum-helper apt-upgrade`:** Must be rejected to prevent package removal or pocket switching. (Pinned in Task 1.)
3. **HTTP redirect from GitHub to an untrusted host (e.g. `https://evil.example/ulum.deb`):** Custom redirect handler must raise and abort before downloading. (Pinned in Task 2.)
4. **Developer folders with mixed casing (`~/.config/Code`, `~/.config/BraveSoftware`, `~/.config/git`):** `LeftoverScanner` must never report them as `PROBABLE` leftovers. (Pinned in Task 3.)
5. **Corrupt `config.toml` syntax error followed by a Settings toggle:** Must refuse to silently overwrite the user's broken file (or save a `.bak` first) and use unique temp files for atomic writes. (Pinned in Task 3.)

---

## File Structure

| Action | File | Responsibility |
| :--- | :--- | :--- |
| Modify | `src/ulum/utils/helper.py` | Harden `repo-copy`, `deb-install`, `apt-upgrade` regex, `rm-stale-lock` liveness re-check |
| Modify | `src/ulum/utils/process.py` | Fail closed when `ulum-helper` is installed and command is unmapped |
| Modify | `scripts/build_deb.sh` | Use `python3 -I` for `/usr/bin/ulum-helper`; add `postinst`/`prerm` |
| Modify | `src/ulum/utils/self_update.py` | Hop-by-hop redirect host pinning; strict SHA256 label match; re-verify hash after `dpkg-repack` |
| Modify | `src/ulum/removal/safety.py`, `src/ulum/utils/fs.py`, `src/ulum/removal/executor.py` | Fail-closed blacklist checks + `O_NOFOLLOW` directory checks |
| Modify | `src/ulum/removal/leftovers.py` | Expand `GENERIC_SYSTEM_DIRS` (case-insensitive) + `.desktop` `StartupWMClass`/`Exec` check |
| Modify | `src/ulum/core/config.py` | Preserve corrupt `config.toml` (no silent wipe) + `NamedTemporaryFile` atomic save |
| Create | `src/ulum/utils/oplock.py` | Cross-process `fcntl.flock` operation lock |
| Modify | `src/ulum/db/database.py`, `src/ulum/db/migrations.py`, `src/ulum/db/repository.py` | `PRAGMA busy_timeout = 5000;`, pre-migration `.bak-v<old>` backup, `prune_history()` |
| Modify | `src/ulum/utils/logging.py` | Add `RotatingFileHandler` (`~/.local/state/ulum/ulum.log`, 1 MB × 3) |
| Modify | `src/ulum/core/system.py`, `src/ulum/core/orchestrator.py`, `src/ulum/adapters/apt.py` | Family-based `SUPPORTED_DISTROS`, `dpkg/status` `mtime` invalidation, empty-scan guard, `apt-get update` failure handling |
| Modify | `assets/ulum.desktop` | Fix `Categories=System;PackageManager;` (single main category) |
| Create | `.github/workflows/ci.yml` | PR CI gate (`pytest`, `lintian`, `desktop-file-validate`, `dpkg -i` + helper smoke test, pinned SHAs) |
| Modify | `.github/workflows/release.yml` | Remove unused `setup-python` mismatch, pin action SHAs, run `lintian` & `.deb` smoke test gate before publishing |
| Create | `tests/unit/test_v081_security_and_safety.py` | Comprehensive regression tests for Tasks 1–5 |
| Modify | `pyproject.toml`, `src/ulum/__init__.py`, `README.md`, `Universal Linux Update Manager.md`, `CHANGELOG.md` | Release v0.8.1 |

---

### Task 1: Harden `ulum-helper`, `process.py`, and `/usr/bin/ulum-helper` Wrapper

**Files:**
- Modify: `src/ulum/utils/helper.py`
- Modify: `src/ulum/utils/process.py`
- Modify: `scripts/build_deb.sh`
- Test: `tests/unit/test_v081_security_and_safety.py`

- [ ] **Step 1: Write failing tests** covering:
  - `repo-copy` rejects non-APT content (`/etc/shadow`-style lines) and accepts valid `deb http://...` / DEB822 `.sources` files.
  - `deb-install` rejects `.deb` whose `dpkg-deb -f` `Package` is not `"ulum"`.
  - `apt-upgrade` rejects trailing `-` (`curl-`) and `/` (`curl/experimental`).
  - `rm-stale-lock` refuses deletion when `fuser` reports a live PID inside the helper.
  - `scripts/build_deb.sh` invokes `/usr/bin/python3 -I -m ulum.utils.helper`.
  - `process._prepare_cmd_and_env()` raises `PermissionError` when helper exists and command is unmapped (unless `ULUM_ALLOW_DIRECT_PKEXEC=1`).
- [ ] **Step 2: Run tests to verify failure** (`pytest tests/unit/test_v081_security_and_safety.py -v`).
- [ ] **Step 3: Implement helper hardening (`_APT_UPGRADE_PKG_RE`, `_validate_apt_source_content()`, `dpkg-deb -f` package check, in-helper lock liveness check), fail-closed `process.py`, and `-I` wrapper flag.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v081_security_and_safety.py tests/unit/test_process_and_helper.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "fix(security): harden ulum-helper validation, lock check, and wrapper isolation"`).

---

### Task 2: Self-Update Redirect Validation & Strict SHA256 Handling

**Files:**
- Modify: `src/ulum/utils/self_update.py`
- Test: `tests/unit/test_v081_security_and_safety.py`

- [ ] **Step 1: Write failing tests** for:
  - `_PinnedRedirectHandler` rejects redirect to `https://evil.example/a.deb` or `http://github.com/a.deb`.
  - `check_latest_release()` ignores an unlabeled random 64-hex string in release notes and only accepts labeled `SHA256` checksums.
  - `apply_update()` re-checks SHA256 before `deb-install` when archiving took place.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement `_PinnedRedirectHandler`, strict checksum extraction, and post-archive re-hash in `self_update.py`.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v081_security_and_safety.py tests/unit/test_new_features.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "fix(security): validate self-update redirects and tighten SHA256 parsing"`).

---

### Task 3: Fail-Closed `SafetyValidator`, Safe Leftover Blocklist & Resilient `config.toml`

**Files:**
- Modify: `src/ulum/removal/safety.py`, `src/ulum/utils/fs.py`, `src/ulum/removal/executor.py`
- Modify: `src/ulum/removal/leftovers.py`
- Modify: `src/ulum/core/config.py`
- Test: `tests/unit/test_v081_security_and_safety.py`

- [ ] **Step 1: Write failing tests** for:
  - `SafetyValidator.validate_cleanup_path()` returns `(False, ...)` if `resolve()` raises.
  - `LeftoverScanner` protects `git`, `Code`, `ssh`, `gnupg`, `keyrings`, `mozilla`, `google-chrome`, `BraveSoftware`, `JetBrains`, `docker`, `obs-studio`, `discord`, `VirtualBox`, `go-build`, `npm`, `cargo`, `rustup` case-insensitively and checks `.desktop` `StartupWMClass=`.
  - `load_config()` raises/flags corrupt TOML so `save_config()` refuses to silently overwrite it without creating a `.bak`; concurrent saves use unique `NamedTemporaryFile` names.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement fail-closed checks, `O_NOFOLLOW` directory check in deletion helpers, expanded case-insensitive `GENERIC_SYSTEM_DIRS` + `.desktop` matching, and resilient `load_config()`/`save_config()`.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v081_security_and_safety.py tests/unit/test_safety.py tests/unit/test_leftovers.py tests/unit/test_system_and_config.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "fix(safety): fail closed, expand leftover protections, and protect corrupt config.toml"`).

---

### Task 4: SQLite Busy Timeout, Pre-Migration Backup, Cross-Process Op Lock, File Logging & Retention

**Files:**
- Create: `src/ulum/utils/oplock.py`
- Modify: `src/ulum/db/database.py`, `src/ulum/db/migrations.py`, `src/ulum/db/repository.py`
- Modify: `src/ulum/utils/logging.py`
- Test: `tests/unit/test_v081_security_and_safety.py`

- [ ] **Step 1: Write failing tests** for `PRAGMA busy_timeout` == `5000`, `run_migrations()` creating `<db>.bak-v<old>` before upgrading an older schema, `OperationLock` blocking a second concurrent acquirer cleanly, `setup_logger()` writing to a rotating log file under `XDG_STATE_HOME` / `~/.local/state/ulum/ulum.log`, and `repo.prune_history(max_rows=5)`.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement `oplock.py`, `busy_timeout`, pre-migration SQLite backup in `migrations.py`, `prune_history()`, and `RotatingFileHandler`.**
- [ ] **Step 4: Run tests** (`pytest tests/unit/test_v081_security_and_safety.py tests/unit/test_db.py -v`).
- [ ] **Step 5: Commit** (`git commit -m "fix(reliability): add sqlite busy_timeout, flock op lock, rotating logs, and history pruning"`).

---

### Task 5: Distro Family Matching, `dpkg/status` Cache Invalidation, Empty-Scan Guard & CI `.deb` Smoke Test

**Files:**
- Modify: `src/ulum/core/system.py`
- Modify: `src/ulum/core/orchestrator.py`
- Modify: `src/ulum/adapters/apt.py`
- Modify: `scripts/build_deb.sh` (`postinst`, `prerm`)
- Modify: `.github/workflows/release.yml`
- Test: `tests/unit/test_v081_security_and_safety.py`

- [ ] **Step 1: Write failing tests** verifying:
  - `get_system_info()` marks Ubuntu `24.04.4` and Linux Mint `22.4` as supported.
  - `check_updates_detailed()` invalidates cache when `/var/lib/dpkg/status` `mtime` > `last_check_at`.
  - `scan_all()` preserves existing DB rows and logs a warning if an adapter unexpectedly returns `[]` when DB previously held `> 0` rows.
  - `AptAdapter.execute_update()` fails clearly on non-zero bulk `apt-get update` instead of silently upgrading stale indexes.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Implement family matching, `mtime` invalidation, empty-scan guard, `apt-get update` error return, `postinst`/`prerm` scripts in `build_deb.sh`, and CI `.deb` install + `ulum-helper` rejection smoke test in `release.yml`.**
- [ ] **Step 4: Run full suite** (`source .venv/bin/activate && xvfb-run -a pytest -v`).
- [ ] **Step 5: Commit** (`git commit -m "fix: improve cache invalidation, distro matching, apt refresh errors, and CI deb smoke test"`).

---

### Task 5b: `lintian` Compliance, `desktop-file-validate` Fix & PR CI Gate

**Files:**
- Modify: `scripts/build_deb.sh`
- Modify: `assets/ulum.desktop`
- Create: `.github/workflows/ci.yml`
- Modify: `.github/workflows/release.yml`
- Test: `tests/unit/test_v081_security_and_safety.py`

- [ ] **Step 1: Write failing packaging tests** asserting `scripts/build_deb.sh` specifies `polkitd | policykit-1, pkexec`, `Recommends: dpkg-repack`, `chmod 0755`, installs `usr/share/doc/ulum/copyright` and `changelog.gz`, wraps control description ≤ 80 cols, and `assets/ulum.desktop` has `Categories=System;PackageManager;`.
- [ ] **Step 2: Run tests to verify failure.**
- [ ] **Step 3: Update `build_deb.sh`, `assets/ulum.desktop`, create `.github/workflows/ci.yml`, and tighten `.github/workflows/release.yml` (remove unused `setup-python`, add `lintian` / `desktop-file-validate` / `dpkg -i` smoke test gate before publish, pin GitHub Action commit SHAs). Confirm whether maintainer email in `DEBIAN/control` should remain public or switch to a GitHub noreply address.**
- [ ] **Step 4: Run live packaging checks:**
  Run: `./scripts/build_deb.sh && lintian dist/ulum_0.8.1_all.deb && desktop-file-validate assets/ulum.desktop`
  Expected: 0 `lintian` errors (`E:`), 0 `desktop-file-validate` errors/hints.
- [ ] **Step 5: Commit** (`git commit -m "build: fix lintian errors, add pkexec dependency, desktop categories, and PR CI gate"`).

---

### Task 6: Release `v0.8.1` Bump, Docs & Package Build

**Files:**
- Modify: `pyproject.toml`, `src/ulum/__init__.py`, `README.md`, `Universal Linux Update Manager.md`, `CHANGELOG.md`

- [ ] **Step 1: Bump version to `0.8.1`.**
- [ ] **Step 2: Update `README.md`, `Universal Linux Update Manager.md`, and `CHANGELOG.md` per `AGENTS.md`** (also replace stale `README.md` `v0.6.2` / `Schema v3` example and add `test_v080_features.py` + `test_v081_security_and_safety.py` to test output; recreate stale local `.venv` with `python3 -m venv --system-site-packages .venv`).
- [ ] **Step 3: Run full suite & build `.deb`:**
  Run: `source .venv/bin/activate && xvfb-run -a pytest -v && ./scripts/build_deb.sh`
  Expected: All tests pass; `dist/ulum_0.8.1_all.deb` built cleanly.
- [ ] **Step 4: Commit** (`git commit -m "chore: release v0.8.1 security and data-safety hotfix"`).
