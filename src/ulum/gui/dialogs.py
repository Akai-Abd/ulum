"""Async Libadwaita 1.5 dialog helpers (no blocking dialog.run())."""
from typing import Callable, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk

from ulum.cli.display import format_bytes
from ulum.core.models import RemovalPlan


def _copy_text_to_clipboard(text: str) -> bool:
    """Safely copy text to the default clipboard, tolerating headless environments."""
    display = Gdk.Display.get_default()
    if display is None:
        return False
    try:
        clipboard = display.get_clipboard()
        if clipboard is None:
            return False
        clipboard.set(text)
        return True
    except Exception:
        return False


def _make_copy_button(text: str, tooltip: str) -> Gtk.Button:
    btn = Gtk.Button()
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    box.append(Gtk.Image.new_from_icon_name("edit-copy-symbolic"))
    box.append(Gtk.Label(label="Copy"))
    btn.set_child(box)
    btn.set_tooltip_text(tooltip)
    btn.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
    btn.connect("clicked", lambda _b: _copy_text_to_clipboard(text))
    return btn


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
    checkbox_label: Optional[str] = None,
    on_confirm_checked: Optional[Callable[[bool], None]] = None,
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

    chk: Optional[Gtk.CheckButton] = None
    if checkbox_label:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(6)
        chk = Gtk.CheckButton(label=checkbox_label)
        chk.set_active(False)
        box.append(chk)
        dlg.set_extra_child(box)
    dlg._option_check = chk  # type: ignore[attr-defined]

    def _on_response(dialog: Adw.AlertDialog, result) -> None:
        try:
            choice = dialog.choose_finish(result)
        except Exception:
            return
        if choice == "confirm":
            if on_confirm_checked is not None:
                on_confirm_checked(bool(chk.get_active()) if chk is not None else False)
            elif on_confirm is not None:
                on_confirm()

    dlg.choose(parent, None, _on_response)
    return dlg


def _apply_monospace_subtitle(row: Adw.ActionRow) -> None:
    """Applies the .monospace CSS class only to an Adw.ActionRow's subtitle label."""
    stack: List[Gtk.Widget] = [row]
    while stack:
        widget = stack.pop()
        if isinstance(widget, Gtk.Label) and widget.has_css_class("subtitle"):
            widget.add_css_class("monospace")
            return
        child = widget.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()


