"""Unit tests for v1.0.0 DistroBackend protocol and DebianAptBackend extraction."""
import subprocess
from pathlib import Path
from unittest.mock import patch

from ulum.core.backend import DebianAptBackend, DistroBackend, detect_backend
from ulum.core.config import UlumConfig
from ulum.core.orchestrator import Orchestrator
from ulum.core.system import get_reboot_status
from ulum.doctor.health import SystemDoctor


class _FakeMinimalBackend:
    name = "custom"
    primary_source = "custompkg"

    def __init__(self, lock_files=None, reboot=None):
        self._lock_files = list(lock_files or [])
        self._reboot = reboot or {"required": True, "packages": ["custom-kernel"]}

    def get_reboot_status(self):
        return dict(self._reboot)

    def get_native_holds(self):
        return ["custom-held"]

    def get_lock_files(self):
        return list(self._lock_files)

    def supports_kernel_cleanup(self):
        return False

    def supports_repo_doctor(self):
        return False


def test_detect_backend_returns_debian_apt_for_ubuntu_and_mint():
    for distro_id in ("ubuntu", "linuxmint", "debian", "UBUNTU", "  linuxmint  "):
        backend = detect_backend(distro_id)
        assert isinstance(backend, DebianAptBackend)
        assert isinstance(backend, DistroBackend)
        assert backend.name == "debian"
        assert backend.primary_source == "apt"


def test_detect_backend_falls_back_gracefully_for_unknown_distro_ids():
    for distro_id in ("nixos", "gentoo", "unknown-os", ""):
        backend = detect_backend(distro_id)
        assert isinstance(backend, DebianAptBackend)
        assert isinstance(backend, DistroBackend)


def test_detect_backend_reads_os_release_when_id_omitted():
    with patch("ulum.core.system.parse_os_release", return_value={"ID": "linuxmint"}):
        backend = detect_backend()
    assert isinstance(backend, DebianAptBackend)


def test_debian_apt_backend_capabilities_and_lock_files_copy():
    backend = DebianAptBackend()
    assert backend.supports_kernel_cleanup() is True
    assert backend.supports_repo_doctor() is True

    locks = backend.get_lock_files()
    assert locks == [
        Path("/var/lib/dpkg/lock-frontend"),
        Path("/var/lib/dpkg/lock"),
        Path("/var/lib/apt/lists/lock"),
        Path("/var/cache/apt/archives/lock"),
    ]
    locks.clear()
    assert len(backend.get_lock_files()) == 4


def test_debian_apt_backend_get_reboot_status(tmp_path: Path):
    flag = tmp_path / "reboot-required"
    pkgs = tmp_path / "reboot-required.pkgs"
    backend = DebianAptBackend(reboot_flag_path=flag, reboot_pkgs_path=pkgs)

    assert backend.get_reboot_status() == {"required": False, "packages": []}

    flag.write_text("*** System restart required ***\n", encoding="utf-8")
    pkgs.write_text("linux-image-6.8\nlibc6\nlibc6\n\n", encoding="utf-8")
    assert backend.get_reboot_status() == {
        "required": True,
        "packages": ["linux-image-6.8", "libc6"],
    }


def test_debian_apt_backend_get_reboot_status_handles_oserror(tmp_path: Path):
    backend = DebianAptBackend(
        reboot_flag_path=tmp_path / "flag",
        reboot_pkgs_path=tmp_path / "pkgs",
    )
    with patch.object(Path, "exists", side_effect=OSError("permission denied")):
        assert backend.get_reboot_status() == {"required": False, "packages": []}


def test_debian_apt_backend_get_native_holds_sorted_and_safe():
    backend = DebianAptBackend()

    with patch("ulum.core.backend.command_exists", return_value=False):
        assert backend.get_native_holds() == []

    with (
        patch("ulum.core.backend.command_exists", return_value=True),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(
                ["apt-mark", "showhold"], 0, "zlib1g\ncurl\ncurl\n\n", ""
            ),
        ),
    ):
        assert backend.get_native_holds() == ["curl", "zlib1g"]

    with (
        patch("ulum.core.backend.command_exists", return_value=True),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(["apt-mark", "showhold"], 1, "", "err"),
        ),
    ):
        assert backend.get_native_holds() == []

    with (
        patch("ulum.core.backend.command_exists", return_value=True),
        patch("ulum.core.backend.run_cmd", side_effect=RuntimeError("boom")),
    ):
        assert backend.get_native_holds() == []


def test_orchestrator_get_apt_holds_delegates_to_backend(temp_db):
    repo, _ = temp_db
    orc = Orchestrator(repo, UlumConfig(enabled_adapters=["apt"]))
    fake = _FakeMinimalBackend()
    with patch("ulum.core.orchestrator.detect_backend", return_value=fake):
        assert orc.get_apt_holds() == ["custom-held"]


def test_system_get_reboot_status_delegates_to_backend(tmp_path: Path):
    fake = _FakeMinimalBackend(reboot={"required": True, "packages": ["custom-pkg"]})
    with patch("ulum.core.system.detect_backend", return_value=fake):
        assert get_reboot_status() == {"required": True, "packages": ["custom-pkg"]}

    flag = tmp_path / "reboot-required"
    pkgs = tmp_path / "reboot-required.pkgs"
    flag.write_text("yes\n", encoding="utf-8")
    pkgs.write_text("linux-generic\n", encoding="utf-8")
    assert get_reboot_status(flag, pkgs) == {"required": True, "packages": ["linux-generic"]}


