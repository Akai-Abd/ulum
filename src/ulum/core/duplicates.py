"""Cross-source duplicate application detection."""
from pathlib import Path
import re
from typing import Dict, List, Optional, Sequence, Tuple

from ulum.adapters.flatpak import is_flatpak_runtime
from ulum.adapters.snap import is_snap_base
from ulum.core.config import get_user_home
from ulum.core.models import ApplicationRecord, SourceType

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

# Curated alias map for well-known desktop applications whose APT, Flatpak,
# Snap, and display names differ across ecosystems.
_CURATED_ALIASES: Dict[str, str] = {
    "firefox": "firefox",
    "firefox-esr": "firefox",
    "org.mozilla.firefox": "firefox",
    "mozilla-firefox": "firefox",
    "vlc": "vlc",
    "org.videolan.vlc": "vlc",
    "vlc-media-player": "vlc",
    "gimp": "gimp",
    "org.gimp.gimp": "gimp",
    "gnu-image-manipulation-program": "gimp",
    "libreoffice": "libreoffice",
    "org.libreoffice.libreoffice": "libreoffice",
    "obs-studio": "obs-studio",
    "com.obsproject.studio": "obs-studio",
    "obs": "obs-studio",
    "chromium": "chromium",
    "chromium-browser": "chromium",
    "org.chromium.chromium": "chromium",
    "chromium-web-browser": "chromium",
    "thunderbird": "thunderbird",
    "org.mozilla.thunderbird": "thunderbird",
    "mozilla-thunderbird": "thunderbird",
    "code": "code",
    "com.visualstudio.code": "code",
    "visual-studio-code": "code",
    "vscode": "code",
}


def _normalize_token(value: str) -> str:
    return _NON_ALNUM_RE.sub("-", value.strip().lower()).strip("-")


def _default_desktop_dirs() -> List[Path]:
    home = get_user_home()
    return [
        Path("/usr/share/applications"),
        Path("/var/lib/flatpak/exports/share/applications"),
        Path("/var/lib/snapd/desktop/applications"),
        home / ".local" / "share" / "applications",
        home / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
    ]


def _read_desktop_entry_name(desktop_file: Path) -> Optional[str]:
    try:
        text = desktop_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    in_desktop_entry = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            if in_desktop_entry:
                break
            in_desktop_entry = line == "[Desktop Entry]"
            continue
        if in_desktop_entry and line.startswith("Name="):
            value = line.split("=", 1)[1].strip()
            return value or None
    return None


def _load_desktop_names(
    desktop_dirs: Sequence[Path], wanted_stems: set[str]
) -> Dict[str, str]:
    if not desktop_dirs or not wanted_stems:
        return {}
    found: Dict[str, str] = {}
    for directory in desktop_dirs:
        try:
            if not directory.is_dir():
                continue
            entries = list(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.suffix.lower() != ".desktop":
                continue
            stem_lower = entry.stem.lower()
            if stem_lower not in wanted_stems or stem_lower in found:
                continue
            try:
                if not entry.is_file():
                    continue
            except OSError:
                continue
            name = _read_desktop_entry_name(entry)
            if name:
                found[stem_lower] = name
    return found


def _base_package_id(package_id: str) -> str:
    return package_id.split("//", 1)[0].strip().lower()


def _is_excluded(app: ApplicationRecord, base_id: str) -> bool:
    if app.source == SourceType.FWUPD:
        return True
    if app.source == SourceType.FLATPAK and is_flatpak_runtime(app):
        return True
    if app.source == SourceType.SNAP and is_snap_base(base_id):
        return True
    if app.source == SourceType.APT and base_id.startswith("lib") and base_id not in _CURATED_ALIASES:
        return True
    return False


def _is_reverse_dns_id(app: ApplicationRecord, base_id: str) -> bool:
    if "." not in base_id:
        return False
    if app.source == SourceType.FLATPAK:
        return True
    parts = base_id.split(".")
    return len(parts) >= 3 and all(part and part[0].isalpha() for part in parts)


def _canonical_name(
    app: ApplicationRecord, base_id: str, desktop_names: Dict[str, str]
) -> str:
    alias = _CURATED_ALIASES.get(base_id)
    if alias:
        return alias

    desktop_name = desktop_names.get(base_id)
    if desktop_name is None and app.source == SourceType.SNAP:
        desktop_name = desktop_names.get(f"{base_id}_{base_id}")
    if desktop_name:
        norm_desktop = _normalize_token(desktop_name)
        if norm_desktop:
            return _CURATED_ALIASES.get(norm_desktop, norm_desktop)

    norm_display = _normalize_token(app.display_name or "")
    if norm_display and norm_display in _CURATED_ALIASES:
        return _CURATED_ALIASES[norm_display]

    if _is_reverse_dns_id(app, base_id):
        last_tok = base_id.rsplit(".", 1)[-1]
        if last_tok in _CURATED_ALIASES:
            return _CURATED_ALIASES[last_tok]
        norm_last = _normalize_token(last_tok)
        if norm_last:
            return norm_last

    return norm_display or _normalize_token(base_id)


def find_duplicate_apps(
    apps: Sequence[ApplicationRecord],
    *,
    desktop_dirs: Optional[Sequence[Path]] = None,
) -> List[Dict]:
    """Find applications installed across multiple sources or scopes.

    Returns a sorted list of dicts:
        [{"canonical_name": str, "records": list[ApplicationRecord]}]
    """
    candidates: List[Tuple[ApplicationRecord, str]] = []
    seen_records: set[Tuple[SourceType, str, str]] = set()
    wanted_stems: set[str] = set()

    for app in apps:
        base_id = _base_package_id(app.package_id)
        if not base_id or _is_excluded(app, base_id):
            continue
        dedup_key = (app.source, app.source_scope.value, app.package_id)
        if dedup_key in seen_records:
            continue
        seen_records.add(dedup_key)
        candidates.append((app, base_id))
        wanted_stems.add(base_id)
        if app.source == SourceType.SNAP:
            wanted_stems.add(f"{base_id}_{base_id}")

    if not candidates:
        return []

    dirs = _default_desktop_dirs() if desktop_dirs is None else desktop_dirs
    desktop_names = _load_desktop_names(dirs, wanted_stems)

    grouped: Dict[str, List[ApplicationRecord]] = {}
    for app, base_id in candidates:
        canon = _canonical_name(app, base_id, desktop_names)
        if not canon:
            continue
        grouped.setdefault(canon, []).append(app)

    results: List[Dict] = []
    for canon in sorted(grouped):
        recs = grouped[canon]
        if len(recs) < 2:
            continue
        recs.sort(key=lambda r: (r.source.value, r.source_scope.value, r.package_id))
        results.append({"canonical_name": canon, "records": recs})
    return results
