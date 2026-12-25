"""Unit tests for v1.0.0 Fedora DNF5/DNF adapter, FedoraDnfBackend, and helper rules."""
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from ulum.adapters.dnf import (
    DnfAdapter,
    parse_dnf_check_update,
    parse_dnf_security_advisories,
)
from ulum.core.backend import DistroBackend, FedoraDnfBackend, detect_backend
from ulum.core.models import (
    ApplicationRecord,
    ScopeType,
    SourceType,
    UrgencyLevel,
)
from ulum.core.system import DISTRO_TIERS, SUPPORTED_DISTROS, detect_package_managers, get_system_info
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command


def test_source_type_includes_dnf():
    assert SourceType.DNF.value == "dnf"


def test_detect_backend_returns_fedora_dnf_backend():
    for distro_id in ("fedora", "FEDORA", "  fedora  "):
        backend = detect_backend(distro_id)
        assert isinstance(backend, FedoraDnfBackend)
        assert isinstance(backend, DistroBackend)
        assert backend.name == "fedora"
        assert backend.primary_source == "dnf"


def test_supported_distros_fedora_41_42_keeps_40_unsupported(tmp_path: Path):
    assert "41*" in SUPPORTED_DISTROS["fedora"]
    assert "42*" in SUPPORTED_DISTROS["fedora"]
    assert "40*" not in SUPPORTED_DISTROS["fedora"]
    assert DISTRO_TIERS["fedora"] == "tier2"

    for ver, expected in (("40", False), ("41", True), ("42", True)):
        os_rel = tmp_path / f"fedora_{ver}.os-release"
        os_rel.write_text(
            f'NAME="Fedora Linux"\nID=fedora\nVERSION_ID="{ver}"\n',
            encoding="utf-8",
        )
        info = get_system_info(os_release_path=os_rel)
        assert info.is_supported is expected


def test_detect_package_managers_includes_dnf():
    with patch("ulum.core.system.command_exists", side_effect=lambda b: b == "dnf5"):
        mgrs = detect_package_managers()
        assert mgrs["dnf"] is True
        assert mgrs["apt"] is False

    with patch("ulum.core.system.command_exists", side_effect=lambda b: b == "dnf"):
        mgrs = detect_package_managers()
        assert mgrs["dnf"] is True

    with patch("ulum.core.system.command_exists", return_value=False):
        mgrs = detect_package_managers()
        assert mgrs["dnf"] is False


def test_fedora_backend_capabilities_and_lock_files_copy():
    backend = FedoraDnfBackend()
    assert backend.supports_kernel_cleanup() is False
    assert backend.supports_repo_doctor() is False

    locks = backend.get_lock_files()
    assert Path("/var/lib/rpm/.rpm.lock") in locks
    original_len = len(locks)
    locks.clear()
    assert len(backend.get_lock_files()) == original_len


