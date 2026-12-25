from pathlib import Path
import hashlib
import io
import json
import logging
import stat
import struct
import urllib.error

import pytest

from ulum.adapters.appimage import AppImageAdapter
from ulum.adapters.appimage_update import (
    MAX_APPIMAGE_BYTES,
    atomic_replace_appimage,
    check_appimage_update,
    parse_upd_info,
    read_upd_info,
)
from ulum.core.config import ConfigCorruptError, UlumConfig, load_config, save_config
from ulum.core.models import ApplicationRecord, ExecutionResult, ScopeType, SourceType


def _build_elf64(
    sections: list[tuple[bytes, bytes, int]] | None = None,
    *,
    endian: str = "<",
    ei_class: int = 2,
    ei_data: int | None = None,
    e_shoff_override: int | None = None,
    e_shentsize: int = 64,
    e_shnum_override: int | None = None,
    e_shstrndx_override: int | None = None,
    shdr_overrides: dict[int, dict[str, int]] | None = None,
    magic: bytes = b"\x7fELF",
) -> bytes:
    """Build a minimal synthetic ELF64 binary with the given (name, data, sh_type) sections."""
    if ei_data is None:
        ei_data = 1 if endian == "<" else 2
    sections = list(sections or [])
    shdr_overrides = shdr_overrides or {}

    # Build shstrtab starting with NUL byte
    shstrtab = bytearray(b"\x00")
    name_offsets: list[int] = []
    for name, _, _ in sections:
        name_offsets.append(len(shstrtab))
        shstrtab.extend(name + b"\x00")
    shstrtab_name_off = len(shstrtab)
    shstrtab.extend(b".shstrtab\x00")

    # Layout: [64-byte ehdr] [section payloads...] [shstrtab] [section headers]
    body = bytearray()
    header_specs: list[tuple[int, int, int, int]] = []
    # Section 0: SHT_NULL
    header_specs.append((0, 0, 0, 0))

    for idx, (_, payload, sh_type) in enumerate(sections):
        off = 64 + len(body)
        if sh_type != 8:  # SHT_NOBITS has no file payload
            body.extend(payload)
            size = len(payload)
        else:
            size = len(payload)
        header_specs.append((name_offsets[idx], sh_type, off, size))

    shstrtab_off = 64 + len(body)
    body.extend(shstrtab)
    header_specs.append((shstrtab_name_off, 3, shstrtab_off, len(shstrtab)))  # SHT_STRTAB = 3

    e_shoff = 64 + len(body) if e_shoff_override is None else e_shoff_override
    e_shnum = len(header_specs) if e_shnum_override is None else e_shnum_override
    e_shstrndx = len(header_specs) - 1 if e_shstrndx_override is None else e_shstrndx_override

    shdr_struct = struct.Struct(f"{endian}IIQQQQIIQQ")
    shdrs = bytearray()
    for idx, (sh_name, sh_type, sh_offset, sh_size) in enumerate(header_specs):
        ov = shdr_overrides.get(idx, {})
        raw = shdr_struct.pack(
            ov.get("sh_name", sh_name),
            ov.get("sh_type", sh_type),
            0,
            0,
            ov.get("sh_offset", sh_offset),
            ov.get("sh_size", sh_size),
            0,
            0,
            0,
            0,
        )
        if e_shentsize > len(raw):
            raw += b"\x00" * (e_shentsize - len(raw))
        shdrs.extend(raw)

    e_ident = magic + bytes([ei_class, ei_data, 1, 0]) + b"\x00" * 8
    ehdr = e_ident + struct.pack(
        f"{endian}HHIQQQIHHHHHH",
        2,  # ET_EXEC
        62,  # EM_X86_64
        1,  # EV_CURRENT
        0,  # e_entry
        0,  # e_phoff
        e_shoff,
        0,  # e_flags
        64,  # e_ehsize
        0,  # e_phentsize
        0,  # e_phnum
        e_shentsize,
        e_shnum,
        e_shstrndx,
    )
    return ehdr + bytes(body) + bytes(shdrs)


# --- read_upd_info ---


def test_read_upd_info_little_endian_nul_padded(tmp_path: Path):
    spec = "gh-releases-zsync|owner|repo|latest|App-*.AppImage.zsync"
    data = _build_elf64([
        (b".text", b"\x90" * 16, 1),
        (b".upd_info", spec.encode("utf-8") + b"\x00" * 32, 1),
        (b".note", b"extra", 7),
    ])
    p = tmp_path / "App.AppImage"
    p.write_bytes(data)
    assert read_upd_info(p) == spec


