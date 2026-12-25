"""Async Libadwaita 1.5 dialog helpers (no blocking dialog.run())."""
import re
from typing import Any, Callable, Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk

from ulum.cli.display import format_bytes
from ulum.core.models import RemovalPlan

_SECURITY_REF_RE = re.compile(r"\b(CVE-\d{4}-\d+|USN-\d+-\d+)\b", re.IGNORECASE)

_BADGE_ORDER: List[tuple[str, tuple[str, ...], re.Pattern[str]]] = [
    (
        "Kernel",
        (
            "linux-image",
            "linux-headers",
            "linux-modules",
            "linux-generic",
            "linux-firmware",
            "linux-base",
            "initramfs-tools",
            "dkms",
        ),
        re.compile(r"\b(?:kernel|vmlinuz|initramfs|drm/(?:i915|amdgpu)|syscall)\b", re.IGNORECASE),
    ),
    (
        "Mesa/GPU",
        (
            "mesa",
            "libgl",
            "libegl",
            "libgbm",
            "libvulkan",
            "vulkan-",
            "nvidia-",
            "libdrm",
            "xserver-xorg-video",
            "intel-media",
            "va-driver",
            "libva",
            "org.freedesktop.platform.gl",
            "org.freedesktop.platform.vaapi",
        ),
        re.compile(r"\b(?:mesa|vulkan|opengl|amdgpu|nvidia|gpu|graphics driver|shader)\b", re.IGNORECASE),
    ),
    (
        "Browser",
        (
            "firefox",
            "chromium",
            "google-chrome",
            "brave",
            "vivaldi",
            "edge",
            "epiphany",
            "libwebkit",
            "webkit2gtk",
            "org.mozilla.firefox",
            "org.chromium.chromium",
            "com.brave.browser",
            "com.google.chrome",
        ),
        re.compile(r"\b(?:firefox|chromium|browser|webkit|gecko)\b", re.IGNORECASE),
    ),
    (
        "ABI/Runtime",
        (
            "libc6",
            "glibc",
            "libstdc++",
            "libgcc",
            "libssl",
            "openssl",
            "libglib",
            "libgtk",
            "python3",
            "systemd",
            "zlib",
            "org.freedesktop.platform",
            "org.gnome.platform",
            "org.kde.platform",
            "core22",
            "core24",
        ),
        re.compile(r"\b(?:abi|soname|shared library|runtime|glibc|libc6)\b", re.IGNORECASE),
    ),
]


def extract_security_refs(changelog_text: str) -> List[Dict[str, str]]:
    """Extract deduplicated CVE/USN security advisory links in order of appearance."""
    if not changelog_text:
        return []
    seen: set[str] = set()
    refs: List[Dict[str, str]] = []
    for match in _SECURITY_REF_RE.finditer(changelog_text):
        ref_id = match.group(1).upper()
        if ref_id in seen:
            continue
        seen.add(ref_id)
        if ref_id.startswith("CVE-"):
            url = f"https://ubuntu.com/security/{ref_id}"
        else:
            url = f"https://ubuntu.com/security/notices/{ref_id}"
        refs.append({"id": ref_id, "url": url})
    return refs


def classify_change_badges(package_id: str, changelog_text: str = "") -> List[str]:
    """Classify package updates into ordered deduplicated 'What changed' badges."""
    raw_pkg = (package_id or "").lower()
    bare_pkg = raw_pkg.split(":", 1)[-1].split("//", 1)[0]
    text = changelog_text or ""
    badges: List[str] = []
    for label, pkg_tokens, text_re in _BADGE_ORDER:
        pkg_match = any(tok in raw_pkg or tok in bare_pkg for tok in pkg_tokens)
        if label == "Kernel" and bare_pkg.startswith("linux-"):
            pkg_match = True
        if label == "ABI/Runtime" and (".platform" in bare_pkg or bare_pkg.endswith(".platform")):
            pkg_match = True
        if pkg_match or (text and text_re.search(text)):
            badges.append(label)
    return badges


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


def _build_dependencies_content(
    qualified_id: str,
    deps: Optional[Dict[str, List[str]]],
) -> Gtk.Widget:
    if not deps:
        return Adw.StatusPage(
            icon_name="package-x-generic-symbolic",
            title="No Dependencies Reported",
            description=f"{qualified_id} reported no dependencies or reverse dependencies.",
        )
    page = Adw.PreferencesPage()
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
    return page


def _build_permissions_content(
    qualified_id: str,
    permissions: Dict[str, Any],
) -> Gtk.Widget:
    broad = list(permissions.get("broad") or [])
    sections = permissions.get("sections") or {}
    if not broad and not sections:
        return Adw.StatusPage(
            icon_name="security-low-symbolic",
            title="No Permissions Reported",
            description=f"{qualified_id} reported no sandbox permission overrides.",
        )

    page = Adw.PreferencesPage()
    if broad:
        broad_group = Adw.PreferencesGroup(title=f"Broad Grants ({len(broad)})")
        broad_group.set_description("Permissions granting wide host, network, or device access.")
        for grant in broad:
            row = Adw.ActionRow(
                use_markup=False,
                title=str(grant),
                subtitle="Broad sandbox access",
            )
            icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
            icon.add_css_class("cell-warning")
            row.add_prefix(icon)
            broad_group.add(row)
        page.add(broad_group)

    for sec_name, entries in sections.items():
        sec_group = Adw.PreferencesGroup()
        sec_group.set_title(str(sec_name))
        if isinstance(entries, dict) and entries:
            for key, val in entries.items():
                row = Adw.ActionRow(
                    use_markup=False,
                    title=str(key),
                    subtitle=str(val) if val else "(empty)",
                )
                _apply_monospace_subtitle(row)
                sec_group.add(row)
        else:
            sec_group.add(Adw.ActionRow(use_markup=False, title="None"))
        page.add(sec_group)

    return page


