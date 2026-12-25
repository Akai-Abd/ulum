"""Unit tests for v1.0.0 Arch Pacman adapter, ArchPacmanBackend, and helper rules."""
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from ulum.adapters.pacman import PacmanAdapter, parse_checkupdates, parse_pacman_q
from ulum.core.backend import ArchPacmanBackend, DistroBackend, FedoraDnfBackend, detect_backend
from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UrgencyLevel
from ulum.core.system import DISTRO_TIERS, SUPPORTED_DISTROS, detect_package_managers, get_system_info
from ulum.doctor.health import SystemDoctor
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command


def test_source_type_includes_pacman():
    assert SourceType.PACMAN.value == "pacman"


def test_detect_backend_returns_arch_pacman_backend():
    for distro_id in ("arch", "endeavouros", "manjaro", "cachyos", "ARCH", "  EndeavourOS  "):
        backend = detect_backend(distro_id)
        assert isinstance(backend, ArchPacmanBackend)
        assert isinstance(backend, DistroBackend)
        assert backend.name == "arch"
        assert backend.primary_source == "pacman"


def test_supported_distros_arch_family_rolling(tmp_path: Path):
    for distro_id in ("arch", "endeavouros", "manjaro", "cachyos"):
        assert SUPPORTED_DISTROS[distro_id] == ["*"]
        assert DISTRO_TIERS[distro_id] == "tier2"

    for distro_id, version_line in (
        ("arch", ""),
        ("arch", 'VERSION_ID="rolling"\n'),
        ("endeavouros", 'VERSION_ID=""\n'),
        ("manjaro", 'VERSION_ID="24.1.0"\n'),
        ("cachyos", 'VERSION_ID="rolling"\n'),
    ):
        os_rel = tmp_path / f"{distro_id}_{abs(hash(version_line))}.os-release"
        os_rel.write_text(
            f'NAME="{distro_id.title()}"\nID={distro_id}\n{version_line}',
            encoding="utf-8",
        )
        info = get_system_info(os_release_path=os_rel)
        assert info.is_supported is True


def test_detect_package_managers_includes_pacman():
    with patch("ulum.core.system.command_exists", side_effect=lambda b: b == "pacman"):
        mgrs = detect_package_managers()
        assert mgrs["pacman"] is True
        assert mgrs["apt"] is False
        assert mgrs["dnf"] is False

    with patch("ulum.core.system.command_exists", return_value=False):
        mgrs = detect_package_managers()
        assert mgrs["pacman"] is False


def test_arch_backend_capabilities_and_lock_files_copy():
    backend = ArchPacmanBackend()
    assert backend.supports_kernel_cleanup() is False
    assert backend.supports_repo_doctor() is False

    locks = backend.get_lock_files()
    assert Path("/var/lib/pacman/db.lck") in locks
    original_len = len(locks)
    locks.clear()
    assert len(backend.get_lock_files()) == original_len


def test_arch_backend_get_reboot_status_modules_comparison(tmp_path: Path):
    # Matching running kernel modules directory -> no reboot required
    matching_dir = tmp_path / "matching"
    (matching_dir / "6.11.5-arch1-1").mkdir(parents=True)
    backend_match = ArchPacmanBackend(modules_dir=matching_dir)
    with patch("ulum.core.backend.platform.release", return_value="6.11.5-arch1-1"):
        assert backend_match.get_reboot_status() == {"required": False, "packages": []}

    # Missing running kernel modules dir with sibling pkgbase -> reboot required
    upgraded_dir = tmp_path / "upgraded"
    new_kdir = upgraded_dir / "6.11.6-1-lts"
    new_kdir.mkdir(parents=True)
    (new_kdir / "pkgbase").write_text("linux-lts\n", encoding="utf-8")
    backend_upgraded = ArchPacmanBackend(modules_dir=upgraded_dir)
    with patch("ulum.core.backend.platform.release", return_value="6.11.5-1-lts"):
        assert backend_upgraded.get_reboot_status() == {
            "required": True,
            "packages": ["linux-lts"],
        }

    # Missing running kernel modules dir with sibling dir lacking pkgbase -> default ["linux"]
    no_pkgbase_dir = tmp_path / "no_pkgbase"
    (no_pkgbase_dir / "6.12.1-arch1-1").mkdir(parents=True)
    backend_fallback = ArchPacmanBackend(modules_dir=no_pkgbase_dir)
    with patch("ulum.core.backend.platform.release", return_value="6.11.5-arch1-1"):
        assert backend_fallback.get_reboot_status() == {
            "required": True,
            "packages": ["linux"],
        }

    # Missing /usr/lib/modules directory -> no false positive
    backend_missing = ArchPacmanBackend(modules_dir=tmp_path / "does-not-exist")
    with patch("ulum.core.backend.platform.release", return_value="6.11.5-arch1-1"):
        assert backend_missing.get_reboot_status() == {"required": False, "packages": []}

    # Empty /usr/lib/modules directory -> no false positive
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    backend_empty = ArchPacmanBackend(modules_dir=empty_dir)
    with patch("ulum.core.backend.platform.release", return_value="6.11.5-arch1-1"):
        assert backend_empty.get_reboot_status() == {"required": False, "packages": []}

    # Unknown running kernel release -> no false positive
    with patch("ulum.core.backend.platform.release", return_value=""):
        assert backend_upgraded.get_reboot_status() == {"required": False, "packages": []}