def test_read_upd_info_big_endian(tmp_path: Path):
    spec = "zsync|https://example.com/releases/App-latest.AppImage.zsync"
    data = _build_elf64(
        [(b".upd_info", spec.encode("utf-8") + b"\x00", 1)],
        endian=">",
    )
    p = tmp_path / "App-be.AppImage"
    p.write_bytes(data)
    assert read_upd_info(p) == spec


def test_read_upd_info_without_section_returns_none(tmp_path: Path):
    data = _build_elf64([(b".text", b"\x90" * 8, 1)])
    p = tmp_path / "NoUpd.AppImage"
    p.write_bytes(data)
    assert read_upd_info(p) is None


def test_read_upd_info_empty_or_whitespace_returns_none(tmp_path: Path):
    data = _build_elf64([(b".upd_info", b"   \x00\x00", 1)])
    p = tmp_path / "Empty.AppImage"
    p.write_bytes(data)
    assert read_upd_info(p) is None


def test_read_upd_info_nobits_section_returns_none(tmp_path: Path):
    data = _build_elf64([(b".upd_info", b"gh-releases-zsync|a|b|latest|*.zsync", 8)])
    p = tmp_path / "Nobits.AppImage"
    p.write_bytes(data)
    assert read_upd_info(p) is None


def test_read_upd_info_missing_file_returns_none(tmp_path: Path):
    assert read_upd_info(tmp_path / "missing.AppImage") is None


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\x7fELF",
        b"\x7fELF" + b"\x00" * 30,
        b"#!/bin/sh\necho not an elf\n" + b"A" * 100,
    ],
)
def test_read_upd_info_non_elf_or_truncated_returns_none(tmp_path: Path, content: bytes):
    p = tmp_path / "bad.AppImage"
    p.write_bytes(content)
    assert read_upd_info(p) is None


def test_read_upd_info_elf32_and_bad_endian_return_none(tmp_path: Path):
    elf32 = _build_elf64([(b".upd_info", b"zsync|https://example.com/a.zsync", 1)], ei_class=1)
    p32 = tmp_path / "elf32.AppImage"
    p32.write_bytes(elf32)
    assert read_upd_info(p32) is None

    bad_endian = _build_elf64([(b".upd_info", b"zsync|https://example.com/a.zsync", 1)], ei_data=3)
    pe = tmp_path / "bad_endian.AppImage"
    pe.write_bytes(bad_endian)
    assert read_upd_info(pe) is None


def test_read_upd_info_corrupt_section_table_headers_return_none(tmp_path: Path):
    cases = {
        "shoff_zero": _build_elf64([(b".upd_info", b"abc", 1)], e_shoff_override=0),
        "shentsize_small": _build_elf64([(b".upd_info", b"abc", 1)], e_shentsize=32),
        "shoff_past_eof": _build_elf64([(b".upd_info", b"abc", 1)], e_shoff_override=999999),
        "shnum_past_eof": _build_elf64([(b".upd_info", b"abc", 1)], e_shnum_override=500),
        "shstrndx_undef": _build_elf64([(b".upd_info", b"abc", 1)], e_shstrndx_override=0),
        "shstrndx_oob": _build_elf64([(b".upd_info", b"abc", 1)], e_shstrndx_override=99),
        "upd_past_eof": _build_elf64(
            [(b".upd_info", b"abc", 1)],
            shdr_overrides={1: {"sh_size": 999999}},
        ),
        "shstrtab_past_eof": _build_elf64(
            [(b".upd_info", b"abc", 1)],
            shdr_overrides={2: {"sh_offset": 999999}},
        ),
        "invalid_utf8": _build_elf64([(b".upd_info", b"\xff\xfe\xfd\x00", 1)]),
    }
    for name, payload in cases.items():
        p = tmp_path / f"{name}.AppImage"
        p.write_bytes(payload)
        assert read_upd_info(p) is None, f"expected None for {name}"


# --- parse_upd_info ---


def test_parse_upd_info_gh_releases_zsync():
    raw = "gh-releases-zsync|owner|repo|latest|App-*.AppImage.zsync\x00\n"
    parsed = parse_upd_info(raw)
    assert parsed == {
        "kind": "gh-releases-zsync",
        "owner": "owner",
        "repo": "repo",
        "tag": "latest",
        "pattern": "App-*.AppImage.zsync",
    }


def test_parse_upd_info_zsync_https():
    url = "https://example.com/releases/App-1.2.3-x86_64.AppImage.zsync"
    assert parse_upd_info(f"zsync|{url}") == {"kind": "zsync", "url": url}