def test_fedora_backend_reboot_status_needs_restarting():
    backend = FedoraDnfBackend()

    reboot_stdout = (
        "Core libraries or services have been updated since boot-up:\n"
        "  * glibc\n"
        "  * kernel\n"
        "  * glibc\n"
        "\n"
        "Reboot is required to fully utilize these updates.\n"
        "More information: https://access.redhat.com/solutions/27943\n"
    )

    with (
        patch("ulum.core.backend.command_exists", side_effect=lambda b: b == "needs-restarting"),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(["needs-restarting", "-r"], 1, reboot_stdout, ""),
        ) as mock_run,
    ):
        status = backend.get_reboot_status()
        assert status == {"required": True, "packages": ["glibc", "kernel"]}
        mock_run.assert_called_once_with(
            ["needs-restarting", "-r"], env={"LC_ALL": "C.UTF-8"}, timeout=15
        )

    with (
        patch("ulum.core.backend.command_exists", side_effect=lambda b: b == "needs-restarting"),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(
                ["needs-restarting", "-r"], 0, "No core libraries or services have been updated.\n", ""
            ),
        ),
    ):
        assert backend.get_reboot_status() == {"required": False, "packages": []}

    with (
        patch("ulum.core.backend.command_exists", side_effect=lambda b: b == "dnf5"),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(["dnf5", "needs-restarting", "-r"], 1, reboot_stdout, ""),
        ) as mock_run,
    ):
        status = backend.get_reboot_status()
        assert status == {"required": True, "packages": ["glibc", "kernel"]}
        assert mock_run.call_args[0][0] == ["dnf5", "needs-restarting", "-r"]

    with (
        patch("ulum.core.backend.command_exists", side_effect=lambda b: b == "needs-restarting"),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(["needs-restarting", "-r"], 2, "", "error"),
        ),
    ):
        assert backend.get_reboot_status() == {"required": False, "packages": []}

    # Exit code 1 without reboot confirmation phrasing/packages must NOT trigger a false positive.
    with (
        patch("ulum.core.backend.command_exists", side_effect=lambda b: b == "needs-restarting"),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(["needs-restarting", "-r"], 1, "", "rpmdb lock error"),
        ),
    ):
        assert backend.get_reboot_status() == {"required": False, "packages": []}

    with (
        patch("ulum.core.backend.command_exists", side_effect=lambda b: b == "needs-restarting"),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(
                ["needs-restarting", "-r"], 1, "Failed to open RPM database\n", ""
            ),
        ),
    ):
        assert backend.get_reboot_status() == {"required": False, "packages": []}

    with (
        patch("ulum.core.backend.command_exists", side_effect=lambda b: b == "needs-restarting"),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(
                ["needs-restarting", "-r"],
                1,
                "Reboot is required to fully utilize these updates.\n",
                "",
            ),
        ),
    ):
        assert backend.get_reboot_status() == {"required": True, "packages": []}

    with patch("ulum.core.backend.command_exists", return_value=False):
        assert backend.get_reboot_status() == {"required": False, "packages": []}


def test_fedora_backend_get_native_holds_versionlock():
    backend = FedoraDnfBackend()
    dnf4_versionlock_out = (
        "Last metadata expiration check: 0:05:00 ago.\n"
        "# locked by admin\n"
        "curl-0:8.9.1-1.fc41.x86_64\n"
        "kernel-0:6.11.4-301.fc41.x86_64\n"
        "curl-0:8.9.1-1.fc41.x86_64\n"
    )
    with (
        patch("ulum.core.backend.command_exists", side_effect=lambda b: b == "dnf"),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(["dnf", "versionlock", "list"], 0, dnf4_versionlock_out, ""),
        ),
    ):
        assert backend.get_native_holds() == [
            "curl-0:8.9.1-1.fc41.x86_64",
            "kernel-0:6.11.4-301.fc41.x86_64",
        ]

    dnf5_versionlock_out = (
        "Updating and loading repositories:\n"
        "Repositories loaded.\n"
        "Package name: curl\n"
        "evr = 0:8.9.1-1.fc41\n"
        "Package name: kernel\n"
        "evr = 0:6.11.4-301.fc41\n"
        "Package name: curl\n"
        "evr = 0:8.9.1-1.fc41\n"
    )
    with (
        patch("ulum.core.backend.command_exists", side_effect=lambda b: b == "dnf5"),
        patch(
            "ulum.core.backend.run_cmd",
            return_value=subprocess.CompletedProcess(["dnf5", "versionlock", "list"], 0, dnf5_versionlock_out, ""),
        ),
    ):
        assert backend.get_native_holds() == ["curl", "kernel"]

    with patch("ulum.core.backend.command_exists", return_value=False):
        assert backend.get_native_holds() == []


