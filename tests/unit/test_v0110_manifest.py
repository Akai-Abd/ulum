"""Unit tests for v0.11.0 manifest engine and helper install actions."""
import csv
import io
import json
import subprocess
import tomllib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from ulum.core.config import AutomationConfig, UlumConfig
from ulum.core.models import ApplicationRecord, ScopeType, SourceType, SystemInfo
from ulum.utils.helper import map_command_to_helper_args, resolve_helper_command


def _make_sample_apps() -> list[ApplicationRecord]:
    return [
        ApplicationRecord(
            source=SourceType.APT,
            source_scope=ScopeType.SYSTEM,
            package_id="curl",
            display_name="curl",
            installed_version="8.5.0-2ubuntu10",
        ),
        ApplicationRecord(
            source=SourceType.FLATPAK,
            source_scope=ScopeType.SYSTEM,
            package_id="org.gnome.Calculator",
            display_name="Calculator",
            installed_version="46.0",
        ),
        ApplicationRecord(
            source=SourceType.SNAP,
            source_scope=ScopeType.SYSTEM,
            package_id="vlc",
            display_name="VLC",
            installed_version="3.0.20",
        ),
        ApplicationRecord(
            source=SourceType.APPIMAGE,
            source_scope=ScopeType.USER,
            package_id="obsidian",
            display_name="Obsidian",
            installed_version="1.6.7",
            install_location="/home/alice/Applications/Obsidian-1.6.7.AppImage",
        ),
    ]


def _make_mock_orchestrator(apps=None, history=None, removals=None):
    apps = _make_sample_apps() if apps is None else apps
    cfg = UlumConfig(
        enabled_adapters=["apt", "flatpak", "snap", "appimage", "fwupd"],
        excluded_packages=["apt:firefox"],
        ignored_leftovers=["/home/alice/.config/old-app", "/home/alice/.cache/stale"],
        appimage_sources={"appimage:obsidian": "github:obsidianmd/obsidian-releases"},
        automation=AutomationConfig(
            cadence="daily",
            quiet_hours="22:00-07:00",
            prestage_downloads=True,
            webhook_url="https://hooks.example.com/secret-endpoint",
        ),
    )
    repo = MagicMock()
    repo.get_applications.return_value = apps
    repo.get_update_history.return_value = history or []
    repo.get_removal_history.return_value = removals or []
    orc = MagicMock()
    orc.config = cfg
    orc.repo = repo
    return orc


def _fake_sys_info() -> SystemInfo:
    return SystemInfo(
        distro_id="linuxmint",
        distro_name="Linux Mint",
        distro_version="22",
        arch="x86_64",
        kernel="6.8.0-50-generic",
        is_supported=True,
    )


