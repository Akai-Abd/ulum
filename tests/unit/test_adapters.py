import subprocess
from ulum.adapters.apt import AptAdapter, parse_apt_upgradable_line
from ulum.adapters.flatpak import FlatpakAdapter
from ulum.adapters.snap import SnapAdapter
from ulum.core.models import ApplicationRecord, ScopeType, SourceType

def test_parse_apt_upgradable_line():
    sec_line = "curl/noble-security 7.88.1-10ubuntu2.4 amd64 [upgradable from: 7.88.1-10ubuntu2.3]"
    parsed_sec = parse_apt_upgradable_line(sec_line)
    assert parsed_sec is not None
    assert parsed_sec["package_id"] == "curl"
    assert parsed_sec["available_version"] == "7.88.1-10ubuntu2.4"
    assert parsed_sec["current_version"] == "7.88.1-10ubuntu2.3"
    assert parsed_sec["urgency"] == "Security"

    multi_origin_sec = "libssl3/noble-updates,noble-security 3.0.13-0ubuntu3.4 amd64 [upgradable from: 3.0.13-0ubuntu3.3]"
    parsed_multi = parse_apt_upgradable_line(multi_origin_sec)
    assert parsed_multi is not None
    assert parsed_multi["urgency"] == "Security"

    non_sec_line = "vim/noble-updates 2:9.1.0016-1ubuntu7.3 amd64 [upgradable from: 2:9.1.0016-1ubuntu7.1]"
    parsed_non_sec = parse_apt_upgradable_line(non_sec_line)
    assert parsed_non_sec is not None
    assert parsed_non_sec["urgency"] == "Unknown"

    header_line = "Listing... Done"
    assert parse_apt_upgradable_line(header_line) is None

def test_apt_adapter_list_installed(monkeypatch):
    adapter = AptAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    def mock_run_cmd(cmd, **kwargs):
        stdout = "curl\t7.88.1-10+deb12u5\tinstall ok installed\nvim\t2:9.0.1378-2\tinstall ok installed\n"
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=stdout, stderr="")

    import ulum.adapters.apt as apt_module
    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd)

    apps = adapter.list_installed()
    assert len(apps) == 2
    assert apps[0].package_id == "curl"
    assert apps[0].installed_version == "7.88.1-10+deb12u5"
    assert apps[1].package_id == "vim"

def test_apt_adapter_check_updates(monkeypatch):
    adapter = AptAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    installed_app = ApplicationRecord(
        source=SourceType.APT,
        source_scope=ScopeType.SYSTEM,
        package_id="curl",
        display_name="curl",
        installed_version="7.88.1",
    )
    monkeypatch.setattr(adapter, "list_installed", lambda: [installed_app])

    def mock_run_cmd(cmd, **kwargs):
        stdout = "Inst curl [7.88.1] (7.88.2 amd64)\nConf curl (7.88.2 amd64)\n"
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=stdout, stderr="")

    import ulum.adapters.apt as apt_module
    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd)

    updates = adapter.check_updates(refresh=False)
    assert len(updates) == 1
    assert updates[0].application.package_id == "curl"
    assert updates[0].available_version == "7.88.2"

def test_flatpak_adapter_list_installed(monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    def mock_run_cmd(cmd, **kwargs):
        stdout = "org.mozilla.firefox\tFirefox\t125.0.3\tsystem\norg.signal.Signal\tSignal\t7.1.0\tuser\n"
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=stdout, stderr="")

    import ulum.adapters.flatpak as flatpak_module
    monkeypatch.setattr(flatpak_module, "run_cmd", mock_run_cmd)

    apps = adapter.list_installed()
    assert len(apps) == 2
    assert apps[0].package_id == "org.mozilla.firefox"
    assert apps[0].source_scope == ScopeType.SYSTEM
    assert apps[1].package_id == "org.signal.Signal"
    assert apps[1].source_scope == ScopeType.USER

def test_flatpak_adapter_list_and_update_runtime(monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    def mock_run_cmd(cmd, **kwargs):
        if "remote-ls" in cmd:
            stdout = "org.gnome.Platform\t51\t\t8aba85f0de52\n"
        else:
            stdout = (
                "com.obsproject.Studio\tOBS Studio\t33.0.3\tstable\tsystem\te0923f676887\n"
                "org.gnome.Platform\tGNOME Application Platform version 51\t\t51\tsystem\t036e16faa6cd\n"
            )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=stdout, stderr="")

    import ulum.adapters.flatpak as flatpak_module
    monkeypatch.setattr(flatpak_module, "run_cmd", mock_run_cmd)

    apps = adapter.list_installed()
    assert len(apps) == 2
    assert apps[0].package_id == "com.obsproject.Studio"
    assert apps[1].package_id == "org.gnome.Platform//51"
    assert apps[1].installed_version == "51 (036e16fa)"

    updates = adapter.check_updates()
    assert len(updates) == 1
    assert updates[0].application.package_id == "org.gnome.Platform//51"
    assert updates[0].available_version == "51 (8aba85f0)"