@pytest.mark.parametrize("tag", ["latest", "v1.2.3", "v1.2.3-rc.1+build.4", "release/v1.0.0"])
def test_parse_upd_info_gh_releases_valid_tags(tag: str):
    parsed = parse_upd_info(f"gh-releases-zsync|owner|repo|{tag}|App-*.AppImage.zsync")
    assert parsed == {
        "kind": "gh-releases-zsync",
        "owner": "owner",
        "repo": "repo",
        "tag": tag,
        "pattern": "App-*.AppImage.zsync",
    }


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "unknown|foo|bar",
        "gh-releases-zsync|owner|repo|latest",
        "gh-releases-zsync|owner|repo|latest|App.zsync|extra",
        "gh-releases-zsync||repo|latest|App.zsync",
        "gh-releases-zsync|owner|../evil|latest|App.zsync",
        "gh-releases-zsync|owner|repo|latest|../App.zsync",
        "gh-releases-zsync|owner|repo|latest|dir/App.zsync",
        "gh-releases-zsync|owner|repo|../../evil|App.zsync",
        "gh-releases-zsync|owner|repo|latest?x=1|App.zsync",
        "gh-releases-zsync|owner|repo|latest#frag|App.zsync",
        "gh-releases-zsync|owner|repo|latest tag|App.zsync",
        "gh-releases-zsync|owner|repo|latest\ttag|App.zsync",
        "gh-releases-zsync|owner|repo|latest\x07|App.zsync",
        "gh-releases-zsync|owner|repo|foo\\bar|App.zsync",
        "gh-releases-zsync|owner|repo|/leading|App.zsync",
        "gh-releases-zsync|owner|repo|trailing/|App.zsync",
        "gh-releases-zsync|owner|repo|a//b|App.zsync",
        "gh-releases-zsync|owner|repo|.|App.zsync",
        "zsync|http://example.com/App.zsync",
        "zsync|file:///tmp/App.zsync",
        "zsync|https://",
        "zsync|",
    ],
)
def test_parse_upd_info_rejects_malformed_or_insecure(raw: str):
    assert parse_upd_info(raw) is None


# --- UlumConfig.appimage_sources ---


def test_config_appimage_sources_default_and_roundtrip(tmp_path: Path):
    assert UlumConfig().appimage_sources == {}

    cfg_file = tmp_path / "config.toml"
    original = UlumConfig(
        enabled_adapters=["apt", "appimage"],
        excluded_packages=["apt:held-pkg"],
        ignored_leftovers=["/tmp/old"],
        require_confirmation=False,
        log_level="DEBUG",
        update_channel="nightly",
        appimage_sources={
            "appimage:obsidian.appimage": "github:obsidianmd/obsidian-releases",
            "appimage:My Tool": "gh-releases-zsync|org|tool|latest|Tool-*.AppImage.zsync",
        },
    )
    save_config(original, cfg_file)
    loaded = load_config(cfg_file)
    assert loaded.enabled_adapters == ["apt", "appimage"]
    assert loaded.excluded_packages == ["apt:held-pkg"]
    assert loaded.ignored_leftovers == ["/tmp/old"]
    assert loaded.require_confirmation is False
    assert loaded.log_level == "DEBUG"
    assert loaded.update_channel == "nightly"
    assert loaded.appimage_sources == original.appimage_sources


def test_config_appimage_sources_empty_omits_table(tmp_path: Path):
    cfg_file = tmp_path / "config.toml"
    save_config(UlumConfig(), cfg_file)
    assert "[appimage_sources]" not in cfg_file.read_text(encoding="utf-8")
    assert load_config(cfg_file).appimage_sources == {}


def test_config_appimage_sources_sanitizes_and_rejects_non_table(tmp_path: Path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[appimage_sources]\n"appimage:ok" = "github:a/b"\n"appimage:num" = 123\n"appimage:blank" = "   "\n',
        encoding="utf-8",
    )
    loaded = load_config(cfg_file)
    assert loaded.appimage_sources == {"appimage:ok": "github:a/b"}

    bad_file = tmp_path / "bad.toml"
    bad_file.write_text('appimage_sources = "not-a-table"\n', encoding="utf-8")
    fallback = load_config(bad_file)
    assert fallback.appimage_sources == {}
    with pytest.raises(ConfigCorruptError):
        save_config(fallback, bad_file)


# --- Task 2: GitHub update checks & atomic binary swap ---