class TestBuildManifest:
    def test_build_manifest_captures_core_sections(self):
        from ulum.core.manifest import build_manifest

        orc = _make_mock_orchestrator()

        def fake_which(name: str) -> bool:
            return name in ("apt-mark", "flatpak")

        def fake_run_cmd(cmd, **kwargs):
            if cmd[:2] == ["apt-mark", "showmanual"]:
                return subprocess.CompletedProcess(cmd, 0, "git\ncurl\n", "")
            if cmd[0] == "flatpak" and "list" in cmd:
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    "org.gnome.Calculator\tsystem\tflathub\n",
                    "",
                )
            return subprocess.CompletedProcess(cmd, 1, "", "")

        with (
            patch("ulum.core.manifest.get_system_info", return_value=_fake_sys_info()),
            patch("ulum.core.manifest.get_user_home", return_value=Path("/home/alice")),
            patch("ulum.core.manifest._detect_username", return_value="alice"),
            patch("ulum.core.manifest.socket.gethostname", return_value="alice-workstation"),
            patch("ulum.core.manifest.command_exists", side_effect=fake_which),
            patch("ulum.core.manifest.run_cmd", side_effect=fake_run_cmd),
        ):
            manifest = build_manifest(orc)

        assert manifest["schema_version"] == 1
        assert manifest["os"]["distro_name"] == "Linux Mint"
        assert manifest["os"]["kernel"] == "6.8.0-50-generic"
        assert manifest["host"]["username"] == "alice"
        assert manifest["host"]["home_dir"] == "/home/alice"
        assert manifest["host"]["hostname"] == "alice-workstation"
        assert manifest["excluded_packages"] == ["apt:firefox"]
        assert manifest["packages"]["apt_manual"] == ["curl", "git"]
        assert manifest["packages"]["flatpak"] == [
            {
                "package_id": "org.gnome.Calculator",
                "scope": "system",
                "remote": "flathub",
            }
        ]
        assert manifest["packages"]["snap"] == ["vlc"]
        assert manifest["packages"]["appimage"] == [
            {
                "package_id": "obsidian",
                "display_name": "Obsidian",
                "version": "1.6.7",
                "install_location": "/home/alice/Applications/Obsidian-1.6.7.AppImage",
                "source": "github:obsidianmd/obsidian-releases",
            }
        ]
        assert manifest["automation"]["webhook_url"] == "https://hooks.example.com/secret-endpoint"
        assert "doctor" not in manifest
        assert "history" not in manifest

    def test_build_manifest_include_history_and_doctor(self):
        from ulum.core.manifest import build_manifest

        orc = _make_mock_orchestrator(
            history=[
                {
                    "id": 1,
                    "source": "apt",
                    "package_id": "curl",
                    "previous_version": "8.4.0",
                    "new_version": "8.5.0",
                    "status": "success",
                    "exit_code": 0,
                    "started_at": "2026-12-25T01:00:00+00:00",
                    "finished_at": "2026-12-25T01:00:05+00:00",
                    "error_summary": None,
                }
            ],
            removals=[
                {
                    "id": 2,
                    "source": "snap",
                    "package_id": "old-snap",
                    "application_name": "Old Snap",
                    "removal_mode": "standard",
                    "removed_packages": ["old-snap"],
                    "removed_paths": ["/home/alice/snap/old-snap"],
                    "preserved_paths": [],
                    "status": "success",
                    "exit_code": 0,
                    "started_at": "2026-12-24T12:00:00+00:00",
                    "finished_at": "2026-12-24T12:00:03+00:00",
                    "error_summary": None,
                }
            ],
        )

        fake_report = MagicMock()
        fake_report.to_dict.return_value = {
            "timestamp": "2026-12-25T02:00:00+00:00",
            "overall_status": "healthy",
            "exit_code": 0,
            "failing_checks": [],
            "checks": [
                {
                    "name": "distribution",
                    "title": "Distribution & Kernel",
                    "status": "ok",
                    "message": "Linux Mint 22",
                    "details": {"distro_id": "linuxmint", "nested": {"flag": True}},
                }
            ],
        }

        with (
            patch("ulum.core.manifest.get_system_info", return_value=_fake_sys_info()),
            patch("ulum.core.manifest.get_user_home", return_value=Path("/home/alice")),
            patch("ulum.core.manifest._detect_username", return_value="alice"),
            patch("ulum.core.manifest.socket.gethostname", return_value="alice-box"),
            patch("ulum.core.manifest.command_exists", return_value=False),
            patch("ulum.doctor.health.SystemDoctor.run_all_checks", return_value=fake_report),
        ):
            manifest = build_manifest(orc, include_doctor=True, include_history=True)

        assert manifest["doctor"]["overall_status"] == "healthy"
        assert len(manifest["history"]) == 2
        assert manifest["history"][0]["action"] == "update"
        assert manifest["history"][0]["package_id"] == "curl"
        assert manifest["history"][1]["action"] == "remove"
        assert manifest["history"][1]["package_id"] == "old-snap"

    def test_build_manifest_handles_doctor_failure_gracefully(self):
        from ulum.core.manifest import build_manifest

        orc = _make_mock_orchestrator()
        with (
            patch("ulum.core.manifest.get_system_info", return_value=_fake_sys_info()),
            patch("ulum.core.manifest.get_user_home", return_value=Path("/home/alice")),
            patch("ulum.core.manifest._detect_username", return_value="alice"),
            patch("ulum.core.manifest.socket.gethostname", return_value="alice-box"),
            patch("ulum.core.manifest.command_exists", return_value=False),
            patch(
                "ulum.doctor.health.SystemDoctor.run_all_checks",
                side_effect=RuntimeError("boom"),
            ),
        ):
            manifest = build_manifest(orc, include_doctor=True)

        assert manifest["doctor"]["overall_status"] == "error"
        assert "boom" in manifest["doctor"]["error"]


