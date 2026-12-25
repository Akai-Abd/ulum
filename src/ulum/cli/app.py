import datetime
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Optional
import typer
from rich.markup import escape as rich_escape
from rich.prompt import Confirm
from ulum import __version__
from ulum.cli.display import (
    console,
    print_deferred_updates_table,
    print_history_table,
    print_inventory_table,
    print_leftovers_table,
    print_removal_plan,
    print_system_info,
    print_updates_table,
)
from ulum.core.config import get_user_home, load_config
from ulum.core.models import is_security_only
from ulum.core.orchestrator import Orchestrator, should_prompt_update_confirmation
from ulum.core.system import detect_package_managers, get_reboot_status, get_system_info
from ulum.db.database import get_db_path, init_db
from ulum.db.repository import Repository
from ulum.doctor.repos import AptRepoDoctor
from ulum.removal.kernels import KernelCleaner
from ulum.adapters.appimage import AppImageAdapter
from ulum.removal.leftovers import LeftoverScanner
from ulum.removal.safety import SafetyValidator
from ulum.utils.oplock import OperationLock, OperationLockError
from ulum.utils.self_update import SelfUpdater

_MAX_MANIFEST_FILE_BYTES = 10 * 1024 * 1024  # 10 MB

_KERNEL_PACKAGE_TOKENS = ("linux-image-", "linux-headers-", "linux-generic", "linux-hwe")


def _targets_include_kernel(targets: list[str]) -> bool:
    return any(
        any(tok in target.lower() for tok in _KERNEL_PACKAGE_TOKENS)
        for target in targets
    )


def _evaluate_preflight_safe(
    targets: list[str],
    total_download_bytes: int,
    includes_kernel: bool = False,
) -> dict:
    try:
        from ulum.core import preflight as preflight_mod
        return preflight_mod.evaluate_preflight(
            targets,
            total_download_bytes=total_download_bytes,
            includes_kernel=includes_kernel,
        )
    except Exception:
        return {
            "metered": {"metered": False, "source": "unknown", "detail": "error"},
            "power": {"on_ac": None, "battery_percent": None, "source": "unknown"},
            "running_apps": [],
            "warnings": [],
            "has_critical_warning": False,
        }


def _resolve_update_targets(
    orc: Orchestrator,
    identifier: Optional[str],
    source: Optional[str],
    security_only: bool,
) -> list[str]:
    if identifier:
        return [identifier]
    try:
        pending = orc.repo.get_updates(source=source)
    except Exception:
        pending = []
    if security_only:
        pending = [u for u in pending if is_security_only(u.get("urgency", "Unknown"))]
    raw_excluded = getattr(getattr(orc, "config", None), "excluded_packages", None)
    excluded_lower = (
        {str(pkg).lower() for pkg in raw_excluded}
        if isinstance(raw_excluded, (list, tuple, set))
        else set()
    )
    resolved: list[str] = []
    seen: set[str] = set()
    for row in pending:
        src_name = row.get("source")
        pkg_id = row.get("package_id")
        if not src_name or not pkg_id:
            continue
        qid = f"{src_name}:{pkg_id}"
        if qid.lower() in excluded_lower:
            continue
        if qid not in seen:
            seen.add(qid)
            resolved.append(qid)
    return resolved


def _is_critical_without_skipped(
    pf: dict,
    remaining_targets: list[str],
    total_bytes: int,
    is_large_download: bool,
    skipped_lower: set[str],
) -> bool:
    if is_large_download:
        return True
    from ulum.core.preflight import (
        BATTERY_CRITICAL_PERCENT,
        BATTERY_KERNEL_CRITICAL_PERCENT,
        LARGE_DOWNLOAD_BYTES,
    )

    metered = pf.get("metered") or {}
    if metered.get("metered") is True and (total_bytes > LARGE_DOWNLOAD_BYTES or total_bytes <= 0):
        return True
    if metered.get("source") == "unknown" and total_bytes > LARGE_DOWNLOAD_BYTES:
        return True

    power = pf.get("power") or {}
    on_ac = power.get("on_ac")
    battery_percent = power.get("battery_percent")
    if on_ac is False and battery_percent is not None:
        if battery_percent < BATTERY_CRITICAL_PERCENT:
            return True
        if battery_percent < BATTERY_KERNEL_CRITICAL_PERCENT and _targets_include_kernel(remaining_targets):
            return True

    for app_entry in pf.get("running_apps") or []:
        qid = str(app_entry.get("qualified_id", "")).lower()
        if qid not in skipped_lower and qid.startswith("snap:"):
            return True
    return False

app = typer.Typer(
    name="ulum",
    help="Universal Linux Update Manager: Orchestrates updates and safe removals across APT, Flatpak, and Snap.",
    add_completion=False,
)

def get_orchestrator() -> Orchestrator:
    conn = init_db()
    repo = Repository(conn)
    config = load_config()
    return Orchestrator(repo=repo, config=config)

@app.command("gui")
def gui_cmd():
    """Launch the graphical user interface as the desktop user."""
    from ulum.gui.window import run_gui
    run_gui()

@app.command("version")
def version_cmd():
    """Show ULUM version and host environment."""
    info = get_system_info()
    console.print(f"[bold cyan]ULUM[/bold cyan] version [bold green]{__version__}[/bold green]")
    console.print(f"Host: {info.distro_name} {info.distro_version} ({info.arch})")

@app.command("sources")
def sources_cmd():
    """Show detected package managers and system status."""
    info = get_system_info()
    managers = detect_package_managers()
    print_system_info(info, managers)

@app.command("scan")
def scan_cmd():
    """Scan and index all installed applications from active sources."""
    orc = get_orchestrator()
    with console.status("[bold cyan]Scanning installed software...[/bold cyan]"):
        counts = orc.scan_all()
    
    total = sum(counts.values())
    console.print(f"[bold green]✓ Scan complete.[/bold green] Indexed {total} applications:")
    for src, count in counts.items():
        console.print(f"  • [cyan]{src.upper()}:[/cyan] {count} packages")