class _FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._buf = io.BytesIO(body)
        self.status = status

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _make_app(path: Path, pkg_id: str = "myapp-1.0.0", version: str = "1.0.0") -> ApplicationRecord:
    return ApplicationRecord(
        source=SourceType.APPIMAGE,
        source_scope=ScopeType.USER,
        package_id=pkg_id,
        display_name="MyApp",
        installed_version=version,
        install_location=str(path),
    )


def _mock_release_json(
    tag: str = "v1.2.0",
    asset_name: str = "MyApp-1.2.0.AppImage",
    download_url: str = "https://github.com/owner/repo/releases/download/v1.2.0/MyApp-1.2.0.AppImage",
    digest: str | None = None,
    body: str = "",
    size: int = 4096,
) -> bytes:
    asset: dict = {
        "name": asset_name,
        "browser_download_url": download_url,
        "size": size,
    }
    if digest is not None:
        asset["digest"] = digest
    return json.dumps({
        "tag_name": tag,
        "body": body,
        "assets": [
            {
                "name": f"{asset_name}.zsync",
                "browser_download_url": f"{download_url}.zsync",
                "size": 512,
            },
            asset,
        ],
    }).encode("utf-8")


def test_max_appimage_bytes_constant():
    assert MAX_APPIMAGE_BYTES == 250 * 1024 * 1024