def show_removal_confirm_dialog(
    parent: Gtk.Window,
    plan: RemovalPlan,
    on_confirm: Optional[Callable[[], None]] = None,
    on_confirm_plan: Optional[Callable[[RemovalPlan], None]] = None,
) -> Adw.AlertDialog:
    """Presents an Adw.AlertDialog summarizing a RemovalPlan with interactive cleanup selection."""
    mode_str = "Complete (Purge Config & Data)" if plan.complete else "Standard Uninstall"
    body_lines = [f"Mode: {mode_str}"]
    pkg_freed = int(getattr(plan, "freed_package_bytes", 0) or 0)
    if pkg_freed > 0:
        body_lines.append(f"Package disk space freed: ~{format_bytes(pkg_freed)}")
    if getattr(plan, "permission_reset_id", None):
        body_lines.append(f"Also resets Flatpak permissions for {plan.permission_reset_id}")
    dlg = Adw.AlertDialog(heading=f"Remove {plan.application.qualified_id}?", body="\n".join(body_lines))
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
    _apply_monospace_subtitle(cmd_row)
    cmd_group.add(cmd_row)
    extra.append(cmd_group)

    if len(plan.packages_to_remove) > 1:
        pkgs_group = Adw.PreferencesGroup(
            title=f"Packages to Remove ({len(plan.packages_to_remove)})"
        )
        preview = ", ".join(plan.packages_to_remove[:12])
        if len(plan.packages_to_remove) > 12:
            preview += f" (+{len(plan.packages_to_remove) - 12} more)"
        p_row = Adw.ActionRow(use_markup=False, title="Packages", subtitle=preview)
        _apply_monospace_subtitle(p_row)
        pkgs_group.add(p_row)
        extra.append(pkgs_group)

    chk_autoremove: Optional[Gtk.CheckButton] = None
    if plan.dependencies_to_remove:
        orphans_group = Adw.PreferencesGroup(
            title=f"Orphaned Dependencies ({len(plan.dependencies_to_remove)})"
        )
        preview = ", ".join(plan.dependencies_to_remove[:12])
        if len(plan.dependencies_to_remove) > 12:
            preview += f" (+{len(plan.dependencies_to_remove) - 12} more)"
        o_row = Adw.ActionRow(use_markup=False, title=preview)
        orphans_group.add(o_row)
        if plan.application.source.value == "apt":
            chk_autoremove = Gtk.CheckButton()
            chk_autoremove.set_active(bool(getattr(plan, "autoremove_orphans", False)))
            chk_autoremove.set_valign(Gtk.Align.CENTER)
            auto_row = Adw.ActionRow(
                use_markup=False,
                title="Also autoremove orphaned dependencies",
            )
            auto_row.add_prefix(chk_autoremove)
            auto_row.set_activatable_widget(chk_autoremove)
            orphans_group.add(auto_row)
        extra.append(orphans_group)

    if plan.safety_warnings:
        warn_group = Adw.PreferencesGroup(title="Safety Warnings")
        for warning in plan.safety_warnings:
            w_row = Adw.ActionRow(use_markup=False, title=str(warning))
            w_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
            warn_group.add(w_row)
        extra.append(warn_group)

    item_checks: List[tuple[object, Gtk.CheckButton]] = []
    if plan.cleanup_items:
        total_label = format_bytes(plan.estimated_freed_bytes)
        paths_group = Adw.PreferencesGroup(
            title=f"Residual Paths to Remove (Total est. freed: {total_label})"
        )
        paths_group.set_description("Uncheck any folder you want to keep.")
        scroller = Gtk.ScrolledWindow()
        scroller.set_min_content_height(100)
        scroller.set_max_content_height(180)
        scroller.set_propagate_natural_height(True)
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")

        def _update_total_label(*_args) -> None:
            selected_bytes = pkg_freed + sum(
                int(getattr(it, "estimated_size_bytes", 0) or 0)
                for it, chk in item_checks
                if chk.get_active()
            )
            paths_group.set_title(
                f"Residual Paths to Remove (Total est. freed: {format_bytes(selected_bytes)})"
            )

        for item in plan.cleanup_items:
            row = Adw.ActionRow(
                use_markup=False,
                title=str(item.path),
                subtitle=f"{item.candidate_type} · {format_bytes(item.estimated_size_bytes)}",
            )
            chk = Gtk.CheckButton()
            chk.set_active(True)
            chk.set_valign(Gtk.Align.CENTER)
            chk.connect("toggled", _update_total_label)
            row.add_prefix(chk)
            row.set_activatable_widget(chk)
            listbox.append(row)
            item_checks.append((item, chk))
        scroller.set_child(listbox)
        paths_group.add(scroller)
        extra.append(paths_group)

    dlg.set_extra_child(extra)
    # Expose controls cleanly for inspection/tests
    dlg._cleanup_checks = item_checks  # type: ignore[attr-defined]
    dlg._autoremove_check = chk_autoremove  # type: ignore[attr-defined]

    def _on_response(dialog: Adw.AlertDialog, result) -> None:
        try:
            choice = dialog.choose_finish(result)
        except Exception:
            return
        if choice == "remove":
            if on_confirm_plan is not None:
                from dataclasses import replace
                selected_items = []
                for it, chk in item_checks:
                    if chk.get_active():
                        it.approved = True
                        selected_items.append(it)
                selected_bytes = pkg_freed + sum(
                    int(getattr(it, "estimated_size_bytes", 0) or 0) for it in selected_items
                )
                updated_plan = replace(
                    plan,
                    cleanup_items=selected_items,
                    estimated_freed_bytes=selected_bytes,
                    autoremove_orphans=(
                        bool(chk_autoremove.get_active()) if chk_autoremove is not None else False
                    ),
                )
                on_confirm_plan(updated_plan)
            elif on_confirm is not None:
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