def test_snap_adapter_list_installed(monkeypatch):
    adapter = SnapAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    def mock_run_cmd(cmd, **kwargs):
        stdout = "Name  Version  Rev  Tracking  Publisher  Notes\ncore22  20240111  1122  latest/stable  canonical✓  base\nvlc  3.0.20  3721  latest/stable  videolan✓  -\n"
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=stdout, stderr="")

    import ulum.adapters.snap as snap_module
    monkeypatch.setattr(snap_module, "run_cmd", mock_run_cmd)

    apps = adapter.list_installed()
    assert len(apps) == 2
    assert apps[0].package_id == "core22"
    assert apps[1].package_id == "vlc"

def test_appimage_adapter(tmp_path, monkeypatch):
    from ulum.adapters.appimage import AppImageAdapter
    adapter = AppImageAdapter()
    app_dir = tmp_path / "Applications"
    app_dir.mkdir()
    fake_app = app_dir / "Cursor-0.45.1.AppImage"
    fake_app.write_text("binary", encoding="utf-8")

    monkeypatch.setattr(adapter, "_get_search_dirs", lambda: [app_dir])
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    apps = adapter.list_installed()
    assert len(apps) == 1
    assert apps[0].package_id == "cursor-0.45.1"
    assert apps[0].installed_version == "0.45.1"

    # Plan removal
    plan = adapter.build_removal_plan(apps[0], complete=True)
    assert plan.is_safe is True
    res = adapter.execute_native_removal(plan)
    assert res.success is True
    assert not fake_app.exists()

def test_appimage_removal_without_cached_location(tmp_path, monkeypatch):
    from ulum.adapters.appimage import AppImageAdapter
    from ulum.core.models import ApplicationRecord, ScopeType, SourceType
    adapter = AppImageAdapter()
    app_dir = tmp_path / "Applications"
    app_dir.mkdir()
    fake_app = app_dir / "Obsidian-1.5.AppImage"
    fake_app.write_text("binary", encoding="utf-8")

    monkeypatch.setattr(adapter, "_get_search_dirs", lambda: [app_dir])
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

    app = ApplicationRecord(
        source=SourceType.APPIMAGE,
        source_scope=ScopeType.USER,
        package_id="obsidian-1.5",
        display_name="Obsidian",
        installed_version="1.5",
        install_location=None,
    )
    plan = adapter.build_removal_plan(app, complete=False)
    assert plan.application.install_location == str(fake_app.resolve())
    res = adapter.execute_native_removal(plan)
    assert res.success is True
    assert not fake_app.exists()


def test_apt_rdepends_does_not_drop_prefix_matched_packages(monkeypatch):
    adapter = AptAdapter()
    target = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.0")

    def mock_run_cmd(cmd, **kwargs):
        stdout = "curl\nReverse Depends:\n  curl-loader\n  |git\n"
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=stdout, stderr="")

    import ulum.adapters.apt as apt_module
    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd)

    plan = adapter.build_removal_plan(target, complete=False)
    assert not plan.is_safe
    assert any("curl-loader" in w for w in plan.safety_warnings)
    deps = adapter.get_dependencies("curl")
    assert "curl-loader" in deps["rdepends"]
    assert "git" in deps["rdepends"]