def test_arch_backend_get_native_holds_ignorepkg(tmp_path: Path):
    conf = tmp_path / "pacman.conf"
    conf.write_text(
        "[options]\n"
        "# IgnorePkg = commented-out\n"
        "IgnorePkg = mesa linux\n"
        "IgnorePkg = linux nvidia\n"
        "Color\n",
        encoding="utf-8",
    )
    backend = ArchPacmanBackend(pacman_conf_path=conf)
    assert backend.get_native_holds() == ["linux", "mesa", "nvidia"]

    missing_backend = ArchPacmanBackend(pacman_conf_path=tmp_path / "missing.conf")
    assert missing_backend.get_native_holds() == []


def test_parse_pacman_q_tags_aur_packages_readonly():
    stdout = "bash 5.2.037-1\nyay 12.4.2-1\ngoogle-chrome 131.0.6778.85-1\n"
    apps = parse_pacman_q(stdout, foreign_packages={"yay", "google-chrome"})
    by_id = {a.package_id: a for a in apps}

    assert set(by_id) == {"bash", "yay", "google-chrome"}
    assert by_id["bash"].source == SourceType.PACMAN
    assert by_id["bash"].source_scope == ScopeType.SYSTEM
    assert by_id["bash"].installed_version == "5.2.037-1"
    assert by_id["bash"].update_supported is True
    assert by_id["bash"].remove_supported is True
    assert by_id["bash"].install_location == "/usr"

    for aur_pkg in ("yay", "google-chrome"):
        assert by_id[aur_pkg].update_supported is False
        assert by_id[aur_pkg].remove_supported is True
        assert by_id[aur_pkg].install_location == "AUR"


def test_pacman_adapter_list_installed_queries_q_and_qm_only():
    adapter = PacmanAdapter()
    seen_cmds = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        if cmd == ["pacman", "-Qm"]:
            return subprocess.CompletedProcess(cmd, 0, "paru-bin 2.0.4-1\n", "")
        if cmd == ["pacman", "-Q"]:
            return subprocess.CompletedProcess(cmd, 0, "curl 8.10.1-1\nparu-bin 2.0.4-1\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        patch("ulum.adapters.pacman.command_exists", side_effect=lambda b: b == "pacman"),
        patch("ulum.adapters.pacman.run_cmd", side_effect=fake_run),
    ):
        apps = adapter.list_installed()

    assert seen_cmds == [["pacman", "-Qm"], ["pacman", "-Q"]]
    by_id = {a.package_id: a for a in apps}
    assert by_id["curl"].update_supported is True
    assert by_id["paru-bin"].update_supported is False
    assert by_id["paru-bin"].install_location == "AUR"

    # pacman -Qm exits 1 when no foreign packages are installed
    def fake_run_no_aur(cmd, **kwargs):
        if cmd == ["pacman", "-Qm"]:
            return subprocess.CompletedProcess(cmd, 1, "", "")
        if cmd == ["pacman", "-Q"]:
            return subprocess.CompletedProcess(cmd, 0, "curl 8.10.1-1\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        patch("ulum.adapters.pacman.command_exists", side_effect=lambda b: b == "pacman"),
        patch("ulum.adapters.pacman.run_cmd", side_effect=fake_run_no_aur),
    ):
        apps_no_aur = adapter.list_installed()
    assert len(apps_no_aur) == 1
    assert apps_no_aur[0].update_supported is True


def test_parse_checkupdates_output():
    stdout = (
        "curl 8.10.1-1 -> 8.11.0-1\n"
        "linux 6.11.5.arch1-1 -> 6.11.6.arch1-1\n"
        "curl 8.10.1-1 -> 8.11.0-1\n"
        "\n"
        "not a valid line\n"
    )
    assert parse_checkupdates(stdout) == [
        {
            "package_id": "curl",
            "installed_version": "8.10.1-1",
            "available_version": "8.11.0-1",
        },
        {
            "package_id": "linux",
            "installed_version": "6.11.5.arch1-1",
            "available_version": "6.11.6.arch1-1",
        },
    ]