def test_dnf_adapter_prefers_dnf5_over_dnf():
    adapter = DnfAdapter()

    with patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b in ("dnf5", "dnf")):
        assert adapter.is_available() is True
        assert adapter.build_update_command() == ["dnf5", "upgrade", "-y"]
        assert adapter.build_update_command(["curl.x86_64"]) == ["dnf5", "upgrade", "-y", "curl.x86_64"]

    with patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b == "dnf"):
        assert adapter.is_available() is True
        assert adapter.build_update_command() == ["dnf", "upgrade", "-y"]
        assert adapter.build_update_command(["curl.x86_64"]) == ["dnf", "upgrade", "-y", "curl.x86_64"]

    with patch("ulum.adapters.dnf.command_exists", return_value=False):
        assert adapter.is_available() is False


def test_parse_dnf_check_update_handles_dnf5_and_dnf4():
    dnf5_stdout = (
        "Updating and loading repositories:\n"
        " Fedora 41 - x86_64                    100% |  12.3 MiB/s |  34.5 MiB |  00m03s\n"
        "Repositories loaded.\n"
        "curl.x86_64                     8.9.1-2.fc41              updates\n"
        "openssl-libs.x86_64             1:3.2.2-9.fc41            updates\n"
        "mytool.x86_64                   1.0^20241001gitabc-1.fc41 updates\n"
        "Obsoleting packages\n"
        "new-pkg.x86_64                  2.0-1.fc41                updates\n"
        "    old-pkg.x86_64              1.0-1.fc41                @updates\n"
    )
    assert parse_dnf_check_update(dnf5_stdout) == [
        {
            "package_id": "curl.x86_64",
            "base_name": "curl",
            "available_version": "8.9.1-2.fc41",
            "repo": "updates",
        },
        {
            "package_id": "openssl-libs.x86_64",
            "base_name": "openssl-libs",
            "available_version": "1:3.2.2-9.fc41",
            "repo": "updates",
        },
        {
            "package_id": "mytool.x86_64",
            "base_name": "mytool",
            "available_version": "1.0^20241001gitabc-1.fc41",
            "repo": "updates",
        },
    ]

    dnf4_stdout = (
        "Last metadata expiration check: 0:12:34 ago on Wed Dec 25 01:00:00 2026.\n"
        "\n"
        "vim-enhanced.x86_64             2:9.1.700-1.fc40          updates\n"
        "Security: kernel-6.11.5-200.fc40.x86_64 is an installed security update\n"
        "Obsoleting Packages\n"
        "replacement.x86_64              1.0-1.fc40                updates\n"
        "    legacy.x86_64               0.9-1.fc40                @updates\n"
    )
    assert parse_dnf_check_update(dnf4_stdout) == [
        {
            "package_id": "vim-enhanced.x86_64",
            "base_name": "vim-enhanced",
            "available_version": "2:9.1.700-1.fc40",
            "repo": "updates",
        },
    ]


def test_parse_dnf_security_advisories_handles_dnf5_and_dnf4():
    dnf5_adv = (
        "Name                Type     Severity  Package                                  Issued\n"
        "FEDORA-2024-abc123  security Moderate  openssl-libs-1:3.2.2-9.fc41.x86_64       2024-10-12 01:02:03\n"
        "FEDORA-2024-def456  bugfix   None      vim-enhanced-2:9.1.700-1.fc41.x86_64     2024-10-13 01:02:03\n"
        "FEDORA-2024-ghi789  security Critical  curl-8.9.1-2.fc41.x86_64                 2024-10-13 04:05:06\n"
    )
    sec5 = parse_dnf_security_advisories(dnf5_adv)
    assert "openssl-libs" in sec5
    assert "openssl-libs.x86_64" in sec5
    assert "curl" in sec5
    assert "curl.x86_64" in sec5
    assert "vim-enhanced" not in sec5

    dnf4_adv = (
        "Last metadata expiration check: 0:10:00 ago.\n"
        "FEDORA-2024-abc123 Important/Sec. openssl-libs-3.2.2-9.fc40.x86_64\n"
        "FEDORA-2024-def456 bugfix         vim-enhanced-9.1.700-1.fc40.x86_64\n"
    )
    sec4 = parse_dnf_security_advisories(dnf4_adv)
    assert "openssl-libs" in sec4
    assert "openssl-libs.x86_64" in sec4
    assert "vim-enhanced" not in sec4


