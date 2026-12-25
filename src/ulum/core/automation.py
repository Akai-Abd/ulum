"""Background automation cycle, quiet-hours gating, pre-staging, HTTPS webhooks, and systemd rendering."""

from __future__ import annotations

import datetime
import ipaddress
import json
import logging
import os
import re
import shutil
import subprocess
from typing import TYPE_CHECKING, Any, Optional
import urllib.error
import urllib.parse
import urllib.request

from ulum.core.config import AutomationConfig, VALID_AUTOMATION_CADENCES
from ulum.core.models import is_security_only
from ulum.core.preflight import check_metered_connection
from ulum.core.system import get_reboot_status
from ulum.utils.process import is_root, run_cmd

if TYPE_CHECKING:
    from ulum.core.orchestrator import Orchestrator

logger = logging.getLogger("ulum")

WEBHOOK_TIMEOUT_SECONDS = 10
ALLOW_LOOPBACK_WEBHOOK_ENV = "ULUM_ALLOW_LOOPBACK_WEBHOOK"
_QUIET_HOURS_RE = re.compile(r"^(\d{2}):(\d{2})-(\d{2}):(\d{2})$")
_CADENCE_TO_CALENDAR = {
    "hourly": "hourly",
    "daily": "daily",
    "weekly": "weekly",
}


def is_in_quiet_hours(window: Optional[str], now_time: datetime.time) -> bool:
    """Return True if now_time falls within a half-open HH:MM-HH:MM window (supports midnight wrap-around)."""
    if not window or not isinstance(window, str):
        return False
    match = _QUIET_HOURS_RE.match(window.strip())
    if not match:
        return False
    sh, sm, eh, em = (int(g) for g in match.groups())
    if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
        return False
    start = (sh, sm, 0)
    end = (eh, em, 0)
    if start == end:
        return False
    current = (now_time.hour, now_time.minute, now_time.second)
    if start < end:
        return start <= current < end
    return current >= start or current < end


def _is_loopback_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        addr = ipaddress.ip_address(host)
        return addr.is_loopback or addr.is_unspecified
    except ValueError:
        return False


