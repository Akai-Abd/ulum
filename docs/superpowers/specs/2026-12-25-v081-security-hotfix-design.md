# Design Spec: Security & Data-Safety Hotfix (v0.8.1)

**Date:** 2026-12-25  
**Status:** Draft — execute **before** `v0.9.0`  
**Target Version:** 0.8.1

## Goals

Eliminate every critical privilege-boundary, data-loss, race-condition, and silent-failure defect identified in the v0.8.0 adversarial audit **before** expanding `ulum-helper` or adding new cleanup/update capabilities.

### 1. Privilege-Boundary Hardening (`ulum-helper` & Polkit)
- **`repo-copy` validation:** Restrict `<src>` in `src/ulum/utils/helper.py` to regular, non-symlink files owned by `PKEXEC_UID` (or `root` when invoked directly) residing in either an allowed APT backup dir or a temporary staging file, **and** validate that every non-comment/non-blank line matches valid `.list` (`deb`/`deb-src`) or DEB822 `.sources` (`Types:`/`URIs:`/`Suites:`/`Components:`/`Signed-By:`/`Enabled:`/`Architectures:`) syntax — blocking arbitrary file exfiltration (e.g. `/etc/shadow` → world-readable `*.list`) and arbitrary repo injection.
- **`deb-install` validation:** Require `dpkg-deb -f <path> Package` == `"ulum"`, reject symlinks/world-writable parents, and verify file ownership (`PKEXEC_UID` or `root`).
- **`apt-upgrade` token safety:** Enforce source-specific token regex disallowing trailing `-` (which causes `apt-get install curl-` to *remove* `curl`) and `/` pocket-switching tokens inside `apt-upgrade`.
- **`rm-stale-lock` liveness re-check:** Inside `ulum-helper`, re-run `fuser` / PID-liveness check (treating `PermissionError` as alive) immediately before unlinking any of the 4 lock files — eliminating the unprivileged-check → root-unlink TOCTOU race.
- **Isolated Python wrapper:** Change `/usr/bin/ulum-helper` in `scripts/build_deb.sh` to `exec /usr/bin/python3 -I -m ulum.utils.helper "$@"` to block `PYTHONPATH` and user site-packages injection.
- **No silent direct-`pkexec` fallback:** In `src/ulum/utils/process.py`, when `/usr/bin/ulum-helper` is installed and `map_command_to_helper_args()` returns `None`, fail closed with a clear `PermissionError` (unless explicitly opted into dev override `ULUM_ALLOW_DIRECT_PKEXEC=1`).

### 2. Self-Update Trust & Redirect Hardening
- Add a custom `urllib.request.HTTPRedirectHandler` in `src/ulum/utils/self_update.py` validating `https://` scheme and `ALLOWED_DOWNLOAD_HOSTS` on **every redirect hop**, not just the initial URL.
- Remove the loose `r"\b([a-fA-F0-9]{64})\b"` fallback regex; require an explicit `SHA256` label match (with bundled Ed25519 / Sigstore verification planned for `v0.11.0`).
- Re-verify `target_deb` SHA256 immediately before invoking `deb-install` if `archive_current_package()` ran in between.

### 3. Data-Safety & Cleanup Guardrails
- **`SafetyValidator` fail-closed:** Replace `except Exception: pass` inside `SYSTEM_BLACKLIST` and `get_protected_user_paths()` checks (`src/ulum/removal/safety.py`) with `return False, ...`.
- **Symlink/TOCTOU-safe deletion:** In `src/ulum/utils/fs.py` and `src/ulum/removal/executor.py`, use `os.open(..., O_RDONLY | O_DIRECTORY | O_NOFOLLOW)` checks before recursive deletion and never follow symlinks.
- **Expand `GENERIC_SYSTEM_DIRS` in `src/ulum/removal/leftovers.py`:** Protect `git`, `Code`, `ssh`, `gnupg`, `keyrings`, `mozilla`, `google-chrome`, `BraveSoftware`, `JetBrains`, `docker`, `obs-studio`, `discord`, `VirtualBox`, `go-build`, `npm`, `cargo`, `rustup` (case-insensitive comparison). Also cross-check `.desktop` `StartupWMClass=` / `Exec=` basenames before flagging `PROBABLE` candidates.
- **Preserve `config.toml` on parse error + atomic temp file:** On `tomllib.TOMLDecodeError` in `load_config()`, log a warning, keep a flag/backup instead of silently letting `save_config()` overwrite the corrupt file; switch `save_config()` from fixed `.tmp` to `tempfile.NamedTemporaryFile(dir=path.parent, delete=False)`.