@app.command("check")
def check_cmd(
    refresh: bool = typer.Option(False, "--refresh", "-r", help="Refresh repository metadata before checking"),
    source: Optional[str] = typer.Option(None, "--source", "-s", help="Filter check to a specific source (apt, flatpak, snap, appimage, fwupd)"),
    security_only: bool = typer.Option(False, "--security-only", help="Filter check to only Security and Critical updates"),
    json_output: bool = typer.Option(False, "--json", help="Output update check results as structured JSON"),
):
    """Check for available updates across all supported sources concurrently."""
    orc = get_orchestrator()
    if json_output:
        detailed = orc.check_updates_detailed(refresh=refresh, source=source)
        updates = detailed["updates"]
        deferred = detailed.get("deferred_updates", [])
        if security_only:
            updates = [u for u in updates if is_security_only(getattr(u, "urgency", "Unknown"))]
            deferred = [u for u in deferred if is_security_only(getattr(u, "urgency", "Unknown"))]
        dl_summary = detailed.get("download_summary") or orc.get_update_download_summary(use_cached=True)
        update_targets = [u.application.qualified_id for u in updates]
        pf = _evaluate_preflight_safe(
            update_targets,
            total_download_bytes=int(dl_summary.get("total_bytes", 0) or 0),
            includes_kernel=_targets_include_kernel(update_targets),
        )
        payload = {
            "updates": [
                {
                    "qualified_id": u.application.qualified_id,
                    "source": u.application.source.value,
                    "source_scope": u.application.source_scope.value,
                    "package_id": u.application.package_id,
                    "display_name": u.application.display_name,
                    "current_version": u.application.installed_version,
                    "available_version": u.available_version,
                    "urgency": getattr(u, "urgency", "Unknown") or "Unknown",
                    "download_size_bytes": getattr(u, "download_size_bytes", None),
                }
                for u in updates
            ],
            "deferred_updates": [
                {
                    "qualified_id": u.application.qualified_id,
                    "source": u.application.source.value,
                    "source_scope": u.application.source_scope.value,
                    "package_id": u.application.package_id,
                    "display_name": u.application.display_name,
                    "current_version": u.application.installed_version,
                    "available_version": u.available_version,
                    "urgency": getattr(u, "urgency", "Unknown") or "Unknown",
                    "update_status": getattr(u, "update_status", "available") or "available",
                    "deferral_note": getattr(u, "deferral_note", None) or "",
                }
                for u in deferred
            ],
            "count": len(updates),
            "source_status": detailed.get("source_status", {}),
            "download_summary": dl_summary,
            "preflight": pf,
            "reboot_required": get_reboot_status(),
            "is_cached": detailed.get("is_cached", False),
            "cache_age_seconds": detailed.get("cache_age_seconds", 0.0),
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        sys.stdout.flush()
        return

    with console.status("[bold cyan]Checking for available updates concurrently...[/bold cyan]"):
        detailed = orc.check_updates_detailed(refresh=refresh, source=source)
        updates = detailed["updates"]
        deferred = detailed.get("deferred_updates", [])
        source_status = detailed.get("source_status", {})
        is_cached = detailed.get("is_cached", False)
        cache_age = detailed.get("cache_age_seconds", 0.0)

    if security_only:
        updates = [u for u in updates if is_security_only(getattr(u, "urgency", "Unknown"))]
        deferred = [u for u in deferred if is_security_only(getattr(u, "urgency", "Unknown"))]

    if is_cached:
        console.print(f"[dim]Showing cached results from {int(cache_age // 60)}m ago. Use --refresh to re-query upstream sources.[/dim]\n")
    elif source_status:
        for src, st in source_status.items():
            if st["status"] == "success":
                console.print(f"  • [cyan]{src.upper()}:[/cyan] {st['count']} updates found [dim]({st['elapsed']:.2f}s)[/dim]")
            elif st["status"] == "skipped":
                console.print(f"  • [yellow]{src.upper()}:[/yellow] Skipped: {rich_escape(str(st.get('error') or 'in offline backoff'))}")
            else:
                console.print(f"  • [red]{src.upper()}:[/red] Failed: {rich_escape(str(st.get('error') or 'error'))} [dim]({st['elapsed']:.2f}s)[/dim]")
        console.print("")

    print_updates_table(updates)
    if deferred:
        print_deferred_updates_table(deferred)
    if updates:
        dl_summary = detailed.get("download_summary") or orc.get_update_download_summary(use_cached=True)
        update_targets = [u.application.qualified_id for u in updates]
        pf = _evaluate_preflight_safe(
            update_targets,
            total_download_bytes=int(dl_summary.get("total_bytes", 0) or 0),
            includes_kernel=_targets_include_kernel(update_targets),
        )
        pf_warnings = pf.get("warnings") or []
        if dl_summary["total_bytes"] > 0:
            console.print(f"  • [cyan]Estimated Download Size:[/cyan] [bold]{dl_summary['formatted_size']}[/bold]")
            if dl_summary["is_large_download"] and not any("large download" in w.lower() for w in pf_warnings):
                console.print(f"    [bold yellow]⚠️ {dl_summary['warning']}[/bold yellow]")
        for warning in pf_warnings:
            console.print(f"  [bold yellow]⚠ {warning}[/bold yellow]")

    reboot = get_reboot_status()
    if reboot["required"]:
        pkgs_txt = f" ({', '.join(reboot['packages'][:5])})" if reboot["packages"] else ""
        console.print(f"  [bold yellow]↻ Reboot required to finish pending system updates{pkgs_txt}.[/bold yellow]")

@app.command("list")
def list_cmd(
    updates_only: bool = typer.Option(False, "--updates", "-u", help="Show only applications with available updates"),
    source: Optional[str] = typer.Option(None, "--source", "-s", help="Filter by source (apt, flatpak, snap, appimage, fwupd)"),
    security_only: bool = typer.Option(False, "--security-only", help="Filter to only Security and Critical updates"),
    json_output: bool = typer.Option(False, "--json", help="Output results as structured JSON"),
):
    """List installed applications or pending updates."""
    orc = get_orchestrator()
    if updates_only:
        upds = orc.repo.get_updates(source=source)
        if security_only:
            upds = [u for u in upds if is_security_only(u.get("urgency", "Unknown"))]
        if json_output:
            sys.stdout.write(json.dumps(upds, indent=2) + "\n")
            sys.stdout.flush()
            return
        if not upds:
            msg = "No security updates recorded." if security_only else "No updates recorded. Run 'ulum check' to scan for new updates."
            console.print(f"[dim]{msg}[/dim]")
            return
        # Display simplified updates
        from ulum.core.models import ApplicationRecord, ScopeType, SourceType, UpdateRecord
        records = [
            UpdateRecord(
                application=ApplicationRecord(
                    source=SourceType(u["source"]),
                    source_scope=ScopeType(u.get("source_scope") or "system"),
                    package_id=u["package_id"],
                    display_name=u.get("display_name") or u["package_id"],
                    installed_version=u["current_version"],
                ),
                available_version=u["available_version"],
                urgency=u.get("urgency", "Unknown"),
            )
            for u in upds
        ]
        print_updates_table(records)
    else:
        apps = orc.repo.get_applications(source=source)
        if json_output:
            payload = [
                {
                    "qualified_id": a.qualified_id,
                    "source": a.source.value,
                    "source_scope": a.source_scope.value,
                    "package_id": a.package_id,
                    "display_name": a.display_name,
                    "installed_version": a.installed_version,
                    "install_location": a.install_location,
                }
                for a in apps
            ]
            sys.stdout.write(json.dumps(payload, indent=2) + "\n")
            sys.stdout.flush()
            return
        if not apps:
            console.print("[yellow]Inventory empty. Run 'ulum scan' first to index installed packages.[/yellow]")
            return
        print_inventory_table(apps)

@app.command("duplicates")
def duplicates_cmd(
    json_output: bool = typer.Option(False, "--json", help="Output detected duplicate apps as structured JSON"),
):
    """Detect applications installed across multiple sources or scopes."""
    from ulum.core.duplicates import find_duplicate_apps

    orc = get_orchestrator()
    apps = orc.repo.get_applications()
    groups = find_duplicate_apps(apps)
    total_records = sum(len(g["records"]) for g in groups)

    if json_output:
        payload = {
            "duplicates": [
                {
                    "canonical_name": g["canonical_name"],
                    "records": [
                        {
                            "qualified_id": r.qualified_id,
                            "source": r.source.value,
                            "source_scope": r.source_scope.value,
                            "package_id": r.package_id,
                            "display_name": r.display_name,
                            "installed_version": r.installed_version,
                            "install_location": r.install_location,
                        }
                        for r in g["records"]
                    ],
                }
                for g in groups
            ],
            "count": len(groups),
            "total_records": total_records,
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        sys.stdout.flush()
        return

    if not apps:
        console.print("[yellow]Inventory empty. Run 'ulum scan' first to index installed packages.[/yellow]")
        return

    if not groups:
        console.print("[bold green]✓ No duplicate applications detected across sources or scopes.[/bold green]")
        return

    from rich.table import Table

    table = Table(title=f"Cross-Source Duplicate Apps ({len(groups)} group(s), {total_records} installs)")
    table.add_column("App", style="bold cyan")
    table.add_column("Qualified ID", style="magenta")
    table.add_column("Scope")
    table.add_column("Version", style="green")

    for group in groups:
        for idx, rec in enumerate(group["records"]):
            table.add_row(
                rich_escape(str(group["canonical_name"])) if idx == 0 else "",
                rich_escape(str(rec.qualified_id)),
                rich_escape(str(rec.source_scope.value)),
                rich_escape(str(rec.installed_version)),
            )

    console.print(table)
    console.print("[dim]Remove an unwanted copy with: ulum remove <qualified_id> --scope <system|user>[/dim]")

@app.command("info")
def info_cmd(identifier: str = typer.Argument(..., help="Qualified package ID (e.g. apt:curl or flatpak:org.mozilla.firefox)")):
    """Show details for a source-qualified application."""
    orc = get_orchestrator()
    app_rec = orc.repo.get_application_by_id(identifier)
    if not app_rec:
        console.print(f"[red]Error:[/red] Application '{identifier}' not found in inventory. Run 'ulum scan' to refresh.")
        raise typer.Exit(code=1)

    console.print(f"\n[bold cyan]Application Details: {app_rec.qualified_id}[/bold cyan]")
    console.print(f"  • Name: [bold]{app_rec.display_name}[/bold]")
    console.print(f"  • Source: [magenta]{app_rec.source.value}[/magenta] (Scope: {app_rec.source_scope.value})")
    console.print(f"  • Installed Version: [green]{app_rec.installed_version}[/green]")
    console.print(f"  • Install Location: {app_rec.install_location or 'Native default'}")
    console.print(f"  • Update Supported: {'Yes' if app_rec.update_supported else 'No'}")
    console.print(f"  • Removal Supported: {'Yes' if app_rec.remove_supported else 'No'}\n")

@app.command("update")
def update_cmd(
    identifier: Optional[str] = typer.Argument(None, help="Target application ID to update"),
    all_packages: bool = typer.Option(False, "--all", "-a", help="Update all eligible packages across all sources"),
    source: Optional[str] = typer.Option(None, "--source", "-s", help="Update all packages for a specific source"),
    security_only: bool = typer.Option(False, "--security-only", help="Update only Security and Critical updates"),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Simulate update without modifying the system"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip interactive confirmation"),
    skip_running: bool = typer.Option(False, "--skip-running", help="Skip packages whose application is currently running"),
):
    """Update a specific application, a single source, or all eligible software."""
    if not identifier and not all_packages and not source and not security_only:
        console.print("[yellow]Please specify an application ID, --source <name>, --security-only, or --all to proceed.[/yellow]")
        console.print("Run [bold]ulum update --help[/bold] for usage.")
        raise typer.Exit(code=1)

    orc = get_orchestrator()
    targets = [identifier] if identifier else None

    if dry_run:
        console.print("[bold yellow]Running in DRY-RUN mode. No changes will be made.[/bold yellow]")

    if security_only:
        console.print("[bold cyan]Filtering exclusively to Security and Critical updates (APT-only)...[/bold cyan]")

    dl_summary = {
        "total_bytes": 0,
        "formatted_size": "0.0 B",
        "is_large_download": False,
        "warning": None,
    }
    has_critical_warning = False
    if not identifier and not dry_run:
        dl_summary = orc.get_update_download_summary()
        if dl_summary["is_large_download"]:
            has_critical_warning = True

    skipped_targets: list[str] = []
    if not dry_run or skip_running:
        resolved_targets = _resolve_update_targets(orc, identifier, source, security_only)
        total_bytes = int(dl_summary.get("total_bytes", 0) or 0)
        pf = _evaluate_preflight_safe(
            resolved_targets,
            total_download_bytes=total_bytes,
            includes_kernel=_targets_include_kernel(resolved_targets),
        )
        effective_warnings = list(pf.get("warnings") or [])
        if skip_running and pf.get("running_apps") and resolved_targets:
            running_ids = {
                str(app_entry.get("qualified_id", "")).lower()
                for app_entry in pf["running_apps"]
            }
            skipped_targets = [t for t in resolved_targets if t.lower() in running_ids]
            if skipped_targets:
                remaining_targets = [t for t in resolved_targets if t.lower() not in running_ids]
                console.print(
                    f"[bold yellow]Skipping running app(s):[/bold yellow] {', '.join(skipped_targets)}"
                )
                if not remaining_targets:
                    console.print("[green]✓ All target package(s) are currently running; nothing to update.[/green]")
                    return
                targets = remaining_targets
                skipped_lower = {s.lower() for s in skipped_targets}
                skipped_patterns = [
                    re.compile(rf"(?<![\w:.-]){re.escape(sk)}(?![\w:.-])")
                    for sk in skipped_lower
                ]
                effective_warnings = [
                    w for w in effective_warnings
                    if not any(pat.search(w.lower()) for pat in skipped_patterns)
                ]
                has_critical_warning = _is_critical_without_skipped(
                    pf,
                    remaining_targets,
                    total_bytes,
                    bool(dl_summary.get("is_large_download")),
                    skipped_lower,
                )
            else:
                has_critical_warning = bool(
                    has_critical_warning or pf.get("has_critical_warning")
                )
        else:
            has_critical_warning = bool(
                has_critical_warning or pf.get("has_critical_warning")
            )
        if dl_summary.get("is_large_download") and not any(
            "large download" in w.lower() for w in effective_warnings
        ):
            console.print(
                f"[bold yellow]⚠️ Metered Connection Warning:[/bold yellow] Large download of {dl_summary['formatted_size']} required."
            )
        for warning in effective_warnings:
            console.print(f"[bold yellow]⚠ {warning}[/bold yellow]")

    if not dry_run and should_prompt_update_confirmation(
        orc.config.require_confirmation,
        has_critical_warning,
        yes_flag=yes,
    ):
        if skipped_targets and targets:
            target_desc = ", ".join(targets[:5]) + (f" (+{len(targets) - 5} more)" if len(targets) > 5 else "")
        elif security_only:
            target_desc = "all pending SECURITY and CRITICAL packages"
        else:
            target_desc = identifier or (f"all {source} packages" if source else "ALL eligible packages")
        if not Confirm.ask(f"Proceed with updating {target_desc}?"):
            console.print("[dim]Update cancelled by user.[/dim]")
            raise typer.Exit(code=0)

    lock_ctx = None
    if not dry_run:
        lock_ctx = OperationLock(timeout=0.0)
        try:
            lock_ctx.acquire()
        except OperationLockError as exc:
            console.print(f"[bold red]Busy:[/bold red] {rich_escape(str(exc))}")
            raise typer.Exit(code=1)

    try:
        results = orc.execute_updates(
            targets=targets, source=source, security_only=security_only, dry_run=dry_run
        )
    finally:
        if lock_ctx is not None:
            lock_ctx.release()
    if not results and security_only:
        console.print("[green]✓ No pending security updates found.[/green]")
        return

    had_failure = False
    had_success = False
    for src, res in results:
        if res.success:
            had_success = True
            console.print(f"[bold green]✓ {src.upper()} update succeeded.[/bold green]")
        else:
            had_failure = True
            console.print(f"[bold red]✗ {src.upper()} update failed (exit code {res.exit_code}):[/bold red] {res.error_summary or res.stderr}")
    if not dry_run:
        diff = getattr(orc, "_last_health_diff", None)
        if isinstance(diff, dict) and diff.get("has_regression"):
            units = ", ".join(rich_escape(str(u)) for u in (diff.get("new_failed_units") or []))
            detail = f": {units}" if units else "."
            console.print(
                f"[bold yellow]⚠ Health Check Warning:[/bold yellow] New failed systemd unit(s) detected after update{detail}"
            )
    if not dry_run and had_success:
        try:
            succeeded_sources = [src for src, res in results if res.success]
            orc.check_updates_detailed(refresh=False)
            orc.scan_all(sources=succeeded_sources or None)
        except Exception as e:
            from ulum.utils.logging import logger
            logger.warning("Post-update inventory sync failed: %s", e)
        reboot = get_reboot_status()
        if reboot["required"]:
            pkgs_txt = f" ({', '.join(reboot['packages'][:5])})" if reboot["packages"] else ""
            console.print(f"[bold yellow]↻ Reboot required to apply updated system components{pkgs_txt}.[/bold yellow]")
    if had_failure:
        raise typer.Exit(code=1)

@app.command("remove")
def remove_cmd(
    identifier: str = typer.Argument(..., help="Qualified ID of application to uninstall (e.g. apt:gimp)"),
    scope: Optional[str] = typer.Option(None, "--scope", help="Filter removal to a specific scope (system or user)"),
    complete: bool = typer.Option(False, "--complete", "-c", help="Perform complete removal (purge config and verified data)"),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview removal plan without changing system"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip interactive confirmation"),
):
    """Safely uninstall an application using its native package manager."""
    orc = get_orchestrator()
    try:
        app_rec, plan = orc.plan_removal(identifier, complete=complete, scope=scope)
    except Exception as e:
        console.print(f"[bold red]Error planning removal:[/bold red] {e}")
        raise typer.Exit(code=1)

    try:
        from ulum.core import preflight as preflight_mod
        running = preflight_mod.find_running_apps([app_rec.qualified_id])
        if running:
            pids = ", ".join(str(r["pid"]) for r in running)
            plan.safety_warnings.append(
                f"Application {app_rec.qualified_id} is currently running (PID {pids}); close it before removing."
            )
    except Exception:
        pass

    print_removal_plan(plan)

    if dry_run:
        console.print("[bold yellow]Dry-run complete. No changes were made.[/bold yellow]")
        raise typer.Exit(code=0)

    if not plan.is_safe:
        console.print("[bold red]Action aborted:[/bold red] Removal plan flagged as unsafe due to critical dependencies.")
        raise typer.Exit(code=1)

    if not yes:
        prompt_text = f"Confirm removal of {app_rec.qualified_id} ({'COMPLETE' if complete else 'STANDARD'})?"
        if not Confirm.ask(prompt_text):
            console.print("[dim]Operation cancelled by user.[/dim]")
            raise typer.Exit(code=0)

    with console.status("[bold red]Executing uninstallation...[/bold red]"):
        res = orc.execute_removal(plan, dry_run=False)

    if res.success:
        console.print(f"[bold green]✓ Uninstallation of {app_rec.qualified_id} succeeded.[/bold green]")
        if res.removed_items:
            console.print(f"[dim]Removed items: {', '.join(res.removed_items)}[/dim]")
    else:
        console.print(f"[bold red]✗ Removal failed (exit code {res.exit_code}):[/bold red] {res.error_summary or res.stderr}")
        raise typer.Exit(code=res.exit_code or 1)