def _redact_url_for_log(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme or "unknown"
        host = parsed.hostname or "unknown"
        return f"{scheme}://{host}"
    except Exception:
        return "<invalid-url>"


def is_valid_webhook_url(url: Optional[str]) -> bool:
    """Validate that a webhook URL uses HTTPS, has a valid host, and avoids loopback unless test-overridden."""
    if not url or not isinstance(url, str):
        return False
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if not parsed.hostname:
        return False
    if _is_loopback_host(parsed.hostname) and os.environ.get(ALLOW_LOOPBACK_WEBHOOK_ENV) != "1":
        return False
    return True


def _detect_webhook_kind(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if host == "ntfy.sh" or host.endswith(".ntfy.sh") or host.startswith("ntfy."):
        return "ntfy"
    if "gotify" in host or path.rstrip("/").endswith("/message"):
        return "gotify"
    return "generic"


def _sanitize_header_value(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").strip()


def build_webhook_payload(url: str, payload: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
    """Format webhook request body and headers for generic JSON, ntfy, or Gotify endpoints."""
    title = _sanitize_header_value(str(payload.get("title") or "ULUM Update Notification"))
    message = str(payload.get("message") or "").strip()
    if not message:
        total = int(payload.get("total_updates") or 0)
        sec = int(payload.get("security_updates") or 0)
        if sec > 0:
            message = f"{total} update(s) ready ({sec} security)."
        elif total > 0:
            message = f"{total} update(s) ready for installation."
        elif payload.get("reboot_required"):
            message = "Reboot required to apply pending system updates."
        elif payload.get("errors"):
            message = "Background update check failed."
        else:
            message = "System is up to date."

    is_urgent = bool(int(payload.get("security_updates") or 0) > 0 or payload.get("errors"))
    kind = _detect_webhook_kind(url)

    if kind == "ntfy":
        return (
            message.encode("utf-8"),
            {
                "Content-Type": "text/plain; charset=utf-8",
                "Title": title,
                "Priority": "high" if is_urgent else "default",
            },
        )
    if kind == "gotify":
        body = {
            "title": title,
            "message": message,
            "priority": 8 if is_urgent else 5,
        }
        return json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"}
    return json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json"}


class _SafeWebhookRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject webhook redirects that downgrade from HTTPS or target blocked hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_valid_webhook_url(newurl):
            raise urllib.error.URLError(
                f"Rejected unsafe webhook redirect target: {_redact_url_for_log(newurl)}"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def send_webhook(url: str, payload: dict[str, Any]) -> bool:
    """POST a notification payload to an HTTPS webhook URL with a 10s timeout."""
    if not is_valid_webhook_url(url):
        logger.warning("Rejected invalid or insecure webhook URL: %s", _redact_url_for_log(str(url or "")))
        return False

    body, headers = build_webhook_payload(url, payload)
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_SafeWebhookRedirectHandler())
    try:
        with opener.open(req, timeout=WEBHOOK_TIMEOUT_SECONDS) as resp:
            status = getattr(resp, "status", 200)
            return 200 <= int(status) < 300
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
        logger.warning("Webhook delivery failed for %s: %s", _redact_url_for_log(url), exc)
        return False


def _send_desktop_notification(title: str, message: str, urgency: str = "normal") -> bool:
    if not shutil.which("notify-send"):
        return False
    safe_urgency = urgency if urgency in ("low", "normal", "critical") else "normal"
    try:
        res = subprocess.run(
            ["notify-send", f"--urgency={safe_urgency}", "--icon=software-update-available", title, message],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("notify-send failed: %s", exc)
        return False


def _update_source_name(update: Any) -> str:
    app = getattr(update, "application", None)
    src = getattr(app, "source", "")
    return str(getattr(src, "value", src)).lower()


def _has_noninteractive_root() -> bool:
    """Return True if root commands can run unattended without prompting."""
    if is_root():
        return True
    if not shutil.which("sudo"):
        return False
    try:
        return (
            subprocess.run(
                ["sudo", "-n", "true"],
                capture_output=True,
                timeout=5,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


def _prestage_updates(
    has_apt_updates: bool,
    has_flatpak_updates: bool,
) -> tuple[list[str], Optional[str], list[str]]:
    if not has_apt_updates and not has_flatpak_updates:
        return [], "no_prestageable_updates", []

    metered = check_metered_connection()
    if metered.get("metered") is True:
        return [], "metered_connection", []

    prestaged: list[str] = []
    errors: list[str] = []
    skipped_reason: Optional[str] = None

    if has_apt_updates:
        if not _has_noninteractive_root():
            logger.info("Skipping unattended APT pre-stage: non-interactive root unavailable.")
            skipped_reason = "privilege_required"
        else:
            try:
                res = run_cmd(["apt-get", "dist-upgrade", "-d", "-y"], require_root=True, timeout=300)
                if res.returncode == 0:
                    prestaged.append("apt")
                else:
                    detail = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                    errors.append(f"APT pre-stage failed: {detail}")
            except (OSError, PermissionError, subprocess.SubprocessError) as exc:
                errors.append(f"APT pre-stage failed: {exc}")

    if has_flatpak_updates:
        try:
            res = run_cmd(["flatpak", "update", "--no-deploy", "-y"], require_root=False, timeout=300)
            if res.returncode == 0:
                prestaged.append("flatpak")
            else:
                detail = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
                errors.append(f"Flatpak pre-stage failed: {detail}")
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append(f"Flatpak pre-stage failed: {exc}")

    return prestaged, (skipped_reason if not prestaged else None), errors


def run_background_cycle(
    orc: Orchestrator,
    now_time: Optional[datetime.time] = None,
) -> dict[str, Any]:
    """Run one background check cycle with optional download pre-staging, quiet hours, and webhooks."""
    current_time = now_time if now_time is not None else datetime.datetime.now().time()
    cfg = getattr(orc, "config", None)
    auto_cfg = getattr(cfg, "automation", None)
    if not isinstance(auto_cfg, AutomationConfig):
        auto_cfg = AutomationConfig()

    updates: list[Any] = []
    errors: list[str] = []
    try:
        detailed = orc.check_updates_detailed(refresh=True)
        updates = list(detailed.get("updates") or [])
        source_status = detailed.get("source_status") or {}
        for src_name, st in source_status.items():
            if isinstance(st, dict) and st.get("status") == "failed":
                err_msg = str(st.get("error") or "unknown error").strip()
                errors.append(f"{src_name} check failed: {err_msg}")
    except Exception as exc:
        logger.warning("Background update check failed: %s", exc)
        errors.append(f"Background update check failed: {exc}")

    total_updates = len(updates)
    security_updates = sum(1 for u in updates if is_security_only(getattr(u, "urgency", "Unknown")))
    has_apt_updates = any(_update_source_name(u) == "apt" for u in updates)
    has_flatpak_updates = any(_update_source_name(u) == "flatpak" for u in updates)

    reboot_info = get_reboot_status()
    reboot_required = bool(reboot_info.get("required", False))
    reboot_packages = list(reboot_info.get("packages") or [])

    prestaged: list[str] = []
    prestage_skipped_reason: Optional[str] = None
    if not auto_cfg.prestage_downloads:
        prestage_skipped_reason = "disabled"
    elif total_updates == 0:
        prestage_skipped_reason = "no_updates"
    else:
        prestaged, prestage_skipped_reason, prestage_errors = _prestage_updates(
            has_apt_updates=has_apt_updates,
            has_flatpak_updates=has_flatpak_updates,
        )
        errors.extend(prestage_errors)

    quiet = is_in_quiet_hours(auto_cfg.quiet_hours, current_time)
    alert_parts: list[str] = []
    title = "ULUM Updates Available"
    urgency = "normal"

    if security_updates > 0:
        alert_parts.append(f"{total_updates} update(s) ready ({security_updates} security).")
        urgency = "critical"
    elif total_updates > 0 and not quiet:
        alert_parts.append(f"{total_updates} update(s) ready for installation.")

    if reboot_required:
        if not alert_parts:
            title = "ULUM Reboot Required"
        alert_parts.append("Reboot required to apply pending updates.")

    if errors:
        if not alert_parts:
            title = "ULUM Background Check Failed"
        alert_parts.append(f"Error: {errors[0]}")

    notified = False
    webhook_sent = False
    if errors:
        status = "error"
    elif total_updates > 0:
        status = "updates_available"
    elif reboot_required:
        status = "reboot_required"
    else:
        status = "up_to_date"

    summary: dict[str, Any] = {
        "status": status,
        "total_updates": total_updates,
        "security_updates": security_updates,
        "reboot_required": reboot_required,
        "reboot_packages": reboot_packages,
        "prestaged": prestaged,
        "prestage_skipped_reason": prestage_skipped_reason,
        "quiet_hours_active": quiet,
        "notified": notified,
        "webhook_sent": webhook_sent,
        "errors": errors,
    }

    if alert_parts:
        message = " ".join(alert_parts)
        notified = _send_desktop_notification(title, message, urgency=urgency)
        if auto_cfg.webhook_url:
            webhook_payload = dict(summary, title=title, message=message)
            webhook_sent = send_webhook(auto_cfg.webhook_url, webhook_payload)
        summary["notified"] = notified
        summary["webhook_sent"] = webhook_sent

    return summary


def render_systemd_units(ulum_bin: str, cadence: str) -> tuple[str, str]:
    """Render systemd user service and timer units executing `ulum background-run`."""
    safe_cadence = cadence.strip().lower() if isinstance(cadence, str) else "daily"
    if safe_cadence not in VALID_AUTOMATION_CADENCES:
        safe_cadence = "daily"
    calendar = _CADENCE_TO_CALENDAR[safe_cadence]
    cadence_label = safe_cadence.capitalize()
    escaped_bin = ulum_bin.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')

    service_text = f"""[Unit]
Description=ULUM {cadence_label} Background Update Checker
After=network-online.target

[Service]
Type=oneshot
ExecStart="{escaped_bin}" background-run
"""
    timer_text = f"""[Unit]
Description=Run ULUM background check {safe_cadence}

[Timer]
OnCalendar={calendar}
RandomizedDelaySec=15m
Persistent=true

[Install]
WantedBy=timers.target
"""
    return service_text, timer_text