class TestRedactManifest:
    def test_redact_recursively_strips_user_home_host_and_secrets(self):
        from ulum.core.manifest import redact_manifest

        raw = {
            "schema_version": 1,
            "host": {
                "username": "alice",
                "home_dir": "/home/alice",
                "hostname": "alice-laptop",
            },
            "ignored_leftovers": [
                "/home/alice/.config/old-app",
                "/home/alice/.cache/stale",
                "/home/alice2/keep-me",
            ],
            "appimage_sources": {
                "/home/alice/Applications/Custom.AppImage": "github:org/repo",
            },
            "automation": {
                "cadence": "daily",
                "quiet_hours": "22:00-07:00",
                "prestage_downloads": True,
                "webhook_url": "https://hooks.example.com/secret-token",
            },
            "packages": {
                "appimage": [
                    {
                        "package_id": "obsidian",
                        "display_name": "Obsidian",
                        "version": "1.6.7",
                        "install_location": "/home/alice/Applications/Obsidian-1.6.7.AppImage",
                    }
                ]
            },
            "nested": {
                "deep_list": [
                    {
                        "note": "Owned by alice on alice-laptop using /home/alice/data",
                        "api_token": "tok_super_secret",
                        "echo": "failed calling https://hooks.example.com/secret-token",
                    }
                ]
            },
        }

        redacted = redact_manifest(raw, username="alice", home_dir="/home/alice", hostname="alice-laptop")

        # Original dict must not be mutated
        assert raw["host"]["username"] == "alice"
        assert raw["automation"]["webhook_url"] == "https://hooks.example.com/secret-token"
        assert raw["ignored_leftovers"][0] == "/home/alice/.config/old-app"

        serialized = json.dumps(redacted)
        assert "/home/alice/" not in serialized
        assert '"alice"' not in serialized
        assert "alice-laptop" not in serialized
        assert "https://hooks.example.com/secret-token" not in serialized
        assert "tok_super_secret" not in serialized

        assert redacted["host"]["username"] == "<user>"
        assert redacted["host"]["home_dir"] == "~"
        assert redacted["host"]["hostname"] == "<hostname>"
        assert redacted["ignored_leftovers"][0] == "~/.config/old-app"
        assert redacted["ignored_leftovers"][1] == "~/.cache/stale"
        assert redacted["ignored_leftovers"][2] == "/home/alice2/keep-me"
        assert "~/Applications/Custom.AppImage" in redacted["appimage_sources"]
        assert redacted["packages"]["appimage"][0]["install_location"] == "~/Applications/Obsidian-1.6.7.AppImage"
        assert not redacted["automation"].get("webhook_url")
        assert redacted["nested"]["deep_list"][0]["note"] == "Owned by <user> on <hostname> using ~/data"
        assert redacted["nested"]["deep_list"][0]["api_token"] is None
        assert "secret-token" not in redacted["nested"]["deep_list"][0]["echo"]

    def test_redact_preserves_schema_keys_and_enum_values_for_common_usernames(self):
        from ulum.core.manifest import diff_manifest, redact_manifest

        raw = {
            "schema_version": 1,
            "os": {
                "distro_id": "ubuntu",
                "distro_name": "Ubuntu",
                "distro_version": "24.04",
                "kernel": "6.8.0-50-generic",
                "arch": "x86_64",
            },
            "host": {
                "username": "user",
                "home_dir": "/home/user",
                "hostname": "host",
            },
            "enabled_adapters": ["apt", "flatpak", "snap", "appimage"],
            "ignored_leftovers": ["/home/user/.config/old-app"],
            "automation": {
                "cadence": "daily",
                "webhook_url": "https://hooks.example.com/secret",
            },
            "packages": {
                "apt_manual": ["git"],
                "flatpak": [
                    {"package_id": "org.gnome.Calculator", "scope": "user", "remote": "flathub"}
                ],
                "snap": ["vlc"],
                "appimage": [],
            },
            "history": [
                {
                    "timestamp": "2026-12-25T01:00:00+00:00",
                    "action": "update",
                    "source": "snap",
                    "package_id": "vlc",
                    "status": "success",
                    "error_summary": "user ran update on host in /home/user/tmp",
                }
            ],
        }

        redacted = redact_manifest(raw, username="user", home_dir="/home/user", hostname="host")
        assert redacted["host"]["username"] == "<user>"
        assert redacted["host"]["home_dir"] == "~"
        assert redacted["host"]["hostname"] == "<hostname>"
        assert redacted["packages"]["flatpak"][0]["scope"] == "user"
        assert redacted["ignored_leftovers"] == ["~/.config/old-app"]
        assert redacted["automation"]["webhook_url"] is None
        assert redacted["history"][0]["error_summary"] == "<user> ran update on <hostname> in ~/tmp"
        assert "host" in redacted
        assert "snap" in redacted["packages"]
        assert "user" in redacted["packages"]["flatpak"][0]["scope"]

        diff = diff_manifest(redacted, [])
        assert diff["apt"] == ["git"]
        assert diff["flatpak"] == [
            {"package_id": "org.gnome.Calculator", "scope": "user", "remote": "flathub"}
        ]
        assert diff["snap"] == ["vlc"]

        # Username matching adapter/source/distro names must not corrupt schema keys or enums
        snap_user_redacted = redact_manifest(
            {**raw, "host": {"username": "snap", "home_dir": "/home/snap", "hostname": "ubuntu"}},
            username="snap",
            home_dir="/home/snap",
            hostname="ubuntu",
        )
        assert "snap" in snap_user_redacted["packages"]
        assert snap_user_redacted["enabled_adapters"] == ["apt", "flatpak", "snap", "appimage"]
        assert snap_user_redacted["os"]["distro_id"] == "ubuntu"
        assert snap_user_redacted["history"][0]["source"] == "snap"
        assert snap_user_redacted["host"]["username"] == "<user>"
        assert snap_user_redacted["host"]["hostname"] == "<hostname>"

    def test_redact_preserves_package_and_remote_ids_matching_username_or_hostname(self):
        from ulum.core.manifest import redact_manifest

        raw = {
            "schema_version": 1,
            "host": {
                "username": "git",
                "home_dir": "/home/git",
                "hostname": "code",
            },
            "excluded_packages": ["apt:git"],
            "ignored_leftovers": [
                "/home/git/.config/old-app",
                "/home/git/code-cache",
            ],
            "automation": {
                "cadence": "daily",
                "webhook_url": "https://hooks.example.com/secret-token",
            },
            "packages": {
                "apt_manual": ["git"],
                "flatpak": [
                    {"package_id": "org.git.Client", "scope": "system", "remote": "code"},
                    {"package_id": "com.visualstudio.code", "scope": "user", "remote": "git"},
                ],
                "snap": ["code"],
                "appimage": [],
            },
        }

        redacted = redact_manifest(raw, username="git", home_dir="/home/git", hostname="code")

        assert redacted["packages"]["apt_manual"] == ["git"]
        assert redacted["packages"]["snap"] == ["code"]
        assert redacted["packages"]["flatpak"] == [
            {"package_id": "org.git.Client", "scope": "system", "remote": "code"},
            {"package_id": "com.visualstudio.code", "scope": "user", "remote": "git"},
        ]
        assert redacted["excluded_packages"] == ["apt:git"]

        assert redacted["host"]["username"] == "<user>"
        assert redacted["host"]["home_dir"] == "~"
        assert redacted["host"]["hostname"] == "<hostname>"
        assert redacted["ignored_leftovers"] == ["~/.config/old-app", "~/<hostname>-cache"]
        assert redacted["automation"]["webhook_url"] is None
        assert "/home/git" not in json.dumps(redacted)
        assert "secret-token" not in json.dumps(redacted)