def test_check_appimage_update_gh_releases_zsync_newer_and_up_to_date(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_file = tmp_path / "MyApp-1.0.0.AppImage"
    app_file.write_bytes(_build_elf64())
    expected_sha = "a" * 64
    payload = _mock_release_json(digest=f"sha256:{expected_sha}")
    seen_urls: list[str] = []

    def fake_open(req, timeout=15, allowed_hosts=None):
        seen_urls.append(req.full_url)
        assert allowed_hosts == frozenset({"api.github.com"})
        return _FakeHTTPResponse(payload)

    monkeypatch.setattr(mod, "_open_pinned_url", fake_open)

    app = _make_app(app_file, version="1.0.0")
    spec = "gh-releases-zsync|owner|repo|latest|MyApp-*.AppImage.zsync"
    upd = check_appimage_update(app, spec)
    assert upd is not None
    assert upd.available_version == "1.2.0"
    assert upd.download_size_bytes == 4096
    assert seen_urls == ["https://api.github.com/repos/owner/repo/releases/latest"]

    # Already on 1.2.0 -> no update
    assert check_appimage_update(_make_app(app_file, version="1.2.0"), spec) is None
    # Newer local version -> no update
    assert check_appimage_update(_make_app(app_file, version="2.0.0"), spec) is None


def test_check_appimage_update_namespaced_tag_and_body_sha(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_file = tmp_path / "MyApp-1.0.0.AppImage"
    app_file.write_bytes(_build_elf64())
    sha_hex = "b" * 64
    payload = _mock_release_json(
        tag="release/v1.3.0",
        asset_name="MyApp-1.3.0.AppImage",
        body=f"Release notes\n{sha_hex}  MyApp-1.3.0.AppImage\n",
    )
    seen_urls: list[str] = []

    def fake_open(req, timeout=15, allowed_hosts=None):
        seen_urls.append(req.full_url)
        return _FakeHTTPResponse(payload)

    monkeypatch.setattr(mod, "_open_pinned_url", fake_open)

    app = _make_app(app_file, version="1.0.0")
    upd = check_appimage_update(app, "gh-releases-zsync|owner|repo|release/v1.3.0|MyApp-*.AppImage.zsync")
    assert upd is not None
    assert upd.available_version == "1.3.0"
    assert seen_urls[0].startswith("https://api.github.com/repos/owner/repo/releases/tags/")


def test_check_appimage_update_manual_github_spec(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_file = tmp_path / "MyApp-1.0.0.AppImage"
    app_file.write_bytes(_build_elf64())
    payload = _mock_release_json(tag="v1.5.0", asset_name="Tool-1.5.0-x86_64.AppImage")
    monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=15, allowed_hosts=None: _FakeHTTPResponse(payload))

    app = _make_app(app_file, version="1.0.0")
    upd = check_appimage_update(app, "github:owner/repo")
    assert upd is not None
    assert upd.available_version == "1.5.0"

    upd_glob = check_appimage_update(app, "github:owner/repo|Tool-*.AppImage")
    assert upd_glob is not None
    assert upd_glob.available_version == "1.5.0"

    # Non-matching glob returns None
    assert check_appimage_update(app, "github:owner/repo|Other-*.AppImage") is None
    # Malformed manual spec returns None
    assert check_appimage_update(app, "github:../evil/repo") is None
    assert check_appimage_update(app, "github:onlyowner") is None


def test_check_appimage_update_rejects_disallowed_asset_host(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_file = tmp_path / "MyApp-1.0.0.AppImage"
    app_file.write_bytes(_build_elf64())
    payload = _mock_release_json(download_url="https://evil.example.com/MyApp-1.2.0.AppImage")
    monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=15, allowed_hosts=None: _FakeHTTPResponse(payload))

    assert check_appimage_update(_make_app(app_file), "github:owner/repo") is None


def test_check_appimage_update_zsync_without_zsync2_reports_unsupported_delta(
    tmp_path: Path, monkeypatch, caplog
):
    import ulum.adapters.appimage_update as mod

    app_file = tmp_path / "MyApp-1.0.0.AppImage"
    app_file.write_bytes(_build_elf64())
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)

    with caplog.at_level(logging.WARNING):
        res = check_appimage_update(_make_app(app_file), "zsync|https://example.com/MyApp.AppImage.zsync")

    assert res is None
    joined = " ".join(r.getMessage() for r in caplog.records).lower()
    assert "zsync2" in joined
    assert "unsupported" in joined or "delta" in joined


def test_check_appimage_update_network_error_returns_none(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_file = tmp_path / "MyApp-1.0.0.AppImage"
    app_file.write_bytes(_build_elf64())

    def fail_open(req, timeout=15, allowed_hosts=None):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(mod, "_open_pinned_url", fail_open)
    assert check_appimage_update(_make_app(app_file), "github:owner/repo") is None


def _setup_app_and_desktop(tmp_path: Path, monkeypatch, filename: str = "MyApp-1.0.0.AppImage"):
    app_dir = tmp_path / "Applications"
    app_dir.mkdir(parents=True, exist_ok=True)
    app_file = app_dir / filename
    original_bytes = _build_elf64([(b".text", b"OLD_BINARY", 1)])
    app_file.write_bytes(original_bytes)
    app_file.chmod(0o755)

    desktop_dir = tmp_path / ".local" / "share" / "applications"
    desktop_dir.mkdir(parents=True, exist_ok=True)
    desktop_file = desktop_dir / "appimage-myapp-1.0.0.desktop"
    desktop_content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=MyApp\n"
        f'Exec="{app_file}" %U\n'
        "X-AppImage-Version=MyApp-1.0.0\n"
    )
    desktop_file.write_text(desktop_content, encoding="utf-8")

    monkeypatch.setattr(AppImageAdapter, "get_desktop_dir", classmethod(lambda cls: desktop_dir))
    return app_dir, app_file, original_bytes, desktop_dir, desktop_file, desktop_content


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://github.com/owner/repo/releases/download/v1.2/MyApp.AppImage",
        "https://evil.example.com/MyApp.AppImage",
        "https://user:pass@github.com/owner/repo/releases/download/v1.2/MyApp.AppImage",
        "file:///tmp/MyApp.AppImage",
    ],
)
def test_atomic_replace_rejects_disallowed_url(tmp_path: Path, monkeypatch, bad_url: str):
    app_dir, app_file, original_bytes, _, desktop_file, desktop_content = _setup_app_and_desktop(tmp_path, monkeypatch)

    res = atomic_replace_appimage(app_file, bad_url)
    assert res.success is False
    assert app_file.read_bytes() == original_bytes
    assert desktop_file.read_text(encoding="utf-8") == desktop_content
    assert not list(app_dir.glob("*.tmp"))


def test_atomic_replace_rejects_non_elf_and_truncated_payloads(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_dir, app_file, original_bytes, _, desktop_file, desktop_content = _setup_app_and_desktop(tmp_path, monkeypatch)
    url = "https://github.com/owner/repo/releases/download/v1.2/MyApp.AppImage"

    for payload in (b"#!/bin/sh\necho fake\n", b"\x7fE", b""):
        monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=60, allowed_hosts=None, p=payload: _FakeHTTPResponse(p))
        res = atomic_replace_appimage(app_file, url)
        assert res.success is False
        assert "elf" in (res.error_summary or res.stderr).lower()
        assert app_file.read_bytes() == original_bytes
        assert desktop_file.read_text(encoding="utf-8") == desktop_content
        assert not list(app_dir.glob("*.tmp"))


