"""Async Libadwaita 1.5 dialog helpers (no blocking dialog.run())."""
from typing import Callable, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from ulum.cli.display import format_bytes
from ulum.core.models import RemovalPlan


def show_info_dialog(parent: Gtk.Window, title: str, message: str) -> Adw.AlertDialog:
    dlg = Adw.AlertDialog(heading=title, body=message)
    dlg.add_response("ok", "OK")
    dlg.set_default_response("ok")
    dlg.set_close_response("ok")
    dlg.present(parent)
    return dlg


def show_error_dialog(parent: Gtk.Window, title: str, error: str) -> Adw.AlertDialog:
    dlg = Adw.AlertDialog(heading=title, body=error)
    dlg.add_response("ok", "Close")
    dlg.set_default_response("ok")
    dlg.set_close_response("ok")
    dlg.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE)
    dlg.present(parent)
    return dlg


def show_confirm_dialog(
    parent: Gtk.Window,
    title: str,
    message: str,
    confirm_label: str = "Confirm",
    destructive: bool = False,
    suggested: bool = False,
    on_confirm: Optional[Callable[[], None]] = None,
) -> Adw.AlertDialog:
    dlg = Adw.AlertDialog(heading=title, body=message)
    dlg.add_response("cancel", "Cancel")
    dlg.add_response("confirm", confirm_label)
    dlg.set_close_response("cancel")
    dlg.set_default_response("cancel" if destructive else "confirm")
    if destructive:
        dlg.set_response_appearance("confirm", Adw.ResponseAppearance.DESTRUCTIVE)
    elif suggested:
        dlg.set_response_appearance("confirm", Adw.ResponseAppearance.SUGGESTED)

    def _on_response(dialog: Adw.AlertDialog, result) -> None:
        try:
            choice = dialog.choose_finish(result)
        except Exception:
            return
        if choice == "confirm" and on_confirm:
            on_confirm()

    dlg.choose(parent, None, _on_response)
    return dlg


def show_removal_confirm_dialog(
    parent: Gtk.Window,
    plan: RemovalPlan,
    on_confirm: Callable[[], None],
) -> Adw.AlertDialog:
    """Presents an Adw.AlertDialog summarizing a RemovalPlan before execution."""
    mode_str = "Complete (Purge Config & Data)" if plan.complete else "Standard Uninstall"
    body = f"Mode: {mode_str}"
    dlg = Adw.AlertDialog(heading=f"Remove {plan.application.qualified_id}?", body=body)
    dlg.add_response("cancel", "Cancel")
    dlg.add_response("remove", "Proceed with Removal")
    dlg.set_close_response("cancel")
    dlg.set_default_response("cancel")
    dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

    extra = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    extra.set_margin_top(6)

    cmd_group = Adw.PreferencesGroup()
    cmd_row = Adw.ActionRow(
        use_markup=False,
        title="Native Command",
        subtitle=" ".join(plan.native_command),
    )
    cmd_row.add_css_class("monospace")
    cmd_group.add(cmd_row)
    extra.append(cmd_group)

    if plan.safety_warnings:
        warn_group = Adw.PreferencesGroup(title="Safety Warnings")
        for warning in plan.safety_warnings:
            w_row = Adw.ActionRow(use_markup=False, title=str(warning))
            w_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
            warn_group.add(w_row)
        extra.append(warn_group)

    if plan.cleanup_items:
        total_label = format_bytes(plan.estimated_freed_bytes)
        paths_group = Adw.PreferencesGroup(title=f"Residual Paths ({total_label})")
        scroller = Gtk.ScrolledWindow()
        scroller.set_min_content_height(100)
        scroller.set_max_content_height(180)
        scroller.set_propagate_natural_height(True)
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        for item in plan.cleanup_items:
            row = Adw.ActionRow(
                use_markup=False,
                title=str(item.path),
                subtitle=format_bytes(item.estimated_size_bytes),
            )
            listbox.append(row)
        scroller.set_child(listbox)
        paths_group.add(scroller)
        extra.append(paths_group)

    dlg.set_extra_child(extra)

    def _on_response(dialog: Adw.AlertDialog, result) -> None:
        try:
            choice = dialog.choose_finish(result)
        except Exception:
            return
        if choice == "remove":
            on_confirm()

    dlg.choose(parent, None, _on_response)
    return dlg


def show_dependencies_dialog(
    parent: Gtk.Window,
    qualified_id: str,
    deps: Optional[Dict[str, List[str]]],
) -> Adw.Dialog:
    """Shows native dependencies and reverse dependencies in an Adw.Dialog."""
    dlg = Adw.Dialog(title=f"Dependencies — {qualified_id}")
    dlg.set_content_width(480)
    dlg.set_content_height(420)

    toolbar_view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    toolbar_view.add_top_bar(header)

    page = Adw.PreferencesPage()
    if not deps:
        status = Adw.StatusPage(
            icon_name="package-x-generic-symbolic",
            title="No Dependencies Reported",
            description=f"{qualified_id} reported no dependencies or reverse dependencies.",
        )
        toolbar_view.set_content(status)
    else:
        for dtype, items in deps.items():
            group = Adw.PreferencesGroup(title=f"{dtype.capitalize()} ({len(items)})")
            if not items:
                empty_row = Adw.ActionRow(use_markup=False, title="None")
                group.add(empty_row)
            else:
                for entry in items[:40]:
                    row = Adw.ActionRow(use_markup=False, title=str(entry))
                    group.add(row)
                if len(items) > 40:
                    more_row = Adw.ActionRow(use_markup=False, title=f"… and {len(items) - 40} more")
                    group.add(more_row)
            page.add(group)
        toolbar_view.set_content(page)

    dlg.set_child(toolbar_view)
    dlg.present(parent)
    return dlg


def show_update_confirm_dialog(
    parent: Gtk.Window,
    heading: str,
    target_count: int,
    download_size_bytes: int = 0,
    is_large_download: bool = False,
    includes_kernel: bool = False,
    sample_packages: Optional[List[str]] = None,
    on_confirm: Optional[Callable[[], None]] = None,
) -> Adw.AlertDialog:
    """Pre-flight confirmation dialog summarizing update count, bandwidth, and reboot risk."""
    lines = [f"Ready to install {target_count} update(s)."]
    if download_size_bytes > 0:
        lines.append(f"Estimated download size: {format_bytes(download_size_bytes)}")
    if is_large_download:
        lines.append("⚠ Large download (> 1 GB). Use caution on metered connections.")
    if includes_kernel:
        lines.append("↻ Includes kernel/system packages — a reboot may be required afterward.")
    if sample_packages:
        preview = ", ".join(sample_packages[:6])
        if len(sample_packages) > 6:
            preview += f" (+{len(sample_packages) - 6} more)"
        lines.append(f"Packages: {preview}")

    return show_confirm_dialog(
        parent,
        title=heading,
        message="\n".join(lines),
        confirm_label="Install Updates",
        suggested=True,
        on_confirm=on_confirm,
    )
