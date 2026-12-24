"""View 0: Home / Bento Dashboard builder."""
from typing import TYPE_CHECKING, List

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, Pango

from ulum.gui.widgets import _make_action_bar, _make_button

if TYPE_CHECKING:
    from ulum.gui.window import MainWindow


def build_home_view(win: "MainWindow") -> None:
    scroller = Gtk.ScrolledWindow()
    scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

    clamp = Adw.Clamp()
    clamp.set_maximum_size(960)
    clamp.set_margin_top(20)
    clamp.set_margin_bottom(24)
    clamp.set_margin_start(16)
    clamp.set_margin_end(16)

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)

    # Reboot Required Banner (shown when /var/run/reboot-required exists)
    win.reboot_banner = Adw.Banner(title="System reboot required to finish applying updates")
    win.reboot_banner.set_revealed(False)
    win.reboot_banner.set_button_label("Dismiss")
    win.reboot_banner.connect("button-clicked", lambda _b: win.reboot_banner.set_revealed(False))
    root.append(win.reboot_banner)

    # Hero Health Score Card
    hero_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    hero_card.add_css_class("card")
    hero_card.add_css_class("bento-card")

    hero_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    hero_meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    hero_meta.set_hexpand(True)

    eyebrow = Gtk.Label(label="SYSTEM HEALTH SCORE")
    eyebrow.add_css_class("caption")
    eyebrow.add_css_class("dim-label")
    eyebrow.set_xalign(0)
    hero_meta.append(eyebrow)

    win.lbl_home_freshness = Gtk.Label(label="Last check: Not yet")
    win.lbl_home_freshness.add_css_class("caption")
    win.lbl_home_freshness.add_css_class("dim-label")
    win.lbl_home_freshness.set_xalign(0)
    win.lbl_home_freshness.set_ellipsize(Pango.EllipsizeMode.END)
    hero_meta.append(win.lbl_home_freshness)
    hero_top.append(hero_meta)

    win.lbl_snapshot_badge = Gtk.Label(label="")
    win.lbl_snapshot_badge.add_css_class("sidebar-badge")
    win.lbl_snapshot_badge.set_valign(Gtk.Align.CENTER)
    win.lbl_snapshot_badge.set_visible(False)
    hero_top.append(win.lbl_snapshot_badge)
    hero_card.append(hero_top)

    win.preflight_chips_box = _make_action_bar()
    win.preflight_chips_box.set_visible(False)
    hero_card.append(win.preflight_chips_box)

    score_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    win.lbl_health_score = Gtk.Label(label="100")
    win.lbl_health_score.add_css_class("health-score-hero")
    score_row.append(win.lbl_health_score)

    denom = Gtk.Label(label="/ 100")
    denom.add_css_class("dim-label")
    denom.set_valign(Gtk.Align.END)
    denom.set_margin_bottom(6)
    score_row.append(denom)

    win.lbl_health_badge = Gtk.Label(label="Calculating...")
    win.lbl_health_badge.add_css_class("status-chip")
    win.lbl_health_badge.add_css_class("status-healthy")
    win.lbl_health_badge.set_valign(Gtk.Align.CENTER)
    score_row.append(win.lbl_health_badge)

    spacer = Gtk.Box()
    spacer.set_hexpand(True)
    score_row.append(spacer)

    hero_card.append(score_row)

    hero_actions = _make_action_bar()
    win.btn_home_check = _make_button("Check Updates", "view-refresh-symbolic")
    win.btn_home_check.connect("clicked", lambda _b: win.on_check_updates_clicked())
    hero_actions.append(win.btn_home_check)

    win.btn_home_update = _make_button(
        "Update All", "software-update-available-symbolic", suggested=True
    )
    win.btn_home_update.connect("clicked", lambda _b: win.on_update_all_clicked())
    hero_actions.append(win.btn_home_update)
    hero_card.append(hero_actions)

    win.level_health = Gtk.LevelBar()
    win.level_health.set_min_value(0)
    win.level_health.set_max_value(100)
    win.level_health.add_offset_value(Gtk.LEVEL_BAR_OFFSET_LOW, 60.0)
    win.level_health.add_offset_value(Gtk.LEVEL_BAR_OFFSET_HIGH, 85.0)
    win.level_health.set_value(100)
    hero_card.append(win.level_health)

    win.lbl_health_deductions = Gtk.Label(label="Checking local system health...")
    win.lbl_health_deductions.add_css_class("caption")
    win.lbl_health_deductions.add_css_class("dim-label")
    win.lbl_health_deductions.set_xalign(0)
    win.lbl_health_deductions.set_wrap(True)
    hero_card.append(win.lbl_health_deductions)

    win.deductions_box = _make_action_bar()
    win.deductions_box.set_visible(False)
    hero_card.append(win.deductions_box)

    # Interactive Urgency Metric Pills
    pills = Gtk.FlowBox()
    pills.set_selection_mode(Gtk.SelectionMode.NONE)
    pills.set_homogeneous(True)
    pills.set_column_spacing(8)
    pills.set_row_spacing(8)
    pills.set_max_children_per_line(4)
    pills.set_min_children_per_line(2)

    def _make_pill(text: str, css_class: str, target: str) -> Gtk.Button:
        btn = Gtk.Button(label=text)
        btn.add_css_class("metric-pill")
        btn.add_css_class(css_class)
        btn.connect("clicked", lambda _b: win._filter_updates_to(target))
        return btn

    win.btn_pill_sec = _make_pill("Security: 0", "pill-danger", "Security")
    win.btn_pill_crit = _make_pill("Critical: 0", "pill-warning", "Critical")
    win.btn_pill_feat = _make_pill("Feature: 0", "pill-info", "Feature")
    win.btn_pill_unk = _make_pill("Other: 0", "pill-neutral", "Unknown")
    for btn in (win.btn_pill_sec, win.btn_pill_crit, win.btn_pill_feat, win.btn_pill_unk):
        pills.append(btn)
    hero_card.append(pills)
    root.append(hero_card)

    # Balanced 2×2 Bento Grid (collapses to 1 column under max-width: 720sp)
    grid = Gtk.Grid()
    grid.set_column_homogeneous(True)
    grid.set_row_spacing(12)
    grid.set_column_spacing(12)
    grid.set_hexpand(True)
    win.home_grid = grid

    # Card: /boot & Kernels
    boot_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    boot_card.add_css_class("card")
    boot_card.add_css_class("bento-card")
    boot_card.set_hexpand(True)
    boot_card.set_valign(Gtk.Align.FILL)
    boot_hdr = Gtk.Label(label="/boot Partition & Kernels")
    boot_hdr.add_css_class("heading")
    boot_hdr.set_xalign(0)
    boot_hdr.set_wrap(True)
    boot_card.append(boot_hdr)

    win.lbl_boot_status = Gtk.Label(label="Inspecting kernels...")
    win.lbl_boot_status.set_xalign(0)
    win.lbl_boot_status.set_wrap(True)
    boot_card.append(win.lbl_boot_status)

    win.progress_boot = Gtk.ProgressBar()
    win.progress_boot.set_show_text(True)
    win.progress_boot.set_ellipsize(Pango.EllipsizeMode.END)
    win.progress_boot.set_text("Inspecting storage...")
    boot_card.append(win.progress_boot)

    boot_btns = _make_action_bar()
    win.btn_clean_kernels = _make_button("Clean Old Kernels", "edit-clear-symbolic")
    win.btn_clean_kernels.connect("clicked", lambda _b: win.on_clean_kernels_clicked())
    boot_btns.append(win.btn_clean_kernels)
    boot_card.append(boot_btns)

    # Card: Quick Actions (flat rows directly inside bento card, no nested .boxed-list)
    qa_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    qa_card.add_css_class("card")
    qa_card.add_css_class("bento-card")
    qa_card.set_hexpand(True)
    qa_card.set_valign(Gtk.Align.FILL)
    qa_hdr = Gtk.Label(label="Quick Actions")
    qa_hdr.add_css_class("heading")
    qa_hdr.set_xalign(0)
    qa_hdr.set_wrap(True)
    qa_card.append(qa_hdr)

    qa_list = Gtk.ListBox()
    qa_list.set_selection_mode(Gtk.SelectionMode.NONE)
    qa_list.set_show_separators(True)
    qa_list.add_css_class("flat-list")

    win.row_qa_sec = Adw.ActionRow(
        use_markup=False,
        title="Update Security Only",
        subtitle="Apply APT security fixes first",
    )
    win.row_qa_sec.set_activatable(True)
    win.row_qa_sec.add_prefix(Gtk.Image.new_from_icon_name("security-high-symbolic"))
    win.row_qa_sec.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
    win.row_qa_sec.connect("activated", lambda _r: win.on_update_security_only_clicked())
    qa_list.append(win.row_qa_sec)

    row_qa_repos = Adw.ActionRow(
        use_markup=False,
        title="Fix 404 Repos",
        subtitle="Comment out broken PPAs with backup",
    )
    row_qa_repos.set_activatable(True)
    row_qa_repos.add_prefix(Gtk.Image.new_from_icon_name("tools-check-symbolic"))
    row_qa_repos.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
    row_qa_repos.connect("activated", lambda _r: win.on_fix_repos_clicked())
    qa_list.append(row_qa_repos)

    row_qa_orphans = Adw.ActionRow()
    row_qa_orphans.set_use_markup(False)
    row_qa_orphans.set_title("Clean Orphans & Cache")
    row_qa_orphans.set_subtitle("Remove unused runtimes and old APT caches")
    row_qa_orphans.set_activatable(True)
    row_qa_orphans.add_prefix(Gtk.Image.new_from_icon_name("edit-clear-all-symbolic"))
    row_qa_orphans.add_suffix(Gtk.Image.new_from_icon_name("go-next-symbolic"))
    row_qa_orphans.connect("activated", lambda _r: win.on_clean_system_clicked())
    qa_list.append(row_qa_orphans)

    qa_card.append(qa_list)

    # Card: Repository Health
    repo_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    repo_card.add_css_class("card")
    repo_card.add_css_class("bento-card")
    repo_card.set_hexpand(True)
    repo_card.set_valign(Gtk.Align.FILL)
    repo_hdr = Gtk.Label(label="Repository Health")
    repo_hdr.add_css_class("heading")
    repo_hdr.set_xalign(0)
    repo_hdr.set_wrap(True)
    repo_card.append(repo_hdr)

    win.lbl_repo_status = Gtk.Label(label="Checking repository sources...")
    win.lbl_repo_status.set_xalign(0)
    win.lbl_repo_status.set_wrap(True)
    repo_card.append(win.lbl_repo_status)

    repo_btns = _make_action_bar()
    btn_open_doc = _make_button("Open Diagnostics", "dialog-information-symbolic")
    btn_open_doc.connect("clicked", lambda _b: win._select_view("doctor"))
    repo_btns.append(btn_open_doc)
    btn_restore = _make_button("Restore Backups", "edit-undo-symbolic")
    btn_restore.connect("clicked", lambda _b: win.on_restore_repos_clicked())
    repo_btns.append(btn_restore)
    repo_card.append(repo_btns)

    # Card: Residual Storage
    left_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    left_card.add_css_class("card")
    left_card.add_css_class("bento-card")
    left_card.set_hexpand(True)
    left_card.set_valign(Gtk.Align.FILL)
    left_hdr = Gtk.Label(label="Residual Storage & Leftovers")
    left_hdr.add_css_class("heading")
    left_hdr.set_xalign(0)
    left_hdr.set_wrap(True)
    left_card.append(left_hdr)

    win.lbl_leftover_status = Gtk.Label(label="Verified Leftovers: 0 B")
    win.lbl_leftover_status.set_xalign(0)
    win.lbl_leftover_status.set_wrap(True)
    left_card.append(win.lbl_leftover_status)

    left_btns = _make_action_bar()
    btn_rev_left = _make_button("Open Leftovers", "go-next-symbolic")
    btn_rev_left.connect("clicked", lambda _b: win._select_view("leftovers"))
    left_btns.append(btn_rev_left)
    btn_scan_left = _make_button("Scan Now", "system-search-symbolic")
    btn_scan_left.connect("clicked", lambda _b: win.on_scan_leftovers_clicked())
    left_btns.append(btn_scan_left)
    left_card.append(left_btns)

    win._home_cards = (boot_card, qa_card, repo_card, left_card)
    win._set_home_grid_columns(2)
    root.append(grid)

    # Recent Operations Group
    win.recent_ops_group = Adw.PreferencesGroup(title="Recent System Operations")
    btn_view_hist = Gtk.Button(label="View all")
    btn_view_hist.add_css_class("flat")
    btn_view_hist.connect("clicked", lambda _b: win._select_view("history"))
    win.recent_ops_group.set_header_suffix(btn_view_hist)
    win._recent_ops_rows: List[Adw.ActionRow] = []
    root.append(win.recent_ops_group)

    clamp.set_child(root)
    scroller.set_child(clamp)
    win.view_stack.add_named(scroller, "home")