def test_atomic_replace_checksum_mismatch_leaves_original_and_desktop_intact(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_dir, app_file, original_bytes, _, desktop_file, desktop_content = _setup_app_and_desktop(tmp_path, monkeypatch)
    new_bytes = _build_elf64([(b".text", b"NEW_BINARY", 1)])
    url = "https://objects.githubusercontent.com/owner/repo/MyApp-1.2.0.AppImage"
    monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=60, allowed_hosts=None: _FakeHTTPResponse(new_bytes))

    res = atomic_replace_appimage(app_file, url, expected_sha256="0" * 64)
    assert res.success is False
    assert "checksum" in (res.error_summary or res.stderr).lower()
    assert app_file.read_bytes() == original_bytes
    assert desktop_file.read_text(encoding="utf-8") == desktop_content
    assert not list(app_dir.glob("*.tmp"))
    assert not (app_dir / f"{app_file.name}.bak").exists()


def test_atomic_replace_enforces_size_cap(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_dir, app_file, original_bytes, _, desktop_file, desktop_content = _setup_app_and_desktop(tmp_path, monkeypatch)
    oversized = _build_elf64([(b".text", b"X" * 2048, 1)])
    monkeypatch.setattr(mod, "MAX_APPIMAGE_BYTES", 512)
    monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=60, allowed_hosts=None: _FakeHTTPResponse(oversized))

    url = "https://release-assets.githubusercontent.com/owner/repo/MyApp.AppImage"
    res = atomic_replace_appimage(app_file, url)
    assert res.success is False
    assert "size" in (res.error_summary or res.stderr).lower() or "large" in (res.error_summary or res.stderr).lower()
    assert app_file.read_bytes() == original_bytes
    assert desktop_file.read_text(encoding="utf-8") == desktop_content
    assert not list(app_dir.glob("*.tmp"))


def test_atomic_replace_rejects_symlinks_and_unsafe_new_filename(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_dir, app_file, original_bytes, _, _, _ = _setup_app_and_desktop(tmp_path, monkeypatch)
    new_bytes = _build_elf64([(b".text", b"NEW", 1)])
    monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=60, allowed_hosts=None: _FakeHTTPResponse(new_bytes))
    url = "https://github.com/owner/repo/releases/download/v1.2/MyApp.AppImage"

    # Symlink target rejected
    link_target = app_dir / "Link.AppImage"
    link_target.symlink_to(app_file)
    assert atomic_replace_appimage(link_target, url).success is False

    # Unsafe new_filename values rejected
    for bad_name in ("../evil.AppImage", "sub/evil.AppImage", "a\\b.AppImage", "evil.sh", ""):
        res = atomic_replace_appimage(app_file, url, new_filename=bad_name)
        assert res.success is False, f"expected failure for {bad_name!r}"
    assert app_file.read_bytes() == original_bytes


def test_atomic_replace_same_filename_swaps_and_creates_bak(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_dir, app_file, original_bytes, _, desktop_file, desktop_content = _setup_app_and_desktop(tmp_path, monkeypatch)
    new_bytes = _build_elf64([(b".text", b"NEW_V2", 1)])
    new_sha = hashlib.sha256(new_bytes).hexdigest()
    url = "https://github.com/owner/repo/releases/download/v1.2/MyApp-1.0.0.AppImage"
    monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=60, allowed_hosts=None: _FakeHTTPResponse(new_bytes))

    # Even if original had no group/other exec, owner exec is set
    app_file.chmod(0o644)
    res = atomic_replace_appimage(app_file, url, expected_sha256=new_sha)
    assert res.success is True
    assert app_file.read_bytes() == new_bytes
    mode = stat.S_IMODE(app_file.stat().st_mode)
    assert mode & stat.S_IXUSR
    assert mode & stat.S_IXGRP
    assert mode & stat.S_IXOTH

    bak_file = app_dir / f"{app_file.name}.bak"
    assert bak_file.is_file()
    assert bak_file.read_bytes() == original_bytes
    assert desktop_file.read_text(encoding="utf-8") == desktop_content
    assert not list(app_dir.glob("*.tmp"))


