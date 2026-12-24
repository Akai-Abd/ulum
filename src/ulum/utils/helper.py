"""Narrow allow-listed privileged helper invoked via pkexec (/usr/bin/ulum-helper).

Only fixed package-management, kernel-purge, lock-repair, and verified self-update
actions are accepted. No arbitrary shell or flag injection is permitted.
"""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

_KERNEL_PKG_RE = re.compile(r"^linux-(image|headers|modules|modules-extra)-[\d.]+[\w.+-]*$")
_PKG_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+:_/~-]*$")
_SNAP_REV_RE = re.compile(r"^\d+$")
_SNAPSHOT_COMMENT_RE = re.compile(r"^[A-Za-z0-9 ._:/()+-]{1,120}$")
_DPKG_FORCE_OPTS = ["-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold"]
_ENV_SAFE = {"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"}
_ALLOWED_LOCK_FILES = frozenset({
    "/var/lib/dpkg/lock-frontend",
    "/var/lib/dpkg/lock",
    "/var/lib/apt/lists/lock",
    "/var/cache/apt/archives/lock",
})
_APT_SOURCES_LIST = Path("/etc/apt/sources.list")
_APT_SOURCES_DIR = Path("/etc/apt/sources.list.d")
_BACKUP_SUFFIX_RE = re.compile(r"\.ulum-backup-\d{8}-\d{6}(?:-\d+)?$")


def _is_allowed_apt_source_target(path_str: str) -> bool:
    if not path_str or "\x00" in path_str:
        return False
    p = Path(path_str)
    if not p.is_absolute() or ".." in p.parts:
        return False
    if p.exists() and p.is_symlink():
        return False
    base_name = _BACKUP_SUFFIX_RE.sub("", p.name)
    if p.parent == Path("/etc/apt"):
        return base_name == _APT_SOURCES_LIST.name
    if p.parent == _APT_SOURCES_DIR:
        return base_name.endswith(".list") or base_name.endswith(".sources")
    return False


def _validate_repo_copy(src_str: str, dst_str: str) -> Tuple[bool, str]:
    if not _is_allowed_apt_source_target(dst_str):
        return False, f"Refusing non-APT destination path in repo-copy: {dst_str!r}"
    if not src_str or "\x00" in src_str:
        return False, f"Invalid source path in repo-copy: {src_str!r}"
    src = Path(src_str)
    if not src.is_absolute() or ".." in src.parts or src.is_symlink() or not src.is_file():
        return False, f"Source must be an existing non-symlink file: {src_str!r}"
    return True, ""


def _validate_pkg_tokens(tokens: Sequence[str], require_non_empty: bool = False) -> Tuple[bool, str]:
    if require_non_empty and not tokens:
        return False, "At least one package argument is required."
    for tok in tokens:
        if not tok or tok.startswith("-") or not _PKG_ID_RE.match(tok):
            return False, f"Invalid package argument: {tok!r}"
    return True, ""


def _validate_deb_file(path_str: str) -> Tuple[bool, str]:
    if not path_str or not path_str.endswith(".deb"):
        return False, "Rollback/update file must be a .deb package."
    p = Path(path_str)
    if p.is_symlink():
        return False, "Refusing to install a symlinked .deb file."
    if not p.is_file():
        return False, f"Package file not found: {path_str}"
    if p.stat().st_size < 1000:
        return False, "Package file is unexpectedly small or corrupt."
    return True, ""


