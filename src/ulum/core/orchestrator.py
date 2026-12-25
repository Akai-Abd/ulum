import asyncio
import datetime
import errno
import inspect
import json
import os
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from ulum.adapters.apt import AptAdapter
from ulum.adapters.appimage import AppImageAdapter
from ulum.adapters.base import BaseAdapter
from ulum.adapters.devtools import CargoAdapter, NpmGlobalAdapter, PipxAdapter, UvToolAdapter
from ulum.adapters.dnf import DnfAdapter
from ulum.adapters.flatpak import FlatpakAdapter
from ulum.adapters.fwupd import FwupdAdapter
from ulum.adapters.pacman import PacmanAdapter
from ulum.adapters.snap import SnapAdapter
from ulum.core.backend import detect_backend
from ulum.core.config import UlumConfig, normalize_qualified_id, save_config
from ulum.core.health_diff import capture_system_baseline, compute_health_diff
from ulum.core.models import (
    ApplicationRecord,
    ExecutionResult,
    RemovalPlan,
    ScopeType,
    SourceType,
    UpdateRecord,
    is_security_only,
)
from ulum.db.repository import Repository
from ulum.removal.executor import RemovalExecutor
from ulum.removal.kernels import KernelCleaner
from ulum.removal.planner import RemovalPlanner
from ulum.utils.helper import (
    _COMMIT_SHA_RE,
    map_command_to_helper_args,
    parse_phase_marker,
    validate_batch_manifest,
)
from ulum.utils.logging import logger
from ulum.utils.process import HELPER_BIN_PATH, run_cmd_stream

_DPKG_STATUS_PATH = Path("/var/lib/dpkg/status")
_NATIVE_DB_PATHS = (
    _DPKG_STATUS_PATH,
    Path("/var/lib/rpm/rpmdb.sqlite"),
    Path("/var/lib/rpm/Packages"),
    Path("/var/lib/pacman/local"),
)
_APT_CACHE_DIR = Path("/var/cache/apt/archives")
_BACKOFF_SETTING_KEY = "source_backoff_state"
_BACKOFF_BASE_SECONDS = 60.0
_BACKOFF_MAX_SECONDS = 3600.0
_OFFLINE_ERROR_MARKERS = (
    "timed out",
    "timeout",
    "network",
    "offline",
    "unreachable",
    "temporary failure resolving",
    "could not resolve",
    "name or service not known",
    "connection refused",
    "connection reset",
    "failed to fetch",
    "no route to host",
    "dial tcp",
    "cannot resolve",
    "unable to connect",
    "unable to load summary from remote",
    "cannot communicate with server",
)
_NETWORK_ERRNOS = frozenset(
    err
    for err in (
        getattr(errno, "ENETUNREACH", None),
        getattr(errno, "EHOSTUNREACH", None),
        getattr(errno, "ETIMEDOUT", None),
        getattr(errno, "ECONNREFUSED", None),
        getattr(errno, "ECONNRESET", None),
        getattr(errno, "ENETDOWN", None),
        getattr(errno, "EAI_AGAIN", None),
    )
    if err is not None
)