def test_dnf_adapter_check_updates_exit_100_0_and_error():
    adapter = DnfAdapter()
    installed = {
        "curl.x86_64": ApplicationRecord(
            source=SourceType.DNF,
            source_scope=ScopeType.SYSTEM,
            package_id="curl.x86_64",
            display_name="curl",
            installed_version="8.9.1-1.fc41",
            install_location="/usr",
        )
    }
    check_stdout = (
        "Updating and loading repositories:\n"
        "Repositories loaded.\n"
        "curl.x86_64            8.9.1-2.fc41        updates\n"
        "nano.x86_64            8.2-1.fc41          updates\n"
    )
    adv_stdout = (
        "Name                Type     Severity  Package                     Issued\n"
        "FEDORA-2024-111111  security Moderate  curl-8.9.1-2.fc41.x86_64    2024-11-01 00:00:00\n"
    )

    def fake_run_100(cmd, **kwargs):
        if cmd[:2] == ["dnf5", "check-update"]:
            return subprocess.CompletedProcess(cmd, 100, check_stdout, "")
        if cmd[:2] == ["dnf5", "advisory"]:
            return subprocess.CompletedProcess(cmd, 0, adv_stdout, "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b in ("dnf5", "dnf")),
        patch("ulum.adapters.dnf.run_cmd", side_effect=fake_run_100) as mock_run,
    ):
        updates = adapter.check_updates(refresh=True, installed_apps=installed)
        assert mock_run.call_args_list[0][0][0] == ["dnf5", "check-update", "--refresh"]
        assert len(updates) == 2
        by_id = {u.application.package_id: u for u in updates}
        assert by_id["curl.x86_64"].available_version == "8.9.1-2.fc41"
        assert by_id["curl.x86_64"].application.installed_version == "8.9.1-1.fc41"
        assert by_id["curl.x86_64"].urgency == UrgencyLevel.SECURITY.value
        assert by_id["nano.x86_64"].urgency == UrgencyLevel.UNKNOWN.value

    # Exit code 0 means clean (no updates available)
    with (
        patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b == "dnf"),
        patch(
            "ulum.adapters.dnf.run_cmd",
            return_value=subprocess.CompletedProcess(["dnf", "check-update"], 0, "", ""),
        ),
    ):
        assert adapter.check_updates(installed_apps=installed) == []

    # Non-0 / non-100 exit code raises RuntimeError
    with (
        patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b == "dnf5"),
        patch(
            "ulum.adapters.dnf.run_cmd",
            return_value=subprocess.CompletedProcess(["dnf5", "check-update"], 1, "", "repo failure"),
        ),
    ):
        with pytest.raises(RuntimeError, match="repo failure"):
            adapter.check_updates(installed_apps=installed)


def test_dnf_adapter_check_updates_dnf4_uses_updateinfo():
    adapter = DnfAdapter()
    check_stdout = "openssl-libs.x86_64  3.2.2-9.fc40  updates\n"
    adv_stdout = "FEDORA-2024-abc123 Important/Sec. openssl-libs-3.2.2-9.fc40.x86_64\n"

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["dnf", "check-update"]:
            return subprocess.CompletedProcess(cmd, 100, check_stdout, "")
        if cmd[:2] == ["dnf", "updateinfo"]:
            return subprocess.CompletedProcess(cmd, 0, adv_stdout, "")
        if cmd[0] == "rpm":
            return subprocess.CompletedProcess(cmd, 0, "openssl-libs\t3.2.2-8.fc40\tx86_64\n", "")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    with (
        patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b in ("dnf", "rpm")),
        patch("ulum.adapters.dnf.run_cmd", side_effect=fake_run),
    ):
        updates = adapter.check_updates()
        assert len(updates) == 1
        assert updates[0].application.source == SourceType.DNF
        assert updates[0].urgency == UrgencyLevel.SECURITY.value
        assert updates[0].application.installed_version == "3.2.2-8.fc40"