def resolve_helper_command(argv: Sequence[str]) -> Tuple[Optional[List[str]], dict, str]:
    """Validate helper argv and map to the exact native command + environment.

    Returns (cmd_list, extra_env, error_message). On rejection, cmd_list is None.
    """
    if not argv:
        return None, {}, "Missing helper action."

    action = argv[0]
    rest = list(argv[1:])

    if action == "apt-update":
        if rest:
            return None, {}, "apt-update accepts no extra arguments."
        return ["apt-get", "update"], dict(_ENV_SAFE), ""

    if action == "apt-upgrade":
        ok, err = _validate_pkg_tokens(rest, require_non_empty=False)
        if not ok:
            return None, {}, err
        if rest:
            return ["apt-get", "install", "-y"] + _DPKG_FORCE_OPTS + rest, dict(_ENV_SAFE), ""
        return ["apt-get", "dist-upgrade", "-y"] + _DPKG_FORCE_OPTS, dict(_ENV_SAFE), ""

    if action in ("apt-remove", "apt-purge"):
        if len(rest) != 1:
            return None, {}, f"{action} expects exactly one package ID."
        ok, err = _validate_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        verb = "purge" if action == "apt-purge" else "remove"
        return ["apt-get", verb, "-y", rest[0]], dict(_ENV_SAFE), ""

    if action == "apt-fix-broken":
        if rest:
            return None, {}, "apt-fix-broken accepts no extra arguments."
        return ["apt-get", "install", "-f", "-y"], dict(_ENV_SAFE), ""

    if action == "apt-autoremove":
        if rest:
            return None, {}, "apt-autoremove accepts no extra arguments."
        return ["apt-get", "autoremove", "-y"], dict(_ENV_SAFE), ""

    if action == "apt-autoclean":
        if rest:
            return None, {}, "apt-autoclean accepts no extra arguments."
        return ["apt-get", "autoclean"], dict(_ENV_SAFE), ""

    if action == "rm-stale-lock":
        if len(rest) != 1 or rest[0] not in _ALLOWED_LOCK_FILES:
            return None, {}, f"Refusing unsupported lock path: {rest!r}"
        return ["rm", "-f", rest[0]], {"LC_ALL": "C.UTF-8"}, ""

    if action == "repo-copy":
        if len(rest) != 2:
            return None, {}, "repo-copy expects <src-file> <apt-source-dst>."
        ok, err = _validate_repo_copy(rest[0], rest[1])
        if not ok:
            return None, {}, err
        return ["cp", rest[0], rest[1]], {"LC_ALL": "C.UTF-8"}, ""

    if action == "dpkg-configure":
        if rest:
            return None, {}, "dpkg-configure accepts no extra arguments."
        return ["dpkg", "--configure", "-a"], dict(_ENV_SAFE), ""

    if action == "snap-refresh":
        ok, err = _validate_pkg_tokens(rest, require_non_empty=False)
        if not ok:
            return None, {}, err
        return ["snap", "refresh"] + rest, {"LC_ALL": "C.UTF-8"}, ""

    if action == "snap-remove":
        purge = False
        if rest and rest[0] == "--purge":
            purge = True
            rest = rest[1:]
        if len(rest) != 1:
            return None, {}, "snap-remove expects [--purge] <snap-name>."
        ok, err = _validate_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        cmd = ["snap", "remove"] + (["--purge"] if purge else []) + [rest[0]]
        return cmd, {"LC_ALL": "C.UTF-8"}, ""

    if action == "snap-remove-revision":
        if len(rest) != 2:
            return None, {}, "snap-remove-revision expects <snap-name> <revision>."
        ok, err = _validate_pkg_tokens([rest[0]], require_non_empty=True)
        if not ok:
            return None, {}, err
        if not _SNAP_REV_RE.match(rest[1]):
            return None, {}, f"Invalid snap revision: {rest[1]!r}"
        return ["snap", "remove", rest[0], f"--revision={rest[1]}"], {"LC_ALL": "C.UTF-8"}, ""

    if action == "flatpak-system-uninstall-unused":
        if rest:
            return None, {}, "flatpak-system-uninstall-unused accepts no extra arguments."
        return ["flatpak", "uninstall", "-y", "--noninteractive", "--system", "--unused"], {"LC_ALL": "C.UTF-8"}, ""

    if action == "flatpak-system-update":
        ok, err = _validate_pkg_tokens(rest, require_non_empty=False)
        if not ok:
            return None, {}, err
        return ["flatpak", "update", "-y", "--noninteractive", "--system"] + rest, {"LC_ALL": "C.UTF-8"}, ""

    if action == "flatpak-system-uninstall":
        if len(rest) != 1:
            return None, {}, "flatpak-system-uninstall expects <app-ref>."
        ok, err = _validate_pkg_tokens(rest, require_non_empty=True)
        if not ok:
            return None, {}, err
        cmd = ["flatpak", "uninstall", "-y", "--noninteractive", "--system", rest[0]]
        return cmd, {"LC_ALL": "C.UTF-8"}, ""

    if action == "kernel-purge":
        if not rest:
            return None, {}, "kernel-purge requires at least one kernel package."
        for pkg in rest:
            if not _KERNEL_PKG_RE.match(pkg):
                return None, {}, f"Refusing non-kernel package in kernel-purge: {pkg!r}"
        return ["apt-get", "purge", "-y"] + rest, dict(_ENV_SAFE), ""

    if action == "snapshot-create":
        if len(rest) != 2:
            return None, {}, "snapshot-create expects <timeshift|snapper> <comment>."
        tool, comment = rest[0], rest[1]
        if not _SNAPSHOT_COMMENT_RE.match(comment) or comment.startswith("-"):
            return None, {}, f"Invalid snapshot comment: {comment!r}"
        if tool == "timeshift":
            return ["timeshift", "--create", "--comments", comment, "--tags", "O"], {"LC_ALL": "C.UTF-8"}, ""
        if tool == "snapper":
            return ["snapper", "create", "--description", comment], {"LC_ALL": "C.UTF-8"}, ""
        return None, {}, f"Unsupported snapshot tool: {tool!r}"

    if action == "deb-install":
        allow_downgrades = False
        if rest and rest[0] == "--allow-downgrades":
            allow_downgrades = True
            rest = rest[1:]
        if len(rest) != 1:
            return None, {}, "deb-install expects [--allow-downgrades] <path.deb>."
        ok, err = _validate_deb_file(rest[0])
        if not ok:
            return None, {}, err
        cmd = ["apt-get", "install", "--reinstall", "-y"]
        if allow_downgrades:
            cmd.append("--allow-downgrades")
        cmd.append(rest[0])
        return cmd, dict(_ENV_SAFE), ""

    return None, {}, f"Unsupported helper action: {action!r}"