def test_apt_multiarch_security_and_update_exec(monkeypatch):
    adapter = AptAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    import ulum.adapters.apt as apt_module

    calls = []
    def mock_run_cmd(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["dpkg-query", "-W"]:
            return subprocess.CompletedProcess(
                cmd, 0, "libc6:amd64\t2.39-1\tinstall ok installed\nlibc6:i386\t2.39-1\tinstall ok installed\n", ""
            )
        if cmd[:3] == ["apt", "list", "--upgradable"]:
            return subprocess.CompletedProcess(
                cmd, 0, "Listing...\nlibc6/noble-security 2.39-2 i386 [upgradable from: 2.39-1]\n", ""
            )
        if cmd[:3] == ["apt-get", "-s", "dist-upgrade"]:
            return subprocess.CompletedProcess(
                cmd, 0, "Inst libc6:i386 [2.39-1] (2.39-2 Ubuntu:24.04/noble-security [i386])\n", ""
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd)
    upds = adapter.check_updates(refresh=False)
    assert len(upds) == 1
    assert upds[0].application.package_id == "libc6:i386"
    assert upds[0].urgency == "Security"

    # Targeted update must allow new dependencies (no --only-upgrade)
    target_cmd = adapter.build_update_command(["linux-image-generic"])
    assert "--only-upgrade" not in target_cmd

    # Bulk execute_update refreshes apt-get update first
    calls.clear()
    res = adapter.execute_update()
    assert res.success
    assert calls[0][:2] == ["apt-get", "update"]
    assert calls[1][:2] == ["apt-get", "dist-upgrade"]


def test_flatpak_user_scope_and_multibranch_update(tmp_path, monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)

    import ulum.adapters.flatpak as flatpak_module
    monkeypatch.setattr(flatpak_module, "is_root", lambda: True)
    monkeypatch.setattr(flatpak_module, "get_user_home", lambda: tmp_path)
    monkeypatch.setattr(flatpak_module, "command_exists", lambda b: b == "runuser")
    monkeypatch.setenv("SUDO_USER", "alice")

    executed = []
    def mock_run_cmd(cmd, **kwargs):
        executed.append((cmd, kwargs.get("env", {})))
        if cmd[:2] == ["flatpak", "list"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                (
                    "org.nickvision.tubeconverter\tParabolic\t2026.5\tstable\tsystem\t11111111\n"
                    "org.nickvision.tubeconverter\tParabolic\t2026.5\tmaster\tsystem\t22222222\n"
                    "com.spotify.Client\tSpotify\t1.2.0\tstable\tuser\t33333333\n"
                ),
                "",
            )
        if "remote-ls" in cmd and "--user" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "com.spotify.Client\tstable\t1.2.1\t44444444\n", "")
        if "remote-ls" in cmd and "--system" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "org.nickvision.tubeconverter\tstable\t2026.6\t55555555\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(flatpak_module, "run_cmd", mock_run_cmd)
    upds = adapter.check_updates(refresh=False)
    ids = {(u.application.source_scope, u.application.package_id) for u in upds}
    assert (ScopeType.SYSTEM, "org.nickvision.tubeconverter") in ids
    assert (ScopeType.USER, "com.spotify.Client") in ids

    executed.clear()
    res = adapter.execute_update(["org.nickvision.tubeconverter", "com.spotify.Client"])
    assert res.success
    cmds = [c for c, _ in executed]
    assert any("--system" in c and "org.nickvision.tubeconverter//stable" in c for c in cmds)
    assert any(c[:3] == ["runuser", "-u", "alice"] and "--user" in c and "com.spotify.Client" in c for c in cmds)


def test_snap_and_apt_check_updates_raise_on_error(monkeypatch):
    import pytest
    import ulum.adapters.snap as snap_module
    import ulum.adapters.apt as apt_module

    snap = SnapAdapter()
    monkeypatch.setattr(snap, "is_available", lambda: True)
    monkeypatch.setattr(
        snap_module,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "error: cannot communicate with server"),
    )
    with pytest.raises(RuntimeError, match="cannot communicate"):
        snap.check_updates()

    apt = AptAdapter()
    monkeypatch.setattr(apt, "is_available", lambda: True)
    monkeypatch.setattr(
        apt_module,
        "run_cmd",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 100, "", "E: Broken packages"),
    )
    with pytest.raises(RuntimeError, match="Broken packages"):
        apt.check_updates()


def test_apt_multiarch_does_not_downgrade_security_and_handles_arch_rdep(monkeypatch):
    adapter = AptAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    import ulum.adapters.apt as apt_module

    def mock_run_cmd(cmd, **kwargs):
        if cmd[:2] == ["dpkg-query", "-W"]:
            return subprocess.CompletedProcess(cmd, 0, "libssl3:amd64\t3.0-1\tinstall ok installed\n", "")
        if cmd[:3] == ["apt", "list", "--upgradable"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                "Listing...\nlibssl3/noble-security 3.0-2 amd64 [upgradable from: 3.0-1]\n"
                "libssl3/noble-updates 3.0-2 i386 [upgradable from: 3.0-1]\n",
                "",
            )
        if cmd[:3] == ["apt-get", "-s", "dist-upgrade"]:
            return subprocess.CompletedProcess(cmd, 0, "Inst libssl3 [3.0-1] (3.0-2 amd64)\n", "")
        if cmd[:3] == ["apt-cache", "rdepends", "--installed"]:
            return subprocess.CompletedProcess(cmd, 0, "libssl3\nReverse Depends:\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd)
    upds = adapter.check_updates(refresh=False)
    assert upds[0].urgency == "Security"

    target = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "libssl3:amd64", "libssl3:amd64", "3.0-1")
    plan = adapter.build_removal_plan(target, complete=False)
    assert plan.is_safe is True