def test_dnf_adapter_list_installed_dependencies_removal_verify_changelog():
    adapter = DnfAdapter()

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["rpm", "-qa"]:
            return subprocess.CompletedProcess(cmd, 0, "curl\t8.9.1-1.fc41\tx86_64\ngpg-pubkey\t1234\t(none)\n", "")
        if cmd[:3] == ["rpm", "-q", "--requires"]:
            return subprocess.CompletedProcess(cmd, 0, "libcurl(x86-64)\nglibc\n", "")
        if cmd == ["dnf5", "repoquery", "--installed", "--whatrequires", "--", "curl"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                "Updating and loading repositories:\nRepositories loaded.\ngit-core-2.47.0\ncurl-8.9.1\n",
                "",
            )
        if cmd[:3] == ["rpm", "-q", "--changelog"]:
            return subprocess.CompletedProcess(cmd, 0, "* Wed Nov 01 2024 Maintainer\n- Fix CVE\n", "")
        if cmd == ["rpm", "-q", "--", "curl.x86_64"]:
            return subprocess.CompletedProcess(cmd, 0, "curl-8.9.1-1.fc41.x86_64\n", "")
        return subprocess.CompletedProcess(cmd, 1, "", "not installed")

    with (
        patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b in ("dnf5", "rpm")),
        patch("ulum.adapters.dnf.run_cmd", side_effect=fake_run),
    ):
        apps = adapter.list_installed()
        assert len(apps) == 1
        assert apps[0].source == SourceType.DNF
        assert apps[0].package_id == "curl.x86_64"
        assert apps[0].installed_version == "8.9.1-1.fc41"

        deps = adapter.get_dependencies("curl.x86_64")
        assert deps["depends"] == ["libcurl(x86-64)", "glibc"]
        assert deps["rdepends"] == ["git-core-2.47.0"]

        plan = adapter.build_removal_plan(apps[0], complete=False)
        assert plan.native_command == ["dnf5", "remove", "-y", "curl.x86_64"]
        assert plan.is_safe is False
        assert plan.safety_warnings

        assert adapter.verify_state("curl.x86_64") is True
        assert adapter.verify_state("missing.x86_64") is False
        assert "Fix CVE" in adapter.get_changelog("curl.x86_64")


def test_dnf_adapter_rdeps_fallback_uses_base_name_and_provides():
    adapter = DnfAdapter()
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:4] == ["dnf5", "repoquery", "--installed", "--whatrequires"]:
            return subprocess.CompletedProcess(cmd, 1, "", "repoquery unavailable")
        if cmd == ["rpm", "-q", "--provides", "--", "libcurl.x86_64"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                "libcurl = 8.9.1-1.fc41\nlibcurl.so.4()(64bit)\nconfig(libcurl) = 8.9.1-1.fc41\n",
                "",
            )
        if cmd == ["rpm", "-q", "--whatrequires", "--", "libcurl", "libcurl.so.4()(64bit)"]:
            return subprocess.CompletedProcess(
                cmd,
                1,
                "no package requires libcurl\ngit-core-2.47.0-1.fc41.x86_64\nlibcurl-8.9.1-1.fc41.x86_64\n",
                "",
            )
        raise AssertionError(f"Unexpected cmd: {cmd}")

    target = ApplicationRecord(
        source=SourceType.DNF,
        source_scope=ScopeType.SYSTEM,
        package_id="libcurl.x86_64",
        display_name="libcurl",
        installed_version="8.9.1-1.fc41",
    )
    with (
        patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b in ("dnf5", "rpm")),
        patch("ulum.adapters.dnf.run_cmd", side_effect=fake_run),
    ):
        plan = adapter.build_removal_plan(target, complete=False)

    assert ["dnf5", "repoquery", "--installed", "--whatrequires", "--", "libcurl"] in calls
    assert ["rpm", "-q", "--provides", "--", "libcurl.x86_64"] in calls
    assert ["rpm", "-q", "--whatrequires", "--", "libcurl", "libcurl.so.4()(64bit)"] in calls
    assert plan.is_safe is False
    assert "git-core-2.47.0-1.fc41.x86_64" in plan.safety_warnings[0]


