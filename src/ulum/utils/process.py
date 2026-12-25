import os
import selectors
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple
from ulum.utils.logging import logger

HELPER_BIN_PATH = Path("/usr/bin/ulum-helper")
INTERNAL_HELPER_ACTIONS = frozenset({"snap-clean-cache", "clear-crash-reports"})


def command_exists(binary: str) -> bool:
    return shutil.which(binary) is not None


def is_root() -> bool:
    return os.geteuid() == 0


def _build_pkexec_cmd(full_cmd: List[str], env_prefix: List[str]) -> List[str]:
    if HELPER_BIN_PATH.is_file() and os.access(HELPER_BIN_PATH, os.X_OK):
        from ulum.utils.helper import map_command_to_helper_args
        helper_args = map_command_to_helper_args(full_cmd)
        if helper_args is not None:
            return ["pkexec", str(HELPER_BIN_PATH)] + helper_args
        if os.environ.get("ULUM_ALLOW_DIRECT_PKEXEC") != "1":
            raise PermissionError(
                f"Refusing direct pkexec fallback for unmapped privileged command: {full_cmd[0]!r}. "
                "Set ULUM_ALLOW_DIRECT_PKEXEC=1 only for local development."
            )
        logger.warning(
            "ULUM_ALLOW_DIRECT_PKEXEC=1 set; falling back to direct pkexec for unmapped command: %s",
            full_cmd[0],
        )
    else:
        logger.warning(
            "ulum-helper not installed at %s; falling back to direct pkexec for: %s",
            HELPER_BIN_PATH,
            full_cmd[0],
        )
    prog = shutil.which(full_cmd[0]) or full_cmd[0]
    return ["pkexec"] + env_prefix + [prog] + full_cmd[1:]


def _select_escalation_cmd(
    cmd: List[str],
    env_prefix: List[str],
    pkexec_builder: Callable[[List[str], List[str]], List[str]],
) -> List[str]:
    can_sudo_nopasswd = False
    if command_exists("sudo"):
        try:
            can_sudo_nopasswd = (
                subprocess.run(
                    ["sudo", "-n", "true"],
                    capture_output=True,
                    timeout=5,
                ).returncode == 0
            )
        except Exception:
            can_sudo_nopasswd = False

    is_gui_or_non_tty = (not sys.stdin.isatty()) or bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    )

    if not can_sudo_nopasswd and is_gui_or_non_tty and command_exists("pkexec"):
        return pkexec_builder(cmd, env_prefix)
    if command_exists("sudo"):
        return ["sudo"] + env_prefix + cmd
    if command_exists("pkexec"):
        return pkexec_builder(cmd, env_prefix)
    raise PermissionError("Root privileges required but neither 'sudo' nor 'pkexec' was found.")


def _prepare_cmd_and_env(
    cmd: Sequence[str],
    require_root: bool = False,
    env: Optional[dict] = None,
) -> Tuple[List[str], dict]:
    full_cmd = list(cmd)
    if require_root and not is_root():
        env_prefix = ["env"] + [f"{k}={v}" for k, v in env.items()] if env else []
        full_cmd = _select_escalation_cmd(full_cmd, env_prefix, _build_pkexec_cmd)

    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    return full_cmd, full_env


def run_helper_action(
    action: str,
    timeout: int = 120,
    on_line: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> subprocess.CompletedProcess[str]:
    """Execute an allow-listed internal ulum-helper action via root/pkexec/sudo."""
    if action not in INTERNAL_HELPER_ACTIONS:
        raise ValueError(f"Unsupported internal helper action: {action!r}")
    base_cmd = [str(HELPER_BIN_PATH), action]
    if not (HELPER_BIN_PATH.is_file() and os.access(HELPER_BIN_PATH, os.X_OK)):
        return subprocess.CompletedProcess(
            base_cmd,
            127,
            stdout="",
            stderr=f"Privileged helper is not installed at {HELPER_BIN_PATH}.",
        )
    if is_root():
        cmd = base_cmd
    else:
        try:
            cmd = _select_escalation_cmd(base_cmd, [], lambda c, _e: ["pkexec"] + c)
        except PermissionError as exc:
            return subprocess.CompletedProcess(base_cmd, 1, stdout="", stderr=str(exc))
    if on_line is not None or cancel_event is not None:
        return run_cmd_stream(cmd, require_root=False, timeout=timeout, on_line=on_line, cancel_event=cancel_event)
    return run_cmd(cmd, require_root=False, timeout=timeout)

def run_cmd(
    cmd: Sequence[str],
    require_root: bool = False,
    timeout: int = 300,
    check: bool = False,
    capture_output: bool = True,
    env: Optional[dict] = None,
) -> subprocess.CompletedProcess[str]:
    full_cmd, full_env = _prepare_cmd_and_env(cmd, require_root=require_root, env=env)

    logger.debug("Executing: %s", " ".join(full_cmd))
    try:
        result = subprocess.run(
            full_cmd,
            text=True,
            capture_output=capture_output,
            timeout=timeout,
            check=check,
            env=full_env,
        )
        return result
    except subprocess.TimeoutExpired:
        logger.error("Command timed out after %ds: %s", timeout, " ".join(full_cmd))
        raise
    except FileNotFoundError:
        logger.error("Binary not found: %s", full_cmd[0] if full_cmd else "")
        raise


def _stop_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2.0)
    except OSError:
        pass


def run_cmd_stream(
    cmd: Sequence[str],
    require_root: bool = False,
    timeout: int = 1800,
    env: Optional[dict] = None,
    on_line: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a command while streaming merged stdout/stderr lines with timeout and cancellation."""
    full_cmd, full_env = _prepare_cmd_and_env(cmd, require_root=require_root, env=env)
    logger.debug("Streaming: %s", " ".join(full_cmd))

    proc = subprocess.Popen(
        full_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=full_env,
    )

    lines: List[str] = []
    start = time.monotonic()
    selector = selectors.DefaultSelector()
    assert proc.stdout is not None
    selector.register(proc.stdout, selectors.EVENT_READ)

    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                _stop_process(proc)
                return subprocess.CompletedProcess(
                    full_cmd,
                    130,
                    stdout="".join(lines),
                    stderr="Operation cancelled by user.",
                )

            if timeout and (time.monotonic() - start) > timeout:
                _stop_process(proc)
                logger.error("Streaming command timed out after %ds: %s", timeout, " ".join(full_cmd))
                raise subprocess.TimeoutExpired(full_cmd, timeout, output="".join(lines))

            events = selector.select(timeout=0.1)
            if not events:
                if proc.poll() is not None:
                    break
                continue

            for key, _ in events:
                line = key.fileobj.readline()
                if not line:
                    if proc.poll() is not None:
                        selector.unregister(key.fileobj)
                    break
                lines.append(line)
                if on_line:
                    on_line(line.rstrip("\r\n"))

            if not selector.get_map():
                break

        # Drain any trailing buffered lines after process exits
        for rem in proc.stdout.readlines():
            lines.append(rem)
            if on_line:
                on_line(rem.rstrip("\r\n"))

        returncode = proc.wait()
        return subprocess.CompletedProcess(full_cmd, returncode, stdout="".join(lines), stderr="")
    finally:
        selector.close()
        if proc.stdout:
            proc.stdout.close()
