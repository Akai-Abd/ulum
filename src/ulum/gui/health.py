"""Pure-Python health score calculation (no GTK dependency)."""
from typing import Any, Dict, Iterable, List, Optional

from ulum.cli.display import format_bytes
from ulum.db.repository import Repository
from ulum.doctor.health import DoctorReport


def calculate_health_score(
    repo: Repository,
    doctor_report: Optional[DoctorReport] = None,
    excluded_packages: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Calculates transparent health score (0-100) with itemized deductions per PRD §6.3."""
    score = 100
    deductions: List[Dict[str, Any]] = []
    excluded = set(excluded_packages or ())

    # 1. Pending updates by urgency
    updates = [
        u for u in repo.get_updates()
        if f"{u['source']}:{u['package_id']}" not in excluded
    ]
    sec_only_count = sum(
        1 for u in updates if str(u.get("urgency", "")).strip().capitalize() == "Security"
    )
    crit_count = sum(
        1 for u in updates if str(u.get("urgency", "")).strip().capitalize() == "Critical"
    )

    sec_deduction = min(30, sec_only_count * 5)
    if sec_deduction > 0:
        score -= sec_deduction
        deductions.append(
            {"factor": f"{sec_only_count} pending Security update(s)", "points": -sec_deduction}
        )

    crit_deduction = min(20, crit_count * 4)
    if crit_deduction > 0:
        score -= crit_deduction
        deductions.append(
            {"factor": f"{crit_count} pending Critical update(s)", "points": -crit_deduction}
        )

    # 2. Doctor report factors
    if doctor_report:
        for c in doctor_report.checks:
            if c.name == "repositories" and c.status in ("warn", "fail"):
                broken = c.details.get("broken_entries_count", 0)
                dead_deduction = min(20, max(10, broken * 10))
                score -= dead_deduction
                deductions.append(
                    {
                        "factor": f"Repository health warning ({c.message})",
                        "points": -dead_deduction,
                    }
                )
            elif c.name == "boot_health" and c.status in ("warn", "fail"):
                score -= 10
                deductions.append(
                    {"factor": f"/boot health alert ({c.message})", "points": -10}
                )
            elif c.name == "scan_freshness" and c.status in ("warn", "fail"):
                score -= 10
                deductions.append({"factor": "No scan in last 24h", "points": -10})
            elif c.name == "locks" and c.status == "fail":
                score -= 10
                deductions.append({"factor": "Stale package manager locks", "points": -10})

    # 3. Verified cleanup candidates > 1 GB
    cands = repo.get_cleanup_candidates(confidence="verified")
    total_bytes = sum(c.get("estimated_size", 0) for c in cands)
    if total_bytes > 1024 * 1024 * 1024:
        score -= 5
        deductions.append(
            {
                "factor": f"Verified leftovers exceed 1 GB ({format_bytes(total_bytes)})",
                "points": -5,
            }
        )

    score = max(0, min(100, score))
    status_label = "Healthy" if score >= 85 else ("Degraded" if score >= 60 else "Action Required")
    return {
        "score": score,
        "status": status_label,
        "deductions": deductions,
    }
