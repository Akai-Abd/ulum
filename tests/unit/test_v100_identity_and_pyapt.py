"""Unit tests for Task 6b: canonical Flatpak multi-arch IDs and optional python3-apt backend."""

import builtins
import subprocess
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

from ulum.adapters.apt import AptAdapter
from ulum.adapters.flatpak import FlatpakAdapter, is_flatpak_runtime
from ulum.core.models import (
    ApplicationRecord,
    ScopeType,
    SourceType,
    UrgencyLevel,
)


def _make_fake_apt_module(packages=None, cache_error=None, upgrade_fn=None):
    """Build a fake 'apt' module providing apt.Cache without touching system APT."""

    class FakeCache:
        def __init__(self):
            if cache_error is not None:
                raise cache_error
            self._pkgs = list(packages or [])
            self.closed = False

        def __iter__(self):
            return iter(self._pkgs)

        def close(self):
            self.closed = True

    if upgrade_fn is not None:
        FakeCache.upgrade = upgrade_fn

    mod = types.ModuleType("apt")
    mod.Cache = FakeCache
    return mod


def _make_fake_pkg(
    name: str,
    installed_ver: str | None = "1.0",
    candidate_ver: str | None = "1.0",
    is_installed: bool = True,
    is_upgradable: bool = False,
    arch: str = "amd64",
    fullname: str | None = None,
    origins: list[tuple[str, str]] | None = None,
    size: int = 0,
    phasing_applied: bool = True,
    record: dict | None = None,
    marked_upgrade: bool = False,
    marked_install: bool = False,
):
    installed = SimpleNamespace(version=installed_ver) if is_installed and installed_ver else None
    origin_objs = [SimpleNamespace(archive=arc, label=lbl) for arc, lbl in (origins or [])]
    candidate = (
        SimpleNamespace(version=candidate_ver, origins=origin_objs, size=size, record=record or {})
        if candidate_ver
        else None
    )
    return SimpleNamespace(
        name=name,
        fullname=fullname or f"{name}:{arch}",
        is_installed=is_installed,
        is_upgradable=is_upgradable,
        installed=installed,
        candidate=candidate,
        architecture=lambda: arch,
        phasing_applied=phasing_applied,
        marked_upgrade=marked_upgrade,
        marked_install=marked_install,
    )


def test_should_keep_qualified_id_backward_compatible_across_all_sources():
    cases = [
        (SourceType.APT, "curl", "apt:curl"),
        (SourceType.APT, "libc6:i386", "apt:libc6:i386"),
        (SourceType.DNF, "firefox", "dnf:firefox"),
        (SourceType.PACMAN, "neovim", "pacman:neovim"),
        (SourceType.SNAP, "vlc", "snap:vlc"),
        (SourceType.APPIMAGE, "obsidian-1.5", "appimage:obsidian-1.5"),
        (SourceType.FWUPD, "abc123", "fwupd:abc123"),
        (SourceType.PIPX, "black", "pipx:black"),
        (SourceType.UV, "ruff", "uv:ruff"),
        (SourceType.NPM, "typescript", "npm:typescript"),
        (SourceType.CARGO, "ripgrep", "cargo:ripgrep"),
        (SourceType.FLATPAK, "org.mozilla.firefox", "flatpak:org.mozilla.firefox"),
    ]
    for source, pkg_id, expected in cases:
        rec = ApplicationRecord(source, ScopeType.SYSTEM, pkg_id, pkg_id, "1.0")
        assert rec.qualified_id == expected
        assert rec.arch is None
        assert rec.branch is None

    # Single-arch stable Flatpak with populated arch/branch metadata still keeps legacy qualified_id
    ff = ApplicationRecord(
        SourceType.FLATPAK,
        ScopeType.SYSTEM,
        "org.mozilla.firefox",
        "Firefox",
        "134.0",
        arch="x86_64",
        branch="stable",
    )
    assert ff.qualified_id == "flatpak:org.mozilla.firefox"


