"""Modular GTK4/Libadwaita view builders for MainWindow."""
from ulum.gui.views.doctor import build_doctor_view
from ulum.gui.views.history import build_history_view
from ulum.gui.views.home import build_home_view
from ulum.gui.views.installed import build_installed_view
from ulum.gui.views.leftovers import build_leftovers_view
from ulum.gui.views.settings import build_settings_view
from ulum.gui.views.updates import build_updates_view

__all__ = [
    "build_doctor_view",
    "build_history_view",
    "build_home_view",
    "build_installed_view",
    "build_leftovers_view",
    "build_settings_view",
    "build_updates_view",
]
