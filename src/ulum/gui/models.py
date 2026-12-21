"""GObject row models for GTK4 Gio.ListStore and Gtk.ColumnView."""
import gi

gi.require_version("GObject", "2.0")
from gi.repository import GObject


class UpdateItem(GObject.Object):
    """Row model for pending software updates."""

    __gtype_name__ = "UlumUpdateItem"

    def __init__(
        self,
        source: str,
        source_scope: str,
        package_id: str,
        qualified_id: str,
        urgency: str,
        current_version: str,
        available_version: str,
        download_size_bytes: int = 0,
        download_size_label: str = "-",
    ) -> None:
        super().__init__()
        self.source = source
        self.source_scope = source_scope
        self.package_id = package_id
        self.qualified_id = qualified_id
        self.urgency = urgency
        self.current_version = current_version
        self.available_version = available_version
        self.download_size_bytes = download_size_bytes
        self.download_size_label = download_size_label


class InstalledAppItem(GObject.Object):
    """Row model for installed applications."""

    __gtype_name__ = "UlumInstalledAppItem"

    def __init__(
        self,
        qualified_id: str,
        display_name: str,
        source: str,
        source_scope: str,
        installed_version: str,
    ) -> None:
        super().__init__()
        self.qualified_id = qualified_id
        self.display_name = display_name
        self.source = source
        self.source_scope = source_scope
        self.installed_version = installed_version


class LeftoverItem(GObject.Object):
    """Row model for residual cleanup candidates."""

    __gtype_name__ = "UlumLeftoverItem"

    def __init__(
        self,
        path: str,
        candidate_type: str,
        confidence: str,
        estimated_size_bytes: int,
        size_label: str,
        evidence: str,
    ) -> None:
        super().__init__()
        self.path = path
        self.candidate_type = candidate_type
        self.confidence = confidence
        self.estimated_size_bytes = estimated_size_bytes
        self.size_label = size_label
        self.evidence = evidence


class HistoryItem(GObject.Object):
    """Row model for operation, update, and removal history."""

    __gtype_name__ = "UlumHistoryItem"

    def __init__(
        self,
        row_id: str,
        kind: str,
        target: str,
        status: str,
        date: str,
    ) -> None:
        super().__init__()
        self.row_id = row_id
        self.kind = kind
        self.target = target
        self.status = status
        self.date = date