def test_helper_dnf_upgrade_and_remove_validation():
    with patch("ulum.utils.helper.shutil.which", side_effect=lambda b: "/usr/bin/dnf5" if b == "dnf5" else None):
        cmd, env, err = resolve_helper_command(["dnf-upgrade"])
        assert err == ""
        assert cmd == ["dnf5", "upgrade", "-y"]
        assert env == {"LC_ALL": "C.UTF-8"}

        cmd, env, err = resolve_helper_command(["dnf-upgrade", "curl.x86_64", "openssl-libs"])
        assert err == ""
        assert cmd == ["dnf5", "upgrade", "-y", "curl.x86_64", "openssl-libs"]

        cmd, env, err = resolve_helper_command(["dnf-remove", "curl.x86_64"])
        assert err == ""
        assert cmd == ["dnf5", "remove", "-y", "curl.x86_64"]

    with patch("ulum.utils.helper.shutil.which", return_value=None):
        cmd, _, err = resolve_helper_command(["dnf-upgrade"])
        assert err == ""
        assert cmd == ["dnf", "upgrade", "-y"]

        cmd, _, err = resolve_helper_command(["dnf-remove", "curl"])
        assert err == ""
        assert cmd == ["dnf", "remove", "-y", "curl"]

    # Reject flag injection, local rpm paths, empty/multi args for remove, shell tokens
    assert resolve_helper_command(["dnf-upgrade", "--nogpgcheck"])[0] is None
    assert resolve_helper_command(["dnf-upgrade", "-y"])[0] is None
    assert resolve_helper_command(["dnf-upgrade", "/tmp/evil.rpm"])[0] is None
    assert resolve_helper_command(["dnf-upgrade", "~/evil.rpm"])[0] is None
    assert resolve_helper_command(["dnf-upgrade", "evil.rpm"])[0] is None
    assert resolve_helper_command(["dnf-upgrade", "EVIL.RPM"])[0] is None
    assert resolve_helper_command(["dnf-upgrade", ""])[0] is None
    assert resolve_helper_command(["dnf-upgrade", "curl;id"])[0] is None
    assert resolve_helper_command(["dnf-remove"])[0] is None
    assert resolve_helper_command(["dnf-remove", ""])[0] is None
    assert resolve_helper_command(["dnf-remove", "a", "b"])[0] is None
    assert resolve_helper_command(["dnf-remove", "-y"])[0] is None
    assert resolve_helper_command(["dnf-remove", "--assumeyes"])[0] is None
    assert resolve_helper_command(["dnf-remove", "/tmp/evil.rpm"])[0] is None
    assert resolve_helper_command(["dnf-remove", "evil.rpm"])[0] is None

    # map_command_to_helper_args
    assert map_command_to_helper_args(["dnf5", "upgrade", "-y"]) == ["dnf-upgrade"]
    assert map_command_to_helper_args(["dnf", "upgrade", "-y", "curl.x86_64"]) == ["dnf-upgrade", "curl.x86_64"]
    assert map_command_to_helper_args(["dnf5", "remove", "-y", "curl.x86_64"]) == ["dnf-remove", "curl.x86_64"]
    assert map_command_to_helper_args(["dnf", "remove", "-y", "curl"]) == ["dnf-remove", "curl"]
    assert map_command_to_helper_args(["dnf", "upgrade", "-y", "--nogpgcheck", "curl"]) is None
    assert map_command_to_helper_args(["dnf", "upgrade", "-y", "/tmp/evil.rpm"]) is None
    assert map_command_to_helper_args(["dnf", "upgrade", "-y", "evil.rpm"]) is None
    assert map_command_to_helper_args(["dnf", "upgrade", "-y", ""]) is None
    assert map_command_to_helper_args(["dnf", "install", "-y", "curl"]) is None