def test_should_disambiguate_dual_branch_flatpak_without_collision(monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    import ulum.adapters.flatpak as flatpak_module

    def mock_run_cmd(cmd, **kwargs):
        if cmd[:2] == ["flatpak", "list"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                (
                    "org.example.App\tExample App\t1.0\tstable\tsystem\t11111111\tx86_64\n"
                    "org.example.App\tExample App\t1.1-beta\tbeta\tsystem\t22222222\tx86_64\n"
                ),
                "",
            )
        if "remote-ls" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                "org.example.App\tbeta\t1.2-beta\t33333333\t12 MB\tx86_64\n",
                "",
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(flatpak_module, "run_cmd", mock_run_cmd)
    apps = adapter.list_installed()
    assert len(apps) == 2
    assert {a.package_id for a in apps} == {"org.example.App", "org.example.App//beta"}
    assert {a.qualified_id for a in apps} == {
        "flatpak:org.example.App",
        "flatpak:org.example.App//beta",
    }
    assert {a.branch for a in apps} == {"stable", "beta"}
    assert {a.arch for a in apps} == {"x86_64"}

    updates = adapter.check_updates(refresh=False, installed_apps=apps)
    assert len(updates) == 1
    assert updates[0].application is apps[1]
    assert updates[0].application.qualified_id == "flatpak:org.example.App//beta"


def test_should_disambiguate_multi_arch_flatpak_and_match_exact_update(monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    import ulum.adapters.flatpak as flatpak_module

    def mock_run_cmd(cmd, **kwargs):
        if cmd[:2] == ["flatpak", "list"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                (
                    "org.example.App\tExample App\t1.0\tstable\tsystem\t11111111\tx86_64\n"
                    "org.example.App\tExample App\t1.0\tstable\tsystem\t22222222\taarch64\n"
                    "org.freedesktop.Platform\tPlatform\t\t23.08\tsystem\t33333333\tx86_64\n"
                    "org.freedesktop.Platform\tPlatform\t\t23.08\tsystem\t44444444\ti386\n"
                    "org.mozilla.firefox\tFirefox\t134.0\tstable\tsystem\t55555555\tx86_64\n"
                ),
                "",
            )
        if "remote-ls" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                (
                    "org.example.App\tstable\t1.1\taaaa1111\t20 MB\taarch64\n"
                    "org.freedesktop.Platform\t23.08\t\tbbbb2222\t50 MB\ti386\n"
                ),
                "",
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(flatpak_module, "run_cmd", mock_run_cmd)
    apps = adapter.list_installed()
    by_qid = {a.qualified_id: a for a in apps}

    assert len(apps) == 5
    # Single-arch stable stays unprefixed
    assert "flatpak:org.mozilla.firefox" in by_qid
    assert by_qid["flatpak:org.mozilla.firefox"].arch == "x86_64"
    assert by_qid["flatpak:org.mozilla.firefox"].branch == "stable"

    # Multi-arch stable and runtime get canonical app_id/arch/branch refs with no collision
    assert "flatpak:org.example.App/x86_64/stable" in by_qid
    assert "flatpak:org.example.App/aarch64/stable" in by_qid
    assert "flatpak:org.freedesktop.Platform/x86_64/23.08" in by_qid
    assert "flatpak:org.freedesktop.Platform/i386/23.08" in by_qid
    assert is_flatpak_runtime(by_qid["flatpak:org.freedesktop.Platform/i386/23.08"]) is True

    # Updates match the exact architecture only
    updates = adapter.check_updates(refresh=False, installed_apps=apps)
    assert len(updates) == 2
    upd_by_qid = {u.application.qualified_id: u for u in updates}
    assert set(upd_by_qid) == {
        "flatpak:org.example.App/aarch64/stable",
        "flatpak:org.freedesktop.Platform/i386/23.08",
    }
    assert upd_by_qid["flatpak:org.example.App/aarch64/stable"].application is by_qid[
        "flatpak:org.example.App/aarch64/stable"
    ]
    assert upd_by_qid["flatpak:org.freedesktop.Platform/i386/23.08"].application is by_qid[
        "flatpak:org.freedesktop.Platform/i386/23.08"
    ]


def test_should_not_misattribute_update_when_arch_missing_for_multi_arch_flatpak(monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    import ulum.adapters.flatpak as flatpak_module

    installed = [
        ApplicationRecord(
            SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.App/x86_64/stable", "App", "1.0", arch="x86_64", branch="stable"
        ),
        ApplicationRecord(
            SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.App/i386/stable", "App", "1.0", arch="i386", branch="stable"
        ),
    ]
    monkeypatch.setattr(
        flatpak_module,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, "org.example.App\tstable\t1.1\tdeadbeef\t5 MB\n", ""
        ),
    )
    assert adapter.check_updates(refresh=False, installed_apps=installed) == []


def test_should_preserve_shared_data_and_ref_for_multi_arch_flatpak_removal(tmp_path, monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    import ulum.adapters.flatpak as flatpak_module

    app_x64 = ApplicationRecord(
        SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.App/x86_64/stable", "App", "1.0", arch="x86_64", branch="stable"
    )
    app_arm = ApplicationRecord(
        SourceType.FLATPAK, ScopeType.SYSTEM, "org.example.App/aarch64/stable", "App", "1.0", arch="aarch64", branch="stable"
    )
    monkeypatch.setattr(adapter, "list_installed", lambda: [app_x64, app_arm])
    monkeypatch.setattr(flatpak_module, "get_user_home", lambda: tmp_path)
    var_app = tmp_path / ".var" / "app" / "org.example.App"
    var_app.mkdir(parents=True)

    assert adapter._disambiguate_ref("org.example.App/x86_64/stable", [app_x64, app_arm]) == "org.example.App/x86_64/stable"

    plan = adapter.build_removal_plan(app_x64, complete=True)
    assert plan.native_command[-1] == "org.example.App/x86_64/stable"
    assert plan.cleanup_items == []
    assert any("shared with another installed branch" in p for p in plan.preserved_items)
    assert plan.permission_reset_id is None


def test_should_return_parity_records_from_python_apt_cache(monkeypatch):
    pkgs = [
        _make_fake_pkg("curl", "8.5.0-1", "8.5.0-2", True, True, "amd64", origins=[("noble-security", "Ubuntu")], size=2048),
        _make_fake_pkg("vim", "9.1-1", "9.1-2", True, True, "amd64", origins=[("noble-updates", "Ubuntu")], size=4096),
        _make_fake_pkg("fwupd", "1.9-1", "1.9-2", True, True, "amd64", origins=[("noble-updates", "Ubuntu")], size=1024, phasing_applied=False),
        _make_fake_pkg("libc6", "2.39-1", "2.39-2", True, True, "amd64", fullname="libc6:amd64", origins=[("noble-security", "Ubuntu")], size=512),
        _make_fake_pkg("htop", "3.3.0-1", "3.3.0-1", True, False, "amd64"),
        _make_fake_pkg("0ad", None, "0.28.0-3", False, False, "amd64"),
    ]
    fake_apt = _make_fake_apt_module(packages=pkgs)
    monkeypatch.setitem(sys.modules, "apt", fake_apt)

    import ulum.adapters.apt as apt_module
    monkeypatch.setattr(apt_module, "run_cmd", MagicMock(side_effect=AssertionError("subprocess should not run")))

    adapter = AptAdapter(use_python_apt=True)
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    installed = adapter.list_installed()
    assert [a.package_id for a in installed] == ["curl", "vim", "fwupd", "libc6", "htop"]
    assert all(a.source == SourceType.APT and a.source_scope == ScopeType.SYSTEM for a in installed)
    assert installed[0].arch == "amd64"
    assert installed[0].qualified_id == "apt:curl"

    libc_rec = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "libc6:amd64", "libc6:amd64", "2.39-1")
    updates = adapter.check_updates(refresh=False, installed_apps={"libc6:amd64": libc_rec})
    by_pkg = {u.application.package_id: u for u in updates}

    assert set(by_pkg) == {"curl", "vim", "fwupd", "libc6:amd64"}
    assert by_pkg["curl"].available_version == "8.5.0-2"
    assert by_pkg["curl"].urgency == UrgencyLevel.SECURITY.value
    assert by_pkg["curl"].download_size_bytes == 2048
    assert by_pkg["curl"].update_status == "available"

    assert by_pkg["vim"].urgency == UrgencyLevel.UNKNOWN.value
    assert by_pkg["fwupd"].update_status == "phased"
    assert by_pkg["fwupd"].deferral_note == "Deferred due to Ubuntu phasing"
    assert by_pkg["libc6:amd64"].application is libc_rec
    assert by_pkg["libc6:amd64"].urgency == UrgencyLevel.SECURITY.value
    # Phased package size (1024) must be excluded from _last_download_size to match apt-get -s dist-upgrade
    assert adapter.get_download_size(use_cached=True) == 2048 + 4096 + 512


def test_should_not_match_mismatched_arch_to_single_arch_flatpak(monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    import ulum.adapters.flatpak as flatpak_module

    installed = [
        ApplicationRecord(
            SourceType.FLATPAK,
            ScopeType.SYSTEM,
            "org.mozilla.firefox",
            "Firefox",
            "134.0",
            arch="x86_64",
            branch="stable",
        )
    ]
    monkeypatch.setattr(
        flatpak_module,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, "org.mozilla.firefox\tstable\t135.0\tdeadbeef\t80 MB\taarch64\n", ""
        ),
    )
    assert adapter.check_updates(refresh=False, installed_apps=installed) == []


def test_should_match_kept_back_phasing_pct_and_download_size_in_python_apt(monkeypatch):
    pkgs = [
        _make_fake_pkg("curl", "8.5.0-1", "8.5.0-2", True, True, "amd64", origins=[("noble-security", "Ubuntu")], size=2048),
        _make_fake_pkg(
            "fwupd",
            "1.9-1",
            "1.9-2",
            True,
            True,
            "amd64",
            origins=[("noble-updates", "Ubuntu")],
            size=1024,
            phasing_applied=False,
            record={"Phased-Update-Percentage": "20"},
        ),
        _make_fake_pkg("linux-generic", "6.8-1", "6.8-2", True, True, "amd64", origins=[("noble-updates", "Ubuntu")], size=8192),
    ]

    def fake_upgrade(self, dist_upgrade=False):
        assert dist_upgrade is True
        # curl upgrades cleanly; linux-generic is held back; fwupd is phased
        for pkg in self._pkgs:
            if pkg.name == "curl":
                pkg.marked_upgrade = True

    monkeypatch.setitem(sys.modules, "apt", _make_fake_apt_module(packages=pkgs, upgrade_fn=fake_upgrade))
    import ulum.adapters.apt as apt_module
    monkeypatch.setattr(apt_module, "run_cmd", MagicMock(side_effect=AssertionError("subprocess should not run")))

    adapter = AptAdapter(use_python_apt=True)
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    updates = adapter.check_updates(refresh=False)
    by_pkg = {u.application.package_id: u for u in updates}

    assert set(by_pkg) == {"curl", "fwupd", "linux-generic"}
    assert by_pkg["curl"].update_status == "available"
    assert by_pkg["curl"].deferral_note is None

    assert by_pkg["fwupd"].update_status == "phased"
    assert by_pkg["fwupd"].deferral_note == "phased 20%"

    assert by_pkg["linux-generic"].update_status == "kept_back"
    assert by_pkg["linux-generic"].deferral_note == "Held back by dependency changes"

    # Both phased (1024) and kept_back (8192) sizes are excluded from _last_download_size
    assert adapter.get_download_size(use_cached=True) == 2048


def test_should_skip_kept_back_classification_when_cache_upgrade_raises(monkeypatch):
    pkgs = [
        _make_fake_pkg("curl", "8.5.0-1", "8.5.0-2", True, True, "amd64", size=2048),
    ]

    def broken_upgrade(self, dist_upgrade=False):
        raise RuntimeError("dependency resolver unavailable")

    monkeypatch.setitem(sys.modules, "apt", _make_fake_apt_module(packages=pkgs, upgrade_fn=broken_upgrade))
    import ulum.adapters.apt as apt_module
    monkeypatch.setattr(apt_module, "run_cmd", MagicMock(side_effect=AssertionError("subprocess should not run")))

    adapter = AptAdapter(use_python_apt=True)
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    updates = adapter.check_updates(refresh=False)
    assert len(updates) == 1
    assert updates[0].update_status == "available"
    assert adapter.get_download_size(use_cached=True) == 2048


def test_should_run_apt_get_update_before_python_apt_when_refresh_true(monkeypatch):
    pkgs = [_make_fake_pkg("curl", "8.5.0-1", "8.5.0-2", True, True, "amd64", origins=[("noble-security", "Ubuntu")])]
    monkeypatch.setitem(sys.modules, "apt", _make_fake_apt_module(packages=pkgs))

    import ulum.adapters.apt as apt_module
    calls = []

    def mock_run_cmd(cmd, **kwargs):
        calls.append((cmd, kwargs.get("require_root")))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd)
    adapter = AptAdapter(use_python_apt=True)
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    updates = adapter.check_updates(refresh=True)
    assert len(updates) == 1
    assert calls == [(["apt-get", "update"], True)]


def test_should_fall_back_to_cli_when_python_apt_missing_or_raises(monkeypatch):
    import ulum.adapters.apt as apt_module

    def mock_run_cmd(cmd, **kwargs):
        if cmd[:2] == ["dpkg-query", "-W"]:
            return subprocess.CompletedProcess(cmd, 0, "curl\t8.5.0-1\tinstall ok installed\n", "")
        if cmd[:3] == ["apt", "list", "--upgradable"]:
            return subprocess.CompletedProcess(
                cmd, 0, "Listing...\ncurl/noble-security 8.5.0-2 amd64 [upgradable from: 8.5.0-1]\n", ""
            )
        if cmd[:3] == ["apt-get", "-s", "dist-upgrade"]:
            return subprocess.CompletedProcess(cmd, 0, "Inst curl [8.5.0-1] (8.5.0-2 amd64)\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd)

    # Case 1: ImportError
    real_import = builtins.__import__

    def fail_apt_import(name, *args, **kwargs):
        if name == "apt":
            raise ImportError("No module named 'apt'")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "apt", raising=False)
    monkeypatch.setattr(builtins, "__import__", fail_apt_import)

    adapter = AptAdapter(use_python_apt=True)
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    assert [a.package_id for a in adapter.list_installed()] == ["curl"]
    upds = adapter.check_updates(refresh=False)
    assert len(upds) == 1
    assert upds[0].application.package_id == "curl"
    assert upds[0].urgency == UrgencyLevel.SECURITY.value

    # Case 2: apt.Cache() raises RuntimeError
    monkeypatch.setattr(builtins, "__import__", real_import)
    monkeypatch.setitem(sys.modules, "apt", _make_fake_apt_module(cache_error=RuntimeError("cache locked")))

    assert [a.package_id for a in adapter.list_installed()] == ["curl"]
    upds2 = adapter.check_updates(refresh=False)
    assert len(upds2) == 1
    assert upds2[0].application.package_id == "curl"
    assert upds2[0].urgency == UrgencyLevel.SECURITY.value


def test_should_keep_default_apt_adapter_on_cli_parser(monkeypatch):
    # Even if apt module is present, default AptAdapter() must NOT use apt.Cache
    monkeypatch.setitem(
        sys.modules,
        "apt",
        _make_fake_apt_module(cache_error=AssertionError("default AptAdapter must not open apt.Cache")),
    )
    import ulum.adapters.apt as apt_module

    def mock_run_cmd(cmd, **kwargs):
        if cmd[:2] == ["dpkg-query", "-W"]:
            return subprocess.CompletedProcess(cmd, 0, "vim\t9.1-1\tinstall ok installed\n", "")
        if cmd[:3] == ["apt", "list", "--upgradable"]:
            return subprocess.CompletedProcess(cmd, 0, "Listing...\n", "")
        if cmd[:3] == ["apt-get", "-s", "dist-upgrade"]:
            return subprocess.CompletedProcess(cmd, 0, "Inst vim [9.1-1] (9.1-2 amd64)\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd)
    adapter = AptAdapter()
    assert adapter.use_python_apt is False
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    assert [a.package_id for a in adapter.list_installed()] == ["vim"]
    upds = adapter.check_updates(refresh=False)
    assert len(upds) == 1
    assert upds[0].application.package_id == "vim"