def test_pacman_adapter_check_updates_exit_codes():
    adapter = PacmanAdapter()
    installed = {
        "curl": ApplicationRecord(
            source=SourceType.PACMAN,
            source_scope=ScopeType.SYSTEM,
            package_id="curl",
            display_name="curl",
            installed_version="8.10.1-1",
            install_location="/usr",
        ),
        "aur-tool": ApplicationRecord(
            source=SourceType.PACMAN,
            source_scope=ScopeType.SYSTEM,
            package_id="aur-tool",
            display_name="aur-tool",
            installed_version="1.0-1",
            install_location="AUR",
            update_supported=False,
        ),
    }

    with (
        patch("ulum.adapters.pacman.command_exists", side_effect=lambda b: b in ("pacman", "checkupdates")),
        patch(
            "ulum.adapters.pacman.run_cmd",
            return_value=subprocess.CompletedProcess(
                ["checkupdates"],
                0,
                "curl 8.10.1-1 -> 8.11.0-1\naur-tool 1.0-1 -> 1.1-1\n",
                "",
            ),
        ) as mock_run,
    ):
        updates = adapter.check_updates(refresh=True, installed_apps=installed)
        mock_run.assert_called_once_with(["checkupdates"], env={"LC_ALL": "C.UTF-8"}, timeout=120)
        assert adapter.last_notice is None

    by_id = {u.application.package_id: u for u in updates}
    assert set(by_id) == {"curl", "aur-tool"}
    assert by_id["curl"].available_version == "8.11.0-1"
    assert by_id["curl"].urgency == UrgencyLevel.UNKNOWN.value
    assert by_id["curl"].application.update_supported is True
    assert by_id["aur-tool"].application.update_supported is False
    assert "AUR" in (by_id["aur-tool"].details or "")

    # Exit code 2 means no updates available
    with (
        patch("ulum.adapters.pacman.command_exists", side_effect=lambda b: b in ("pacman", "checkupdates")),
        patch(
            "ulum.adapters.pacman.run_cmd",
            return_value=subprocess.CompletedProcess(["checkupdates"], 2, "", ""),
        ),
    ):
        assert adapter.check_updates(installed_apps=installed) == []

    # Exit code 1 raises RuntimeError
    with (
        patch("ulum.adapters.pacman.command_exists", side_effect=lambda b: b in ("pacman", "checkupdates")),
        patch(
            "ulum.adapters.pacman.run_cmd",
            return_value=subprocess.CompletedProcess(["checkupdates"], 1, "", "cannot fetch db"),
        ),
    ):
        with pytest.raises(RuntimeError, match="cannot fetch db"):
            adapter.check_updates(installed_apps=installed)


def test_pacman_adapter_missing_checkupdates_warns_and_never_runs_sy():
    adapter = PacmanAdapter()
    with (
        patch("ulum.adapters.pacman.command_exists", side_effect=lambda b: b == "pacman"),
        patch("ulum.adapters.pacman.run_cmd") as mock_run,
    ):
        updates = adapter.check_updates(refresh=True)

    assert updates == []
    mock_run.assert_not_called()
    assert adapter.last_notice is not None
    assert "pacman-contrib" in adapter.last_notice
    assert "checkupdates" in adapter.last_notice


def test_pacman_adapter_build_update_command_always_full_syu():
    adapter = PacmanAdapter()
    assert adapter.build_update_command() == ["pacman", "-Syu", "--noconfirm"]
    assert adapter.build_update_command(["curl", "git"]) == ["pacman", "-Syu", "--noconfirm"]