def _is_offline_or_timeout_error(exc: BaseException) -> bool:
    """Return True when an adapter exception represents a transient offline/timeout failure."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, subprocess.TimeoutExpired, ConnectionError)):
        return True
    if isinstance(exc, OSError) and getattr(exc, "errno", None) in _NETWORK_ERRNOS:
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in _OFFLINE_ERROR_MARKERS)


def _normalize_utc(dt: datetime.datetime) -> datetime.datetime:
    return dt.replace(tzinfo=datetime.timezone.utc) if dt.tzinfo is None else dt


def _is_dpkg_status_newer(last_dt: datetime.datetime) -> bool:
    last_ts = _normalize_utc(last_dt).timestamp()
    for db_path in _NATIVE_DB_PATHS:
        try:
            if os.stat(str(db_path)).st_mtime > last_ts:
                return True
        except OSError:
            continue
    return False

def _run_async(coro):
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop and loop.is_running():
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()
    return asyncio.run(coro)


def should_prompt_update_confirmation(
    require_confirmation: bool,
    has_critical_warning: bool,
    yes_flag: bool = False,
) -> bool:
    """Return True if an update should prompt for interactive confirmation."""
    if yes_flag:
        return False
    return bool(require_confirmation or has_critical_warning)


def _is_helper_available() -> bool:
    return HELPER_BIN_PATH.is_file() and os.access(HELPER_BIN_PATH, os.X_OK)


class Orchestrator:
    def __init__(self, repo: Repository, config: UlumConfig):
        self.repo = repo
        self.config = config
        self.adapters: Dict[str, BaseAdapter] = {
            "apt": AptAdapter(),
            "dnf": DnfAdapter(),
            "pacman": PacmanAdapter(),
            "flatpak": FlatpakAdapter(),
            "snap": SnapAdapter(),
            "appimage": AppImageAdapter(),
            "fwupd": FwupdAdapter(),
            "pipx": PipxAdapter(),
            "uv": UvToolAdapter(),
            "npm": NpmGlobalAdapter(),
            "cargo": CargoAdapter(),
        }
        self._last_download_summary: Optional[Dict[str, Any]] = None
        self._last_health_diff: Optional[Dict[str, Any]] = None

    def get_available_adapters(self) -> Dict[str, BaseAdapter]:
        return {
            name: adp
            for name, adp in self.adapters.items()
            if name in self.config.enabled_adapters and adp.is_available()
        }

    async def _scan_source_async(
        self, name: str, adapter: BaseAdapter, timeout: float
    ) -> Tuple[str, List[ApplicationRecord], float, Optional[str]]:
        start_time = time.perf_counter()
        try:
            apps = await asyncio.wait_for(
                asyncio.to_thread(adapter.list_installed),
                timeout=timeout,
            )
            elapsed = time.perf_counter() - start_time
            return (name, apps, elapsed, None)
        except asyncio.TimeoutError:
            elapsed = time.perf_counter() - start_time
            logger.error("Adapter '%s' timed out scanning after %.1fs", name, timeout)
            return (name, [], elapsed, f"Timed out after {int(timeout)}s")
        except Exception as e:
            elapsed = time.perf_counter() - start_time
            logger.error("Failed scanning installed packages for '%s': %s", name, e)
            return (name, [], elapsed, str(e))

    async def _scan_all_parallel(self, active_adapters: Dict[str, BaseAdapter], timeout: float):
        tasks = [
            self._scan_source_async(name, adapter, timeout=timeout)
            for name, adapter in active_adapters.items()
        ]
        return await asyncio.gather(*tasks)

    def scan_all(self, timeout: float = 30.0, sources: Optional[List[str]] = None) -> Dict[str, int]:
        active = self.get_available_adapters()
        if sources is not None:
            wanted = set(sources)
            active = {name: adp for name, adp in active.items() if name in wanted}
        if not active:
            return {}
        results = _run_async(self._scan_all_parallel(active, timeout=timeout))
        counts: Dict[str, int] = {}
        for name, apps, elapsed, err in results:
            if err is None:
                if not apps:
                    existing_count = len(self.repo.get_applications(source=name))
                    if existing_count > 0:
                        logger.warning(
                            "Adapter '%s' returned 0 installed packages while DB holds %d; "
                            "preserving existing inventory.",
                            name,
                            existing_count,
                        )
                        counts[name] = existing_count
                        continue
                self.repo.save_applications(apps, prune_source=name)
                counts[name] = len(apps)
            else:
                logger.error("Scan error for '%s': %s", name, err)
        if sources is None:
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            self.repo.set_setting("last_scan_at", now_iso)
        try:
            self.repo.prune_history(max_rows=1000)
        except Exception as e:
            logger.debug("History prune skipped after scan: %s", e)
        return counts

    def _load_backoff_state(self) -> Dict[str, Dict[str, Any]]:
        try:
            raw = self.repo.get_setting(_BACKOFF_SETTING_KEY)
            if not raw:
                return {}
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                return {}
            return {
                str(k): v
                for k, v in parsed.items()
                if isinstance(v, dict)
            }
        except Exception as e:
            logger.debug("Failed loading source backoff state: %s", e)
            return {}

    def _save_backoff_state(self, state: Dict[str, Dict[str, Any]]) -> None:
        try:
            self.repo.set_setting(_BACKOFF_SETTING_KEY, json.dumps(state))
        except Exception as e:
            logger.debug("Failed saving source backoff state: %s", e)

    @staticmethod
    def _active_backoff_entry(
        state: Dict[str, Dict[str, Any]],
        source: str,
        now: datetime.datetime,
    ) -> Optional[Tuple[Dict[str, Any], int]]:
        entry = state.get(source)
        if not isinstance(entry, dict):
            return None
        next_retry_raw = entry.get("next_retry_at")
        if not next_retry_raw:
            return None
        try:
            next_retry_dt = _normalize_utc(datetime.datetime.fromisoformat(str(next_retry_raw)))
        except Exception:
            return None
        if now < next_retry_dt:
            remaining = max(1, int((next_retry_dt - now).total_seconds()))
            return entry, remaining
        return None

    @staticmethod
    def _parse_failures(entry: Any, default: int = 0) -> int:
        if not isinstance(entry, dict):
            return default
        raw = entry.get("failures", default)
        if isinstance(raw, bool):
            return default
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _record_source_offline_failure(
        state: Dict[str, Dict[str, Any]],
        source: str,
        error: str,
        now: datetime.datetime,
    ) -> Dict[str, Any]:
        prev = state.get(source)
        prev_failures = Orchestrator._parse_failures(prev, default=0)
        failures = prev_failures + 1
        cooldown = min(_BACKOFF_BASE_SECONDS * (2 ** min(failures - 1, 10)), _BACKOFF_MAX_SECONDS)
        next_retry_dt = now + datetime.timedelta(seconds=cooldown)
        entry = {
            "failures": failures,
            "backoff_seconds": cooldown,
            "last_failure_at": now.isoformat(),
            "next_retry_at": next_retry_dt.isoformat(),
            "last_error": error,
        }
        state[source] = entry
        return entry

    async def _check_source_async(
        self,
        name: str,
        adapter: BaseAdapter,
        refresh: bool,
        timeout: float,
        cached_apps: Optional[Any] = None,
        allow_root_refresh: bool = True,
    ) -> Tuple[str, List[UpdateRecord], float, Optional[str], bool]:
        start_time = time.perf_counter()
        try:
            sig_params = inspect.signature(adapter.check_updates).parameters
            kwargs: Dict[str, Any] = {"refresh": refresh}
            if cached_apps and "installed_apps" in sig_params:
                kwargs["installed_apps"] = cached_apps
            if "allow_root_refresh" in sig_params:
                kwargs["allow_root_refresh"] = allow_root_refresh
            upds = await asyncio.wait_for(
                asyncio.to_thread(adapter.check_updates, **kwargs),
                timeout=timeout,
            )
            elapsed = time.perf_counter() - start_time
            filtered = [
                u for u in upds
                if u.application.qualified_id not in self.config.excluded_packages
            ]
            return (name, filtered, elapsed, None, False)
        except asyncio.TimeoutError:
            elapsed = time.perf_counter() - start_time
            logger.error("Adapter '%s' timed out checking updates after %.1fs", name, timeout)
            return (name, [], elapsed, f"Timed out after {int(timeout)}s", True)
        except Exception as e:
            elapsed = time.perf_counter() - start_time
            logger.error("Failed checking updates for '%s': %s", name, e)
            return (name, [], elapsed, str(e), _is_offline_or_timeout_error(e))

    async def _check_all_parallel(
        self,
        active_adapters: Dict[str, BaseAdapter],
        refresh: bool,
        timeout: float,
        cached_by_source: Optional[Dict[str, Any]] = None,
        allow_root_refresh: bool = True,
    ):
        tasks = [
            self._check_source_async(
                name,
                adapter,
                refresh=refresh,
                timeout=timeout,
                cached_apps=(cached_by_source or {}).get(name),
                allow_root_refresh=allow_root_refresh,
            )
            for name, adapter in active_adapters.items()
        ]
        return await asyncio.gather(*tasks)

    def check_updates_detailed(
        self,
        refresh: bool = False,
        source: Optional[str] = None,
        timeout: float = 30.0,
        now: Optional[datetime.datetime] = None,
        allow_root_refresh: bool = True,
    ) -> Dict[str, Any]:
        active_adapters = self.get_available_adapters()
        if source:
            if source in self.adapters and self.adapters[source].is_available():
                active_adapters = {source: self.adapters[source]}
            else:
                active_adapters = {}

        # 1-hour cache check when not refreshing and inspecting all sources
        CACHE_TTL_SECONDS = 3600
        now_dt = _normalize_utc(now) if now is not None else datetime.datetime.now(datetime.timezone.utc)
        last_check_str = self.repo.get_setting("last_check_at")
        last_adapters_str = self.repo.get_setting("last_check_adapters")
        current_adapters_key = ",".join(sorted(active_adapters.keys()))
        adapters_match = (not last_adapters_str) or (last_adapters_str == current_adapters_key)

        if not refresh and not source and last_check_str and adapters_match:
            try:
                last_dt = _normalize_utc(datetime.datetime.fromisoformat(last_check_str))
                age = (now_dt - last_dt).total_seconds()
                if age < CACHE_TTL_SECONDS and not _is_dpkg_status_newer(last_dt):
                    cached_data = self.repo.get_updates(include_deferred=True)
                    cached_updates: List[UpdateRecord] = []
                    cached_deferred: List[UpdateRecord] = []
                    app_map = {(a.source.value, a.source_scope.value, a.package_id): a for a in self.repo.get_applications()}
                    for row in cached_data:
                        src_enum = SourceType(row["source"]) if row["source"] in [s.value for s in SourceType] else SourceType.APT
                        raw_scope = row.get("source_scope") or "system"
                        scope_enum = ScopeType(raw_scope) if raw_scope in [s.value for s in ScopeType] else ScopeType.SYSTEM
                        app = app_map.get((row["source"], scope_enum.value, row["package_id"])) or ApplicationRecord(
                            source=src_enum,
                            source_scope=scope_enum,
                            package_id=row["package_id"],
                            display_name=row.get("display_name") or row["package_id"],
                            installed_version=row["current_version"],
                        )
                        if app.qualified_id in self.config.excluded_packages:
                            continue
                        rec = UpdateRecord(
                            application=app,
                            available_version=row["available_version"],
                            details=row.get("details"),
                            urgency=row.get("urgency", "Unknown"),
                            download_size_bytes=row.get("download_size_bytes"),
                            update_status=row.get("update_status", "available") or "available",
                            deferral_note=row.get("deferral_note"),
                        )
                        if rec.update_status == "available":
                            cached_updates.append(rec)
                        else:
                            cached_deferred.append(rec)
                    return {
                        "updates": cached_updates,
                        "deferred_updates": cached_deferred,
                        "source_status": {},
                        "download_summary": self._last_download_summary
                        or {
                            "total_bytes": sum(
                                int(u.download_size_bytes or 0) for u in cached_updates
                            ),
                            "formatted_size": "",
                            "is_large_download": False,
                            "warning": None,
                            "breakdown": {},
                        },
                        "is_cached": True,
                        "cache_age_seconds": age,
                    }
            except Exception as e:
                logger.debug("Failed reading cached updates: %s", e)

        backoff_state = self._load_backoff_state()
        adapters_to_run: Dict[str, BaseAdapter] = {}
        source_status: Dict[str, dict] = {}
        for name, adapter in active_adapters.items():
            active_backoff = self._active_backoff_entry(backoff_state, name, now_dt)
            if active_backoff is not None:
                entry, remaining_s = active_backoff
                failures = max(1, self._parse_failures(entry, default=1))
                logger.info(
                    "Skipping '%s' update check during offline backoff (%ds remaining, %d failure(s)).",
                    name,
                    remaining_s,
                    failures,
                )
                source_status[name] = {
                    "status": "skipped",
                    "elapsed": 0.0,
                    "count": 0,
                    "error": f"In offline backoff ({remaining_s}s remaining; {failures} consecutive failure(s))",
                    "backoff_remaining_seconds": remaining_s,
                    "consecutive_failures": failures,
                    "next_retry_at": entry.get("next_retry_at"),
                }
            else:
                adapters_to_run[name] = adapter

        # Pre-load cached DB applications per source to avoid redundant full inventory scans
        cached_by_source: Dict[str, Any] = {}
        for src_name in adapters_to_run:
            try:
                apps_for_src = self.repo.get_applications(source=src_name)
                if apps_for_src:
                    if src_name == "flatpak":
                        cached_by_source[src_name] = apps_for_src
                    elif src_name in ("apt", "snap", "dnf", "pacman"):
                        cached_by_source[src_name] = {a.package_id: a for a in apps_for_src}
            except Exception as e:
                logger.debug("Could not load cached apps for '%s': %s", src_name, e)

        # Run concurrent parallel checks across non-backed-off active adapters
        results = (
            _run_async(
                self._check_all_parallel(
                    adapters_to_run,
                    refresh=refresh,
                    timeout=timeout,
                    cached_by_source=cached_by_source,
                    allow_root_refresh=allow_root_refresh,
                )
            )
            if adapters_to_run
            else []
        )

        all_updates: List[UpdateRecord] = []
        actionable_updates: List[UpdateRecord] = []
        deferred_updates: List[UpdateRecord] = []
        backoff_changed = False
        for name, upds, elapsed, err, is_offline in results:
            if err is None:
                if name in backoff_state:
                    backoff_state.pop(name, None)
                    backoff_changed = True
                all_updates.extend(upds)
                src_actionable = [
                    u for u in upds
                    if (getattr(u, "update_status", "available") or "available") == "available"
                ]
                src_deferred = [
                    u for u in upds
                    if (getattr(u, "update_status", "available") or "available") != "available"
                ]
                actionable_updates.extend(src_actionable)
                deferred_updates.extend(src_deferred)
                st_ok: Dict[str, Any] = {
                    "status": "success",
                    "elapsed": elapsed,
                    "count": len(src_actionable),
                    "error": None,
                }
                adapter_notice = getattr(adapters_to_run.get(name), "last_notice", None)
                if adapter_notice:
                    st_ok["notice"] = adapter_notice
                source_status[name] = st_ok
            else:
                st_entry: Dict[str, Any] = {
                    "status": "failed",
                    "elapsed": elapsed,
                    "count": 0,
                    "error": err,
                }
                if is_offline:
                    bf_entry = self._record_source_offline_failure(backoff_state, name, err, now_dt)
                    backoff_changed = True
                    st_entry["consecutive_failures"] = bf_entry["failures"]
                    st_entry["next_retry_at"] = bf_entry["next_retry_at"]
                source_status[name] = st_entry

        if backoff_changed:
            self._save_backoff_state(backoff_state)

        all_succeeded = bool(source_status) and all(st["status"] == "success" for st in source_status.values())
        if source is None and all_succeeded:
            self.repo.save_updates(all_updates, clear_previous=True)
            self.repo.set_setting("last_check_at", now_dt.isoformat())
            self.repo.set_setting("last_check_adapters", current_adapters_key)
        else:
            for name, st in source_status.items():
                if st["status"] == "success":
                    self.repo.delete_updates_by_source(name)
            self.repo.save_updates(all_updates, clear_previous=False)

        dl_summary = self._compute_download_summary(adapters_to_run, use_cached=True)
        if source is None and all_succeeded:
            self._last_download_summary = dl_summary

        return {
            "updates": actionable_updates,
            "deferred_updates": deferred_updates,
            "source_status": source_status,
            "download_summary": dl_summary,
            "is_cached": False,
            "cache_age_seconds": 0.0,
        }

    def check_updates(
        self,
        refresh: bool = False,
        source: Optional[str] = None,
        timeout: float = 30.0,
        now: Optional[datetime.datetime] = None,
    ) -> List[UpdateRecord]:
        return self.check_updates_detailed(refresh=refresh, source=source, timeout=timeout, now=now)["updates"]

    def _compute_download_summary(
        self, adapters: Dict[str, BaseAdapter], use_cached: bool = False
    ) -> Dict[str, Any]:
        from ulum.cli.display import format_bytes
        total_bytes = 0
        breakdown: Dict[str, Dict[str, Any]] = {}
        for name, adapter in adapters.items():
            if hasattr(adapter, "get_download_size"):
                try:
                    sig = inspect.signature(adapter.get_download_size)
                    if "use_cached" in sig.parameters:
                        sz = adapter.get_download_size(use_cached=use_cached)
                    else:
                        sz = adapter.get_download_size()
                except Exception:
                    sz = 0
                total_bytes += sz
                breakdown[name] = {"bytes": sz, "formatted": format_bytes(sz)}
                try:
                    self.repo.record_download_estimate(source=name, estimated_bytes=sz)
                except Exception as e:
                    logger.debug("Failed recording download estimate for '%s': %s", name, e)
            else:
                breakdown[name] = {"bytes": 0, "formatted": "0 B"}

        is_large = total_bytes > (1024 * 1024 * 1024)  # > 1 GB
        warning_msg = (
            f"Notice: Large download ({format_bytes(total_bytes)}) detected. Metered connection caution."
            if is_large else None
        )
        return {
            "total_bytes": total_bytes,
            "formatted_size": format_bytes(total_bytes),
            "is_large_download": is_large,
            "warning": warning_msg,
            "breakdown": breakdown,
        }

    def get_update_download_summary(self, use_cached: bool = False) -> Dict[str, Any]:
        """Calculates total estimated download size and flags metered connection cautions."""
        if use_cached and self._last_download_summary is not None:
            return self._last_download_summary
        return self._compute_download_summary(self.get_available_adapters(), use_cached=use_cached)

    def get_apt_holds(self) -> List[str]:
        """Return packages natively held via the active distro backend (read-only)."""
        return detect_backend().get_native_holds()

    def get_changelog(self, identifier: str, scope: Optional[str] = None) -> str:
        """Fetch changelog / release notes text for a qualified package ID."""
        if ":" in identifier:
            src, pkg = identifier.split(":", 1)
        else:
            app = self.repo.get_application_by_id(identifier, scope=scope)
            src, pkg = (app.source.value, app.package_id) if app else ("apt", identifier)
        adapter = self.adapters.get(src)
        if not adapter or not adapter.is_available():
            return f"Source '{src}' is not available on this system."
        if not hasattr(adapter, "get_changelog"):
            return f"Changelogs are not supported for '{src}' packages."
        sig = inspect.signature(adapter.get_changelog)
        if "scope" in sig.parameters and scope:
            return str(adapter.get_changelog(pkg, scope=scope))
        return str(adapter.get_changelog(pkg))

    def add_exclusion(self, identifier: str) -> str:
        """Add a normalized qualified package ID to config.excluded_packages and persist atomically."""
        norm = normalize_qualified_id(identifier)
        if norm not in self.config.excluded_packages:
            self.config.excluded_packages.append(norm)
            save_config(self.config)
        return norm

    def remove_exclusion(self, identifier: str) -> bool:
        """Remove a normalized qualified package ID from config.excluded_packages and persist atomically."""
        norm = normalize_qualified_id(identifier)
        if norm in self.config.excluded_packages:
            self.config.excluded_packages = [p for p in self.config.excluded_packages if p != norm]
            save_config(self.config)
            return True
        return False

    def ignore_leftover(self, path_str: str) -> str:
        """Persist a normalized residual leftover path in config.ignored_leftovers so future scans skip it."""
        from pathlib import Path
        cleaned = str(path_str).strip()
        if not cleaned:
            raise ValueError("Leftover path cannot be empty.")
        norm = str(Path(cleaned).expanduser().resolve())
        if norm not in self.config.ignored_leftovers:
            self.config.ignored_leftovers.append(norm)
            save_config(self.config)
        return norm

    def unignore_leftover(self, path_str: str) -> bool:
        from pathlib import Path
        cleaned = str(path_str).strip()
        if not cleaned:
            return False
        norm = str(Path(cleaned).expanduser().resolve())
        if norm in self.config.ignored_leftovers or cleaned in self.config.ignored_leftovers:
            self.config.ignored_leftovers = [
                p for p in self.config.ignored_leftovers if p not in (norm, cleaned)
            ]
            save_config(self.config)
            return True
        return False

    def _is_update_cache_stale(self, ttl_seconds: int = 3600) -> bool:
        last_check_str = self.repo.get_setting("last_check_at")
        if not last_check_str:
            return False
        try:
            last_dt = _normalize_utc(datetime.datetime.fromisoformat(last_check_str))
            age = (datetime.datetime.now(datetime.timezone.utc) - last_dt).total_seconds()
            return age >= ttl_seconds or _is_dpkg_status_newer(last_dt)
        except Exception:
            return True

    def execute_updates(
        self,
        targets: Optional[List[str]] = None,
        source: Optional[str] = None,
        security_only: bool = False,
        dry_run: bool = False,
        on_line=None,
        cancel_event=None,
        target_scopes: Optional[Dict[str, str]] = None,
        unattended: bool = False,
    ) -> List[Tuple[str, ExecutionResult]]:
        def _resolve_scope(src: str, pkg: str) -> Optional[str]:
            if target_scopes:
                qid = f"{src}:{pkg}"
                if qid in target_scopes:
                    return target_scopes[qid]
            try:
                matches = [
                    u.get("source_scope")
                    for u in self.repo.get_updates(source=src)
                    if u.get("package_id") == pkg and u.get("source_scope")
                ]
                unique = set(matches)
                if len(unique) == 1:
                    return next(iter(unique))
            except Exception:
                pass
            return None

        def _snapshot_pending(src: str) -> Dict[Tuple[str, str], dict]:
            snap: Dict[Tuple[str, str], dict] = {}
            try:
                for row in self.repo.get_updates(source=src):
                    scope_val = row.get("source_scope") or "system"
                    pkg_val = row.get("package_id")
                    if pkg_val:
                        snap[(scope_val, pkg_val)] = row
            except Exception as e:
                logger.debug("Failed snapshotting pending updates for '%s': %s", src, e)
            return snap

        def _lookup_pending(
            snap: Dict[Tuple[str, str], dict],
            pkg: str,
            scope: Optional[str],
        ) -> Optional[dict]:
            if scope and (scope, pkg) in snap:
                return snap[(scope, pkg)]
            matches = [row for (_sc, p), row in snap.items() if p == pkg]
            return matches[0] if len(matches) == 1 else None

        def _build_update_metadata(
            pkg_scope: Optional[str],
            pending_row: Optional[dict],
            rollback_meta: Optional[Dict[str, Any]] = None,
            src: Optional[str] = None,
        ) -> Optional[str]:
            meta: Dict[str, Any] = {}
            if pkg_scope:
                meta["source_scope"] = pkg_scope
            if pending_row and pending_row.get("urgency"):
                meta["urgency"] = pending_row["urgency"]
            if src == "fwupd":
                meta["reboot_required"] = True
            if rollback_meta:
                meta.update(rollback_meta)
            return json.dumps(meta) if meta else None

        def _capture_rollback_meta(
            adapter: BaseAdapter,
            src: str,
            pkg: str,
            pkg_scope: Optional[str],
        ) -> Dict[str, Any]:
            extra: Dict[str, Any] = {}
            try:
                if src == "snap" and hasattr(adapter, "get_active_revision"):
                    rev = adapter.get_active_revision(pkg)
                    if rev:
                        extra["prev_revision"] = rev
                elif src == "flatpak" and hasattr(adapter, "get_active_commit"):
                    commit = adapter.get_active_commit(pkg, scope=pkg_scope or "system")
                    if commit:
                        extra["prev_commit"] = commit
            except Exception as exc:
                logger.debug("Failed capturing rollback metadata for %s:%s: %s", src, pkg, exc)
            return extra

        def _invoke_execute(adapter: BaseAdapter, pkgs):
            sig = inspect.signature(adapter.execute_update)
            kwargs: Dict[str, Any] = {}
            if "on_line" in sig.parameters and on_line is not None:
                kwargs["on_line"] = on_line
            if "cancel_event" in sig.parameters and cancel_event is not None:
                kwargs["cancel_event"] = cancel_event
            return adapter.execute_update(pkgs, **kwargs)
        self._last_health_diff = None
        baseline: Optional[Dict[str, Any]] = None
        ran_any_live = False
        results: List[Tuple[str, ExecutionResult]] = []
        active_adapters = self.get_available_adapters()
        resolved_scopes: Dict[str, str] = dict(target_scopes or {})

        if security_only:
            excluded = set(self.config.excluded_packages)
            pending_upds = self.repo.get_updates(source=source)
            if not pending_upds and not dry_run and self.repo.get_setting("last_check_at") is None:
                self.check_updates_detailed(refresh=True, source=source)
                pending_upds = self.repo.get_updates(source=source)
            sec_targets: List[str] = []
            seen_sec: set[str] = set()
            scopes_by_qid: Dict[str, set[str]] = {}
            for u in pending_upds:
                if not is_security_only(u.get("urgency", "Unknown")):
                    continue
                qid = f"{u['source']}:{u['package_id']}"
                if qid in excluded:
                    continue
                if u.get("source_scope"):
                    scopes_by_qid.setdefault(qid, set()).add(u["source_scope"])
                if qid not in seen_sec:
                    seen_sec.add(qid)
                    sec_targets.append(qid)
            for qid, qscopes in scopes_by_qid.items():
                if len(qscopes) == 1 and qid not in resolved_scopes:
                    resolved_scopes[qid] = next(iter(qscopes))
            target_scopes = resolved_scopes
            if not sec_targets:
                logger.info("No security updates found.")
                return []
            if targets:
                sec_set = set(sec_targets)
                filtered_targets = []
                for t in targets:
                    if ":" in t:
                        norm = t
                    else:
                        app = self.repo.get_application_by_id(t)
                        norm = f"{app.source.value}:{app.package_id}" if app else f"apt:{t}"
                    if norm in sec_set:
                        filtered_targets.append(norm)
                if not filtered_targets:
                    logger.info("None of the requested targets are security updates.")
                    return []
                targets = filtered_targets
            else:
                targets = sec_targets

        try:
            if targets:
                # Group target package IDs by source
                grouped: Dict[str, List[str]] = {}
                for t in targets:
                    if ":" in t:
                        src, pkg = t.split(":", 1)
                    else:
                        app = self.repo.get_application_by_id(t)
                        src, pkg = (app.source.value, app.package_id) if app else ("apt", t)
                    grouped.setdefault(src, []).append(pkg)

                for src, pkgs in grouped.items():
                    if unattended and src == "fwupd":
                        reason = "Firmware updates (fwupd) are never allowed in unattended mode."
                        results.append(
                            (src, ExecutionResult(success=False, exit_code=1, stderr=reason, error_summary=reason))
                        )
                        continue
                    adapter = self.adapters.get(src)
                    if not adapter or not adapter.is_available():
                        reason = (
                            f"Unknown package source '{src}'"
                            if not adapter
                            else f"Adapter '{src}' is not available on this system"
                        )
                        res = ExecutionResult(success=False, exit_code=1, stderr=reason, error_summary=reason)
                        results.append((src, res))
                        continue
                    if adapter and adapter.is_available():
                        pending_snap = _snapshot_pending(src)
                        resolved_pkg_scopes = {pkg: _resolve_scope(src, pkg) for pkg in pkgs}
                        started = datetime.datetime.now(datetime.timezone.utc).isoformat()
                        rollback_by_pkg: Dict[str, Dict[str, Any]] = {}
                        if dry_run:
                            cmd = adapter.build_update_command(pkgs)
                            if cmd:
                                res = ExecutionResult(success=True, exit_code=0, stdout=f"Dry-run command: {' '.join(cmd)}")
                            else:
                                notice = (
                                    getattr(adapter, "last_notice", None)
                                    or f"No automated update command for '{src}' (read-only or unsupported)."
                                )
                                res = ExecutionResult(success=True, exit_code=0, stdout=f"Skipped ({src}): {notice}")
                        else:
                            if baseline is None:
                                baseline = capture_system_baseline()
                            for pkg in pkgs:
                                pkg_scope = resolved_pkg_scopes.get(pkg)
                                pending_row = _lookup_pending(pending_snap, pkg, pkg_scope)
                                if not pkg_scope and pending_row:
                                    pkg_scope = pending_row.get("source_scope")
                                rollback_by_pkg[pkg] = _capture_rollback_meta(adapter, src, pkg, pkg_scope)
                            if on_line:
                                on_line(f"[{src.upper()}] Updating {', '.join(pkgs)}...")
                            ran_any_live = True
                            res = _invoke_execute(adapter, pkgs)
                        finished = datetime.datetime.now(datetime.timezone.utc).isoformat()
                        if not dry_run:
                            if res.success:
                                for pkg in pkgs:
                                    self.repo.delete_update(src, pkg, scope=resolved_pkg_scopes.get(pkg))
                            for pkg in pkgs:
                                pkg_scope = resolved_pkg_scopes.get(pkg)
                                pending_row = _lookup_pending(pending_snap, pkg, pkg_scope)
                                if not pkg_scope and pending_row:
                                    pkg_scope = pending_row.get("source_scope")
                                prev_ver = pending_row.get("current_version") if pending_row else None
                                new_ver = pending_row.get("available_version") if pending_row else None
                                if prev_ver is None:
                                    try:
                                        app_rec = self.repo.get_application_by_id(f"{src}:{pkg}", scope=pkg_scope)
                                        if app_rec:
                                            prev_ver = app_rec.installed_version
                                            if not pkg_scope:
                                                pkg_scope = app_rec.source_scope.value
                                    except Exception:
                                        pass
                                self.repo.record_update_history(
                                    source=src,
                                    package_id=pkg,
                                    previous_version=prev_ver,
                                    new_version=new_ver,
                                    status="success" if res.success else "failed",
                                    exit_code=res.exit_code,
                                    started_at=started,
                                    finished_at=finished,
                                    error_summary=res.error_summary,
                                    metadata_json=_build_update_metadata(
                                        pkg_scope,
                                        pending_row,
                                        rollback_meta=rollback_by_pkg.get(pkg),
                                        src=src,
                                    ),
                                )
                                self.repo.record_operation_history(
                                    operation_type="update",
                                    target_id=f"{src}:{pkg}",
                                    source=src,
                                    status="success" if res.success else "failed",
                                    exit_code=res.exit_code,
                                    approved_plan_summary=f"Update {src}:{pkg}",
                                    started_at=started,
                                    finished_at=finished,
                                    error_summary=res.error_summary,
                                )
                        results.append((src, res))
            else:
                sources_to_run = [source] if source else list(active_adapters.keys())
                if unattended:
                    sources_to_run = [s for s in sources_to_run if s != "fwupd"]
                cache_stale = self._is_update_cache_stale()
                for src in sources_to_run:
                    adapter = self.adapters.get(src)
                    if not adapter or not adapter.is_available():
                        if source is not None:
                            reason = (
                                f"Unknown package source '{src}'"
                                if not adapter
                                else f"Adapter '{src}' is not available on this system"
                            )
                            results.append((src, ExecutionResult(success=False, exit_code=1, stderr=reason, error_summary=reason)))
                        continue
                    if adapter and adapter.is_available():
                        src_excluded = {p for p in self.config.excluded_packages if p.startswith(f"{src}:")}
                        pkg_scopes: Dict[str, Optional[str]] = {}
                        bulk_rows: List[dict] = []
                        if src_excluded:
                            cached_src = [] if cache_stale else self.repo.get_updates(source=src)
                            if cached_src:
                                pkgs = []
                                cached_snap: Dict[Tuple[str, str], dict] = {}
                                for u in cached_src:
                                    if f"{src}:{u['package_id']}" not in src_excluded:
                                        scope_val = u.get("source_scope") or "system"
                                        pkgs.append(u["package_id"])
                                        pkg_scopes[u["package_id"]] = u.get("source_scope")
                                        cached_snap[(scope_val, u["package_id"])] = u
                                bulk_rows = list(cached_snap.values())
                            else:
                                live_upds = adapter.check_updates(refresh=False)
                                pkgs = []
                                fresh_snap: Dict[Tuple[str, str], dict] = {}
                                for u in live_upds:
                                    if (getattr(u, "update_status", "available") or "available") != "available":
                                        continue
                                    if u.application.qualified_id not in src_excluded:
                                        scope_val = u.application.source_scope.value
                                        pkgs.append(u.application.package_id)
                                        pkg_scopes[u.application.package_id] = scope_val
                                        fresh_snap[(scope_val, u.application.package_id)] = {
                                            "source": src,
                                            "source_scope": scope_val,
                                            "package_id": u.application.package_id,
                                            "current_version": u.application.installed_version,
                                            "available_version": u.available_version,
                                            "urgency": getattr(u, "urgency", "Unknown"),
                                        }
                                bulk_rows = list(fresh_snap.values())
                            if not pkgs:
                                continue
                        else:
                            pkgs = None
                            bulk_rows = [] if cache_stale else list(_snapshot_pending(src).values())
                        started = datetime.datetime.now(datetime.timezone.utc).isoformat()
                        bulk_rollback: Dict[Tuple[Optional[str], str], Dict[str, Any]] = {}
                        if dry_run:
                            cmd = adapter.build_update_command(pkgs)
                            if cmd:
                                res = ExecutionResult(success=True, exit_code=0, stdout=f"Dry-run command: {' '.join(cmd)}")
                            else:
                                notice = (
                                    getattr(adapter, "last_notice", None)
                                    or f"No automated update command for '{src}' (read-only or unsupported)."
                                )
                                res = ExecutionResult(success=True, exit_code=0, stdout=f"Skipped ({src}): {notice}")
                        elif source is None and not adapter.build_update_command(pkgs):
                            notice = (
                                getattr(adapter, "last_notice", None)
                                or f"No automated update command for '{src}' (read-only or unsupported)."
                            )
                            logger.info("Skipping '%s' during bulk update: %s", src, notice)
                            if on_line:
                                on_line(f"[{src.upper()}] Skipped: {notice}")
                            continue
                        else:
                            if baseline is None:
                                baseline = capture_system_baseline()
                            for row in bulk_rows:
                                r_scope = row.get("source_scope")
                                r_pkg = row["package_id"]
                                bulk_rollback[(r_scope, r_pkg)] = _capture_rollback_meta(adapter, src, r_pkg, r_scope)
                            if on_line:
                                on_line(f"[{src.upper()}] Running bulk update...")
                            ran_any_live = True
                            res = _invoke_execute(adapter, pkgs)
                        finished = datetime.datetime.now(datetime.timezone.utc).isoformat()
                        if not dry_run:
                            if res.success:
                                if pkgs is not None:
                                    for pkg in pkgs:
                                        self.repo.delete_update(src, pkg, scope=pkg_scopes.get(pkg) or _resolve_scope(src, pkg))
                                else:
                                    self.repo.delete_updates_by_source(src, update_status="available")
                            if bulk_rows:
                                for row in bulk_rows:
                                    r_scope = row.get("source_scope")
                                    r_pkg = row["package_id"]
                                    self.repo.record_update_history(
                                        source=src,
                                        package_id=r_pkg,
                                        previous_version=row.get("current_version"),
                                        new_version=row.get("available_version"),
                                        status="success" if res.success else "failed",
                                        exit_code=res.exit_code,
                                        started_at=started,
                                        finished_at=finished,
                                        error_summary=res.error_summary,
                                        metadata_json=_build_update_metadata(
                                            r_scope,
                                            row,
                                            rollback_meta=bulk_rollback.get((r_scope, r_pkg)),
                                            src=src,
                                        ),
                                    )
                            else:
                                self.repo.record_update_history(
                                    source=src,
                                    package_id="<bulk>",
                                    previous_version=None,
                                    new_version=None,
                                    status="success" if res.success else "failed",
                                    exit_code=res.exit_code,
                                    started_at=started,
                                    finished_at=finished,
                                    error_summary=res.error_summary,
                                )
                            self.repo.record_operation_history(
                                operation_type="update",
                                target_id=f"{src}:<bulk>",
                                source=src,
                                status="success" if res.success else "failed",
                                exit_code=res.exit_code,
                                approved_plan_summary=f"Bulk update {src}",
                                started_at=started,
                                finished_at=finished,
                                error_summary=res.error_summary,
                            )
                        results.append((src, res))
        finally:
            if ran_any_live and baseline is not None:
                self._last_health_diff = compute_health_diff(baseline, capture_system_baseline())

        return results

    def execute_updates_batch(
        self,
        targets: Optional[List[str]] = None,
        source: Optional[str] = None,
        security_only: bool = False,
        dry_run: bool = False,
        on_line=None,
        cancel_event=None,
        target_scopes: Optional[Dict[str, str]] = None,
        unattended: bool = False,
    ) -> List[Tuple[str, ExecutionResult]]:
        """Execute privileged root updates in one ulum-helper batch-update session."""
        from ulum.core.preflight import check_power_state

        privileged_sources = frozenset({"apt", "dnf", "pacman", "snap", "flatpak", "fwupd"})
        active_adapters = self.get_available_adapters()
        resolved_scopes: Dict[str, str] = dict(target_scopes or {})
        results: List[Tuple[str, ExecutionResult]] = []

        if security_only:
            excluded = set(self.config.excluded_packages)
            pending_upds = self.repo.get_updates(source=source)
            if not pending_upds and not dry_run and self.repo.get_setting("last_check_at") is None:
                self.check_updates_detailed(refresh=True, source=source)
                pending_upds = self.repo.get_updates(source=source)
            sec_targets: List[str] = []
            seen_sec: set[str] = set()
            scopes_by_qid: Dict[str, set[str]] = {}
            for u in pending_upds:
                if not is_security_only(u.get("urgency", "Unknown")):
                    continue
                qid = f"{u['source']}:{u['package_id']}"
                if qid in excluded:
                    continue
                if u.get("source_scope"):
                    scopes_by_qid.setdefault(qid, set()).add(u["source_scope"])
                if qid not in seen_sec:
                    seen_sec.add(qid)
                    sec_targets.append(qid)
            for qid, qscopes in scopes_by_qid.items():
                if len(qscopes) == 1 and qid not in resolved_scopes:
                    resolved_scopes[qid] = next(iter(qscopes))
            if not sec_targets:
                logger.info("No security updates found.")
                return []
            if targets:
                sec_set = set(sec_targets)
                filtered_targets: List[str] = []
                for t in targets:
                    if ":" in t:
                        norm = t
                    else:
                        app = self.repo.get_application_by_id(t)
                        norm = f"{app.source.value}:{app.package_id}" if app else f"apt:{t}"
                    if norm in sec_set:
                        filtered_targets.append(norm)
                if not filtered_targets:
                    logger.info("None of the requested targets are security updates.")
                    return []
                targets = filtered_targets
            else:
                targets = sec_targets

        def _resolve_scopes(src: str, pkg: str) -> List[str]:
            qid = f"{src}:{pkg}"
            if qid in resolved_scopes:
                return [resolved_scopes[qid]]
            try:
                matches = {
                    u["source_scope"]
                    for u in self.repo.get_updates(source=src)
                    if u.get("package_id") == pkg and u.get("source_scope")
                }
                return sorted(matches)
            except Exception:
                return []

        def _resolve_scope(src: str, pkg: str) -> Optional[str]:
            scopes = _resolve_scopes(src, pkg)
            return scopes[0] if len(scopes) == 1 else None

        def _snapshot_pending(src: str, scope: Optional[str] = None) -> Dict[Tuple[str, str], dict]:
            snap: Dict[Tuple[str, str], dict] = {}
            try:
                for row in self.repo.get_updates(source=src, scope=scope):
                    scope_val = row.get("source_scope") or "system"
                    pkg_val = row.get("package_id")
                    if pkg_val:
                        snap[(scope_val, pkg_val)] = row
            except Exception as exc:
                logger.debug("Failed snapshotting pending updates for '%s': %s", src, exc)
            return snap

        def _lookup_pending(
            snap: Dict[Tuple[str, str], dict],
            pkg: str,
            scope: Optional[str],
        ) -> Optional[dict]:
            if scope and (scope, pkg) in snap:
                return snap[(scope, pkg)]
            matches = [row for (_sc, p), row in snap.items() if p == pkg]
            return matches[0] if len(matches) == 1 else None

        def _build_update_metadata(
            pkg_scope: Optional[str],
            pending_row: Optional[dict],
            rollback_meta: Optional[Dict[str, Any]] = None,
            src: Optional[str] = None,
        ) -> Optional[str]:
            meta: Dict[str, Any] = {}
            if pkg_scope:
                meta["source_scope"] = pkg_scope
            if pending_row and pending_row.get("urgency"):
                meta["urgency"] = pending_row["urgency"]
            if src == "fwupd":
                meta["reboot_required"] = True
            if rollback_meta:
                meta.update(rollback_meta)
            return json.dumps(meta) if meta else None

        def _capture_rollback_meta(
            adapter: BaseAdapter,
            src: str,
            pkg: str,
            pkg_scope: Optional[str],
        ) -> Dict[str, Any]:
            extra: Dict[str, Any] = {}
            try:
                if src == "snap" and hasattr(adapter, "get_active_revision"):
                    rev = adapter.get_active_revision(pkg)
                    if rev:
                        extra["prev_revision"] = rev
                elif src == "flatpak" and hasattr(adapter, "get_active_commit"):
                    commit = adapter.get_active_commit(pkg, scope=pkg_scope or "system")
                    if commit:
                        extra["prev_commit"] = commit
            except Exception as exc:
                logger.debug("Failed capturing rollback metadata for %s:%s: %s", src, pkg, exc)
            return extra

        def _record_item_outcome(
            src: str,
            pkgs: Optional[List[str]],
            item_scope: Optional[str],
            pending_snap: Dict[Tuple[str, str], dict],
            rollback_by_key: Dict[Tuple[Optional[str], str], Dict[str, Any]],
            res: ExecutionResult,
            started: str,
            finished: str,
            summary_prefix: str,
        ) -> None:
            if res.success:
                if pkgs:
                    for pkg in pkgs:
                        del_scope = item_scope or _resolve_scope(src, pkg)
                        self.repo.delete_update(src, pkg, scope=del_scope)
                else:
                    self.repo.delete_updates_by_source(src, update_status="available", scope=item_scope)

            if pkgs:
                for pkg in pkgs:
                    pkg_scope = item_scope or _resolve_scope(src, pkg)
                    pending_row = _lookup_pending(pending_snap, pkg, pkg_scope)
                    if not pkg_scope and pending_row:
                        pkg_scope = pending_row.get("source_scope")
                    prev_ver = pending_row.get("current_version") if pending_row else None
                    new_ver = pending_row.get("available_version") if pending_row else None
                    if prev_ver is None:
                        try:
                            app_rec = self.repo.get_application_by_id(f"{src}:{pkg}", scope=pkg_scope)
                            if app_rec:
                                prev_ver = app_rec.installed_version
                                if not pkg_scope:
                                    pkg_scope = app_rec.source_scope.value
                        except Exception:
                            pass
                    self.repo.record_update_history(
                        source=src,
                        package_id=pkg,
                        previous_version=prev_ver,
                        new_version=new_ver,
                        status="success" if res.success else "failed",
                        exit_code=res.exit_code,
                        started_at=started,
                        finished_at=finished,
                        error_summary=res.error_summary,
                        metadata_json=_build_update_metadata(
                            pkg_scope,
                            pending_row,
                            rollback_meta=rollback_by_key.get((pkg_scope, pkg)),
                            src=src,
                        ),
                    )
                    self.repo.record_operation_history(
                        operation_type="update",
                        target_id=f"{src}:{pkg}",
                        source=src,
                        status="success" if res.success else "failed",
                        exit_code=res.exit_code,
                        approved_plan_summary=f"{summary_prefix} {src}:{pkg}",
                        started_at=started,
                        finished_at=finished,
                        error_summary=res.error_summary,
                    )
            else:
                rows = list(pending_snap.values())
                if rows:
                    for row in rows:
                        r_scope = row.get("source_scope")
                        r_pkg = row["package_id"]
                        self.repo.record_update_history(
                            source=src,
                            package_id=r_pkg,
                            previous_version=row.get("current_version"),
                            new_version=row.get("available_version"),
                            status="success" if res.success else "failed",
                            exit_code=res.exit_code,
                            started_at=started,
                            finished_at=finished,
                            error_summary=res.error_summary,
                            metadata_json=_build_update_metadata(
                                r_scope,
                                row,
                                rollback_meta=rollback_by_key.get((r_scope, r_pkg)),
                                src=src,
                            ),
                        )
                else:
                    self.repo.record_update_history(
                        source=src,
                        package_id="<bulk>",
                        previous_version=None,
                        new_version=None,
                        status="success" if res.success else "failed",
                        exit_code=res.exit_code,
                        started_at=started,
                        finished_at=finished,
                        error_summary=res.error_summary,
                    )
                self.repo.record_operation_history(
                    operation_type="update",
                    target_id=f"{src}:<bulk>",
                    source=src,
                    status="success" if res.success else "failed",
                    exit_code=res.exit_code,
                    approved_plan_summary=f"{summary_prefix} {src}",
                    started_at=started,
                    finished_at=finished,
                    error_summary=res.error_summary,
                )

        def _capture_item_state(
            src: str,
            pkgs: Optional[List[str]],
            item_scope: Optional[str],
            cache_stale: bool,
        ) -> Tuple[Dict[Tuple[str, str], dict], Dict[Tuple[Optional[str], str], Dict[str, Any]]]:
            adapter = self.adapters[src]
            if pkgs is not None:
                snap = _snapshot_pending(src, scope=item_scope)
                rb: Dict[Tuple[Optional[str], str], Dict[str, Any]] = {}
                for pkg in pkgs:
                    pkg_scope = item_scope or _resolve_scope(src, pkg)
                    pending_row = _lookup_pending(snap, pkg, pkg_scope)
                    if not pkg_scope and pending_row:
                        pkg_scope = pending_row.get("source_scope")
                    rb[(pkg_scope, pkg)] = _capture_rollback_meta(adapter, src, pkg, pkg_scope)
                return snap, rb
            snap = {} if cache_stale else _snapshot_pending(src, scope=item_scope)
            rb = {}
            for row in snap.values():
                r_scope = row.get("source_scope")
                r_pkg = row["package_id"]
                rb[(r_scope, r_pkg)] = _capture_rollback_meta(adapter, src, r_pkg, r_scope)
            return snap, rb

        cache_stale = self._is_update_cache_stale()
        work_items: List[Tuple[str, Optional[List[str]]]] = []
        if targets:
            grouped: Dict[str, List[str]] = {}
            for t in targets:
                if ":" in t:
                    src, pkg = t.split(":", 1)
                else:
                    app = self.repo.get_application_by_id(t)
                    src, pkg = (app.source.value, app.package_id) if app else ("apt", t)
                grouped.setdefault(src, []).append(pkg)
            for src, pkgs in grouped.items():
                if unattended and src == "fwupd":
                    reason = "Firmware updates (fwupd) are never allowed in unattended mode."
                    results.append((src, ExecutionResult(success=False, exit_code=1, stderr=reason, error_summary=reason)))
                    continue
                adapter = self.adapters.get(src)
                if not adapter or not adapter.is_available():
                    reason = (
                        f"Unknown package source '{src}'"
                        if not adapter
                        else f"Adapter '{src}' is not available on this system"
                    )
                    results.append((src, ExecutionResult(success=False, exit_code=1, stderr=reason, error_summary=reason)))
                    continue
                work_items.append((src, pkgs))
        else:
            sources_to_run = [source] if source else list(active_adapters.keys())
            if unattended:
                sources_to_run = [s for s in sources_to_run if s != "fwupd"]
            for src in sources_to_run:
                adapter = self.adapters.get(src)
                if not adapter or not adapter.is_available():
                    if source is not None:
                        reason = (
                            f"Unknown package source '{src}'"
                            if not adapter
                            else f"Adapter '{src}' is not available on this system"
                        )
                        results.append((src, ExecutionResult(success=False, exit_code=1, stderr=reason, error_summary=reason)))
                    continue
                src_excluded = {p for p in self.config.excluded_packages if p.startswith(f"{src}:")}
                if src_excluded:
                    cached_src = [] if cache_stale else self.repo.get_updates(source=src)
                    if cached_src:
                        pkgs = [
                            u["package_id"]
                            for u in cached_src
                            if f"{src}:{u['package_id']}" not in src_excluded
                        ]
                    else:
                        pkgs = [
                            u.application.package_id
                            for u in adapter.check_updates(refresh=False)
                            if (getattr(u, "update_status", "available") or "available") == "available"
                            and u.application.qualified_id not in src_excluded
                        ]
                    if not pkgs:
                        continue
                    work_items.append((src, pkgs))
                else:
                    work_items.append((src, None))

        manifest: List[List[str]] = []
        batch_items: List[Tuple[str, Optional[List[str]], Optional[str]]] = []
        unprivileged_items: List[Tuple[str, Optional[List[str]], Optional[str]]] = []

        for src, pkgs in work_items:
            adapter = self.adapters[src]
            if src not in privileged_sources:
                unprivileged_items.append((src, pkgs, None))
                continue

            batch_pkgs: Optional[List[str]] = pkgs
            batch_scope: Optional[str] = None
            if src == "apt":
                src_steps = [["apt-upgrade"] + list(pkgs)] if pkgs else [["apt-update"], ["apt-upgrade"]]
            elif src == "flatpak":
                if pkgs:
                    sys_pkgs: List[str] = []
                    user_pkgs: List[str] = []
                    for pkg in pkgs:
                        pkg_scopes = _resolve_scopes("flatpak", pkg)
                        if not pkg_scopes:
                            if pkg not in sys_pkgs:
                                sys_pkgs.append(pkg)
                            continue
                        if "system" in pkg_scopes and pkg not in sys_pkgs:
                            sys_pkgs.append(pkg)
                        if "user" in pkg_scopes and pkg not in user_pkgs:
                            user_pkgs.append(pkg)
                    if user_pkgs:
                        unprivileged_items.append(("flatpak", user_pkgs, "user"))
                    batch_pkgs = sys_pkgs
                    batch_scope = "system"
                    src_steps = [["flatpak-system-update"] + sys_pkgs] if sys_pkgs else []
                else:
                    batch_scope = "system"
                    src_steps = [["flatpak-system-update"]]
                    user_rows = self.repo.get_updates(source="flatpak", scope="user")
                    if user_rows:
                        user_bulk_pkgs = list(dict.fromkeys(r["package_id"] for r in user_rows if r.get("package_id")))
                        if user_bulk_pkgs:
                            unprivileged_items.append(("flatpak", user_bulk_pkgs, "user"))
            elif src == "fwupd":
                if not dry_run and hasattr(adapter, "check_power_guard"):
                    allowed, guard_msg = adapter.check_power_guard(check_power_state())
                    if not allowed:
                        results.append(
                            (src, ExecutionResult(success=False, exit_code=1, stderr=guard_msg, error_summary=guard_msg))
                        )
                        continue
                    if guard_msg and on_line is not None:
                        on_line(guard_msg)
                if pkgs is None:
                    try:
                        dev_ids = [u.application.package_id for u in adapter.check_updates(refresh=False)]
                    except Exception as exc:
                        msg = str(exc)
                        results.append((src, ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)))
                        continue
                else:
                    dev_ids = list(pkgs)
                if not dev_ids:
                    continue
                src_steps = [["fwupd-update", dev_id] for dev_id in dev_ids]
            else:
                native_cmd = adapter.build_update_command(pkgs)
                mapped = map_command_to_helper_args(native_cmd) if native_cmd else None
                if not mapped:
                    reason = f"Refusing unmapped privileged update command for '{src}'."
                    results.append((src, ExecutionResult(success=False, exit_code=2, stderr=reason, error_summary=reason)))
                    continue
                src_steps = [mapped]

            if src_steps:
                manifest.extend(src_steps)
                batch_items.append((src, batch_pkgs, batch_scope))

        self._last_health_diff = None
        baseline: Optional[Dict[str, Any]] = None
        ran_any_live = False
        fell_back_flatpak_bulk = False
        fell_back_flatpak_pkgs: set[str] = set()

        def _run_batch_fallback() -> None:
            nonlocal fell_back_flatpak_bulk
            logger.warning("Privileged helper %s missing; falling back to per-source execution.", HELPER_BIN_PATH)
            for src, pkgs, item_scope in batch_items:
                fb_targets = [f"{src}:{p}" for p in pkgs] if pkgs else None
                fb_scopes = dict(resolved_scopes)
                if pkgs and item_scope:
                    for p in pkgs:
                        # Leave unpinned dual-scope flatpak targets unscoped so fallback clears both rows.
                        if f"{src}:{p}" not in fb_scopes and len(_resolve_scopes(src, p)) <= 1:
                            fb_scopes[f"{src}:{p}"] = item_scope
                if src == "flatpak":
                    if pkgs is None:
                        fell_back_flatpak_bulk = True
                    else:
                        fell_back_flatpak_pkgs.update(pkgs)
                results.extend(
                    self.execute_updates(
                        targets=fb_targets,
                        source=None if fb_targets else src,
                        dry_run=False,
                        on_line=on_line,
                        cancel_event=cancel_event,
                        target_scopes=fb_scopes,
                        unattended=unattended,
                    )
                )

        try:
            if batch_items and manifest:
                manifest_json = json.dumps(manifest)
                validated, manifest_err = validate_batch_manifest(manifest_json)
                if validated is None:
                    for src, _, _ in batch_items:
                        results.append(
                            (src, ExecutionResult(success=False, exit_code=2, stderr=manifest_err, error_summary=manifest_err))
                        )
                elif dry_run:
                    dry_stdout = f"Dry-run command: {HELPER_BIN_PATH} batch-update {manifest_json}"
                    for src, _, _ in batch_items:
                        results.append((src, ExecutionResult(success=True, exit_code=0, stdout=dry_stdout)))
                elif not _is_helper_available():
                    _run_batch_fallback()
                else:
                    baseline = capture_system_baseline()
                    ran_any_live = True
                    item_states = [
                        _capture_item_state(src, pkgs, item_scope, cache_stale)
                        for src, pkgs, item_scope in batch_items
                    ]
                    started = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    phase_exits: Dict[str, int] = {}
                    active_phase: List[Optional[str]] = [None]

                    def _on_batch_line(line: str) -> None:
                        marker = parse_phase_marker(line)
                        if marker is not None:
                            kind, phase_src, rc_val = marker
                            if kind == "phase" and active_phase[0] is None:
                                active_phase[0] = phase_src
                            elif kind == "phase_done" and rc_val is not None and active_phase[0] == phase_src:
                                if phase_exits.get(phase_src, 0) == 0:
                                    phase_exits[phase_src] = rc_val
                                active_phase[0] = None
                        if on_line is not None:
                            on_line(line)

                    try:
                        proc = run_cmd_stream(
                            [str(HELPER_BIN_PATH), "batch-update", manifest_json],
                            require_root=True,
                            timeout=3600,
                            on_line=_on_batch_line,
                            cancel_event=cancel_event,
                        )
                    except FileNotFoundError:
                        _run_batch_fallback()
                        proc = None
                    except PermissionError as exc:
                        err_msg = str(exc)
                        for src, _, _ in batch_items:
                            results.append(
                                (src, ExecutionResult(success=False, exit_code=1, stderr=err_msg, error_summary=err_msg))
                            )
                        proc = None

                    if proc is not None:
                        finished = datetime.datetime.now(datetime.timezone.utc).isoformat()
                        for (src, pkgs, item_scope), (pending_snap, rb_map) in zip(batch_items, item_states):
                            if src in phase_exits:
                                rc = phase_exits[src]
                                err_sum = None if rc == 0 else ((proc.stderr or "").strip() or f"{src} failed (exit {rc})")
                            elif proc.returncode == 0:
                                rc = 0
                                err_sum = None
                            else:
                                rc = proc.returncode
                                err_sum = f"Aborted before '{src}' ran (batch exited {proc.returncode})"
                            res = ExecutionResult(
                                success=(rc == 0),
                                exit_code=rc,
                                stdout=proc.stdout,
                                stderr=proc.stderr,
                                error_summary=err_sum,
                            )
                            _record_item_outcome(
                                src,
                                pkgs,
                                item_scope,
                                pending_snap,
                                rb_map,
                                res,
                                started,
                                finished,
                                "Batch update",
                            )
                            results.append((src, res))

            for src, pkgs, item_scope in unprivileged_items:
                if src == "flatpak" and item_scope == "user":
                    if fell_back_flatpak_bulk:
                        continue
                    if pkgs and fell_back_flatpak_pkgs:
                        pkgs = [p for p in pkgs if p not in fell_back_flatpak_pkgs]
                        if not pkgs:
                            continue
                adapter = self.adapters[src]
                if dry_run:
                    cmd = adapter.build_update_command(pkgs)
                    if cmd:
                        res = ExecutionResult(success=True, exit_code=0, stdout=f"Dry-run command: {' '.join(cmd)}")
                    else:
                        notice = (
                            getattr(adapter, "last_notice", None)
                            or f"No automated update command for '{src}' (read-only or unsupported)."
                        )
                        res = ExecutionResult(success=True, exit_code=0, stdout=f"Skipped ({src}): {notice}")
                    results.append((src, res))
                    continue

                if baseline is None:
                    baseline = capture_system_baseline()
                ran_any_live = True
                pending_snap, rb_map = _capture_item_state(src, pkgs, item_scope, cache_stale)
                started = datetime.datetime.now(datetime.timezone.utc).isoformat()
                sig = inspect.signature(adapter.execute_update)
                kwargs: Dict[str, Any] = {}
                if "on_line" in sig.parameters and on_line is not None:
                    kwargs["on_line"] = on_line
                if "cancel_event" in sig.parameters and cancel_event is not None:
                    kwargs["cancel_event"] = cancel_event
                if "scope" in sig.parameters and item_scope is not None:
                    kwargs["scope"] = item_scope
                res = adapter.execute_update(pkgs, **kwargs)
                finished = datetime.datetime.now(datetime.timezone.utc).isoformat()
                _record_item_outcome(
                    src,
                    pkgs,
                    item_scope,
                    pending_snap,
                    rb_map,
                    res,
                    started,
                    finished,
                    "Update",
                )
                results.append((src, res))
        finally:
            if ran_any_live and baseline is not None:
                self._last_health_diff = compute_health_diff(baseline, capture_system_baseline())

        return results

    def revert_update(self, history_id: int, dry_run: bool = False) -> ExecutionResult:
        """Revert a previously recorded successful update when supported by the source."""
        row = self.repo.get_update_history_by_id(history_id)
        if not row:
            msg = f"Update history record #{history_id} not found."
            return ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)

        status = row.get("status")
        if status != "success":
            msg = f"Cannot revert history #{history_id} with status '{status}'."
            return ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)

        source = str(row.get("source") or "")
        pkg = str(row.get("package_id") or "")
        prev_ver = str(row.get("previous_version") or "")
        meta: Dict[str, Any] = {}
        raw_meta = row.get("metadata_json")
        if raw_meta:
            try:
                parsed = json.loads(raw_meta)
                if isinstance(parsed, dict):
                    meta = parsed
            except (TypeError, ValueError):
                meta = {}

        if not pkg or pkg == "<bulk>":
            msg = f"Cannot revert bulk or unnamed history record #{history_id}."
            return ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)

        started = datetime.datetime.now(datetime.timezone.utc).isoformat()
        res: ExecutionResult

        if source == "snap":
            if dry_run:
                return ExecutionResult(success=True, exit_code=0, stdout=f"Dry-run command: snap revert {pkg}")
            adapter = self.adapters.get("snap")
            if not adapter or not adapter.is_available():
                msg = "Adapter 'snap' is not available on this system."
                res = ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)
            else:
                res = adapter.revert_package(pkg)
        elif source == "flatpak":
            prev_commit = meta.get("prev_commit")
            scope = str(meta.get("source_scope") or "system")
            scope_flag = "--user" if scope.lower() == "user" else "--system"
            if not prev_commit or not _COMMIT_SHA_RE.fullmatch(str(prev_commit)):
                msg = f"No valid previous commit SHA recorded for Flatpak '{pkg}' (history #{history_id})."
                res = ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)
                if dry_run:
                    return res
            elif dry_run:
                return ExecutionResult(
                    success=True,
                    exit_code=0,
                    stdout=f"Dry-run command: flatpak update -y --noninteractive {scope_flag} --commit={prev_commit} {pkg}",
                )
            else:
                adapter = self.adapters.get("flatpak")
                if not adapter or not adapter.is_available():
                    msg = "Adapter 'flatpak' is not available on this system."
                    res = ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)
                else:
                    res = adapter.revert_to_commit(pkg, str(prev_commit), scope=scope)
        elif source == "apt":
            pkg_base, _, pkg_arch = pkg.partition(":")
            allowed_suffixes = (f"_{pkg_arch}.deb", "_all.deb") if pkg_arch else (".deb",)
            cached_debs: List[Path] = []
            if prev_ver:
                prefix = f"{pkg_base}_{prev_ver.replace(':', '%3a')}_"
                try:
                    cached_debs = sorted(
                        entry
                        for entry in _APT_CACHE_DIR.iterdir()
                        if (
                            entry.name.startswith(prefix)
                            and entry.name.endswith(allowed_suffixes)
                            and not entry.is_symlink()
                            and entry.is_file()
                        )
                    )
                except OSError:
                    cached_debs = []

            lines = [
                f"Automatic APT downgrade is disabled for safety ({pkg} -> {prev_ver or 'unknown'}).",
            ]
            if cached_debs:
                lines.append(f"Cached package found: {cached_debs[0]}")
                lines.append(f"Manual command: sudo apt-get install --allow-downgrades {shlex.quote(str(cached_debs[0]))}")
            elif prev_ver:
                lines.append(f"Manual command: sudo apt-get install {shlex.quote(f'{pkg}={prev_ver}')}")
            else:
                lines.append(f"No previous version recorded for '{pkg}'.")

            snapshot_tool = KernelCleaner.detect_snapshot_tool()
            if snapshot_tool == "timeshift":
                lines.append("Snapshot tool detected (Timeshift): run 'sudo timeshift --list' and restore a pre-update snapshot.")
            elif snapshot_tool == "snapper":
                lines.append("Snapshot tool detected (Snapper): run 'sudo snapper list' and undo/rollback the pre-update snapshot.")
            elif snapshot_tool == "btrfs":
                lines.append("Btrfs detected: restore from an existing pre-update subvolume snapshot if configured.")

            res = ExecutionResult(
                success=False,
                exit_code=0,
                stdout="\n".join(lines),
                error_summary="Manual APT downgrade required",
            )
            if dry_run:
                return res
        else:
            msg = f"Revert is not supported for source '{source}'."
            res = ExecutionResult(success=False, exit_code=1, stderr=msg, error_summary=msg)
            if dry_run:
                return res

        finished = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.repo.record_operation_history(
            operation_type="revert",
            target_id=f"{source}:{pkg}",
            source=source,
            status="success" if res.success else "failed",
            exit_code=res.exit_code,
            approved_plan_summary=f"Revert #{history_id} ({source}:{pkg})",
            started_at=started,
            finished_at=finished,
            error_summary=res.error_summary,
        )
        return res

    def plan_removal(
        self,
        identifier: str,
        complete: bool = False,
        scope: Optional[str] = None,
    ) -> Tuple[ApplicationRecord, RemovalPlan]:
        normalized_scope: Optional[str] = None
        if scope is not None:
            cand = scope.strip().lower()
            if cand not in (ScopeType.SYSTEM.value, ScopeType.USER.value):
                raise ValueError(f"Invalid scope: {scope!r}. Expected 'system' or 'user'.")
            normalized_scope = cand

        app = self.repo.get_application_by_id(identifier, scope=normalized_scope)
        if not app:
            # Fallback: create ad-hoc record from identifier
            if ":" in identifier:
                src, pkg = identifier.split(":", 1)
            else:
                src, pkg = "apt", identifier
            resolved_scope = ScopeType(normalized_scope) if normalized_scope else ScopeType.SYSTEM
            try:
                resolved_source_type = SourceType(src)
            except ValueError as exc:
                raise ValueError(f"Unknown package source '{src}' in identifier '{identifier}'.") from exc
            app = ApplicationRecord(
                source=resolved_source_type,
                source_scope=resolved_scope,
                package_id=pkg,
                display_name=pkg,
                installed_version="unknown",
            )

        adapter = self.adapters.get(app.source.value)
        if not adapter:
            raise ValueError(f"No adapter found for source '{app.source.value}'")

        planner = RemovalPlanner(adapter)
        plan = planner.create_plan(app, complete=complete)
        return app, plan

    def execute_removal(self, plan: RemovalPlan, dry_run: bool = False) -> ExecutionResult:
        adapter = self.adapters.get(plan.application.source.value)
        if not adapter:
            raise ValueError(f"No adapter found for source '{plan.application.source.value}'")

        executor = RemovalExecutor(adapter)
        started = datetime.datetime.now(datetime.timezone.utc).isoformat()
        res = executor.execute(plan, dry_run=dry_run, clean_files=plan.complete)
        finished = datetime.datetime.now(datetime.timezone.utc).isoformat()

        if not dry_run:
            if res.success:
                self.repo.delete_application(
                    plan.application.source.value,
                    plan.application.package_id,
                    scope=plan.application.source_scope.value,
                )
            self.repo.record_removal_history(
                source=plan.application.source.value,
                package_id=plan.application.package_id,
                application_name=plan.application.display_name,
                removal_mode="complete" if plan.complete else "standard",
                removed_packages=plan.packages_to_remove,
                removed_paths=res.removed_items,
                preserved_paths=res.preserved_items,
                status="success" if res.success else "failed",
                exit_code=res.exit_code,
                started_at=started,
                finished_at=finished,
                error_summary=res.error_summary,
            )
            self.repo.record_operation_history(
                operation_type="removal",
                target_id=plan.application.qualified_id,
                source=plan.application.source.value,
                status="success" if res.success else "failed",
                exit_code=res.exit_code,
                approved_plan_summary=f"{'Complete' if plan.complete else 'Standard'} removal of {plan.application.qualified_id}",
                started_at=started,
                finished_at=finished,
                error_summary=res.error_summary,
            )
        return res