def test_atomic_replace_versioned_filename_updates_desktop_and_prunes_old(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_dir, app_file, original_bytes, desktop_dir, desktop_file, _ = _setup_app_and_desktop(
        tmp_path, monkeypatch, filename="MyApp-1.0.0.AppImage"
    )
    unrelated = desktop_dir / "other.desktop"
    unrelated_text = '[Desktop Entry]\nName=Other\nExec="/usr/bin/other" %U\n'
    unrelated.write_text(unrelated_text, encoding="utf-8")

    new_bytes = _build_elf64([(b".text", b"NEW_V1_2_0", 1)])
    new_sha = hashlib.sha256(new_bytes).hexdigest()
    new_name = "MyApp-1.2.0.AppImage"
    url = f"https://github.com/owner/repo/releases/download/v1.2.0/{new_name}"
    monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=60, allowed_hosts=None: _FakeHTTPResponse(new_bytes))

    res = atomic_replace_appimage(app_file, url, expected_sha256=new_sha, new_filename=new_name)
    assert res.success is True

    new_path = app_dir / new_name
    assert new_path.is_file()
    assert new_path.read_bytes() == new_bytes
    assert new_path.stat().st_mode & stat.S_IXUSR

    # Old versioned binary pruned after swap, .bak rollback preserved
    assert not app_file.exists()
    bak_file = app_dir / f"{app_file.name}.bak"
    assert bak_file.is_file()
    assert bak_file.read_bytes() == original_bytes

    # Matching .desktop updated; unrelated .desktop untouched
    updated_desktop = desktop_file.read_text(encoding="utf-8")
    assert f'Exec="{new_path}" %U' in updated_desktop
    assert "X-AppImage-Version=MyApp-1.2.0" in updated_desktop
    assert unrelated.read_text(encoding="utf-8") == unrelated_text