def show_changelog_dialog(
    parent: Gtk.Window,
    qualified_id: str,
    changelog_text: str,
) -> Adw.Dialog:
    """Shows package changelog or release notes in a scrollable monospace Adw.Dialog."""
    text = changelog_text or "No changelog available."
    dlg = Adw.Dialog(title=f"Changelog — {qualified_id}")
    dlg.set_content_width(640)
    dlg.set_content_height(480)

    toolbar_view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    header.pack_end(_make_copy_button(text, "Copy changelog"))
    toolbar_view.add_top_bar(header)

    scroller = Gtk.ScrolledWindow()
    scroller.set_vexpand(True)
    scroller.set_hexpand(True)
    scroller.set_margin_top(12)
    scroller.set_margin_bottom(12)
    scroller.set_margin_start(12)
    scroller.set_margin_end(12)

    tv = Gtk.TextView()
    tv.set_editable(False)
    tv.set_cursor_visible(False)
    tv.set_monospace(True)
    tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    tv.set_top_margin(8)
    tv.set_bottom_margin(8)
    tv.set_left_margin(8)
    tv.set_right_margin(8)
    tv.get_buffer().set_text(text)
    scroller.set_child(tv)

    toolbar_view.set_content(scroller)
    dlg.set_child(toolbar_view)
    dlg.present(parent)
    return dlg


def show_history_error_dialog(
    parent: Gtk.Window,
    heading: str,
    details: str,
    subtitle: str = "",
) -> Adw.Dialog:
    """Shows recorded error details for a failed history entry with plain-text monospace output."""
    text = details or "No error details were recorded for this operation."
    dlg = Adw.Dialog(title=heading)
    dlg.set_content_width(580)
    dlg.set_content_height(360)

    toolbar_view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    header.pack_end(_make_copy_button(text, "Copy error details"))
    toolbar_view.add_top_bar(header)

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    content.set_margin_top(12)
    content.set_margin_bottom(12)
    content.set_margin_start(12)
    content.set_margin_end(12)

    if subtitle:
        lbl = Gtk.Label(label=subtitle)
        lbl.set_use_markup(False)
        lbl.set_xalign(0)
        lbl.set_wrap(True)
        lbl.add_css_class("dim-label")
        content.append(lbl)

    scroller = Gtk.ScrolledWindow()
    scroller.set_vexpand(True)
    scroller.set_hexpand(True)
    scroller.add_css_class("card")

    tv = Gtk.TextView()
    tv.set_editable(False)
    tv.set_cursor_visible(False)
    tv.set_monospace(True)
    tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    tv.set_top_margin(8)
    tv.set_bottom_margin(8)
    tv.set_left_margin(8)
    tv.set_right_margin(8)
    tv.get_buffer().set_text(text)
    scroller.set_child(tv)

    content.append(scroller)
    toolbar_view.set_content(content)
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
    snapshot_tool: Optional[str] = None,
    on_confirm_options: Optional[Callable[[bool], None]] = None,
    preflight_warnings: Optional[List[str]] = None,
) -> Adw.AlertDialog:
    """Pre-flight confirmation dialog summarizing update count, bandwidth, snapshot option, and reboot risk."""
    lines = [f"Ready to install {target_count} update(s)."]
    if download_size_bytes > 0:
        lines.append(f"Estimated download size: {format_bytes(download_size_bytes)}")
    warnings_list = [str(w).strip() for w in (preflight_warnings or []) if str(w).strip()]
    if is_large_download and not any("large download" in w.lower() for w in warnings_list):
        lines.append("⚠ Large download (> 1 GB). Use caution on metered connections.")
    if includes_kernel:
        lines.append("↻ Includes kernel/system packages — a reboot may be required afterward.")
    for warning in warnings_list:
        lines.append(f"⚠ {warning}")
    if sample_packages:
        preview = ", ".join(sample_packages[:6])
        if len(sample_packages) > 6:
            preview += f" (+{len(sample_packages) - 6} more)"
        lines.append(f"Packages: {preview}")

    checkbox_label = (
        f"Create {snapshot_tool.capitalize()} snapshot before updating"
        if snapshot_tool in ("timeshift", "snapper")
        else None
    )
    return show_confirm_dialog(
        parent,
        title=heading,
        message="\n".join(lines),
        confirm_label="Install Updates",
        suggested=True,
        on_confirm=on_confirm,
        checkbox_label=checkbox_label,
        on_confirm_checked=on_confirm_options,
    )