def map_command_to_helper_args(cmd: Sequence[str]) -> Optional[List[str]]:
    """Translate a known native root command into narrow ulum-helper arguments when possible."""
    if not cmd:
        return None
    prog = Path(cmd[0]).name
    args = list(cmd[1:])

    if prog == "apt-get":
        if args == ["update"]:
            return ["apt-update"]
        if args[:2] == ["install", "-f"]:
            return ["apt-fix-broken"]
        if args in (["autoremove", "-y"], ["autoremove"]):
            return ["apt-autoremove"]
        if args == ["autoclean"]:
            return ["apt-autoclean"]
        if args and args[0] == "dist-upgrade":
            pkgs = [a for a in args[1:] if a != "-y" and not a.startswith("-o") and not a.startswith("Dpkg::")]
            if not pkgs:
                return ["apt-upgrade"]
        if args and args[0] == "install":
            # Filter known safe options
            allow_down = "--allow-downgrades" in args
            reinstall = "--reinstall" in args
            filtered: List[str] = []
            skip_next = False
            for a in args[1:]:
                if skip_next:
                    skip_next = False
                    continue
                if a == "-o":
                    skip_next = True
                    continue
                if a in ("-y", "--reinstall", "--allow-downgrades"):
                    continue
                filtered.append(a)
            if len(filtered) == 1 and filtered[0].endswith(".deb") and reinstall:
                return (["deb-install", "--allow-downgrades", filtered[0]] if allow_down else ["deb-install", filtered[0]])
            if filtered and all(_PKG_ID_RE.match(p) and not p.startswith("-") for p in filtered):
                return ["apt-upgrade"] + filtered
        if args[:2] == ["remove", "-y"] and len(args) == 3:
            return ["apt-remove", args[2]]
        if args[:2] == ["purge", "-y"]:
            pkgs = args[2:]
            if pkgs and all(_KERNEL_PKG_RE.match(p) for p in pkgs):
                return ["kernel-purge"] + pkgs
            if len(pkgs) == 1:
                return ["apt-purge", pkgs[0]]

    if prog == "dpkg" and args == ["--configure", "-a"]:
        return ["dpkg-configure"]

    if prog == "rm" and len(args) == 2 and args[0] == "-f" and args[1] in _ALLOWED_LOCK_FILES:
        return ["rm-stale-lock", args[1]]

    if prog == "cp" and len(args) == 2 and _is_allowed_apt_source_target(args[1]):
        return ["repo-copy", args[0], args[1]]

    if prog == "snap":
        if args and args[0] == "refresh":
            pkgs = args[1:]
            if all(_PKG_ID_RE.match(p) and not p.startswith("-") for p in pkgs):
                return ["snap-refresh"] + pkgs
        if args and args[0] == "remove":
            rest = args[1:]
            if len(rest) == 2 and rest[1].startswith("--revision="):
                rev = rest[1].split("=", 1)[1]
                if _SNAP_REV_RE.match(rev) and _PKG_ID_RE.match(rest[0]) and not rest[0].startswith("-"):
                    return ["snap-remove-revision", rest[0], rev]
            if len(rest) == 2 and rest[0] == "--purge":
                return ["snap-remove", "--purge", rest[1]]
            if len(rest) == 1 and not rest[0].startswith("-"):
                return ["snap-remove", rest[0]]

    if prog == "timeshift" and len(args) == 5 and args[0] == "--create" and args[1] == "--comments" and args[3] == "--tags" and args[4] == "O":
        if _SNAPSHOT_COMMENT_RE.match(args[2]) and not args[2].startswith("-"):
            return ["snapshot-create", "timeshift", args[2]]

    if prog == "snapper" and len(args) == 3 and args[0] == "create" and args[1] == "--description":
        if _SNAPSHOT_COMMENT_RE.match(args[2]) and not args[2].startswith("-"):
            return ["snapshot-create", "snapper", args[2]]

    if prog == "flatpak" and "--system" in args:
        if args[:1] == ["uninstall"] and "--unused" in args:
            return ["flatpak-system-uninstall-unused"]
        if args[:1] == ["update"]:
            refs = [a for a in args[1:] if a not in ("-y", "--noninteractive", "--system")]
            if all(_PKG_ID_RE.match(r) and not r.startswith("-") for r in refs):
                return ["flatpak-system-update"] + refs
        if args[:1] == ["uninstall"]:
            if "--delete-data" in args:
                return None
            refs = [a for a in args[1:] if a not in ("-y", "--noninteractive", "--system")]
            if len(refs) == 1 and _PKG_ID_RE.match(refs[0]) and not refs[0].startswith("-"):
                return ["flatpak-system-uninstall", refs[0]]

    return None


def main(argv: Optional[Sequence[str]] = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    cmd, extra_env, err = resolve_helper_command(raw_args)
    if cmd is None:
        sys.stderr.write(f"ulum-helper rejected request: {err}\n")
        return 2

    if not shutil.which(cmd[0]):
        sys.stderr.write(f"ulum-helper error: binary not found: {cmd[0]}\n")
        return 127

    full_env = os.environ.copy()
    full_env.update(extra_env)
    proc = subprocess.run(cmd, env=full_env)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