### 4. Concurrency, Caching, Logging & Packaging Reliability
- **SQLite busy timeout:** Add `PRAGMA busy_timeout = 5000;` in `src/ulum/db/database.py`.
- **Cross-process operation lock:** Add `src/ulum/utils/oplock.py` using `fcntl.flock` on `~/.local/share/ulum/ulum.lock` for mutating update/removal/cleanup/repair commands so GUI, CLI, and systemd timers never collide.
- **Rotating file logs:** Add `RotatingFileHandler` (`~/.local/state/ulum/ulum.log`, 1 MB × 3 backups) in `src/ulum/utils/logging.py` so GUI failures launched from the Start Menu are diagnosable.
- **`apt-get update` failure surfacing:** In `src/ulum/adapters/apt.py`, when pre-upgrade `apt-get update` fails, attach a clear warning to `ExecutionResult.stderr`/`stdout` (or abort unless `--allow-stale-index` — default: fail safely with clear message on exit `!= 0` for bulk update).
- **Empty-scan protection:** In `Orchestrator.scan_all()`, do not prune all DB rows for a source if an adapter unexpectedly returns `0` packages when previous DB count was `> 0` unless confirmed by an explicit check (logs warning and preserves previous inventory).
- **Smart cache invalidation:** In `Orchestrator.check_updates_detailed()`, invalidate the 1-hour cache whenever `/var/lib/dpkg/status` `mtime` is newer than `last_check_at`.
- **Dynamic `SUPPORTED_DISTROS`:** Match LTS/major families (`24.04*`, `22*`) instead of hardcoded point releases (`24.04.1`–`.3`).
- **DB history retention:** Add `Repository.prune_history(max_rows: int = 1000)` to bound table growth over time.
- **`.deb` packaging compliance (`lintian` & `desktop-file-validate`):**
  - Replace obsolete `policykit-1 | polkitd` with `polkitd | policykit-1, pkexec` and add `Recommends: dpkg-repack` in `scripts/build_deb.sh`.
  - Install `/usr/share/doc/ulum/copyright` (from `LICENSE`) and `/usr/share/doc/ulum/changelog.gz` (from `CHANGELOG.md`) to eliminate both `lintian` **E:** errors.
  - Wrap `DEBIAN/control` extended description lines to `<= 80` columns, enforce `umask 022` / `chmod 0755` on all directories and `/usr/bin/*` wrappers (eliminating `0775` warnings), and add `postinst`/`prerm` maintainer scripts.
  - Fix `assets/ulum.desktop` `Categories=System;PackageManager;` (single main category per `desktop-file-validate`).
  - Flag public maintainer email in `DEBIAN/control` for owner confirmation before public tag.
- **Automatic SQLite pre-migration backup:** Before `run_migrations()` upgrades a database whose `user_version < CURRENT_SCHEMA_VERSION`, write an atomic backup (`<db>.bak-v<old>`) so schema upgrades are always recoverable.
- **PR CI workflow & supply-chain hygiene:** Add `.github/workflows/ci.yml` running `pytest`, `lintian`, `desktop-file-validate`, `ruff`/`bandit` (if installed/configured), and real `dpkg -i` + `ulum-helper` rejection smoke test on every PR; remove the unused `actions/setup-python@v5` mismatch in `release.yml` and pin GitHub Actions to verified commit SHAs.
- **Doc & local dev hygiene:** Update stale `README.md` example (`v0.6.2` / `Schema v3`, missing `test_v080_features.py` row) and document recreating `.venv` if moved.

## Constraints

- Python `>=3.12`; zero new runtime dependencies.
- Preserve all valid existing `ulum-helper` and CLI/GUI workflows.
- Must ship and pass CI **before** starting `v0.9.0`.
