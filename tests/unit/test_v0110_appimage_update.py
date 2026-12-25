from pathlib import Path
import struct

import pytest

from ulum.adapters.appimage_update import parse_upd_info, read_upd_info
from ulum.core.config import ConfigCorruptError, UlumConfig, load_config, save_config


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