@app.command("leftovers")
def leftovers_cmd(
    json_output: bool = typer.Option(False, "--json", help="Output discovered leftover candidates as structured JSON"),
    ignore: Optional[str] = typer.Option(None, "--ignore", help="Add a leftover path to the permanent ignore list"),
    unignore: Optional[str] = typer.Option(None, "--unignore", help="Remove a leftover path from the ignore list"),
):
    """Discover unassociated cache, configuration, or data leftovers."""
    orc = get_orchestrator()
    if ignore:
        try:
            saved = orc.ignore_leftover(ignore)
        except ValueError as e:
            console.print(f"[bold red]Error:[/bold red] {e}")
            raise typer.Exit(code=1)
        orc.repo.mark_candidate_removed(saved)
        console.print(f"[bold green]✓ Ignored leftover path:[/bold green] {saved}")
        return
    if unignore:
        if orc.unignore_leftover(unignore):
            console.print(f"[bold green]✓ Unignored leftover path:[/bold green] {unignore}")
        else:
            console.print(f"[yellow]Path was not in ignore list:[/yellow] {unignore}")
        return

    scanner = LeftoverScanner(
        orc.repo, adapters=orc.adapters, ignored_paths=orc.config.ignored_leftovers
    )
    if json_output:
        candidates = scanner.scan_leftovers()
        orc.repo.save_cleanup_candidates(candidates, source="system", package_id="<residual>")
        payload = {
            "candidates": [
                {
                    "path": str(c.path),
                    "candidate_type": c.candidate_type,
                    "confidence": c.confidence.value,
                    "estimated_size_bytes": c.estimated_size_bytes,
                    "evidence": c.evidence,
                }
                for c in candidates
            ],
            "count": len(candidates),
            "total_estimated_bytes": sum(c.estimated_size_bytes for c in candidates),
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        sys.stdout.flush()
        return
    with console.status("[bold cyan]Scanning for residual leftover candidates...[/bold cyan]"):
        candidates = scanner.scan_leftovers()
    orc.repo.save_cleanup_candidates(candidates, source="system", package_id="<residual>")
    print_leftovers_table(candidates)

@app.command("cleanup")
def cleanup_cmd(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation for verified leftovers, kernels, or system cleanup"),
    kernels: bool = typer.Option(False, "--kernels", "-k", help="Purge obsolete Linux kernels and free /boot partition space"),
    orphans: bool = typer.Option(False, "--orphans", help="Remove orphaned APT packages, unused Flatpak runtimes, and disabled Snap revisions"),
    cache: bool = typer.Option(False, "--cache", help="Clean obsolete cached APT .deb packages (apt-get autoclean)"),
    rc: bool = typer.Option(False, "--rc", help="Purge residual dpkg configuration-only (rc) packages"),
    journal_max: Optional[str] = typer.Option(None, "--journal-max", help="Vacuum systemd journal logs to max size (100M, 200M, 500M, or 1G)"),
    crash_reports: bool = typer.Option(False, "--crash-reports", help="Remove crash report files (.crash/.upload/.uploaded) from /var/crash"),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Simulate cleanup without modifying the system"),
    json_output: bool = typer.Option(False, "--json", help="Output cleanup plan as structured JSON"),
):
    """Review and remove verified residual leftovers, obsolete kernels, orphaned packages, or caches."""
    from ulum.utils.helper import _ALLOWED_JOURNAL_VACUUM_SIZES

    if journal_max is not None and journal_max not in _ALLOWED_JOURNAL_VACUUM_SIZES:
        allowed = ", ".join(sorted(_ALLOWED_JOURNAL_VACUUM_SIZES))
        msg = f"Invalid --journal-max value {journal_max!r}. Allowed values: {allowed}."
        if json_output:
            sys.stdout.write(json.dumps({"error": msg}, indent=2) + "\n")
            sys.stdout.flush()
        else:
            console.print(f"[bold red]Error:[/bold red] {msg}")
        raise typer.Exit(code=2)

    orc = get_orchestrator()
    if orphans or cache or rc or journal_max is not None or crash_reports:
        from ulum.cli.display import format_bytes
        from ulum.removal.system_cleanup import SystemCleaner

        plan = SystemCleaner.plan_cleanup(include_orphans=orphans, include_cache=cache)
        dpkg_rc_packages = SystemCleaner.get_dpkg_rc_packages()
        snap_cache_bytes = SystemCleaner.get_snap_cache_size()
        journal_bytes = SystemCleaner.get_journal_disk_usage()
        crash_report_paths = [str(p) for p in SystemCleaner.get_crash_reports()]
        plan["dpkg_rc_packages"] = dpkg_rc_packages
        plan["snap_cache_bytes"] = snap_cache_bytes
        plan["journal_bytes"] = journal_bytes
        plan["crash_reports"] = crash_report_paths
        plan["has_actions"] = bool(
            plan.get("has_actions")
            or (rc and dpkg_rc_packages)
            or (journal_max is not None and journal_bytes > 0)
            or (crash_reports and crash_report_paths)
        )
        if json_output:
            sys.stdout.write(json.dumps(plan, indent=2) + "\n")
            sys.stdout.flush()
            return
        if not plan["has_actions"]:
            console.print("[green]✓ System is clean. No matching cleanup actions found for the requested options.[/green]")
            return
        console.print("[bold cyan]Planned System & Runtime Cleanup:[/bold cyan]")
        if plan["apt_orphans"]:
            console.print(f"  • APT Orphans ({len(plan['apt_orphans'])}): [red]{', '.join(plan['apt_orphans'][:10])}{'...' if len(plan['apt_orphans']) > 10 else ''}[/red]")
        if plan["apt_cache_bytes"] > 0:
            console.print(f"  • APT Archive Cache: [yellow]{plan['apt_cache_formatted']}[/yellow] total .deb files (autoclean removes obsolete files only)")
        if plan["flatpak_unused"]:
            refs = ", ".join(f"{u['ref']} ({u['scope']})" for u in plan["flatpak_unused"][:8])
            console.print(f"  • Unused Flatpak Runtimes ({len(plan['flatpak_unused'])}): [magenta]{refs}[/magenta]")
        if plan["snap_disabled"]:
            snaps = ", ".join(f"{s['name']}@{s['revision']}" for s in plan["snap_disabled"][:8])
            console.print(f"  • Disabled Snap Revisions ({len(plan['snap_disabled'])}): [cyan]{snaps}[/cyan]")
        if rc and dpkg_rc_packages:
            console.print(f"  • Residual dpkg Configs ({len(dpkg_rc_packages)}): [red]{', '.join(dpkg_rc_packages[:10])}{'...' if len(dpkg_rc_packages) > 10 else ''}[/red]")
        if journal_max is not None and journal_bytes > 0:
            console.print(f"  • Systemd Journal Vacuum: [yellow]{format_bytes(journal_bytes)}[/yellow] → max [cyan]{journal_max}[/cyan]")
        if crash_reports and crash_report_paths:
            console.print(f"  • Crash Reports ({len(crash_report_paths)}): [red]/var/crash[/red]")
        if dry_run:
            console.print("[bold yellow]Dry-run mode: No changes were made.[/bold yellow]")
            return
        if not yes and not Confirm.ask("Proceed with these safe system cleanup operations?"):
            console.print("[dim]System cleanup cancelled.[/dim]")
            return
        from ulum.utils.process import run_cmd, run_helper_action

        actions_done: list[str] = []
        errors: list[str] = []
        exit_code = 0
        with console.status("[bold red]Running system cleanup...[/bold red]"):
            if orphans or cache:
                if plan.get("apt_orphans") or plan.get("flatpak_unused") or plan.get("snap_disabled") or plan.get("apt_cache_bytes", 0) > 0:
                    res = SystemCleaner.execute_cleanup(plan)
                    actions_done.extend(res.removed_items)
                    if not res.success:
                        errors.append(res.error_summary or res.stderr or "System cleanup failed")
                        exit_code = res.exit_code or 1
            if rc and dpkg_rc_packages:
                res_rc = run_cmd(
                    ["dpkg", "--purge"] + dpkg_rc_packages,
                    require_root=True,
                    timeout=300,
                    env={"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"},
                )
                if res_rc.returncode == 0:
                    actions_done.append(f"apt-purge-rc ({len(dpkg_rc_packages)} pkgs)")
                else:
                    errors.append((res_rc.stderr or res_rc.stdout or f"dpkg --purge failed ({res_rc.returncode})").strip())
                    exit_code = exit_code or res_rc.returncode or 1
            if journal_max is not None and journal_bytes > 0:
                res_j = run_cmd(
                    ["journalctl", f"--vacuum-size={journal_max}"],
                    require_root=True,
                    timeout=120,
                    env={"LC_ALL": "C.UTF-8"},
                )
                if res_j.returncode == 0:
                    actions_done.append(f"journal-vacuum ({journal_max})")
                else:
                    errors.append((res_j.stderr or res_j.stdout or f"journalctl vacuum failed ({res_j.returncode})").strip())
                    exit_code = exit_code or res_j.returncode or 1
            if crash_reports and crash_report_paths:
                res_cr = run_helper_action("clear-crash-reports")
                if res_cr.returncode == 0:
                    actions_done.append(f"clear-crash-reports ({len(crash_report_paths)} files)")
                else:
                    errors.append((res_cr.stderr or res_cr.stdout or f"clear-crash-reports failed ({res_cr.returncode})").strip())
                    exit_code = exit_code or res_cr.returncode or 1
        if not errors:
            console.print(f"[bold green]✓ System cleanup complete.[/bold green] Actions: {', '.join(actions_done)}")
        else:
            console.print(f"[bold red]✗ System cleanup finished with errors:[/bold red] {'; '.join(errors)}")
            raise typer.Exit(code=exit_code or 1)
        return
    if kernels:
        if not json_output:
            console.print("[bold cyan]Scanning for obsolete Linux kernels...[/bold cyan]")
        plan = KernelCleaner.plan_cleanup()
        if json_output:
            sys.stdout.write(json.dumps(plan, indent=2) + "\n")
            sys.stdout.flush()
            if not plan.get("is_safe", True) or plan.get("safety_error"):
                raise typer.Exit(code=1)
            return
        console.print(f"  • Running Kernel: [bold green]{plan['running_kernel']}[/bold green] (Protected)")
        console.print(f"  • Kept Kernels: [green]{', '.join(plan['kept_kernels'])}[/green]")

        if plan.get("snapshot_recommended"):
            console.print(f"  • Snapshot Tool: [cyan]{plan['snapshot_tool'].capitalize()}[/cyan] detected (pre-cleanup snapshot available)")

        for w in plan.get("dkms_warnings", []):
            console.print(f"  • [yellow]DKMS Warning:[/yellow] {w}")

        if not plan.get("is_safe", True) or plan.get("safety_error"):
            err_msg = plan.get("safety_error") or "Plan rejected by safety guard."
            console.print(f"[bold red]Action aborted by safety guard:[/bold red] {err_msg}")
            raise typer.Exit(code=1)

        if not plan["packages_to_remove"]:
            console.print("[green]✓ System is clean. No obsolete kernels found.[/green]")
            return
        console.print(f"  • Obsolete Packages to Purge ({len(plan['packages_to_remove'])}): [red]{', '.join(plan['packages_to_remove'])}[/red]")
        console.print(f"  • Estimated Freed Disk Space: [bold green]{plan['formatted_freed']}[/bold green]")
        if dry_run:
            console.print("[bold yellow]Dry-run mode: No packages were purged.[/bold yellow]")
            return
        if not yes:
            if not Confirm.ask(f"Purge these {len(plan['packages_to_remove'])} obsolete kernel packages?"):
                console.print("[dim]Kernel cleanup cancelled.[/dim]")
                return
        started_kc = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with console.status("[bold red]Purging obsolete kernel packages...[/bold red]"):
            res = KernelCleaner.execute_cleanup(plan, dry_run=False)
        finished_kc = datetime.datetime.now(datetime.timezone.utc).isoformat()
        try:
            removable = plan.get("removable_kernels") or []
            est_bytes = int(plan.get("estimated_freed_bytes") or 0)
            orc.repo.record_kernel_clean(
                kernel_release=",".join(removable) if removable else "<unknown>",
                package_ids=list(plan.get("packages_to_remove") or []),
                estimated_freed_bytes=est_bytes,
                actual_freed_bytes=est_bytes if res.success else 0,
                snapshot_tool=plan.get("snapshot_tool"),
                status="success" if res.success else "failed",
                started_at=started_kc,
                finished_at=finished_kc,
                error_summary=res.error_summary,
            )
        except Exception as e:
            from ulum.utils.logging import logger
            logger.debug("Failed recording kernel cleanup audit row: %s", e)
        if res.success:
            console.print(f"[bold green]✓ Successfully cleaned old kernels. Freed ~{plan['formatted_freed']}.[/bold green]")
        else:
            console.print(f"[bold red]✗ Kernel purge failed:[/bold red] {res.error_summary or res.stderr}")
            raise typer.Exit(code=res.exit_code or 1)
        return

    candidates = orc.repo.get_cleanup_candidates(confidence="verified")
    if json_output:
        payload = {
            "candidates": candidates,
            "count": len(candidates),
            "total_estimated_bytes": sum(int(c.get("estimated_size") or 0) for c in candidates),
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        sys.stdout.flush()
        return
    if not candidates:
        console.print("[green]✓ No verified leftovers pending cleanup.[/green]")
        return

    console.print(f"[bold yellow]Found {len(candidates)} verified leftover candidate(s):[/bold yellow]")
    for c in candidates:
        console.print(f"  • [red]{c['path']}[/red] ({c['candidate_type']}) - {c['evidence']}")

    if not yes:
        if not Confirm.ask("Permanently delete these verified leftover directories?"):
            console.print("[dim]Cleanup cancelled.[/dim]")
            return

    from ulum.utils.fs import remove_cleanup_candidates
    remove_cleanup_candidates(
        candidates,
        orc.repo,
        on_deleted=lambda p: console.print(f"[green]✓ Deleted:[/green] {p}"),
        on_skipped=lambda p, reason: console.print(f"[yellow]Skipped {p}:[/yellow] {reason}"),
        on_error=lambda p, e: console.print(f"[red]Failed to delete {p}:[/red] {e}"),
    )

@app.command("dependencies")
def dependencies_cmd(identifier: str = typer.Argument(..., help="Package ID to inspect (e.g. apt:vlc)")):
    """Inspect native package dependencies and reverse dependencies."""
    orc = get_orchestrator()
    if ":" in identifier:
        src, pkg = identifier.split(":", 1)
    else:
        app_rec = orc.repo.get_application_by_id(identifier)
        src, pkg = (app_rec.source.value, app_rec.package_id) if app_rec else ("apt", identifier)

    adapter = orc.adapters.get(src)
    if not adapter or not adapter.is_available():
        console.print(f"[red]Error:[/red] Adapter for source '{src}' is not available.")
        raise typer.Exit(code=1)

    deps = adapter.get_dependencies(pkg)
    console.print(f"\n[bold cyan]Dependency Inspection for {src}:{pkg}[/bold cyan]")
    for dep_type, items in deps.items():
        console.print(f"[bold]{dep_type.capitalize()} ({len(items)}):[/bold]")
        if items:
            for item in items[:25]:
                console.print(f"  • {item}")
            if len(items) > 25:
                console.print(f"  [dim]... and {len(items) - 25} more[/dim]")
        else:
            console.print("  [dim]None reported[/dim]")
    console.print()

@app.command("history")
def history_cmd(limit: int = typer.Option(20, "--limit", "-l", help="Number of records to display")):
    """Show update history."""
    orc = get_orchestrator()
    hist = orc.repo.get_update_history(limit=limit)
    print_history_table(hist, kind="update")

@app.command("revert")
def revert_cmd(
    history_id: int = typer.Argument(..., help="Update history record ID to revert"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview revert command without executing"),
    yes: bool = typer.Option(False, "-y", "--yes", help="Skip confirmation prompt"),
):
    """Revert a previous Snap or Flatpak update by history ID."""
    if not yes and not dry_run:
        if not typer.confirm(f"Revert update history record #{history_id}?"):
            console.print("[dim]Revert cancelled by user.[/dim]")
            raise typer.Exit(0)

    orc = get_orchestrator()
    res = orc.revert_update(history_id, dry_run=dry_run)
    if res.stdout:
        console.print(res.stdout, markup=False)
    if not res.success:
        msg = rich_escape(str(res.error_summary or res.stderr or "Revert failed."))
        if res.exit_code == 0:
            console.print(f"[bold yellow]{msg}[/bold yellow]")
            raise typer.Exit(code=0)
        console.print(f"[bold red]✗ Revert failed:[/bold red] {msg}")
        raise typer.Exit(code=res.exit_code or 1)

@app.command("removal-history")
def removal_history_cmd(limit: int = typer.Option(20, "--limit", "-l", help="Number of records to display")):
    """Show uninstallation and cleanup history."""
    orc = get_orchestrator()
    hist = orc.repo.get_removal_history(limit=limit)
    print_history_table(hist, kind="removal")

def _build_repair_plan(repo: Repository, limit: int = 10) -> dict:
    """Inspect recent operation_history and system snapshot tools to build a read-only recovery plan."""
    history = repo.get_operation_history(limit=limit)
    snapshot_tool = KernelCleaner.detect_snapshot_tool()

    recorded_snapshots: list[str] = []
    recent_snaps: list[str] = []
    for row in history:
        snap_id = str(row.get("snapshot_id") or "").strip()
        if snap_id and snap_id not in recorded_snapshots:
            recorded_snapshots.append(snap_id)
        if row.get("source") == "snap":
            target = str(row.get("target_id") or "")
            pkg = target.split(":", 1)[1] if ":" in target else target
            if pkg and pkg != "<bulk>" and pkg not in recent_snaps:
                recent_snaps.append(pkg)

    recovery_commands: list[dict] = [
        {
            "label": "Configure interrupted dpkg packages",
            "command": "sudo dpkg --configure -a",
            "action": "dpkg-configure",
        },
        {
            "label": "Repair broken APT dependencies",
            "command": "sudo apt-get install -f -y",
            "action": "apt-fix-broken",
        },
    ]

    if recent_snaps:
        for pkg in recent_snaps[:5]:
            recovery_commands.append(
                {
                    "label": f"Revert Snap package ({pkg})",
                    "command": f"sudo snap revert {shlex.quote(pkg)}",
                    "action": "snap-revert",
                    "target": pkg,
                }
            )
    else:
        recovery_commands.append(
            {
                "label": "Revert a Snap package",
                "command": "sudo snap revert <package>",
                "action": "snap-revert",
            }
        )

    snapshot_guidance: Optional[str] = None
    if snapshot_tool == "timeshift":
        recovery_commands.append(
            {
                "label": "List Timeshift snapshots",
                "command": "sudo timeshift --list",
                "action": "snapshot-list",
            }
        )
        if recorded_snapshots:
            for snap_id in recorded_snapshots[:5]:
                recovery_commands.append(
                    {
                        "label": f"Restore Timeshift snapshot ({snap_id})",
                        "command": f"sudo timeshift --restore --snapshot {shlex.quote(snap_id)}",
                        "action": "snapshot-restore",
                        "snapshot_id": snap_id,
                    }
                )
        else:
            recovery_commands.append(
                {
                    "label": "Restore Timeshift snapshot",
                    "command": "sudo timeshift --restore --snapshot <SNAPSHOT_NAME>",
                    "action": "snapshot-restore",
                }
            )
    elif snapshot_tool == "snapper":
        recovery_commands.append(
            {
                "label": "List Snapper snapshots",
                "command": "sudo snapper list",
                "action": "snapshot-list",
            }
        )
        if recorded_snapshots:
            for snap_id in recorded_snapshots[:5]:
                recovery_commands.append(
                    {
                        "label": f"Rollback Snapper snapshot ({snap_id})",
                        "command": f"sudo snapper rollback {shlex.quote(snap_id)}",
                        "action": "snapshot-restore",
                        "snapshot_id": snap_id,
                    }
                )
        else:
            recovery_commands.append(
                {
                    "label": "Rollback Snapper snapshot",
                    "command": "sudo snapper rollback <SNAPSHOT_NUMBER>",
                    "action": "snapshot-restore",
                }
            )
    elif snapshot_tool == "btrfs":
        recovery_commands.append(
            {
                "label": "List Btrfs subvolume snapshots",
                "command": "sudo btrfs subvolume list /",
                "action": "snapshot-guidance",
            }
        )
        snapshot_guidance = "Btrfs detected: restore a pre-update subvolume snapshot manually from a live session or TTY."
    else:
        snapshot_guidance = (
            "No snapshot tool (Timeshift or Snapper) detected. "
            "Use dpkg/apt-get/snap revert commands above for package-level recovery, "
            "or install Timeshift/Snapper for full-system rollback snapshots."
        )

    return {
        "operation_history": history,
        "snapshot_tool": snapshot_tool,
        "recorded_snapshots": recorded_snapshots,
        "recent_snap_packages": recent_snaps,
        "recovery_commands": recovery_commands,
        "snapshot_guidance": snapshot_guidance,
    }


@app.command("repair")
def repair_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="Show last operation history and recovery commands without making changes"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm running allow-listed dpkg/apt repair commands without prompting"),
    json_output: bool = typer.Option(False, "--json", help="Output emergency recovery summary and commands as JSON"),
    limit: int = typer.Option(10, "--limit", "-l", help="Number of recent operation_history entries to inspect"),
):
    """Emergency TTY recovery summarizing recent operations and offering safe repair steps."""
    orc = get_orchestrator()
    plan = _build_repair_plan(orc.repo, limit=max(1, limit))

    if json_output and (dry_run or not yes):
        payload = dict(plan)
        payload["dry_run"] = dry_run
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        sys.stdout.flush()
        return

    if not json_output:
        console.print("[bold cyan]ULUM Emergency Recovery & Repair[/bold cyan]\n")
        history = plan["operation_history"]
        console.print("[bold]Recent Operation History:[/bold]")
        if not history:
            console.print("  [dim]No previous operations recorded in history.[/dim]")
        else:
            for row in history:
                ts = str(row.get("started_at") or "unknown")
                op_type = str(row.get("operation_type") or "op")
                target = str(row.get("target_id") or row.get("source") or "system")
                status = str(row.get("status") or "unknown")
                status_style = "green" if status == "success" else "red"
                line = f"  • [{status_style}]{status.upper()}[/{status_style}] {rich_escape(op_type)} {rich_escape(target)} [dim]({rich_escape(ts)})[/dim]"
                if row.get("snapshot_id"):
                    line += f" [cyan][snapshot: {rich_escape(str(row['snapshot_id']))}][/cyan]"
                if row.get("error_summary"):
                    line += f" — [red]{rich_escape(str(row['error_summary']))}[/red]"
                console.print(line)

        console.print("\n[bold]Recovery Commands:[/bold]")
        for item in plan["recovery_commands"]:
            console.print(f"  • {rich_escape(item['label'])}: [cyan]{rich_escape(item['command'])}[/cyan]")
        if plan["snapshot_guidance"]:
            console.print(f"\n[yellow]{rich_escape(plan['snapshot_guidance'])}[/yellow]")

    if dry_run:
        console.print("\n[bold yellow]Dry-run mode: No privileged repair commands were executed.[/bold yellow]")
        return

    from ulum.utils.process import command_exists, run_cmd

    executed_actions: list[dict] = []
    any_failed = False
    started = datetime.datetime.now(datetime.timezone.utc).isoformat()

    def _run_allowlisted_repair(label: str, cmd: list[str]) -> None:
        nonlocal any_failed
        def _record_exec_failure(exit_code: int, err_msg: str) -> None:
            nonlocal any_failed
            any_failed = True
            executed_actions.append(
                {
                    "label": label,
                    "command": " ".join(cmd),
                    "success": False,
                    "exit_code": exit_code,
                    "error": err_msg,
                }
            )
            if not json_output:
                console.print(f"[bold red]✗ Failed ({exit_code}):[/bold red] {rich_escape(err_msg)}")

        if not command_exists(cmd[0]):
            _record_exec_failure(127, f"Command '{cmd[0]}' not found on system.")
            return
        try:
            res = run_cmd(cmd, require_root=True, timeout=600)
        except PermissionError as exc:
            _record_exec_failure(126, str(exc) or "Permission denied.")
            return
        except subprocess.TimeoutExpired as exc:
            timeout_val = getattr(exc, "timeout", 600) or 600
            _record_exec_failure(124, f"Command timed out after {int(timeout_val)}s: {' '.join(cmd)}")
            return
        except OSError as exc:
            exit_code = 127 if isinstance(exc, FileNotFoundError) else (exc.errno or 1)
            _record_exec_failure(exit_code, str(exc) or "OS execution error.")
            return
        ok = (res.returncode == 0)
        err_msg = (res.stderr or res.stdout or "").strip() if not ok else None
        if not ok:
            any_failed = True
        executed_actions.append(
            {
                "label": label,
                "command": " ".join(cmd),
                "success": ok,
                "exit_code": res.returncode,
                "error": err_msg,
            }
        )
        if not json_output:
            if ok:
                console.print(f"[bold green]✓ Completed:[/bold green] {rich_escape(' '.join(cmd))}")
            else:
                console.print(f"[bold red]✗ Failed ({res.returncode}):[/bold red] {rich_escape(err_msg or 'unknown error')}")

    def _confirm_step(prompt_text: str) -> bool:
        try:
            return bool(Confirm.ask(prompt_text, default=False))
        except (EOFError, KeyboardInterrupt, typer.Abort):
            return False

    if yes or _confirm_step("Run 'dpkg --configure -a' to finish interrupted package configuration?"):
        _run_allowlisted_repair("dpkg-configure", ["dpkg", "--configure", "-a"])

    if yes or _confirm_step("Run 'apt-get install -f -y' to repair broken dependencies?"):
        _run_allowlisted_repair("apt-fix-broken", ["apt-get", "install", "-f", "-y"])

    if not yes and plan["recent_snap_packages"] and command_exists("snap"):
        for pkg in plan["recent_snap_packages"][:3]:
            if _confirm_step(f"Revert Snap package '{pkg}' via 'snap revert {pkg}'?"):
                _run_allowlisted_repair(f"snap-revert:{pkg}", ["snap", "revert", pkg])

    if executed_actions:
        finished = datetime.datetime.now(datetime.timezone.utc).isoformat()
        summary = ", ".join(a["label"] for a in executed_actions)
        errors = [a["error"] for a in executed_actions if a.get("error")]
        orc.repo.record_operation_history(
            operation_type="repair",
            target_id="system:repair",
            source="apt",
            status="failed" if any_failed else "success",
            exit_code=1 if any_failed else 0,
            approved_plan_summary=f"Emergency repair ({summary})",
            started_at=started,
            finished_at=finished,
            error_summary="; ".join(errors) if errors else None,
        )
    elif not json_output:
        console.print("[dim]No repair actions confirmed or executed.[/dim]")

    if json_output:
        payload = dict(plan)
        payload["dry_run"] = False
        payload["executed_actions"] = executed_actions
        payload["success"] = not any_failed
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        sys.stdout.flush()

    if any_failed:
        raise typer.Exit(code=1)


@app.command("doctor")
def doctor_cmd(
    fix: bool = typer.Option(False, "--fix", "-f", help="Attempt automatic repair of interrupted dpkg/apt locks and state"),
    fix_repos: bool = typer.Option(False, "--fix-repos", help="Scan for and disable broken or 404 APT repositories"),
    restore_repos: bool = typer.Option(False, "--restore-repos", help="Restore all disabled APT repositories from their safety backups"),
    json_output: bool = typer.Option(False, "--json", help="Output health diagnostic report in JSON format"),
):
    """Diagnose system compatibility, package managers, and database health."""
    from ulum.doctor.health import SystemDoctor

    report = SystemDoctor.run_all_checks()

    if json_output:
        sys.stdout.write(report.to_json() + "\n")
        sys.stdout.flush()
        if report.exit_code != 0:
            raise typer.Exit(code=report.exit_code)
        return

    console.print("[bold cyan]Running ULUM Health Diagnostics (8-Point Checklist)...[/bold cyan]\n")

    for i, check in enumerate(report.checks, 1):
        if check.status == "ok":
            icon = "[bold green]✓[/bold green]"
            style = "green"
        elif check.status == "warn":
            icon = "[bold yellow]![/bold yellow]"
            style = "yellow"
        else:
            icon = "[bold red]✗[/bold red]"
            style = "red"
        console.print(f"{icon} [bold]{i}. {check.title}:[/bold] [{style}]{check.message}[/{style}]")

    if restore_repos:
        console.print("\n[bold yellow]Restoring APT repository configurations from safety backups...[/bold yellow]")
        rest_res = AptRepoDoctor.restore_all_backups()
        if rest_res["restored_count"] == 0:
            console.print("[dim]No repository backup files found to restore.[/dim]")
        else:
            console.print(f"[bold green]✓ Restored {rest_res['restored_count']} repository source file(s):[/bold green]")
            for r in rest_res["restored_files"]:
                console.print(f"  • Restored [cyan]{Path(r['target']).name}[/cyan] from backup")

    if fix or fix_repos:
        if fix_repos:
            console.print("\n[bold yellow]Diagnosing APT repository health (detecting 404s/broken keys)...[/bold yellow]")
            repo_res = AptRepoDoctor.fix_all_broken(dry_run=False)
            if repo_res.get("disabled_entries"):
                try:
                    repo = get_orchestrator().repo
                    for d in repo_res["disabled_entries"]:
                        repo.record_repo_fix(
                            file_path=str(d.get("file", "")),
                            line_number=d.get("line_number"),
                            line_text=d.get("line_content"),
                            error=d.get("reason"),
                            backup_path=d.get("backup_path"),
                            status="disabled",
                        )
                except Exception as e:
                    from ulum.utils.logging import logger
                    logger.debug("Failed recording repo fix audit row: %s", e)
            if repo_res["found_count"] == 0:
                console.print("[green]✓ All APT repositories are healthy (no 404 errors detected).[/green]")
            else:
                console.print(f"[bold green]✓ Disabled {repo_res['disabled_count']} broken/404 repository entry(s):[/bold green]")
                for d in repo_res["disabled_entries"]:
                    console.print(f"  • Disabled in [cyan]{Path(d['file']).name}:{d['line_number']}[/cyan] ({d['reason']})")
                    if d.get("backup_path"):
                        console.print(f"    [dim]Safety backup created at: {d['backup_path']}[/dim]")

        if fix:
            console.print("\n[bold yellow]Attempting automated package manager recovery & stale lock repair...[/bold yellow]")
            fix_res = SystemDoctor.repair_stale_locks()
            if fix_res["removed_stale_locks"]:
                console.print(f"[bold green]✓ Removed {len(fix_res['removed_stale_locks'])} stale package lock(s).[/bold green]")
            if fix_res["dpkg_configured"]:
                console.print("[bold green]✓ Configured unconfigured packages (dpkg --configure -a).[/bold green]")
            if fix_res["apt_fixed"]:
                console.print("[bold green]✓ Repaired broken dependencies (apt-get install -f).[/bold green]")

    if report.overall_status == "healthy":
        console.print("\n[bold green]✓ All diagnostic checks passed (System Healthy).[/bold green]")
    elif report.overall_status == "degraded":
        console.print("\n[bold yellow]! Diagnostic check completed with warnings (System Degraded).[/bold yellow]")
    else:
        console.print(f"\n[bold red]✗ Diagnostic check failed ({len(report.failing_checks)} checks failed: {', '.join(report.failing_checks)}).[/bold red]")
        raise typer.Exit(code=1)


@app.command("repos")
def repos_cmd(
    json_output: bool = typer.Option(False, "--json", help="Output configured APT repositories and GPG keyring status as JSON"),
    disable_id: Optional[str] = typer.Option(None, "--disable", help="Disable a repository entry by its ID"),
    enable_id: Optional[str] = typer.Option(None, "--enable", help="Enable a repository entry by its ID"),
):
    """Inspect configured APT repositories (.list/.sources), GPG keyrings, and enable/disable entries."""
    if disable_id is not None and enable_id is not None:
        err_msg = "Cannot pass both --disable and --enable at the same time."
        if json_output:
            sys.stdout.write(json.dumps({"error": err_msg}, indent=2) + "\n")
            sys.stdout.flush()
        else:
            console.print(f"[red]Error:[/red] {err_msg}")
        raise typer.Exit(code=2)

    if disable_id is not None or enable_id is not None:
        is_enable = enable_id is not None
        target_id = enable_id if is_enable else disable_id
        action = "enable" if is_enable else "disable"
        ok, msg = (
            AptRepoDoctor.enable_repository(target_id)
            if is_enable
            else AptRepoDoctor.disable_repository(target_id)
        )
        if json_output:
            payload = {
                "success": bool(ok),
                "action": action,
                "id": target_id,
                "message": msg,
            }
            sys.stdout.write(json.dumps(payload, indent=2) + "\n")
            sys.stdout.flush()
        elif ok:
            console.print(f"[bold green]✓[/bold green] {rich_escape(msg)}")
        else:
            console.print(f"[red]Error:[/red] {rich_escape(msg)}")
        if not ok:
            raise typer.Exit(code=1)
        return

    from ulum.doctor import keyring as keyring_mod

    repos = AptRepoDoctor.list_repositories()
    keyring_summary: dict = {
        "deprecated_trusted_gpg": False,
        "expired_keys": [],
        "expired_count": 0,
        "expiring_soon_keys": [],
        "expiring_soon_count": 0,
    }
    try:
        extra_keyrings = keyring_mod.collect_signed_by_keyrings()
        kr_report = keyring_mod.inspect_keyrings(extra_keyrings=extra_keyrings)
        expired_keys = list(kr_report.get("expired_keys") or [])
        expiring_soon_keys = list(kr_report.get("expiring_soon_keys") or [])
        keyring_summary = {
            "deprecated_trusted_gpg": bool(kr_report.get("deprecated_trusted_gpg", False)),
            "expired_keys": expired_keys,
            "expired_count": len(expired_keys),
            "expiring_soon_keys": expiring_soon_keys,
            "expiring_soon_count": len(expiring_soon_keys),
        }
    except Exception as exc:
        keyring_summary["error"] = str(exc)

    if json_output:
        payload = {
            "repos": repos,
            "count": len(repos),
            "keyrings": keyring_summary,
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        sys.stdout.flush()
        return

    if not repos:
        console.print("[dim]No APT repositories found in /etc/apt.[/dim]")
    else:
        from rich.table import Table

        table = Table(title=f"APT Repositories ({len(repos)})")
        table.add_column("ID", style="magenta", no_wrap=True)
        table.add_column("Status", no_wrap=True)
        table.add_column("Source", style="dim")
        table.add_column("URI", style="cyan")
        table.add_column("Suites")
        table.add_column("Flags")

        for repo in repos:
            is_enabled = bool(repo.get("enabled", True))
            status_txt = "[green]enabled[/green]" if is_enabled else "[yellow]disabled[/yellow]"
            loc = f"{Path(str(repo.get('file') or '')).name}:{repo.get('line', '?')}"
            uris_txt = ", ".join(str(u) for u in (repo.get("uris") or [repo.get("uri") or ""]))
            suites_txt = " ".join(str(s) for s in (repo.get("suites") or []))
            flags: list[str] = []
            if repo.get("duplicate"):
                flags.append("[yellow]duplicate[/yellow]")
            if repo.get("codename_mismatch"):
                flags.append("[yellow]codename-mismatch[/yellow]")
            if repo.get("signed_by_inline"):
                flags.append("[dim]inline-key[/dim]")
            if isinstance(repo.get("last_failure"), dict) and repo["last_failure"].get("error"):
                flags.append("[red]failed[/red]")
            table.add_row(
                str(repo.get("id") or ""),
                status_txt,
                rich_escape(loc),
                rich_escape(uris_txt),
                rich_escape(suites_txt),
                ", ".join(flags) if flags else "[dim]ok[/dim]",
            )
        console.print(table)

    console.print("\n[bold]GPG Keyring Summary:[/bold]")
    if "error" in keyring_summary:
        console.print(f"  [yellow]! Could not inspect keyrings: {rich_escape(str(keyring_summary['error']))}[/yellow]")
    else:
        if keyring_summary["deprecated_trusted_gpg"]:
            console.print("  [yellow]! Deprecated /etc/apt/trusted.gpg keyring file exists.[/yellow]")
        for key in keyring_summary["expired_keys"]:
            console.print(
                f"  [red]✗ Expired key:[/red] {rich_escape(str(key.get('uid') or key.get('key_id') or 'Unknown'))} "
                f"({rich_escape(str(key.get('key_id', '')))}) in {rich_escape(str(key.get('keyring', '')))}"
            )
        for key in keyring_summary["expiring_soon_keys"]:
            days = key.get("days_remaining")
            days_txt = f"{days}d" if days is not None else "soon"
            console.print(
                f"  [yellow]! Expiring in {days_txt}:[/yellow] {rich_escape(str(key.get('uid') or key.get('key_id') or 'Unknown'))} "
                f"({rich_escape(str(key.get('key_id', '')))}) in {rich_escape(str(key.get('keyring', '')))}"
            )
        if (
            not keyring_summary["deprecated_trusted_gpg"]
            and not keyring_summary["expired_keys"]
            and not keyring_summary["expiring_soon_keys"]
        ):
            console.print("  [green]✓ All inspected GPG keyrings are valid.[/green]")

@app.command("background-run")
def background_run_cmd(
    json_output: bool = typer.Option(False, "--json", help="Output background run summary as structured JSON"),
):
    """Run one background update check cycle with pre-staging, quiet hours, and notifications."""
    from ulum.core.automation import run_background_cycle

    orc = get_orchestrator()
    summary = run_background_cycle(orc)
    if json_output:
        sys.stdout.write(json.dumps(summary, indent=2) + "\n")
        sys.stdout.flush()
        return

    status = summary.get("status", "unknown")
    total = int(summary.get("total_updates") or 0)
    sec = int(summary.get("security_updates") or 0)
    if status == "error":
        console.print(f"[bold red]✗ Background check reported errors:[/bold red] {'; '.join(summary.get('errors') or [])}")
    elif total > 0:
        sec_txt = f" ({sec} security)" if sec > 0 else ""
        console.print(f"[bold cyan]• {total} update(s) available{sec_txt}.[/bold cyan]")
    else:
        console.print("[bold green]✓ System is up to date.[/bold green]")
    if summary.get("prestaged"):
        console.print(f"  [dim]Pre-staged: {', '.join(summary['prestaged'])}[/dim]")
    if summary.get("reboot_required"):
        console.print("  [bold yellow]↻ Reboot required to apply pending system updates.[/bold yellow]")

@app.command("schedule")
def schedule_cmd(
    install: bool = typer.Option(False, "--install", "-i", help="Install background update notification timer via systemd"),
    uninstall: bool = typer.Option(False, "--uninstall", "-u", help="Remove background update notification timer"),
    status: bool = typer.Option(False, "--status", "-s", help="Check status of background update timer"),
):
    """Manage automated background update checks and desktop notifications."""
    import subprocess
    from ulum.core.automation import render_systemd_units

    systemd_user = get_user_home() / ".config" / "systemd" / "user"
    service_file = systemd_user / "ulum-check.service"
    timer_file = systemd_user / "ulum-check.timer"

    if uninstall:
        if timer_file.exists():
            subprocess.run(["systemctl", "--user", "disable", "--now", "ulum-check.timer"], capture_output=True)
            timer_file.unlink(missing_ok=True)
            service_file.unlink(missing_ok=True)
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
            console.print("[bold green]✓ Background update check timer removed.[/bold green]")
        else:
            console.print("[dim]No active timer was found.[/dim]")
        return

    if not install or status:
        res = subprocess.run(["systemctl", "--user", "is-active", "ulum-check.timer"], capture_output=True, text=True)
        is_active = res.stdout.strip() == "active"
        console.print(f"Background Update Timer: {'[green]Active (Running)[/green]' if is_active else '[yellow]Inactive[/yellow]'}")
        if not is_active:
            console.print("[dim]Run 'ulum schedule --install' to enable background update checks.[/dim]")
        return

    from ulum.utils.fs import atomic_write_text

    systemd_user.mkdir(parents=True, exist_ok=True)
    ulum_bin = shutil.which("ulum") or f"{get_user_home()}/.local/bin/ulum"
    cadence = load_config().automation.cadence
    service_content, timer_content = render_systemd_units(ulum_bin, cadence)
    atomic_write_text(service_file, service_content)
    atomic_write_text(timer_file, timer_content)
    reload_res = subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True)
    enable_res = subprocess.run(["systemctl", "--user", "enable", "--now", "ulum-check.timer"], capture_output=True, text=True)
    if reload_res.returncode != 0 or enable_res.returncode != 0:
        err = (enable_res.stderr or reload_res.stderr or "").strip()
        console.print(f"[bold yellow]! Timer unit files written, but activation failed:[/bold yellow] {err or 'systemctl --user unavailable'}")
        raise typer.Exit(code=1)
    console.print("[bold green]✓ Background update notification timer installed and activated.[/bold green]")
    console.print(f"ULUM will silently check ({cadence}) and display a desktop notification when updates arrive.")


_MANIFEST_FORMATS = ("json", "toml", "md", "csv")


def _load_manifest_file(file: Path) -> dict:
    import tomllib

    if not file.is_file():
        raise FileNotFoundError(f"Manifest file not found: {file}")
    if file.stat().st_size > _MAX_MANIFEST_FILE_BYTES:
        raise ValueError(
            f"Manifest file exceeds maximum allowed size ({_MAX_MANIFEST_FILE_BYTES // (1024 * 1024)} MB)."
        )
    raw = file.read_text(encoding="utf-8")
    if file.suffix.lower() == ".toml":
        parsed = tomllib.loads(raw)
    else:
        parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Manifest root must be a JSON/TOML object.")
    packages = parsed.get("packages")
    if packages is not None and not isinstance(packages, dict):
        raise ValueError("Manifest 'packages' section must be an object/table.")
    return parsed


def _validate_import_packages(
    missing_apt: list[str],
    missing_flatpak: list[dict],
    missing_snap: list[str],
) -> tuple[list[tuple[str, str, str]], list[str]]:
    from ulum.utils.helper import (
        _validate_apt_install_tokens,
        _validate_flatpak_install_pair,
        _validate_snap_install_name,
    )

    errors: list[str] = []
    if missing_apt:
        ok, err = _validate_apt_install_tokens(missing_apt)
        if not ok:
            errors.append(err)

    validated_flatpaks: list[tuple[str, str, str]] = []
    for item in missing_flatpak:
        pkg_id = str(item.get("package_id") or "").strip()
        scope = str(item.get("scope") or "system").strip().lower()
        remote = str(item.get("remote") or "flathub").strip()
        if scope not in ("system", "user"):
            errors.append(f"Invalid flatpak scope {scope!r} for {pkg_id!r}. Expected 'system' or 'user'.")
            continue
        ok, err = _validate_flatpak_install_pair([remote, pkg_id])
        if not ok:
            errors.append(err)
            continue
        validated_flatpaks.append((scope, remote, pkg_id))

    for snap_name in missing_snap:
        ok, err = _validate_snap_install_name([snap_name])
        if not ok:
            errors.append(err)

    return validated_flatpaks, errors


@app.command("export")
def export_cmd(
    fmt: str = typer.Option("json", "--format", "-f", help="Output format: json, toml, md, or csv"),
    include_doctor: bool = typer.Option(False, "--include-doctor", help="Include System Doctor health summary"),
    include_history: bool = typer.Option(False, "--include-history", help="Include update and removal history"),
    redact: bool = typer.Option(False, "--redact", help="Strip username, home directory path, hostname, and secrets"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Write manifest output to a file path"),
):
    """Export system configuration, installed packages, and optional audit data."""
    from ulum.core.manifest import build_manifest, format_manifest, redact_manifest
    from ulum.utils.fs import atomic_write_text

    normalized_fmt = fmt.strip().lower()
    if normalized_fmt not in _MANIFEST_FORMATS:
        allowed = ", ".join(_MANIFEST_FORMATS)
        console.print(
            f"[bold red]Error:[/bold red] Unsupported manifest format {rich_escape(fmt)!r}. Expected one of: {allowed}."
        )
        raise typer.Exit(code=2)

    orc = get_orchestrator()
    if not orc.repo.get_applications() and not orc.repo.get_setting("last_scan_at"):
        try:
            orc.scan_all()
        except Exception as exc:
            console.print(f"[yellow]! Warning: initial scan failed ({rich_escape(str(exc))}); manifest may be incomplete.[/yellow]")
    manifest = build_manifest(orc, include_doctor=include_doctor, include_history=include_history)
    if redact:
        host = manifest.get("host") or {}
        manifest = redact_manifest(
            manifest,
            username=str(host.get("username") or ""),
            home_dir=str(host.get("home_dir") or ""),
            hostname=str(host.get("hostname") or ""),
        )

    rendered = format_manifest(manifest, normalized_fmt)
    if output is not None:
        try:
            atomic_write_text(output, rendered)
        except OSError as exc:
            console.print(f"[bold red]Error writing manifest:[/bold red] {rich_escape(str(exc))}")
            raise typer.Exit(code=1)
        console.print(f"[bold green]✓ Manifest exported to[/bold green] {rich_escape(str(output))}")
        return

    sys.stdout.write(rendered)
    sys.stdout.flush()


@app.command("import")
def import_cmd(
    file: Path = typer.Argument(..., help="Path to a JSON or TOML manifest file"),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview missing packages without installing"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip interactive confirmation before installing"),
):
    """Compare a manifest against installed software and optionally install missing packages."""
    from ulum.core.manifest import diff_manifest
    from ulum.utils.process import run_cmd

    try:
        manifest = _load_manifest_file(file)
    except Exception as exc:
        console.print(f"[bold red]Error loading manifest:[/bold red] {rich_escape(str(exc))}")
        raise typer.Exit(code=1)

    orc = get_orchestrator()
    installed = orc.repo.get_applications()
    if not installed and not orc.repo.get_setting("last_scan_at"):
        try:
            orc.scan_all()
            installed = orc.repo.get_applications()
        except Exception as exc:
            console.print(f"[yellow]! Warning: inventory scan failed ({rich_escape(str(exc))}); diff may be incomplete.[/yellow]")

    manifest_os = manifest.get("os") if isinstance(manifest.get("os"), dict) else {}
    manifest_distro = str(manifest_os.get("distro_id") or "").strip().lower()
    host_distro = get_system_info().distro_id.strip().lower()
    if manifest_distro and host_distro and manifest_distro != host_distro:
        console.print(
            f"[bold yellow]⚠ Cross-distro manifest:[/bold yellow] exported on '{rich_escape(manifest_distro)}', "
            f"importing on '{rich_escape(host_distro)}'. Verify APT/DNF/Pacman package names before confirming."
        )

    diff = diff_manifest(manifest, installed)

    missing_apt = list(diff.get("apt") or [])
    missing_flatpak = list(diff.get("flatpak") or [])
    missing_snap = list(diff.get("snap") or [])
    missing_appimage = list(diff.get("appimage") or [])
    excluded = list(diff.get("excluded_packages") or [])

    validated_flatpaks, validation_errors = _validate_import_packages(
        missing_apt, missing_flatpak, missing_snap
    )
    if validation_errors:
        for err in validation_errors:
            console.print(f"[bold red]Invalid manifest package entry:[/bold red] {rich_escape(err)}")
        raise typer.Exit(code=2)

    if excluded:
        escaped_excl = ", ".join(rich_escape(str(pkg)) for pkg in excluded)
        console.print(f"[yellow]Excluded / held packages in manifest:[/yellow] {escaped_excl}")

    total_installable = len(missing_apt) + len(validated_flatpaks) + len(missing_snap)
    if total_installable == 0 and not missing_appimage:
        console.print("[bold green]✓ All packages from this manifest are already installed.[/bold green]")
        return

    if missing_apt:
        console.print(f"[bold cyan]Missing APT packages ({len(missing_apt)}):[/bold cyan]")
        console.print("  " + ", ".join(rich_escape(pkg) for pkg in missing_apt))
    if validated_flatpaks:
        console.print(f"[bold cyan]Missing Flatpak packages ({len(validated_flatpaks)}):[/bold cyan]")
        for scope, remote, pkg_id in validated_flatpaks:
            console.print(
                f"  • {rich_escape(pkg_id)} [dim](scope={rich_escape(scope)}, remote={rich_escape(remote)})[/dim]"
            )
    if missing_snap:
        console.print(f"[bold cyan]Missing Snap packages ({len(missing_snap)}):[/bold cyan]")
        console.print("  " + ", ".join(rich_escape(pkg) for pkg in missing_snap))
    if missing_appimage:
        console.print(
            f"[bold yellow]Missing AppImages ({len(missing_appimage)}, manual download required):[/bold yellow]"
        )
        for item in missing_appimage:
            name = rich_escape(str(item.get("display_name") or item.get("package_id") or "AppImage"))
            src_hint = str(item.get("source") or item.get("install_location") or "").strip()
            hint_txt = f" — {rich_escape(src_hint)}" if src_hint else ""
            console.print(f"  • {name}{hint_txt}")

    if dry_run:
        console.print("[bold yellow]Dry-run complete. No packages were installed.[/bold yellow]")
        return

    if total_installable == 0:
        console.print("[dim]No installable APT, Flatpak, or Snap packages missing. AppImages are informational only.[/dim]")
        return

    if not yes:
        if not typer.confirm(f"Install {total_installable} missing package(s) from {file.name}?"):
            console.print("[dim]Import cancelled by user.[/dim]")
            raise typer.Exit(code=0)

    def _run_install_step(label: str, cmd: list[str], *, require_root: bool, env: dict[str, str]) -> bool:
        try:
            res = run_cmd(cmd, require_root=require_root, env=env)
        except (OSError, PermissionError, subprocess.TimeoutExpired) as exc:
            console.print(f"[bold red]✗ {label} failed:[/bold red] {rich_escape(str(exc))}")
            return False
        if res.returncode == 0:
            console.print(f"[bold green]✓ Installed {label}.[/bold green]")
            return True
        detail = rich_escape((res.stderr or res.stdout or f"exit {res.returncode}").strip())
        console.print(f"[bold red]✗ {label} failed:[/bold red] {detail}")
        return False

    had_failure = False
    if missing_apt:
        ok = _run_install_step(
            f"{len(missing_apt)} APT package(s)",
            ["apt-get", "install", "-y"] + missing_apt,
            require_root=True,
            env={"DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C.UTF-8"},
        )
        had_failure = had_failure or not ok

    for scope, remote, pkg_id in validated_flatpaks:
        scope_flag = "--user" if scope == "user" else "--system"
        ok = _run_install_step(
            f"Flatpak: {rich_escape(pkg_id)} ({scope})",
            ["flatpak", "install", scope_flag, "-y", "--noninteractive", remote, pkg_id],
            require_root=(scope == "system"),
            env={"LC_ALL": "C.UTF-8"},
        )
        had_failure = had_failure or not ok

    for snap_name in missing_snap:
        ok = _run_install_step(
            f"Snap: {rich_escape(snap_name)}",
            ["snap", "install", snap_name],
            require_root=True,
            env={"LC_ALL": "C.UTF-8"},
        )
        had_failure = had_failure or not ok

    if had_failure:
        raise typer.Exit(code=1)

@app.command("changelog")
def changelog_cmd(
    package: str = typer.Argument(..., help="Qualified package ID (e.g. apt:firefox, flatpak:org.mozilla.firefox, snap:vlc)"),
    scope: Optional[str] = typer.Option(None, "--scope", help="Package scope for Flatpak (system or user)"),
):
    """Display changelog or release notes for a package."""
    orc = get_orchestrator()
    text = orc.get_changelog(package, scope=scope)
    console.print(text)

@app.command("hold")
def hold_cmd(
    add: Optional[str] = typer.Option(None, "--add", "-a", help="Add a package ID to ULUM exclusions (e.g. apt:firefox)"),
    remove: Optional[str] = typer.Option(None, "--remove", "-r", help="Remove a package ID from ULUM exclusions"),
    list_holds: bool = typer.Option(False, "--list", "-l", help="List held/excluded packages"),
    json_output: bool = typer.Option(False, "--json", help="Output holds as structured JSON"),
):
    """Manage ULUM update exclusions and view native APT holds."""
    orc = get_orchestrator()
    if add:
        try:
            norm = orc.add_exclusion(add)
        except ValueError as e:
            console.print(f"[bold red]Error:[/bold red] {e}")
            raise typer.Exit(code=1)
        console.print(f"[bold green]✓ Excluded from updates:[/bold green] [cyan]{norm}[/cyan]")
        if not list_holds and not json_output:
            return
    if remove:
        try:
            removed = orc.remove_exclusion(remove)
        except ValueError as e:
            console.print(f"[bold red]Error:[/bold red] {e}")
            raise typer.Exit(code=1)
        if removed:
            console.print(f"[bold green]✓ Removed exclusion:[/bold green] [cyan]{remove}[/cyan]")
        else:
            console.print(f"[yellow]Package '{remove}' was not in ULUM exclusions.[/yellow]")
        if not list_holds and not json_output:
            return

    exclusions = list(orc.config.excluded_packages)
    apt_holds = orc.get_apt_holds()
    if json_output:
        sys.stdout.write(
            json.dumps({"excluded_packages": exclusions, "apt_holds": apt_holds}, indent=2) + "\n"
        )
        sys.stdout.flush()
        return

    console.print("[bold cyan]ULUM Excluded Packages:[/bold cyan]")
    if exclusions:
        for pkg in exclusions:
            console.print(f"  • [yellow]{pkg}[/yellow]")
    else:
        console.print("  [dim]None configured (use 'ulum hold --add <id>').[/dim]")

    console.print("\n[bold cyan]Native APT Holds (apt-mark showhold):[/bold cyan]")
    if apt_holds:
        for pkg in apt_holds:
            console.print(f"  • [magenta]apt:{pkg}[/magenta]")
    else:
        console.print("  [dim]None.[/dim]")

@app.command("integrate")
def integrate_cmd(
    path: Optional[str] = typer.Argument(None, help="Path to AppImage file to integrate into desktop launcher"),
    all_appimages: bool = typer.Option(False, "--all", "-a", help="Scan and integrate all unintegrated AppImages"),
    remove: Optional[str] = typer.Option(None, "--remove", help="Remove an integrated desktop launcher entry"),
):
    """Integrate standalone AppImage applications into desktop start menu and launcher."""
    if remove:
        ok, msg = AppImageAdapter.unintegrate_appimage(remove)
        if ok:
            console.print(f"[bold green]✓ {msg}[/bold green]")
        else:
            console.print(f"[bold red]✗ {msg}[/bold red]")
            raise typer.Exit(code=1)
    elif path:
        p = Path(path)
        ok, msg, dfile = AppImageAdapter.integrate_appimage(p)
        if ok:
            if dfile:
                try:
                    get_orchestrator().repo.record_appimage_integration(
                        binary_path=str(p.resolve()),
                        desktop_path=str(dfile),
                        display_name=p.stem,
                        status="integrated",
                    )
                except Exception as e:
                    from ulum.utils.logging import logger
                    logger.debug("Failed recording AppImage integration audit row: %s", e)
            console.print(f"[bold green]✓ {msg}[/bold green] (Created: {dfile})")
        else:
            console.print(f"[bold red]✗ Integration failed:[/bold red] {msg}")
            raise typer.Exit(code=1)
    elif all_appimages:
        results = AppImageAdapter.integrate_all_unintegrated()
        if not results:
            console.print("[green]✓ No unintegrated AppImages found in ~/Downloads, ~/Applications, ~/.local/bin, or ~/bin.[/green]")
        else:
            integrated = [r for r in results if r.get("success") and r.get("desktop_file")]
            if integrated:
                try:
                    repo = get_orchestrator().repo
                    for r in integrated:
                        repo.record_appimage_integration(
                            binary_path=str(r["path"]),
                            desktop_path=str(r["desktop_file"]),
                            display_name=Path(str(r["name"])).stem,
                            status="integrated",
                        )
                except Exception as e:
                    from ulum.utils.logging import logger
                    logger.debug("Failed recording AppImage integrations audit rows: %s", e)
            console.print(f"[bold green]✓ Integrated {len(results)} AppImage(s):[/bold green]")
            for r in results:
                status = "[green]✓[/green]" if r["success"] else "[red]✗[/red]"
                console.print(f"  {status} {r['name']}: {r['message']}")
    else:
        unintegrated = AppImageAdapter.find_unintegrated_appimages()
        if not unintegrated:
            console.print("[green]✓ All detected AppImages are already integrated into desktop launcher.[/green]")
        else:
            console.print(f"[yellow]Found {len(unintegrated)} unintegrated AppImage(s):[/yellow]")
            for u in unintegrated:
                console.print(f"  • {u}")
            console.print("\nRun [bold]ulum integrate --all[/bold] to integrate all into your application menu.")

@app.command("self-update")
def self_update_cmd(
    check: bool = typer.Option(False, "--check", "-c", help="Only check for updates without installing"),
    rollback: bool = typer.Option(False, "--rollback", help="Roll back to the most recent archived .deb package"),
    channel: Optional[str] = typer.Option(None, "--channel", help="Release channel to check: stable or nightly"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation when installing update"),
):
    """Check for new ULUM releases on GitHub, apply updates, or roll back."""
    if rollback:
        archives = SelfUpdater.list_rollback_packages()
        if not archives:
            console.print("[yellow]No archived rollback .deb packages found.[/yellow]")
            raise typer.Exit(code=1)
        target_deb = archives[0]
        if not yes and not Confirm.ask(f"Roll back ULUM using {target_deb.name}?"):
            console.print("[dim]Rollback cancelled.[/dim]")
            return
        started_rb = datetime.datetime.now(datetime.timezone.utc).isoformat()
        res_rb = SelfUpdater.rollback_to_package(target_deb)
        finished_rb = datetime.datetime.now(datetime.timezone.utc).isoformat()
        try:
            get_orchestrator().repo.record_self_update(
                from_version=__version__,
                to_version=target_deb.stem,
                rollback_artefact_path=str(target_deb),
                status="rollback_success" if res_rb.success else "rollback_failed",
                started_at=started_rb,
                finished_at=finished_rb,
                error_summary=res_rb.error_summary,
            )
        except Exception as e:
            from ulum.utils.logging import logger
            logger.debug("Failed recording self-update rollback audit row: %s", e)
        if res_rb.success:
            console.print(f"[bold green]✓ Rolled back ULUM using {target_deb.name}.[/bold green]")
            return
        console.print(f"[bold red]✗ Rollback failed:[/bold red] {res_rb.error_summary or res_rb.stderr}")
        raise typer.Exit(code=res_rb.exit_code or 1)
    selected_channel = (channel or load_config().update_channel or "stable").strip().lower()
    if selected_channel not in ("stable", "nightly"):
        console.print(f"[bold red]Invalid channel:[/bold red] {selected_channel}. Expected 'stable' or 'nightly'.")
        raise typer.Exit(code=1)
    with console.status(f"[bold cyan]Checking GitHub ({selected_channel}) for ULUM updates...[/bold cyan]"):
        res = SelfUpdater.check_latest_release(channel=selected_channel)

    if not res.get("success"):
        console.print(f"[bold red]Could not check for updates:[/bold red] {res.get('error')}")
        raise typer.Exit(code=1)

    console.print(f"Current ULUM Version: [bold cyan]v{res['current_version']}[/bold cyan]")
    console.print(f"Latest Online Release: [bold green]{res['tag_name']}[/bold green]")

    if not res.get("update_available"):
        console.print("[bold green]✓ ULUM is up to date! You are on the latest release.[/bold green]")
        return

    console.print(f"\n[bold yellow]★ New Version Available: {res['tag_name']}[/bold yellow]")
    if res.get("deb_filename"):
        console.print(f"Package: [cyan]{res['deb_filename']}[/cyan]")
    if res.get("sha256"):
        console.print(f"Checksum SHA256: [cyan]{res['sha256']}[/cyan]")
    if res.get("release_url"):
        console.print(f"Release URL: {res['release_url']}")

    if check:
        return

    deb_url = res.get("download_url")
    if not deb_url:
        console.print("[yellow]No .deb package asset found for automated installation. Please visit the release URL.[/yellow]")
        return

    if not yes:
        if not Confirm.ask(f"Download and upgrade ULUM to {res['tag_name']} now?"):
            console.print("[dim]Update cancelled.[/dim]")
            return

    started_su = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with console.status(f"[bold green]Downloading, verifying, and installing ULUM {res['tag_name']}...[/bold green]"):
        install_res = SelfUpdater.apply_update(
            deb_url,
            expected_sha256=res.get("sha256"),
            require_sha256=True,
            signature_url=res.get("signature_url"),
        )
    finished_su = datetime.datetime.now(datetime.timezone.utc).isoformat()
    try:
        get_orchestrator().repo.record_self_update(
            from_version=str(res.get("current_version") or __version__),
            to_version=str(res.get("latest_version") or res.get("tag_name") or "").lstrip("v"),
            release_url=res.get("release_url"),
            download_sha256=res.get("sha256"),
            verified=bool(res.get("sha256")) and install_res.success,
            status="success" if install_res.success else "failed",
            started_at=started_su,
            finished_at=finished_su,
            error_summary=install_res.error_summary,
        )
    except Exception as e:
        from ulum.utils.logging import logger
        logger.debug("Failed recording self-update audit row: %s", e)

    if install_res.success:
        console.print(f"[bold green]✓ Successfully upgraded ULUM to {res['tag_name']}![/bold green]")
    else:
        console.print(f"[bold red]✗ Upgrade failed:[/bold red] {install_res.error_summary or install_res.stderr}")
        raise typer.Exit(code=install_res.exit_code or 1)
