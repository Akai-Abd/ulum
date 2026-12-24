import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from ulum.core.config import get_user_home

_LOG_LEVEL_MAP = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}

LOG_MAX_BYTES = 1024 * 1024
LOG_BACKUP_COUNT = 3
_MANAGED_HANDLER_ATTR = "_ulum_managed_file_handler"


def get_log_file_path() -> Path:
    if os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_USER"):
        base = get_user_home() / ".local" / "state"
    else:
        xdg = os.environ.get("XDG_STATE_HOME")
        base = Path(xdg) if xdg else get_user_home() / ".local" / "state"
    return base / "ulum" / "ulum.log"


def _ensure_file_handler(logger: logging.Logger) -> None:
    managed = [h for h in logger.handlers if getattr(h, _MANAGED_HANDLER_ATTR, False)]
    if (
        hasattr(os, "geteuid")
        and os.geteuid() == 0
        and (os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_USER"))
    ):
        for old in managed:
            logger.removeHandler(old)
            try:
                old.close()
            except OSError:
                pass
        return

    log_path = get_log_file_path()
    try:
        target_resolved = log_path.resolve()
    except OSError:
        target_resolved = log_path.absolute()

    for existing in managed:
        if isinstance(existing, RotatingFileHandler):
            try:
                existing_path = Path(existing.baseFilename).resolve()
            except OSError:
                existing_path = Path(existing.baseFilename).absolute()
            if existing_path == target_resolved:
                return

    for old in managed:
        logger.removeHandler(old)
        try:
            old.close()
        except OSError:
            pass

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            str(log_path),
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        setattr(file_handler, _MANAGED_HANDLER_ATTR, True)
        logger.addHandler(file_handler)
    except OSError as exc:
        logger.warning("Could not initialize log file '%s': %s", log_path, exc)


def _resolve_log_level(debug: bool, level_name: Optional[str]) -> int:
    if debug or os.environ.get("ULUM_DEBUG") == "1":
        return logging.DEBUG
    raw_name = level_name
    if raw_name is None:
        try:
            from ulum.core.config import load_config

            raw_name = load_config().log_level
        except Exception:
            raw_name = "INFO"
    key = str(raw_name).strip().upper() if raw_name is not None else "INFO"
    return _LOG_LEVEL_MAP.get(key, logging.INFO)


def setup_logger(debug: bool = False, level_name: Optional[str] = None) -> logging.Logger:
    level = _resolve_log_level(debug=debug, level_name=level_name)
    logger = logging.getLogger("ulum")
    has_stream = any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        for h in logger.handlers
    )
    if not has_stream:
        handler = logging.StreamHandler(sys.stderr)
        formatter = logging.Formatter("[%(levelname)s] %(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(level)
    _ensure_file_handler(logger)
    return logger


logger = setup_logger()