def test_appimage_adapter_check_and_execute_wiring(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage as appimage_mod
    import ulum.adapters.appimage_update as upd_mod

    app_dir = tmp_path / "Applications"
    app_dir.mkdir()
    desktop_dir = tmp_path / ".local" / "share" / "applications"
    desktop_dir.mkdir(parents=True)

    # App with embedded .upd_info
    embedded_spec = "gh-releases-zsync|org|embed|latest|Embed-*.AppImage.zsync"
    embed_file = app_dir / "Embed-1.0.0.AppImage"
    embed_file.write_bytes(_build_elf64([(b".upd_info", embedded_spec.encode("utf-8") + b"\x00", 1)]))

    # App configured via [appimage_sources]
    cfg_file = app_dir / "Cfg-2.0.0.AppImage"
    cfg_file.write_bytes(_build_elf64([(b".text", b"cfg", 1)]))

    # Plain standalone AppImage with no source
    plain_file = app_dir / "Plain-1.0.0.AppImage"
    plain_file.write_bytes(_build_elf64([(b".text", b"plain", 1)]))

    adapter = AppImageAdapter()
    monkeypatch.setattr(adapter, "_get_search_dirs", lambda: [app_dir])
    monkeypatch.setattr(AppImageAdapter, "get_desktop_dir", classmethod(lambda cls: desktop_dir))
    monkeypatch.setattr(
        appimage_mod,
        "load_config",
        lambda: UlumConfig(appimage_sources={"appimage:cfg-2.0.0": "github:org/cfg"}),
    )

    # First verify plain-only returns [] and execute_update is safe no-op
    monkeypatch.setattr(adapter, "_get_search_dirs", lambda: [])
    assert adapter.check_updates() == []
    noop = adapter.execute_update()
    assert noop.success is True
    assert noop.exit_code == 0

    # Now enable all 3 apps and mock GitHub API + downloads
    monkeypatch.setattr(adapter, "_get_search_dirs", lambda: [app_dir])
    embed_new = _build_elf64([(b".text", b"EMBED_NEW", 1)])
    cfg_new = _build_elf64([(b".text", b"CFG_NEW", 1)])
    embed_sha = hashlib.sha256(embed_new).hexdigest()
    cfg_sha = hashlib.sha256(cfg_new).hexdigest()

    def fake_open(req, timeout=15, allowed_hosts=None):
        u = req.full_url
        if "repos/org/embed/releases/latest" in u:
            return _FakeHTTPResponse(_mock_release_json(
                tag="v1.1.0",
                asset_name="Embed-1.1.0.AppImage",
                download_url="https://github.com/org/embed/releases/download/v1.1.0/Embed-1.1.0.AppImage",
                digest=f"sha256:{embed_sha}",
            ))
        if "repos/org/cfg/releases/latest" in u:
            return _FakeHTTPResponse(_mock_release_json(
                tag="v2.5.0",
                asset_name="Cfg-2.5.0.AppImage",
                download_url="https://github.com/org/cfg/releases/download/v2.5.0/Cfg-2.5.0.AppImage",
                digest=f"sha256:{cfg_sha}",
            ))
        if u.endswith("Embed-1.1.0.AppImage"):
            return _FakeHTTPResponse(embed_new)
        if u.endswith("Cfg-2.5.0.AppImage"):
            return _FakeHTTPResponse(cfg_new)
        raise AssertionError(f"Unexpected URL: {u}")

    monkeypatch.setattr(upd_mod, "_open_pinned_url", fake_open)

    updates = adapter.check_updates(refresh=True)
    by_id = {u.application.package_id: u for u in updates}
    assert set(by_id.keys()) == {"embed-1.0.0", "cfg-2.0.0"}
    assert by_id["embed-1.0.0"].available_version == "1.1.0"
    assert by_id["cfg-2.0.0"].available_version == "2.5.0"

    # Targeted execute_update only swaps cfg-2.0.0
    res = adapter.execute_update(targets=["cfg-2.0.0"])
    assert res.success is True
    assert (app_dir / "Cfg-2.5.0.AppImage").is_file()
    assert not cfg_file.exists()
    assert embed_file.exists()  # untouched because not targeted

    # Verify failure propagation when swap fails
    monkeypatch.setattr(
        upd_mod,
        "atomic_replace_appimage",
        lambda *a, **kw: ExecutionResult(success=False, exit_code=1, stderr="boom", error_summary="boom"),
    )
    fail_res = adapter.execute_update(targets=["embed-1.0.0"])
    assert fail_res.success is False
    assert fail_res.exit_code == 1


def test_atomic_replace_keeps_old_binary_when_desktop_update_fails(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    app_dir, app_file, original_bytes, _, desktop_file, desktop_content = _setup_app_and_desktop(
        tmp_path, monkeypatch, filename="MyApp-1.0.0.AppImage"
    )
    new_bytes = _build_elf64([(b".text", b"NEW_V1_2_0", 1)])
    new_name = "MyApp-1.2.0.AppImage"
    url = f"https://github.com/owner/repo/releases/download/v1.2.0/{new_name}"
    monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=60, allowed_hosts=None: _FakeHTTPResponse(new_bytes))

    real_replace = mod.os.replace

    def fail_desktop_replace(src, dst):
        if Path(dst) == desktop_file:
            raise OSError("read-only desktop file")
        return real_replace(src, dst)

    monkeypatch.setattr(mod.os, "replace", fail_desktop_replace)

    res = atomic_replace_appimage(app_file, url, new_filename=new_name)
    assert res.success is True
    assert "failed updating desktop launcher" in res.stderr.lower()
    assert desktop_file.name in res.stderr
    assert app_file.is_file()
    assert app_file.read_bytes() == original_bytes
    assert (app_dir / new_name).is_file()
    assert (app_dir / new_name).read_bytes() == new_bytes
    assert desktop_file.read_text(encoding="utf-8") == desktop_content


def test_extract_sha256_skips_generic_fallback_for_multi_asset_release(tmp_path: Path, monkeypatch):
    import ulum.adapters.appimage_update as mod

    other_sha = "c" * 64
    app_file = tmp_path / "MyApp-1.0.0.AppImage"
    app_file.write_bytes(_build_elf64())

    # Multi-asset release with a generic SHA256 line for another asset must not bind it
    multi_release = json.dumps({
        "tag_name": "v1.2.0",
        "body": f"arm64 build\nSHA256: {other_sha}\n",
        "assets": [
            {
                "name": "MyApp-1.2.0-x86_64.AppImage",
                "browser_download_url": "https://github.com/owner/repo/releases/download/v1.2.0/MyApp-1.2.0-x86_64.AppImage",
                "size": 100,
            },
            {
                "name": "MyApp-1.2.0-arm64.AppImage",
                "browser_download_url": "https://github.com/owner/repo/releases/download/v1.2.0/MyApp-1.2.0-arm64.AppImage",
                "size": 100,
            },
        ],
    }).encode("utf-8")
    monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=15, allowed_hosts=None: _FakeHTTPResponse(multi_release))
    resolved_multi = mod.resolve_appimage_update(_make_app(app_file), "github:owner/repo|MyApp-*-x86_64.AppImage")
    assert resolved_multi is not None
    assert resolved_multi.sha256 is None

    # Single binary asset (+ optional .zsync) still accepts generic SHA256 fallback
    single_release = _mock_release_json(
        tag="v1.2.0",
        asset_name="MyApp-1.2.0.AppImage",
        body=f"SHA256: {other_sha}\n",
    )
    monkeypatch.setattr(mod, "_open_pinned_url", lambda req, timeout=15, allowed_hosts=None: _FakeHTTPResponse(single_release))
    resolved_single = mod.resolve_appimage_update(_make_app(app_file), "github:owner/repo")
    assert resolved_single is not None
    assert resolved_single.sha256 == other_sha