class TestDiffManifest:
    def test_diff_manifest_returns_only_missing_items(self):
        from ulum.core.manifest import diff_manifest

        manifest = {
            "excluded_packages": ["apt:firefox"],
            "packages": {
                "apt_manual": ["curl", "git", "htop"],
                "flatpak": [
                    {"package_id": "org.gnome.Calculator", "scope": "system", "remote": "flathub"},
                    {"package_id": "org.gimp.GIMP", "scope": "system", "remote": "flathub"},
                ],
                "snap": ["vlc", "code"],
                "appimage": [
                    {"package_id": "obsidian", "display_name": "Obsidian", "version": "1.6.7"},
                    {"package_id": "krita", "display_name": "Krita", "version": "5.2.0"},
                ],
            },
        }

        installed = _make_sample_apps()
        diff = diff_manifest(manifest, installed)

        assert diff["apt"] == ["git", "htop"]
        assert diff["flatpak"] == [
            {"package_id": "org.gimp.GIMP", "scope": "system", "remote": "flathub"}
        ]
        assert diff["snap"] == ["code"]
        assert diff["appimage"] == [
            {"package_id": "krita", "display_name": "Krita", "version": "5.2.0"}
        ]
        assert diff["excluded_packages"] == ["apt:firefox"]


class TestFormatManifest:
    def _sample_manifest_with_history(self) -> dict:
        return {
            "schema_version": 1,
            "ulum_version": "0.11.0",
            "generated_at": "2026-12-25T03:00:00+00:00",
            "os": {
                "distro_id": "linuxmint",
                "distro_name": "Linux Mint",
                "distro_version": "22",
                "kernel": "6.8.0-50-generic",
                "arch": "x86_64",
            },
            "host": {
                "username": "<user>",
                "home_dir": "~",
                "hostname": "<hostname>",
            },
            "enabled_adapters": ["apt", "flatpak", "snap", "appimage"],
            "excluded_packages": ["apt:firefox"],
            "ignored_leftovers": ["~/.config/old-app"],
            "appimage_sources": {"appimage:obsidian": "github:obsidianmd/obsidian-releases"},
            "automation": {
                "cadence": "daily",
                "quiet_hours": "22:00-07:00",
                "prestage_downloads": True,
                "webhook_url": None,
            },
            "packages": {
                "apt_manual": ["curl", "git"],
                "flatpak": [
                    {"package_id": "org.gnome.Calculator", "scope": "system", "remote": "flathub"}
                ],
                "snap": ["vlc"],
                "appimage": [
                    {
                        "package_id": "obsidian",
                        "display_name": "Obsidian",
                        "version": "1.6.7",
                        "install_location": "~/Applications/Obsidian-1.6.7.AppImage",
                    }
                ],
            },
            "history": [
                {
                    "timestamp": "2026-12-25T01:00:05+00:00",
                    "action": "update",
                    "source": "apt",
                    "package_id": "curl",
                    "previous_version": "8.4.0",
                    "new_version": "8.5.0",
                    "status": "success",
                    "exit_code": 0,
                    "error_summary": "",
                }
            ],
        }

    def test_format_json_is_valid(self):
        from ulum.core.manifest import format_manifest

        m = self._sample_manifest_with_history()
        out = format_manifest(m, "json")
        parsed = json.loads(out)
        assert parsed == m

    def test_format_toml_roundtrips_with_tomllib(self):
        from ulum.core.manifest import format_manifest

        m = self._sample_manifest_with_history()
        m["doctor"] = {
            "overall_status": "healthy",
            "checks": [
                {
                    "name": "distribution",
                    "status": "ok",
                    "details": {"distro_id": "linuxmint", "nested": {"flag": True}},
                }
            ],
        }
        out = format_manifest(m, "toml")
        parsed = tomllib.loads(out)
        assert parsed["schema_version"] == 1
        assert parsed["os"]["distro_name"] == "Linux Mint"
        assert parsed["packages"]["apt_manual"] == ["curl", "git"]
        assert parsed["packages"]["flatpak"][0]["remote"] == "flathub"
        assert parsed["history"][0]["package_id"] == "curl"
        assert parsed["doctor"]["checks"][0]["details"]["nested"]["flag"] is True
        assert "webhook_url" not in parsed["automation"]

    def test_format_markdown_includes_packages_and_history(self):
        from ulum.core.manifest import format_manifest

        m = self._sample_manifest_with_history()
        out = format_manifest(m, "md")
        assert "# ULUM System Manifest" in out
        assert "curl" in out
        assert "org.gnome.Calculator" in out
        assert "vlc" in out
        assert "Obsidian" in out
        assert "## History" in out
        assert "8.4.0" in out
        assert "8.5.0" in out

    def test_format_csv_includes_packages_and_history_audit_rows(self):
        from ulum.core.manifest import format_manifest

        m = self._sample_manifest_with_history()
        out = format_manifest(m, "csv")
        rows = list(csv.DictReader(io.StringIO(out)))
        pkg_rows = [r for r in rows if r["record_type"] == "package"]
        hist_rows = [r for r in rows if r["record_type"] == "history"]
        assert any(r["source"] == "apt" and r["package_id"] == "curl" for r in pkg_rows)
        assert any(r["source"] == "flatpak" and r["package_id"] == "org.gnome.Calculator" for r in pkg_rows)
        assert len(hist_rows) == 1
        assert hist_rows[0]["action"] == "update"
        assert hist_rows[0]["package_id"] == "curl"
        assert hist_rows[0]["previous_version"] == "8.4.0"
        assert hist_rows[0]["new_version"] == "8.5.0"
        assert hist_rows[0]["status"] == "success"

    def test_format_rejects_unknown_format(self):
        from ulum.core.manifest import format_manifest

        with pytest.raises(ValueError, match="Unsupported manifest format"):
            format_manifest(self._sample_manifest_with_history(), "yaml")