def test_pacman_adapter_dependencies_removal_plan_and_verify():
    adapter = PacmanAdapter()
    qi_stdout = (
        "Name            : curl\n"
        "Version         : 8.10.1-1\n"
        "Depends On      : ca-certificates  glibc  openssl\n"
        "Required By     : git  pacman\n"
    )
    qi_none = (
        "Name            : lonely\n"
        "Depends On      : None\n"
        "Required By     : None\n"
    )

    def fake_run(cmd, **kwargs):
        if cmd == ["pacman", "-Qi", "curl"]:
            return subprocess.CompletedProcess(cmd, 0, qi_stdout, "")
        if cmd == ["pacman", "-Qi", "lonely"]:
            return subprocess.CompletedProcess(cmd, 0, qi_none, "")
        if cmd == ["pacman", "-Q", "curl"]:
            return subprocess.CompletedProcess(cmd, 0, "curl 8.10.1-1\n", "")
        if cmd == ["pacman", "-Q", "missing"]:
            return subprocess.CompletedProcess(cmd, 1, "", "error: package 'missing' was not found")
        if cmd == ["pacman", "-Rns", "--noconfirm", "lonely"]:
            return subprocess.CompletedProcess(cmd, 0, "removing lonely...\n", "")
        if cmd == ["pacman", "-Syu", "--noconfirm"]:
            return subprocess.CompletedProcess(cmd, 0, "upgrading...\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    target_curl = ApplicationRecord(
        source=SourceType.PACMAN,
        source_scope=ScopeType.SYSTEM,
        package_id="curl",
        display_name="curl",
        installed_version="8.10.1-1",
    )
    target_lonely = ApplicationRecord(
        source=SourceType.PACMAN,
        source_scope=ScopeType.SYSTEM,
        package_id="lonely",
        display_name="lonely",
        installed_version="1.0-1",
    )

    with (
        patch("ulum.adapters.pacman.command_exists", side_effect=lambda b: b == "pacman"),
        patch("ulum.adapters.pacman.run_cmd", side_effect=fake_run) as mock_run,
    ):
        deps = adapter.get_dependencies("curl")
        assert deps == {"depends": ["ca-certificates", "glibc", "openssl"], "rdepends": ["git", "pacman"]}
        assert adapter.get_dependencies("lonely") == {"depends": [], "rdepends": []}

        plan_curl = adapter.build_removal_plan(target_curl)
        assert plan_curl.native_command == ["pacman", "-Rns", "--noconfirm", "curl"]
        assert plan_curl.is_safe is False
        assert plan_curl.safety_warnings

        plan_lonely = adapter.build_removal_plan(target_lonely)
        assert plan_lonely.is_safe is True
        res_rm = adapter.execute_native_removal(plan_lonely)
        assert res_rm.success is True
        assert res_rm.removed_items == ["lonely"]

        res_up = adapter.execute_update()
        assert res_up.success is True
        assert any(
            call.args[0] == ["pacman", "-Syu", "--noconfirm"] and call.kwargs.get("require_root") is True
            for call in mock_run.call_args_list
        )

        assert adapter.verify_state("curl") is True
        assert adapter.verify_state("missing") is False


def test_helper_pacman_upgrade_and_remove_validation():
    cmd, env, err = resolve_helper_command(["pacman-upgrade"])
    assert err == ""
    assert cmd == ["pacman", "-Syu", "--noconfirm"]
    assert env == {"LC_ALL": "C.UTF-8"}

    cmd, env, err = resolve_helper_command(["pacman-upgrade", "curl", "lib32-mesa"])
    assert err == ""
    assert cmd == ["pacman", "-Syu", "--noconfirm", "curl", "lib32-mesa"]

    cmd, env, err = resolve_helper_command(["pacman-remove", "curl"])
    assert err == ""
    assert cmd == ["pacman", "-Rns", "--noconfirm", "curl"]
    assert env == {"LC_ALL": "C.UTF-8"}

    # Reject partial upgrades (-Sy/-S), flags, package tarballs, traversal, shell tokens
    for bad in (
        ["pacman-upgrade", "-Sy"],
        ["pacman-upgrade", "-Sy", "curl"],
        ["pacman-upgrade", "-S", "curl"],
        ["pacman-upgrade", "--noconfirm"],
        ["pacman-upgrade", "--overwrite=*"],
        ["pacman-upgrade", "/tmp/evil.pkg.tar.zst"],
        ["pacman-upgrade", "evil.pkg.tar.zst"],
        ["pacman-upgrade", "evil.pkg.tar.xz"],
        ["pacman-upgrade", "EVIL.PKG.TAR.GZ"],
        ["pacman-upgrade", "evil.pkg.tar"],
        ["pacman-upgrade", ""],
        ["pacman-upgrade", "curl;id"],
        ["pacman-remove"],
        ["pacman-remove", ""],
        ["pacman-remove", "a", "b"],
        ["pacman-remove", "-d"],
        ["pacman-remove", "--nodeps"],
        ["pacman-remove", "/tmp/evil.pkg.tar.zst"],
        ["pacman-remove", "evil.pkg.tar.zst"],
    ):
        assert resolve_helper_command(bad)[0] is None, f"Expected rejection for {bad}"

    # map_command_to_helper_args
    assert map_command_to_helper_args(["pacman", "-Syu", "--noconfirm"]) == ["pacman-upgrade"]
    assert map_command_to_helper_args(["pacman", "-Syu"]) == ["pacman-upgrade"]
    assert map_command_to_helper_args(["pacman", "-Syu", "--noconfirm", "curl"]) == ["pacman-upgrade", "curl"]
    assert map_command_to_helper_args(["pacman", "-Rns", "--noconfirm", "curl"]) == ["pacman-remove", "curl"]

    for rejected in (
        ["pacman", "-Sy", "curl"],
        ["pacman", "-Sy"],
        ["pacman", "-S", "curl"],
        ["pacman", "-U", "/tmp/evil.pkg.tar.zst"],
        ["pacman", "-Syu", "--noconfirm", "evil.pkg.tar.zst"],
        ["pacman", "-Syu", "--noconfirm", "--overwrite=*"],
        ["pacman", "-Rns", "--noconfirm", "-d"],
        ["pacman", "-Rns", "--noconfirm", "evil.pkg.tar.zst"],
    ):
        assert map_command_to_helper_args(rejected) is None, f"Expected None for {rejected}"

    # Lock allow-list includes Arch pacman db lock and still rejects arbitrary paths
    cmd, _, err = resolve_helper_command(["rm-stale-lock", "/var/lib/pacman/db.lck"])
    assert err == ""
    assert cmd == ["rm", "-f", "/var/lib/pacman/db.lck"]
    assert resolve_helper_command(["rm-stale-lock", "/etc/passwd"])[0] is None


