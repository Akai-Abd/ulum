from pathlib import Path
from ulum.adapters.apt import AptAdapter
from ulum.core.models import (
    ApplicationRecord,
    CleanupCandidate,
    ConfidenceLevel,
    ExecutionResult,
    RemovalPlan,
    ScopeType,
    SourceType,
)
from ulum.removal.executor import RemovalExecutor

def test_removal_executor_dry_run(monkeypatch):
    adapter = AptAdapter()
    target = ApplicationRecord(
        source=SourceType.APT,
        source_scope=ScopeType.SYSTEM,
        package_id="curl",
        display_name="curl",
        installed_version="1.0",
    )
    plan = RemovalPlan(
        application=target,
        complete=False,
        native_command=["apt-get", "remove", "-y", "curl"],
        packages_to_remove=["curl"],
        dependencies_to_remove=[],
        cleanup_items=[],
        preserved_items=[],
    )

    executor = RemovalExecutor(adapter)
    res = executor.execute(plan, dry_run=True)
    assert res.success
    assert "Dry-run" in res.stdout

def test_removal_executor_real_execution(tmp_path, monkeypatch):
    adapter = AptAdapter()
    fake_home = tmp_path / "home"
    target_config = fake_home / ".config" / "testtool"
    target_config.mkdir(parents=True)
    (target_config / "config.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.setattr(
        adapter,
        "execute_native_removal",
        lambda plan: ExecutionResult(success=True, exit_code=0, removed_items=["testtool"]),
    )

    target = ApplicationRecord(
        source=SourceType.APT,
        source_scope=ScopeType.SYSTEM,
        package_id="testtool",
        display_name="testtool",
        installed_version="1.0",
    )
    plan = RemovalPlan(
        application=target,
        complete=True,
        native_command=["apt-get", "purge", "-y", "testtool"],
        packages_to_remove=["testtool"],
        dependencies_to_remove=[],
        cleanup_items=[
            CleanupCandidate(
                path=target_config,
                candidate_type="config",
                evidence="Exact match",
                confidence=ConfidenceLevel.VERIFIED,
            )
        ],
        preserved_items=[],
    )

    executor = RemovalExecutor(adapter)
    res = executor.execute(plan, dry_run=False, clean_files=True)
    assert res.success
    assert str(target_config) in res.removed_items
    assert not target_config.exists()


def test_orchestrator_update_clears_pending_updates(temp_db, monkeypatch):
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.core.models import UpdateRecord
    repo, _ = temp_db
    config = UlumConfig()
    orc = Orchestrator(repo, config)

    app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1.0")
    repo.save_updates([UpdateRecord(app, "1.1")])
    assert len(repo.get_updates()) == 1

    monkeypatch.setattr(
        orc.adapters["apt"],
        "execute_update",
        lambda targets=None: ExecutionResult(success=True, exit_code=0),
    )

    results = orc.execute_updates(targets=["apt:curl"], dry_run=False)
    assert results[0][1].success
    assert len(repo.get_updates()) == 0

def test_orchestrator_execute_security_only(temp_db, monkeypatch):
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.core.models import UpdateRecord

    repo, _ = temp_db
    config = UlumConfig()
    orc = Orchestrator(repo, config)

    sec_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1.0")
    feat_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "vim", "vim", "2.0")
    repo.save_updates([
        UpdateRecord(sec_app, "1.1", urgency="Security"),
        UpdateRecord(feat_app, "2.1", urgency="Unknown"),
    ])
    assert len(repo.get_updates()) == 2

    executed_targets = []
    def mock_execute(targets=None):
        if targets:
            executed_targets.extend(targets)
        return ExecutionResult(success=True, exit_code=0)

    monkeypatch.setattr(orc.adapters["apt"], "execute_update", mock_execute)

    results = orc.execute_updates(security_only=True, dry_run=False)
    assert len(results) == 1
    assert results[0][1].success
    assert executed_targets == ["curl"]

    # Security update was cleared, feature update remains
    remaining = repo.get_updates()
    assert len(remaining) == 1
    assert remaining[0]["package_id"] == "vim"

    # Operation history entry recorded
    op_hist = repo.get_operation_history(operation_type="update")
    assert len(op_hist) >= 1
    assert op_hist[0]["status"] == "success"