class TestHelperInstallActions:
    def test_apt_install_valid_and_rejections(self):
        cmd, env, err = resolve_helper_command(
            ["apt-install", "curl", "git", "libssl3:amd64", "libstdc++6", "python3.12"]
        )
        assert err == ""
        assert cmd == [
            "apt-get",
            "install",
            "-y",
            "curl",
            "git",
            "libssl3:amd64",
            "libstdc++6",
            "python3.12",
        ]
        assert env["DEBIAN_FRONTEND"] == "noninteractive"

        for bad in (
            ["apt-install"],
            ["apt-install", "--force"],
            ["apt-install", "-y"],
            ["apt-install", "curl", "-f"],
            ["apt-install", ""],
            ["apt-install", "../evil"],
            ["apt-install", "foo;id"],
            ["apt-install", "curl-"],
            ["apt-install", "pkg+"],
            ["apt-install", "pkg_"],
            ["apt-install", "pkg~1"],
            ["apt-install", "/tmp/evil.deb"],
        ):
            cmd, _, err = resolve_helper_command(bad)
            assert cmd is None, f"expected rejection for {bad!r}, got {cmd!r}"
            assert err

    def test_flatpak_system_install_valid_and_rejections(self):
        cmd, env, err = resolve_helper_command(
            ["flatpak-system-install", "flathub", "org.gnome.Calculator"]
        )
        assert err == ""
        assert cmd == [
            "flatpak",
            "install",
            "--system",
            "-y",
            "--noninteractive",
            "flathub",
            "org.gnome.Calculator",
        ]
        assert env["LC_ALL"] == "C.UTF-8"

        # Full ref format is valid
        cmd_ref, _, err_ref = resolve_helper_command(
            ["flatpak-system-install", "flathub", "app/org.gnome.Calculator/x86_64/stable"]
        )
        assert err_ref == ""
        assert cmd_ref is not None

        for bad in (
            ["flatpak-system-install"],
            ["flatpak-system-install", "flathub"],
            ["flatpak-system-install", "flathub", "a", "b"],
            ["flatpak-system-install", "--user", "org.gnome.Calculator"],
            ["flatpak-system-install", "flathub", "--from"],
            ["flatpak-system-install", "bad/remote", "org.gnome.Calculator"],
            ["flatpak-system-install", "flathub", "org/../evil"],
            ["flatpak-system-install", "flathub", "org.app;id"],
            ["flatpak-system-install", "flathub", "file:///tmp/evil.flatpakref"],
            ["flatpak-system-install", "flathub", "https://evil.example/app.flatpakref"],
            ["flatpak-system-install", "flathub", "evil.flatpakref"],
            ["flatpak-system-install", "flathub", "evil.flatpak"],
            ["flatpak-system-install", "bad:remote", "org.gnome.Calculator"],
            ["flatpak-system-install", "", "org.gnome.Calculator"],
        ):
            cmd, _, err = resolve_helper_command(bad)
            assert cmd is None, f"expected rejection for {bad!r}, got {cmd!r}"
            assert err

    def test_snap_install_valid_and_rejections(self):
        cmd, env, err = resolve_helper_command(["snap-install", "vlc"])
        assert err == ""
        assert cmd == ["snap", "install", "vlc"]
        assert env["LC_ALL"] == "C.UTF-8"

        for bad in (
            ["snap-install"],
            ["snap-install", "vlc", "code"],
            ["snap-install", "--classic"],
            ["snap-install", "-x"],
            ["snap-install", ""],
            ["snap-install", "../evil"],
            ["snap-install", "vlc;id"],
            ["snap-install", "foo/bar"],
            ["snap-install", "evil.snap"],
            ["snap-install", "bad_name"],
            ["snap-install", "bad:name"],
            ["snap-install", "bad+name"],
            ["snap-install", "bad~name"],
            ["snap-install", "bad-"],
            ["snap-install", "BadCase"],
        ):
            cmd, _, err = resolve_helper_command(bad)
            assert cmd is None, f"expected rejection for {bad!r}, got {cmd!r}"
            assert err

    def test_install_actions_disallowed_in_batch_update(self):
        from ulum.utils.helper import validate_batch_manifest

        for step in (
            ["apt-install", "curl"],
            ["flatpak-system-install", "flathub", "org.gnome.Calculator"],
            ["snap-install", "vlc"],
        ):
            steps, err = validate_batch_manifest(json.dumps([step]))
            assert steps is None, f"expected batch rejection for {step!r}"
            assert "not allowed" in err.lower()

    def test_map_command_to_helper_args_for_flatpak_and_snap_install(self):
        assert map_command_to_helper_args(
            ["flatpak", "install", "--system", "-y", "--noninteractive", "flathub", "org.gnome.Calculator"]
        ) == ["flatpak-system-install", "flathub", "org.gnome.Calculator"]
        assert map_command_to_helper_args(
            ["flatpak", "install", "--system", "--from", "flathub", "org.gnome.Calculator"]
        ) is None
        assert map_command_to_helper_args(["snap", "install", "vlc"]) == ["snap-install", "vlc"]
        assert map_command_to_helper_args(["snap", "install", "evil.snap"]) is None
        assert map_command_to_helper_args(["snap", "install", "--classic", "code"]) is None
        assert map_command_to_helper_args(
            ["flatpak", "install", "--system", "flathub", "evil.flatpakref"]
        ) is None


