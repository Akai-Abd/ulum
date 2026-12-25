"""Collapsible bottom Live Operation Drawer with streaming output and cancellation."""
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk, Pango

from ulum.utils.helper import parse_phase_marker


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


class OperationDrawer:
    """Encapsulates the non-blocking Gtk.Revealer drawer for streaming commands."""

    def __init__(self, on_cancel: Callable[[], None]) -> None:
        self.current_phase: Optional[str] = None
        self.revealer = Gtk.Revealer()
        self.revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.revealer.set_reveal_child(False)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_margin_start(12)
        outer.set_margin_end(12)
        outer.set_margin_bottom(12)
        outer.set_margin_top(4)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.add_css_class("op-drawer-card")
        card.set_margin_top(0)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_title = Gtk.Label(label="Idle")
        self.lbl_title.add_css_class("heading")
        self.lbl_title.set_xalign(0)
        self.lbl_title.set_hexpand(True)
        self.lbl_title.set_ellipsize(Pango.EllipsizeMode.END)
        top_row.append(self.lbl_title)

        self.btn_copy_log = Gtk.Button(label="Copy Log")
        self.btn_copy_log.set_tooltip_text("Copy log")
        self.btn_copy_log.update_property([Gtk.AccessibleProperty.LABEL], ["Copy log"])
        self.btn_copy_log.connect("clicked", lambda _b: self.copy_log())
        top_row.append(self.btn_copy_log)

        self.btn_cancel = Gtk.Button(label="Cancel")
        self.btn_cancel.add_css_class("destructive-action")
        self.btn_cancel.connect("clicked", lambda _b: on_cancel())
        top_row.append(self.btn_cancel)

        self.btn_close = Gtk.Button(label="Dismiss")
        self.btn_close.set_sensitive(False)
        self.btn_close.connect("clicked", lambda _b: self.revealer.set_reveal_child(False))
        top_row.append(self.btn_close)
        card.append(top_row)

        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(True)
        self.progress.set_ellipsize(Pango.EllipsizeMode.END)
        self.progress.set_text("Preparing...")
        card.append(self.progress)

        self.log_expander = Gtk.Expander(label="Live Output Log")
        self.log_expander.set_expanded(False)

        self.scroller = Gtk.ScrolledWindow()
        self.scroller.set_min_content_height(130)
        self.scroller.set_max_content_height(220)
        self.scroller.set_propagate_natural_height(True)

        self.log_buffer = Gtk.TextBuffer()
        self.log_view = Gtk.TextView(buffer=self.log_buffer)
        self.log_view.set_editable(False)
        self.log_view.set_monospace(True)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.scroller.set_child(self.log_view)
        self.log_expander.set_child(self.scroller)
        card.append(self.log_expander)

        outer.append(card)
        self.revealer.set_child(outer)

    def copy_log(self) -> bool:
        """Copy the buffered operation log text to the clipboard."""
        start_iter = self.log_buffer.get_start_iter()
        end_iter = self.log_buffer.get_end_iter()
        text = self.log_buffer.get_text(start_iter, end_iter, False)
        return _copy_text_to_clipboard(text)

    def _should_auto_scroll(self) -> bool:
        """Return True only when the log scroller is already near the bottom."""
        adj = self.scroller.get_vadjustment()
        if adj is None:
            return True
        return (adj.get_value() + adj.get_page_size()) >= (adj.get_upper() - 24)

    def start(self, title: str) -> None:
        self.current_phase = None
        self.log_buffer.set_text("")
        self.lbl_title.set_text(title)
        self.progress.remove_css_class("error")
        self.progress.set_text("Running...")
        self.progress.set_fraction(0.0)
        self.btn_cancel.set_sensitive(True)
        self.btn_cancel.add_css_class("destructive-action")
        self.btn_close.set_sensitive(False)
        self.revealer.set_reveal_child(True)

    def append_line(self, line: str) -> None:
        should_scroll = self._should_auto_scroll()
        end_iter = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end_iter, line + "\n")
        if should_scroll:
            self.log_view.scroll_to_iter(self.log_buffer.get_end_iter(), 0.0, False, 0.0, 1.0)
        marker = parse_phase_marker(line)
        if marker is not None:
            kind, src, code = marker
            label = src.upper()
            if kind == "phase":
                self.current_phase = src
                self.progress.set_text(f"Updating {label}...")
            elif code == 0:
                self.progress.set_text(f"{label} complete")
            else:
                self.progress.set_text(f"{label} failed (exit {code})")
            return
        stripped = line.strip()
        if stripped:
            short = stripped[:90] + ("…" if len(stripped) > 90 else "")
            self.progress.set_text(short)

    def set_cancelling(self) -> None:
        self.btn_cancel.set_sensitive(False)
        self.btn_cancel.remove_css_class("destructive-action")
        self.progress.set_text("Cancelling...")

    def finish(self, state: str, label: Optional[str] = None) -> None:
        """state is one of 'ok', 'cancelled', 'error'."""
        self.btn_cancel.set_sensitive(False)
        self.btn_cancel.remove_css_class("destructive-action")
        self.btn_close.set_sensitive(True)
        if state == "cancelled":
            self.progress.add_css_class("error")
            self.progress.set_fraction(0.0)
            self.progress.set_text(label or "Cancelled")
        elif state == "error":
            self.progress.add_css_class("error")
            self.progress.set_fraction(0.0)
            self.progress.set_text(label or "Failed")
        else:
            self.progress.remove_css_class("error")
            self.progress.set_fraction(1.0)
            self.progress.set_text(label or "Finished")