def test_dnf_adapter_complete_cleanup_validates_base_name_and_option_terminators(tmp_path: Path):
    adapter = DnfAdapter()
    config_dir = tmp_path / ".config" / "curl"
    config_dir.mkdir(parents=True)

    for bad_id in ("", "-foo", "--nodeps", "../evil", "a/b", "..", "foo..bar", ".x86_64"):
        target = ApplicationRecord(
            source=SourceType.DNF,
            source_scope=ScopeType.SYSTEM,
            package_id=bad_id,
            display_name="bad",
            installed_version="1.0",
        )
        with (
            patch.object(adapter, "_query_reverse_dependencies", return_value=[]),
            patch("ulum.adapters.dnf.get_user_home", return_value=tmp_path),
            pytest.raises(ValueError, match="Invalid DNF package ID"),
        ):
            adapter.build_removal_plan(target, complete=True)

    good_target = ApplicationRecord(
        source=SourceType.DNF,
        source_scope=ScopeType.SYSTEM,
        package_id="curl.x86_64",
        display_name="curl",
        installed_version="8.9.1-1.fc41",
    )
    with (
        patch.object(adapter, "_query_reverse_dependencies", return_value=[]),
        patch("ulum.adapters.dnf.get_user_home", return_value=tmp_path),
    ):
        plan = adapter.build_removal_plan(good_target, complete=True)
    assert [item.path for item in plan.cleanup_items] == [config_dir]

    recorded = []

    def fake_run(cmd, **kwargs):
        recorded.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with (
        patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b in ("dnf5", "rpm")),
        patch("ulum.adapters.dnf.run_cmd", side_effect=fake_run),
    ):
        adapter.get_dependencies("curl.x86_64")
        adapter.verify_state("curl.x86_64")
        adapter.get_changelog("curl.x86_64")

    with (
        patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b == "dnf5"),
        patch("ulum.adapters.dnf.run_cmd", side_effect=fake_run),
    ):
        adapter.verify_state("curl.x86_64")

    with (
        patch("ulum.adapters.dnf.command_exists", side_effect=lambda b: b == "dnf"),
        patch("ulum.adapters.dnf.run_cmd", side_effect=fake_run),
    ):
        adapter.verify_state("curl.x86_64")

    assert ["rpm", "-q", "--requires", "--", "curl.x86_64"] in recorded
    assert ["dnf5", "repoquery", "--installed", "--whatrequires", "--", "curl"] in recorded
    assert ["rpm", "-q", "--", "curl.x86_64"] in recorded
    assert ["rpm", "-q", "--changelog", "--", "curl.x86_64"] in recorded
    assert ["dnf5", "list", "--installed", "--", "curl.x86_64"] in recorded
    assert ["dnf", "list", "installed", "--", "curl.x86_64"] in recorded


def test_helper_allows_fedora_lock_files_with_liveness_check():
    fedora_locks = (
        "/var/lib/rpm/.rpm.lock",
        "/var/cache/dnf/metadata_lock.pid",
        "/run/dnf/dnf.pid",
    )
    for lock in fedora_locks:
        with patch("ulum.utils.helper._check_lock_not_active", return_value=(True, "")) as mock_check:
            cmd, _, err = resolve_helper_command(["rm-stale-lock", lock])
        assert err == ""
        assert cmd == ["rm", "-f", lock]
        mock_check.assert_called_once_with(lock)

        with patch("ulum.utils.helper._check_lock_not_active", return_value=(False, "active lock")):
            cmd, _, err = resolve_helper_command(["rm-stale-lock", lock])
        assert cmd is None
        assert "active lock" in err