class TestManifestCLI:
    def _isolate_env(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ULUM_DB_PATH", str(tmp_path / "cli_manifest.db"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    def test_cli_export_json_redacted_is_valid_and_strips_sensitive_data(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner
        from ulum.cli.app import app

        self._isolate_env(tmp_path, monkeypatch)
        orc = _make_mock_orchestrator()

        with (
            patch("ulum.cli.app.get_orchestrator", return_value=orc),
            patch("ulum.core.manifest.get_system_info", return_value=_fake_sys_info()),
            patch("ulum.core.manifest.get_user_home", return_value=Path("/home/alice")),
            patch("ulum.core.manifest._detect_username", return_value="alice"),
            patch("ulum.core.manifest.socket.gethostname", return_value="alice-workstation"),
            patch("ulum.core.manifest.command_exists", return_value=False),
        ):
            result = CliRunner().invoke(app, ["export", "--format", "json", "--redact"])

        assert result.exit_code == 0, result.stdout
        parsed = json.loads(result.stdout)
        assert parsed["schema_version"] == 1
        assert parsed["host"]["username"] == "<user>"
        assert parsed["host"]["home_dir"] == "~"
        assert parsed["host"]["hostname"] == "<hostname>"
        assert not parsed["automation"].get("webhook_url")
        assert "/home/alice" not in result.stdout
        assert "alice-workstation" not in result.stdout
        assert "https://hooks.example.com/secret-endpoint" not in result.stdout
        assert parsed["ignored_leftovers"] == ["~/.config/old-app", "~/.cache/stale"]

    def test_cli_export_toml_to_output_file(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner
        from ulum.cli.app import app

        self._isolate_env(tmp_path, monkeypatch)
        orc = _make_mock_orchestrator()
        out_path = tmp_path / "exports" / "manifest.toml"

        with (
            patch("ulum.cli.app.get_orchestrator", return_value=orc),
            patch("ulum.core.manifest.get_system_info", return_value=_fake_sys_info()),
            patch("ulum.core.manifest.get_user_home", return_value=Path("/home/alice")),
            patch("ulum.core.manifest._detect_username", return_value="alice"),
            patch("ulum.core.manifest.socket.gethostname", return_value="alice-workstation"),
            patch("ulum.core.manifest.command_exists", return_value=False),
        ):
            result = CliRunner().invoke(
                app, ["export", "--format", "toml", "--redact", "--output", str(out_path)]
            )

        assert result.exit_code == 0, result.stdout
        assert out_path.is_file()
        parsed = tomllib.loads(out_path.read_text(encoding="utf-8"))
        assert parsed["schema_version"] == 1
        assert parsed["host"]["home_dir"] == "~"
        assert "webhook_url" not in parsed["automation"]

    def test_cli_export_rejects_unsupported_format(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner
        from ulum.cli.app import app

        self._isolate_env(tmp_path, monkeypatch)
        result = CliRunner().invoke(app, ["export", "--format", "yaml"])
        assert result.exit_code != 0
        assert "unsupported" in (result.output or "").lower()

    def test_cli_import_dry_run_lists_missing_without_executing(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner
        from ulum.cli.app import app

        self._isolate_env(tmp_path, monkeypatch)
        orc = _make_mock_orchestrator()
        manifest_path = tmp_path / "manifest.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "excluded_packages": ["apt:firefox"],
                    "packages": {
                        "apt_manual": ["curl", "htop"],
                        "flatpak": [
                            {"package_id": "org.gnome.Calculator", "scope": "system", "remote": "flathub"},
                            {"package_id": "org.gimp.GIMP", "scope": "user", "remote": "flathub"},
                        ],
                        "snap": ["vlc", "code"],
                        "appimage": [
                            {"package_id": "krita", "display_name": "Krita", "version": "5.2.0"},
                        ],
                    },
                }
            ),
            encoding="utf-8",
        )

        with (
            patch("ulum.cli.app.get_orchestrator", return_value=orc),
            patch("ulum.utils.process.run_cmd") as mock_run,
        ):
            result = CliRunner().invoke(app, ["import", str(manifest_path), "--dry-run"])

        assert result.exit_code == 0, result.stdout
        assert "htop" in result.stdout
        assert "org.gimp.GIMP" in result.stdout
        assert "code" in result.stdout
        assert "krita" in result.stdout.lower()
        assert "apt:firefox" in result.stdout
        mock_run.assert_not_called()

    def test_cli_import_rejects_flag_like_package_before_running_commands(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner
        from ulum.cli.app import app

        self._isolate_env(tmp_path, monkeypatch)
        orc = _make_mock_orchestrator(apps=[])
        manifest_path = tmp_path / "evil.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "packages": {
                        "apt_manual": ["curl", "--force"],
                        "flatpak": [],
                        "snap": [],
                        "appimage": [],
                    },
                }
            ),
            encoding="utf-8",
        )

        with (
            patch("ulum.cli.app.get_orchestrator", return_value=orc),
            patch("ulum.utils.process.run_cmd") as mock_run,
        ):
            result = CliRunner().invoke(app, ["import", str(manifest_path), "--yes"])

        assert result.exit_code != 0
        assert "--force" in result.output or "invalid" in result.output.lower()
        mock_run.assert_not_called()

    def test_cli_import_yes_executes_allowlisted_installs(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner
        from ulum.cli.app import app

        self._isolate_env(tmp_path, monkeypatch)
        orc = _make_mock_orchestrator(apps=[])
        manifest_path = tmp_path / "restore.toml"
        manifest_path.write_text(
            "\n".join(
                [
                    "schema_version = 1",
                    "",
                    "[packages]",
                    'apt_manual = ["curl", "git"]',
                    'snap = ["vlc"]',
                    "",
                    "[[packages.flatpak]]",
                    'package_id = "org.gnome.Calculator"',
                    'scope = "system"',
                    'remote = "flathub"',
                    "",
                    "[[packages.flatpak]]",
                    'package_id = "org.gimp.GIMP"',
                    'scope = "user"',
                    'remote = "flathub"',
                    "",
                ]
            ),
            encoding="utf-8",
        )

        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((list(cmd), bool(kwargs.get("require_root", False))))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with (
            patch("ulum.cli.app.get_orchestrator", return_value=orc),
            patch("ulum.utils.process.run_cmd", side_effect=fake_run),
        ):
            result = CliRunner().invoke(app, ["import", str(manifest_path), "--yes"])

        assert result.exit_code == 0, result.stdout
        assert (["apt-get", "install", "-y", "curl", "git"], True) in calls
        assert (
            ["flatpak", "install", "--system", "-y", "--noninteractive", "flathub", "org.gnome.Calculator"],
            True,
        ) in calls
        assert (
            ["flatpak", "install", "--user", "-y", "--noninteractive", "flathub", "org.gimp.GIMP"],
            False,
        ) in calls
        assert (["snap", "install", "vlc"], True) in calls