def test_orchestrator_parallel_check_updates_and_timeout(temp_db, monkeypatch):
    import time
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.core.models import UpdateRecord

    repo, _ = temp_db
    config = UlumConfig(enabled_adapters=["apt", "flatpak"])
    orc = Orchestrator(repo, config)

    # Mock APT: fast with 1 update
    apt_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1.0")
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["apt"], "check_updates", lambda refresh=False: [UpdateRecord(apt_app, "1.1", urgency="Security")])

    # Mock Flatpak: hangs
    def slow_check(refresh=False):
        time.sleep(1.0)
        return []

    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["flatpak"], "check_updates", slow_check)

    # Run check with a 0.2s timeout for testing
    detailed = orc.check_updates_detailed(refresh=True, timeout=0.2)
    assert len(detailed["updates"]) == 1
    assert detailed["updates"][0].application.package_id == "curl"
    assert detailed["source_status"]["apt"]["status"] == "success"
    assert detailed["source_status"]["flatpak"]["status"] == "failed"
    assert "Timed out" in detailed["source_status"]["flatpak"]["error"]

def test_orchestrator_check_updates_cached(temp_db, monkeypatch):
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.core.models import UpdateRecord

    repo, _ = temp_db
    config = UlumConfig(enabled_adapters=["apt"])
    orc = Orchestrator(repo, config)

    apt_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1.0")
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["apt"], "check_updates", lambda refresh=False: [UpdateRecord(apt_app, "1.1")])

    # First check: live
    res1 = orc.check_updates_detailed(refresh=False)
    assert not res1["is_cached"]

    # Second check without refresh: cached
    res2 = orc.check_updates_detailed(refresh=False)
    assert res2["is_cached"]
    assert len(res2["updates"]) == 1
    assert res2["updates"][0].application.package_id == "curl"


def test_orchestrator_security_only_with_non_security_target_does_not_bulk_update(temp_db, monkeypatch):
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.core.models import UpdateRecord

    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt"]))

    sec_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1.0")
    feat_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "vim", "vim", "2.0")
    repo.save_updates([
        UpdateRecord(sec_app, "1.1", urgency="Security"),
        UpdateRecord(feat_app, "2.1", urgency="Unknown"),
    ])

    bulk_called = []
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(
        orc.adapters["apt"],
        "execute_update",
        lambda targets=None: bulk_called.append(targets) or ExecutionResult(success=True, exit_code=0),
    )

    results = orc.execute_updates(targets=["apt:vim"], security_only=True, dry_run=False)
    assert results == []
    assert bulk_called == []


def test_orchestrator_cached_updates_preserve_source_identity(temp_db):
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.core.models import UpdateRecord
    import datetime

    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig())
    apt_vlc = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "vlc", "vlc (apt)", "3.0")
    snap_vlc = ApplicationRecord(SourceType.SNAP, ScopeType.SYSTEM, "vlc", "vlc (snap)", "3.1")
    repo.save_applications([apt_vlc, snap_vlc])
    repo.save_updates([UpdateRecord(snap_vlc, "3.2")])
    repo.set_setting("last_check_at", datetime.datetime.now(datetime.timezone.utc).isoformat())

    detailed = orc.check_updates_detailed(refresh=False)
    assert detailed["is_cached"] is True
    assert len(detailed["updates"]) == 1
    assert detailed["updates"][0].application.source == SourceType.SNAP
    assert detailed["updates"][0].application.display_name == "vlc (snap)"


def test_orchestrator_source_filter_and_failure_do_not_poison_cache(temp_db, monkeypatch):
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.core.models import UpdateRecord

    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt", "flatpak"]))

    apt_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1.0")
    fp_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.foo.Bar", "Bar", "1.0")
    repo.save_updates([UpdateRecord(fp_app, "1.1")])

    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["apt"], "check_updates", lambda refresh=False: [UpdateRecord(apt_app, "1.1")])
    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["flatpak"], "check_updates", lambda refresh=False: (_ for _ in ()).throw(RuntimeError("network down")))

    # Partial failure: keeps prior flatpak row, saves apt row, does NOT set last_check_at
    res = orc.check_updates_detailed(refresh=True)
    assert res["source_status"]["apt"]["status"] == "success"
    assert res["source_status"]["flatpak"]["status"] == "failed"
    assert repo.get_setting("last_check_at") is None
    assert len(repo.get_updates()) == 2

    # Source-filtered check also must not wipe other sources or set global last_check_at
    res_apt = orc.check_updates_detailed(refresh=True, source="apt")
    assert len(res_apt["updates"]) == 1
    assert repo.get_setting("last_check_at") is None
    assert len(repo.get_updates()) == 2