def show_dependencies_dialog(
    parent: Gtk.Window,
    qualified_id: str,
    deps: Optional[Dict[str, List[str]]],
    permissions: Optional[Dict[str, Any]] = None,
) -> Adw.Dialog:
    """Shows native dependencies (and Flatpak Permissions tab when supplied) in an Adw.Dialog."""
    has_perms_tab = permissions is not None
    title_prefix = "Dependencies & Permissions" if has_perms_tab else "Dependencies"
    dlg = Adw.Dialog(title=f"{title_prefix} — {qualified_id}")
    dlg.set_content_width(520 if has_perms_tab else 480)
    dlg.set_content_height(460 if has_perms_tab else 420)

    toolbar_view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    toolbar_view.add_top_bar(header)

    deps_widget = _build_dependencies_content(qualified_id, deps)
    if not has_perms_tab:
        toolbar_view.set_content(deps_widget)
    else:
        view_stack = Adw.ViewStack()
        deps_page = view_stack.add_titled(deps_widget, "dependencies", "Dependencies")
        deps_page.set_icon_name("package-x-generic-symbolic")

        perms_widget = _build_permissions_content(qualified_id, permissions)
        perms_page = view_stack.add_titled(perms_widget, "permissions", "Permissions")
        perms_page.set_icon_name("security-medium-symbolic")

        switcher = Adw.ViewSwitcher(stack=view_stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)
        toolbar_view.set_content(view_stack)

    dlg.set_child(toolbar_view)
    dlg.present(parent)
    return dlg


def _make_wrapping_flowbox() -> Gtk.FlowBox:
    fb = Gtk.FlowBox()
    fb.add_css_class("action-flowbox")
    fb.set_selection_mode(Gtk.SelectionMode.NONE)
    fb.set_homogeneous(False)
    fb.set_column_spacing(6)
    fb.set_row_spacing(6)
    fb.set_min_children_per_line(1)
    fb.set_max_children_per_line(10)
    return fb


def show_changelog_dialog(
    parent: Gtk.Window,
    qualified_id: str,
    changelog_text: str,
    package_id: str = "",
) -> Adw.Dialog:
    """Shows package changelog, 'What changed' badges, and clickable CVE/USN links."""
    text = changelog_text or "No changelog available."
    dlg = Adw.Dialog(title=f"Changelog — {qualified_id}")
    dlg.set_content_width(640)
    dlg.set_content_height(500)

    toolbar_view = Adw.ToolbarView()
    header = Adw.HeaderBar()
    header.pack_end(_make_copy_button(text, "Copy changelog"))
    toolbar_view.add_top_bar(header)

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    content.set_margin_top(12)
    content.set_margin_bottom(12)
    content.set_margin_start(12)
    content.set_margin_end(12)

    badges = classify_change_badges(package_id or qualified_id, text)
    if badges:
        badge_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_title = Gtk.Label(label="What changed:")
        lbl_title.set_use_markup(False)
        lbl_title.add_css_class("caption")
        lbl_title.add_css_class("dim-label")
        lbl_title.set_valign(Gtk.Align.CENTER)
        badge_row.append(lbl_title)

        badge_box = _make_wrapping_flowbox()
        badge_box.set_hexpand(True)
        for badge in badges:
            pill = Gtk.Label(label=badge)
            pill.set_use_markup(False)
            pill.add_css_class("deduction-chip")
            pill.add_css_class("pill-warning" if badge == "Kernel" else "pill-info")
            badge_box.append(pill)
        badge_row.append(badge_box)
        content.append(badge_row)

    refs = extract_security_refs(text)
    if refs:
        refs_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_refs = Gtk.Label(label="Security:")
        lbl_refs.set_use_markup(False)
        lbl_refs.add_css_class("caption")
        lbl_refs.add_css_class("dim-label")
        lbl_refs.set_valign(Gtk.Align.CENTER)
        refs_row.append(lbl_refs)

        links_box = _make_wrapping_flowbox()
        links_box.set_hexpand(True)
        for ref in refs[:24]:
            link_btn = Gtk.LinkButton.new_with_label(ref["url"], ref["id"])
            link_btn.set_tooltip_text(ref["url"])
            links_box.append(link_btn)
        if len(refs) > 24:
            more_lbl = Gtk.Label(label=f"+{len(refs) - 24} more")
            more_lbl.set_use_markup(False)
            more_lbl.add_css_class("dim-label")
            links_box.append(more_lbl)
        refs_row.append(links_box)
        content.append(refs_row)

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