def test_doctor_delegates_checks_to_backend(tmp_path: Path):
    fake_lock = tmp_path / "custom.lock"
    fake_lock.write_text("", encoding="utf-8")
    fake = _FakeMinimalBackend(lock_files=[fake_lock])

    with (
        patch("ulum.doctor.health.detect_backend", return_value=fake),
        patch("ulum.doctor.health.detect_package_managers", return_value={"flatpak": True, "apt": False}),
    ):
        pm_res = SystemDoctor.check_package_managers()
    assert pm_res.status == "warn"
    assert "CUSTOMPKG missing on custom base" in pm_res.message

    with patch("ulum.doctor.health.detect_backend", return_value=fake):
        repo_res = SystemDoctor.check_repositories(live_network=True)
    assert repo_res.status == "ok"
    assert repo_res.details["supported"] is False

    with (
        patch("ulum.doctor.health.detect_backend", return_value=fake),
        patch("ulum.doctor.health.KernelCleaner.list_kernel_packages") as mock_list_kernels,
    ):
        boot_res = SystemDoctor.check_boot_health()
    mock_list_kernels.assert_not_called()
    assert boot_res.details["installed_kernels_count"] == 0
    assert boot_res.details["reboot_required"] is True
    assert boot_res.details["reboot_packages"] == ["custom-kernel"]
    assert "0 kernels installed" not in boot_res.message
    assert "Booted kernel:" in boot_res.message
    assert "custom" in boot_res.message

    with (
        patch("ulum.doctor.health.detect_backend", return_value=fake),
        patch("ulum.doctor.health.KernelCleaner.list_kernel_packages"),
        patch("ulum.doctor.health.shutil.disk_usage") as mock_usage,
    ):
        mock_usage.return_value = type("Usage", (), {"free": 50 * 1024 * 1024, "total": 500 * 1024 * 1024})()
        low_boot_res = SystemDoctor.check_boot_health()
    assert low_boot_res.status == "fail"
    assert "ulum cleanup --kernels" not in low_boot_res.message
    assert "Booted kernel:" in low_boot_res.message

    with (
        patch("ulum.doctor.health.detect_backend", return_value=fake),
        patch.object(SystemDoctor, "get_holding_pids", return_value=[]) as mock_pids,
    ):
        lock_res = SystemDoctor.check_locks()
    assert lock_res.status == "ok"
    mock_pids.assert_called_once_with(fake_lock)


def test_orchestrator_registers_dnf_and_pacman_and_config_defaults(temp_db, tmp_path: Path):
    from ulum.adapters.dnf import DnfAdapter
    from ulum.adapters.pacman import PacmanAdapter
    from ulum.core.backend import ArchPacmanBackend, FedoraDnfBackend
    from ulum.core.config import load_config

    repo, _ = temp_db
    base_defaults = ["apt", "flatpak", "snap", "appimage", "fwupd"]

    with patch("ulum.core.backend.detect_backend", return_value=DebianAptBackend()):
        ubuntu_cfg = UlumConfig()
        assert ubuntu_cfg.enabled_adapters == base_defaults

    with patch("ulum.core.backend.detect_backend", return_value=FedoraDnfBackend()):
        fedora_cfg = UlumConfig()
        assert fedora_cfg.enabled_adapters == ["dnf", "flatpak", "snap", "appimage", "fwupd"]
        cfg_file = tmp_path / "fedora.toml"
        cfg_file.write_text('require_confirmation = false\n', encoding="utf-8")
        assert load_config(cfg_file).enabled_adapters == ["dnf", "flatpak", "snap", "appimage", "fwupd"]
        cfg_file.write_text('enabled_adapters = ["flatpak"]\n', encoding="utf-8")
        assert load_config(cfg_file).enabled_adapters == ["flatpak"]

    with patch("ulum.core.backend.detect_backend", return_value=ArchPacmanBackend()):
        arch_cfg = UlumConfig()
        assert arch_cfg.enabled_adapters == ["pacman", "flatpak", "snap", "appimage", "fwupd"]

    orc_ubuntu = Orchestrator(repo, ubuntu_cfg)
    assert isinstance(orc_ubuntu.adapters["dnf"], DnfAdapter)
    assert isinstance(orc_ubuntu.adapters["pacman"], PacmanAdapter)

    for backend_cfg, expected_key in (
        (ubuntu_cfg, "apt"),
        (fedora_cfg, "dnf"),
        (arch_cfg, "pacman"),
    ):
        orc = Orchestrator(repo, backend_cfg)
        with (
            patch.object(orc.adapters["apt"], "is_available", return_value=(expected_key == "apt")),
            patch.object(orc.adapters["dnf"], "is_available", return_value=(expected_key == "dnf")),
            patch.object(orc.adapters["pacman"], "is_available", return_value=(expected_key == "pacman")),
            patch.object(orc.adapters["flatpak"], "is_available", return_value=False),
            patch.object(orc.adapters["snap"], "is_available", return_value=False),
            patch.object(orc.adapters["appimage"], "is_available", return_value=False),
            patch.object(orc.adapters["fwupd"], "is_available", return_value=False),
        ):
            assert list(orc.get_available_adapters().keys()) == [expected_key]