def test_orchestrator_bulk_update_honors_excluded_packages(temp_db, monkeypatch):
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.core.models import UpdateRecord

    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt"], excluded_packages=["apt:firefox"]))

    curl_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1.0")
    ff_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "firefox", "firefox", "120.0")
    repo.save_updates([UpdateRecord(curl_app, "1.1"), UpdateRecord(ff_app, "121.0")])

    called_with = []
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(
        orc.adapters["apt"],
        "execute_update",
        lambda targets=None: called_with.append(targets) or ExecutionResult(success=True, exit_code=0),
    )

    results = orc.execute_updates(dry_run=False)
    assert len(results) == 1
    assert called_with == [["curl"]]
    remaining = repo.get_updates()
    assert len(remaining) == 1
    assert remaining[0]["package_id"] == "firefox"


def test_orchestrator_unknown_source_returns_failure_and_removal_records_op(temp_db, monkeypatch):
    import datetime
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.core.models import UpdateRecord

    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt"]))

    res_unknown_target = orc.execute_updates(targets=["bogus:pkg"], dry_run=True)
    assert len(res_unknown_target) == 1
    assert res_unknown_target[0][1].success is False
    assert "Unknown package source" in (res_unknown_target[0][1].error_summary or "")

    res_unknown_src = orc.execute_updates(source="bogus", dry_run=True)
    assert len(res_unknown_src) == 1
    assert res_unknown_src[0][1].success is False

    # Cached updates must honor excluded_packages
    curl_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1.0")
    ff_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "firefox", "firefox", "120.0")
    repo.save_updates([UpdateRecord(curl_app, "1.1"), UpdateRecord(ff_app, "121.0")])
    repo.set_setting("last_check_at", datetime.datetime.now(datetime.timezone.utc).isoformat())
    orc.config.excluded_packages = ["apt:firefox"]
    cached = orc.check_updates_detailed(refresh=False)
    assert cached["is_cached"] is True
    assert [u.application.package_id for u in cached["updates"]] == ["curl"]

    # execute_removal must record operation_history
    monkeypatch.setattr(orc.adapters["apt"], "execute_native_removal", lambda plan: ExecutionResult(success=True, exit_code=0, removed_items=["curl"]))
    plan = RemovalPlan(
        application=curl_app,
        complete=False,
        native_command=["apt-get", "remove", "-y", "curl"],
        packages_to_remove=["curl"],
        dependencies_to_remove=[],
        cleanup_items=[],
        preserved_items=[],
    )
    rem_res = orc.execute_removal(plan, dry_run=False)
    assert rem_res.success is True
    ops = repo.get_operation_history(operation_type="removal")
    assert len(ops) == 1
    assert ops[0]["target_id"] == "apt:curl"


def test_orchestrator_download_summary_cache_and_selective_scan(temp_db, monkeypatch):
    from ulum.core.config import UlumConfig
    from ulum.core.orchestrator import Orchestrator
    from ulum.core.models import UpdateRecord

    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt", "flatpak"]))

    apt_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "1.0")
    fp_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.test.App", "Test", "1.0")

    size_calls = []
    monkeypatch.setattr(orc.adapters["apt"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["flatpak"], "is_available", lambda: True)
    monkeypatch.setattr(orc.adapters["apt"], "check_updates", lambda refresh=False: [UpdateRecord(apt_app, "1.1")])
    monkeypatch.setattr(orc.adapters["flatpak"], "check_updates", lambda refresh=False: [UpdateRecord(fp_app, "1.1")])
    monkeypatch.setattr(orc.adapters["apt"], "get_download_size", lambda use_cached=False: size_calls.append(("apt", use_cached)) or 1024)
    monkeypatch.setattr(orc.adapters["flatpak"], "get_download_size", lambda use_cached=False: size_calls.append(("flatpak", use_cached)) or 2048)

    detailed = orc.check_updates_detailed(refresh=True)
    assert detailed["download_summary"]["total_bytes"] == 3072
    assert size_calls == [("apt", True), ("flatpak", True)]

    # Calling get_update_download_summary(use_cached=True) must not re-query adapters
    size_calls.clear()
    cached_summary = orc.get_update_download_summary(use_cached=True)
    assert cached_summary["total_bytes"] == 3072
    assert size_calls == []

    # scan_all(sources=["flatpak"]) must only scan flatpak and not overwrite global last_scan_at
    scanned = []
    monkeypatch.setattr(orc.adapters["apt"], "list_installed", lambda: scanned.append("apt") or [apt_app])
    monkeypatch.setattr(orc.adapters["flatpak"], "list_installed", lambda: scanned.append("flatpak") or [fp_app])
    counts = orc.scan_all(sources=["flatpak"])
    assert scanned == ["flatpak"]
    assert counts == {"flatpak": 1}
    assert repo.get_setting("last_scan_at") is None