def test_repair_stale_locks_non_debian_backend_guard(tmp_path: Path):
    for backend in (ArchPacmanBackend(), FedoraDnfBackend()):
        with (
            patch("ulum.doctor.health.detect_backend", return_value=backend),
            patch("ulum.doctor.health.run_cmd") as mock_run,
            patch("ulum.doctor.health.command_exists", return_value=True),
        ):
            res = SystemDoctor.repair_stale_locks()
        assert res == {
            "removed_stale_locks": [],
            "dpkg_configured": False,
            "apt_fixed": False,
            "success": True,
        }
        mock_run.assert_not_called()

    # Stale lock removal failure on non-Debian reports success=False without calling dpkg/apt-get
    with (
        patch("ulum.doctor.health.detect_backend", return_value=ArchPacmanBackend()),
        patch("pathlib.Path.exists", return_value=True),
        patch.object(SystemDoctor, "get_holding_pids", return_value=[999999]),
        patch("os.kill", side_effect=OSError("No such process")),
        patch("ulum.doctor.health.command_exists", return_value=True),
        patch("ulum.doctor.health.run_cmd", side_effect=RuntimeError("rm failed")),
    ):
        res_fail = SystemDoctor.repair_stale_locks()
    assert res_fail["removed_stale_locks"] == []
    assert res_fail["dpkg_configured"] is False
    assert res_fail["apt_fixed"] is False
    assert res_fail["success"] is False

    # None return from run_cmd must fail closed (not count lock as removed or succeed)
    with (
        patch("ulum.doctor.health.detect_backend", return_value=ArchPacmanBackend()),
        patch("pathlib.Path.exists", return_value=True),
        patch.object(SystemDoctor, "get_holding_pids", return_value=[999999]),
        patch("os.kill", side_effect=OSError("No such process")),
        patch("ulum.doctor.health.command_exists", return_value=True),
        patch("ulum.doctor.health.run_cmd", return_value=None),
    ):
        res_none = SystemDoctor.repair_stale_locks()
    assert res_none["removed_stale_locks"] == []
    assert res_none["success"] is False


def test_pacman_adapter_rejects_invalid_package_ids_before_cli_calls():
    adapter = PacmanAdapter()
    bad_ids = (
        "",
        "-d",
        "--nodeps",
        "../evil",
        "curl/extra",
        "curl;id",
        "evil.pkg.tar.zst",
        "curl\n-Sy",
    )

    with (
        patch("ulum.adapters.pacman.command_exists", side_effect=lambda b: b == "pacman"),
        patch("ulum.adapters.pacman.run_cmd") as mock_run,
    ):
        for bad_id in bad_ids:
            assert adapter.get_dependencies(bad_id) == {"depends": [], "rdepends": []}
            assert adapter.verify_state(bad_id) is False
            target = ApplicationRecord(
                source=SourceType.PACMAN,
                source_scope=ScopeType.SYSTEM,
                package_id=bad_id,
                display_name=bad_id,
                installed_version="1.0-1",
            )
            with pytest.raises(ValueError, match="Invalid Pacman package ID"):
                adapter.build_removal_plan(target, complete=True)

    mock_run.assert_not_called()