def test_flatpak_user_scope_check_and_remove_use_run_user(tmp_path, monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    import ulum.adapters.flatpak as flatpak_module

    monkeypatch.setattr(flatpak_module, "is_root", lambda: True)
    monkeypatch.setattr(flatpak_module, "get_user_home", lambda: tmp_path)
    monkeypatch.setattr(flatpak_module, "command_exists", lambda b: b == "runuser")
    monkeypatch.setenv("SUDO_USER", "alice")

    calls = []
    def mock_run_cmd(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["flatpak", "list"]:
            return subprocess.CompletedProcess(
                cmd, 0, "com.spotify.Client\tSpotify\t1.2.0\tstable\tuser\t33333333\n", ""
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(flatpak_module, "run_cmd", mock_run_cmd)
    adapter.check_updates(refresh=False)
    assert any(c[:3] == ["runuser", "-u", "alice"] and "remote-ls" in c and "--user" in c for c in calls)

    calls.clear()
    user_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.USER, "com.spotify.Client", "Spotify", "1.2.0")
    plan = adapter.build_removal_plan(user_app, complete=False)
    res = adapter.execute_native_removal(plan)
    assert res.success is True
    assert any(c[:3] == ["runuser", "-u", "alice"] and "uninstall" in c and "--user" in c for c in calls)


def test_apt_single_pass_skips_dpkg_when_clean_and_caches_size(monkeypatch):
    adapter = AptAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    import ulum.adapters.apt as apt_module

    calls = []
    def mock_run_cmd_clean(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:3] == ["apt-get", "-s", "dist-upgrade"]:
            return subprocess.CompletedProcess(
                cmd, 0, "0 upgraded, 0 newly installed, 0 to remove.\nNeed to get 0 B of archives.\n", ""
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd_clean)
    assert adapter.check_updates(refresh=False) == []
    assert not any(c[:2] == ["dpkg-query", "-W"] for c in calls)
    assert adapter.get_download_size(use_cached=True) == 0

    calls.clear()
    def mock_run_cmd_upd(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:3] == ["apt-get", "-s", "dist-upgrade"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                "Inst curl [8.0] (8.1 amd64)\nNeed to get 12.5 MB of archives.\n",
                "",
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(apt_module, "run_cmd", mock_run_cmd_upd)
    cached_app = ApplicationRecord(SourceType.APT, ScopeType.SYSTEM, "curl", "curl", "8.0")
    upds = adapter.check_updates(refresh=False, installed_apps={"curl": cached_app})
    assert len(upds) == 1
    assert upds[0].application is cached_app
    assert not any(c[:2] == ["dpkg-query", "-W"] for c in calls)
    calls.clear()
    assert adapter.get_download_size(use_cached=True) == int(12.5 * 1024**2)
    assert calls == []


def test_flatpak_single_pass_download_size_and_cached_apps(monkeypatch):
    adapter = FlatpakAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    import ulum.adapters.flatpak as flatpak_module

    calls = []
    def mock_run_cmd(cmd, **kwargs):
        calls.append(cmd)
        if "remote-ls" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                "org.mozilla.firefox\tstable\t134.0\tabcdef123456\t85.0 MB\n",
                "",
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(flatpak_module, "run_cmd", mock_run_cmd)
    ff_app = ApplicationRecord(SourceType.FLATPAK, ScopeType.SYSTEM, "org.mozilla.firefox", "Firefox", "133.0")
    upds = adapter.check_updates(refresh=False, installed_apps=[ff_app])
    assert len(upds) == 1
    assert upds[0].download_size_bytes == 85 * 1024**2
    assert not any(c[:2] == ["flatpak", "list"] for c in calls)
    calls.clear()
    assert adapter.get_download_size(use_cached=True) == 85 * 1024**2
    assert calls == []


def test_snap_check_updates_skips_list_when_clean_or_cached(monkeypatch):
    adapter = SnapAdapter()
    monkeypatch.setattr(adapter, "is_available", lambda: True)
    import ulum.adapters.snap as snap_module

    calls = []
    def mock_run_cmd_clean(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "Name  Version  Rev  Tracking  Publisher  Notes\n", "")

    monkeypatch.setattr(snap_module, "run_cmd", mock_run_cmd_clean)
    assert adapter.check_updates(refresh=False) == []
    assert not any(c[:2] == ["snap", "list"] for c in calls)

    calls.clear()
    def mock_run_cmd_upd(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "Name  Version  Rev  Size  Publisher  Notes\nvlc  3.0.21  999  50MB  videolan  -\n", "")

    monkeypatch.setattr(snap_module, "run_cmd", mock_run_cmd_upd)
    vlc_app = ApplicationRecord(SourceType.SNAP, ScopeType.SYSTEM, "vlc", "vlc", "3.0.20")
    upds = adapter.check_updates(refresh=False, installed_apps={"vlc": vlc_app})
    assert len(upds) == 1
    assert upds[0].application is vlc_app
    assert not any(c[:2] == ["snap", "list"] for c in calls)


