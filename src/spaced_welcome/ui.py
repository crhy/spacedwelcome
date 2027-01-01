# SPDX-License-Identifier: GPL-3.0-or-later
"""GTK 3 first-run interface for Spaced Welcome."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import signal
import sys
import threading
from typing import Any

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from .about import COMMUNITY_LINKS, HELP_URL, HOMEPAGE_LABEL, HOMEPAGE_URL, display_version
from .catalog import App, CatalogError, load_catalog
from .help import BAZAAR_APP_ID, GUIDES, SUGGESTIONS, AppSuggestion, bazaar_command
from .progress import ProgressModel
from .network import OFFLINE_MESSAGE, is_online, network_settings_command
from .session import REBOOT_MESSAGE, is_live_session

# spaced-welcome-install exits with this code when there is no internet.
OFFLINE_EXIT = 3


# Every colour comes from the desktop theme: text only on the surface it belongs to.
CSS = b"""
@define-color welcome_card mix(@theme_bg_color, @theme_fg_color, 0.06);
@define-color welcome_line mix(@theme_bg_color, @theme_fg_color, 0.25);
@define-color welcome_quiet mix(@theme_fg_color, @theme_bg_color, 0.15);
window.spaced-welcome, window.spaced-welcome .app-surface {
  background-color: @theme_bg_color;
  color: @theme_fg_color;
}
.hero-title { font-size: 28px; font-weight: 700; color: @theme_fg_color; }
.hero-subtitle { font-size: 14px; color: @welcome_quiet; }
.choice-card {
  background-image: none;
  background-color: @welcome_card;
  border: 1px solid @welcome_line;
  border-radius: 10px;
  padding: 13px 16px;
  color: @theme_fg_color;
  box-shadow: none;
}
.choice-card:hover {
  background-color: mix(@theme_bg_color, @theme_fg_color, 0.11);
  border-color: @theme_selected_bg_color;
}
.choice-card:active { background-color: mix(@theme_bg_color, @theme_fg_color, 0.16); }
.choice-card.recommended-choice {
  background-color: mix(@theme_bg_color, @theme_selected_bg_color, 0.14);
  border: 2px solid @theme_selected_bg_color;
}
.choice-card.recommended-choice:hover {
  background-color: mix(@theme_bg_color, @theme_selected_bg_color, 0.22);
}
.choice-title { font-size: 16px; font-weight: 700; color: @theme_fg_color; }
.choice-detail { font-size: 11px; color: @welcome_quiet; }
.choice-icon { color: @theme_fg_color; }
.app-list { background-color: @theme_base_color; }
.app-row { padding: 8px 10px; border-bottom: 1px solid alpha(@theme_text_color, 0.15); }
.app-name { font-weight: 700; color: @theme_text_color; }
.app-detail, .app-status {
  font-size: 11px;
  color: mix(@theme_text_color, @theme_base_color, 0.15);
}
.source-label { color: @theme_text_color; }
.app-install { padding: 2px 12px; }
.status { font-size: 12px; color: @welcome_quiet; }
.warning { font-size: 15px; font-weight: 700; color: mix(#d9574f, @theme_fg_color, 0.35); }
.help-row {
  background-color: @welcome_card;
  border: 1px solid @welcome_line;
  border-radius: 8px;
  padding: 10px 12px;
}
.help-goal { font-size: 14px; font-weight: 700; color: @theme_fg_color; }
textview, textview text { background-color: @theme_base_color; color: @theme_text_color; }
"""

WARNING_TEXT = (
    "IF YOU CLOSE THIS APP WITHOUT INSTALLING ANYTHING:\n"
    "YOU WILL NOT HAVE A BROWSER OR BE ABLE TO PLAY MEDIA FILES."
)


# Spaced Linux points web links at Brave, which is offered here rather than
# preinstalled. Until a browser is installed, links would otherwise open in a
# text editor.
BROWSER_KEY = "brave"


class AppRow(Gtk.Box):
    def __init__(self, app: App, on_install):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.app = app
        self.get_style_context().add_class("app-row")

        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        name = Gtk.Label(label=app.name, xalign=0)
        name.get_style_context().add_class("app-name")
        detail = Gtk.Label(label=app.description, xalign=0)
        detail.set_ellipsize(3)
        detail.get_style_context().add_class("app-detail")
        labels.pack_start(name, False, False, 0)
        labels.pack_start(detail, False, False, 0)
        self.pack_start(labels, True, True, 0)

        source = Gtk.Label(label=app.source_label)
        source.get_style_context().add_class("source-label")
        source.set_width_chars(8)
        self.pack_start(source, False, False, 0)

        self.status = Gtk.Label(label="Ready", xalign=0)
        self.status.set_width_chars(34)
        self.status.set_line_wrap(True)
        self.status.get_style_context().add_class("app-status")
        self.pack_start(self.status, False, False, 0)

        self.install_button = Gtk.Button(label="Install")
        self.install_button.set_tooltip_text(f"Install only {app.name}")
        self.install_button.set_valign(Gtk.Align.CENTER)
        self.install_button.get_style_context().add_class("app-install")
        self.install_button.connect("clicked", lambda _button: on_install(app.key))
        self.pack_start(self.install_button, False, False, 0)

    def set_installed(self, installed: bool) -> None:
        self.installed = installed
        self.install_button.set_label("Open" if installed else "Install")
        self.install_button.set_tooltip_text(
            f"Open {self.app.name}" if installed else f"Install only {self.app.name}"
        )


class WelcomeWindow(Gtk.Window):
    def __init__(self):
        super().__init__(title="Welcome to Spaced Linux")
        self.set_name("spaced-welcome")
        self.get_style_context().add_class("spaced-welcome")
        self.set_default_size(900, 720)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_border_width(0)
        self.catalog = load_catalog()
        self.model = ProgressModel()
        self.rows: dict[str, AppRow] = {}
        self.install_process: subprocess.Popen[str] | None = None
        self.running = False
        self.pending_bazaar: tuple[AppSuggestion | None] | None = None
        self.pending_link: str | None = None
        self.pending_confirm: tuple[AppSuggestion] | None = None
        self.help_buttons: dict[str, Gtk.Button] = {}
        self.help_suggestions: dict[str, AppSuggestion] = {}

        # Installed builds find these through hicolor normally. Add the source
        # tree while developing so screenshots and tests resolve the same art.
        source_icons = Path(__file__).resolve().parents[2] / "data/icons"
        if source_icons.is_dir():
            Gtk.IconTheme.get_default().append_search_path(str(source_icons))

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            self.get_screen(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        surface = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        surface.get_style_context().add_class("app-surface")
        surface.set_border_width(28)
        self.add(surface)

        if not self._warning_hidden():
            warning = Gtk.Label(label=WARNING_TEXT, xalign=0.5)
            warning.set_line_wrap(True)
            warning.get_style_context().add_class("warning")
            warning.set_margin_bottom(10)
            surface.pack_start(warning, False, False, 0)

        title = Gtk.Label(label="Welcome to Spaced Linux")
        title.get_style_context().add_class("hero-title")
        surface.pack_start(title, False, False, 0)
        subtitle = Gtk.Label(
            label="Keep the base system lean. Add SpacedBazaar and suggested apps whenever you like."
        )
        subtitle.get_style_context().add_class("hero-subtitle")
        subtitle.set_margin_top(4)
        subtitle.set_margin_bottom(18)
        surface.pack_start(subtitle, False, False, 0)

        self.pages = Gtk.Stack()
        self.pages.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.pages.set_transition_duration(220)
        switcher = Gtk.StackSwitcher()
        switcher.set_stack(self.pages)
        switcher.set_halign(Gtk.Align.CENTER)
        switcher.set_margin_bottom(14)
        surface.pack_start(switcher, False, False, 0)
        surface.pack_start(self.pages, True, True, 0)

        self.bazaar_confirm = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.bazaar_confirm.get_style_context().add_class("choice-card")
        self.bazaar_confirm_label = Gtk.Label(label="", xalign=0)
        self.bazaar_confirm_label.set_line_wrap(True)
        self.bazaar_confirm.pack_start(self.bazaar_confirm_label, False, False, 0)
        confirm_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.bazaar_confirm_yes = Gtk.Button(label="Install")
        self.bazaar_confirm_yes.connect("clicked", self._confirm_bazaar_install)
        self.bazaar_confirm_no = Gtk.Button(label="Cancel")
        self.bazaar_confirm_no.connect("clicked", self._cancel_bazaar_install)
        confirm_actions.pack_start(self.bazaar_confirm_yes, True, True, 0)
        confirm_actions.pack_start(self.bazaar_confirm_no, True, True, 0)
        self.bazaar_confirm.pack_start(confirm_actions, False, False, 0)
        # main() calls show_all() on the window, which would reveal the card
        # at start-up. Show its children once, hide it, and keep it out of
        # later show_all() calls so only set_visible() controls it.
        self.bazaar_confirm.show_all()
        self.bazaar_confirm.set_visible(False)
        self.bazaar_confirm.set_no_show_all(True)
        surface.pack_start(self.bazaar_confirm, False, False, 0)

        setup_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.pages.add_titled(setup_page, "setup", "Set Up")
        # None = still checking, True/False = the last answer. Installs are
        # refused only on a definite False; the installer re-checks anyway.
        self.online: bool | None = None
        setup_page.pack_start(self._build_offline_banner(), False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.suggested_button = self._choice(
            "system-software-install",
            "Install Recommended Essentials",
            "SpacedBazaar, Brave, LibreOffice, and VLC",
        )
        self.suggested_button.get_style_context().add_class("recommended-choice")
        self.suggested_button.connect("clicked", self._start_suggested_install)
        actions.pack_start(self.suggested_button, True, True, 0)
        self.bazaar_button = self._choice(
            "io.github.crhy.SpacedBazaar",
            "Install SpacedBazaar and then pick your own apps.",
            "Choose applications in SpacedBazaar",
        )
        self.bazaar_button.connect("clicked", self._open_bazaar)
        self._refresh_bazaar_button()
        actions.pack_start(self.bazaar_button, True, True, 0)
        self.nvidia_button = self._choice(
            "video-display", "Video Drivers", "Check graphics and manage AMD or NVIDIA drivers"
        )
        self.nvidia_button.connect("clicked", self._open_nvidia_installer)
        actions.pack_start(self.nvidia_button, True, True, 0)
        setup_page.pack_start(actions, False, False, 0)

        apps_label = Gtk.Label(label="Suggested Applications", xalign=0)
        apps_label.get_style_context().add_class("choice-title")
        apps_label.set_margin_start(10)
        apps_label.set_margin_top(18)
        apps_label.set_margin_bottom(6)
        setup_page.pack_start(apps_label, False, False, 0)

        app_scroll = Gtk.ScrolledWindow()
        app_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        app_scroll.set_min_content_height(230)
        app_scroll.set_shadow_type(Gtk.ShadowType.IN)
        app_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        app_box.get_style_context().add_class("app-list")
        for app in self.catalog.suggested():
            row = AppRow(app, self._open_or_install)
            row.set_installed(self._flatpak_installed(app.app_id))
            self.rows[app.key] = row
            app_box.pack_start(row, False, False, 0)
        app_scroll.add(app_box)
        setup_page.pack_start(app_scroll, True, True, 0)

        status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        status_box.set_halign(Gtk.Align.CENTER)
        status_box.set_margin_top(12)
        self.spinner = Gtk.Spinner()
        status_box.pack_start(self.spinner, False, False, 0)
        self.status = Gtk.Label(label="Nothing else is installed until you choose.")
        self.status.get_style_context().add_class("status")
        status_box.pack_start(self.status, False, False, 0)
        surface.pack_start(status_box, False, False, 0)

        about_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        about_box.set_halign(Gtk.Align.CENTER)
        about_box.set_margin_top(10)
        self.version_label = Gtk.Label(label=f"Version {display_version()}")
        self.version_label.get_style_context().add_class("status")
        about_box.pack_start(self.version_label, False, False, 0)
        self.homepage_link = self._link(HOMEPAGE_URL, HOMEPAGE_LABEL)
        about_box.pack_start(self.homepage_link, False, False, 0)
        for label, url in COMMUNITY_LINKS:
            about_box.pack_start(self._link(url, label), False, False, 0)
        setup_page.pack_start(about_box, False, False, 0)

        self.details_expander = Gtk.Expander(label="Details")
        self.details_expander.set_margin_top(8)
        detail_scroll = Gtk.ScrolledWindow()
        detail_scroll.set_min_content_height(125)
        detail_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.details = Gtk.TextView()
        self.details.set_editable(False)
        self.details.set_cursor_visible(False)
        self.details.set_monospace(True)
        self.details.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        detail_scroll.add(self.details)
        self.details_expander.add(detail_scroll)
        setup_page.pack_start(self.details_expander, False, False, 0)

        self.pages.add_titled(self._build_help_page(), "help", "Help & Apps")

        self.connect("delete-event", self._on_delete)
        self.connect("destroy", self._on_destroy)
        self._check_network()

    def _build_offline_banner(self) -> Gtk.Widget:
        """Shown instead of failing every app when there is no internet."""
        self.offline_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.offline_box.get_style_context().add_class("offline-banner")
        self.offline_box.set_margin_bottom(12)
        icon = Gtk.Image.new_from_icon_name("network-offline", Gtk.IconSize.DIALOG)
        self.offline_box.pack_start(icon, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        heading = Gtk.Label(label="You are offline", xalign=0)
        heading.get_style_context().add_class("choice-title")
        text.pack_start(heading, False, False, 0)
        self.offline_label = Gtk.Label(label=OFFLINE_MESSAGE, xalign=0)
        self.offline_label.set_line_wrap(True)
        text.pack_start(self.offline_label, False, False, 0)
        self.offline_box.pack_start(text, True, True, 0)
        self.network_settings_button = Gtk.Button(label="Network settings")
        self.network_settings_button.set_valign(Gtk.Align.CENTER)
        self.network_settings_button.connect("clicked", self._open_network_settings)
        self.network_settings_button.set_sensitive(network_settings_command() is not None)
        self.offline_box.pack_start(self.network_settings_button, False, False, 0)
        self.retry_button = Gtk.Button(label="Try again")
        self.retry_button.set_valign(Gtk.Align.CENTER)
        self.retry_button.connect("clicked", lambda _button: self._check_network())
        self.offline_box.pack_start(self.retry_button, False, False, 0)
        # Like the Bazaar card: only set_visible() decides, not show_all().
        self.offline_box.show_all()
        self.offline_box.set_visible(False)
        self.offline_box.set_no_show_all(True)
        return self.offline_box

    def _check_network(self) -> None:
        """Ask off the GTK main loop; a slow network never freezes the window."""
        self.status.set_text("Checking the internet connection…")
        threading.Thread(target=lambda: GLib.idle_add(self._apply_network, is_online()), daemon=True).start()

    def _apply_network(self, online: bool) -> bool:
        self.online = online
        self.offline_box.set_visible(not online)
        if online:
            self.status.set_text("Nothing else is installed until you choose.")
        else:
            self.status.set_text("Connect to the internet to install applications.")
        self._set_running(self.running)
        return False

    def _open_network_settings(self, _button: Gtk.Button) -> None:
        command = network_settings_command()
        if command is None:
            return
        try:
            subprocess.Popen(command, start_new_session=True)
        except OSError as error:
            self.status.set_text(f"Could not open the network settings: {error}")

    def _link(self, uri: str, label: str) -> Gtk.LinkButton:
        link = Gtk.LinkButton(uri=uri, label=label)
        link.connect("activate-link", lambda button: self._open_link(button.get_uri()))
        return link

    @staticmethod
    def _has_browser() -> bool:
        app = Gio.AppInfo.get_default_for_uri_scheme("https")
        return app is not None and any(
            kind in ("x-scheme-handler/https", "x-scheme-handler/http")
            for kind in (app.get_supported_types() or [])
        )

    def _open_link(self, uri: str) -> bool:
        """Open a web link, offering to install Brave when no browser exists."""
        if self._has_browser():
            Gtk.show_uri_on_window(self, uri, Gtk.get_current_event_time())
            return True
        if self.running:
            self.status.set_text("A web browser can be installed when the current installation finishes.")
            return True
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text="Install a web browser?",
        )
        dialog.format_secondary_text(
            "No web browser is installed yet. Install Brave to open this page now?"
        )
        dialog.add_buttons("Not Now", Gtk.ResponseType.CANCEL, "Install Brave", Gtk.ResponseType.ACCEPT)
        dialog.set_default_response(Gtk.ResponseType.ACCEPT)
        response = dialog.run()
        dialog.destroy()
        if response == Gtk.ResponseType.ACCEPT:
            self.pending_link = uri
            self.pages.set_visible_child_name("setup")
            self._start_install(BROWSER_KEY)
        return True

    def _open_in_browser(self, uri: str) -> None:
        # The new browser's desktop entry may not be registered yet, so start
        # it directly rather than through the MIME database.
        subprocess.Popen(
            ["flatpak", "run", self.catalog.get(BROWSER_KEY).app_id, uri],
            start_new_session=True,
        )

    @staticmethod
    def _choice(icon_name: str, heading: str, detail: str) -> Gtk.Button:
        button = Gtk.Button()
        button.get_style_context().add_class("choice-card")
        button.set_relief(Gtk.ReliefStyle.NONE)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        icon = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.LARGE_TOOLBAR)
        icon.get_style_context().add_class("choice-icon")
        row.pack_start(icon, False, False, 0)
        copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        heading_label = Gtk.Label(label=heading, xalign=0)
        heading_label.get_style_context().add_class("choice-title")
        detail_label = Gtk.Label(label=detail, xalign=0)
        detail_label.set_line_wrap(True)
        detail_label.get_style_context().add_class("choice-detail")
        copy.pack_start(heading_label, False, False, 0)
        copy.pack_start(detail_label, False, False, 0)
        row.pack_start(copy, True, True, 0)
        button.add(row)
        button.heading_label = heading_label
        return button

    def _build_help_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.set_border_width(4)

        community = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        community.pack_start(Gtk.Label(label="Get help from the Spaced Linux community", xalign=0), True, True, 0)
        community.pack_start(self._link(HELP_URL, "Online Help"), False, False, 0)
        for label, url in COMMUNITY_LINKS:
            community.pack_start(self._link(url, label), False, False, 0)
        content.pack_start(community, False, False, 0)

        desktop_heading = Gtk.Label(label="Desktop quick start", xalign=0)
        desktop_heading.get_style_context().add_class("choice-title")
        content.pack_start(desktop_heading, False, False, 0)
        desktop_help = Gtk.Label(
            label=(
                "Rotate the desktop cube with Ctrl+Alt+left-drag. Zoom with "
                "Shift+Super+mouse wheel (or Shift+Super+Up/Down). Capture an "
                "area with Shift+Print (or Ctrl+Shift+left-drag in Compiz). Draw with fire using "
                "Shift+Super+left-drag, then clear it with Shift+Super+C."
            ),
            xalign=0,
        )
        desktop_help.set_line_wrap(True)
        desktop_help.get_style_context().add_class("choice-detail")
        content.pack_start(desktop_help, False, False, 0)

        safety = Gtk.Label(
            label=(
                "Spaced Linux creates a Timeshift snapshot named “Fresh install” "
                "after the first installed-system boot. The system is fully "
                "configurable, but changing or removing system files can break it."
            ),
            xalign=0,
        )
        safety.set_line_wrap(True)
        safety.set_margin_bottom(10)
        safety.get_style_context().add_class("choice-detail")
        content.pack_start(safety, False, False, 0)

        for title, instructions, source_url in GUIDES:
            guide = Gtk.Expander(label=title)
            guide_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            guide_box.set_border_width(10)
            copy = Gtk.Label(label=instructions, xalign=0)
            copy.set_line_wrap(True)
            copy.set_selectable(True)
            guide_box.pack_start(copy, False, False, 0)
            source = Gtk.LinkButton.new_with_label(source_url, "More information online")
            source.set_halign(Gtk.Align.START)
            guide_box.pack_start(source, False, False, 0)
            guide.add(guide_box)
            content.pack_start(guide, False, False, 0)

        heading = Gtk.Label(label="What would you like to do?", xalign=0)
        heading.get_style_context().add_class("choice-title")
        content.pack_start(heading, False, False, 0)
        introduction = Gtk.Label(
            label=(
                "Choose an activity to open the recommended app directly in "
                "SpacedBazaar. The store is installed if needed; choose whether "
                "to install the recommended app when its page opens."
            ),
            xalign=0,
        )
        introduction.set_line_wrap(True)
        introduction.set_margin_bottom(6)
        introduction.get_style_context().add_class("choice-detail")
        content.pack_start(introduction, False, False, 0)

        for suggestion in SUGGESTIONS:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.get_style_context().add_class("help-row")
            copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            goal = Gtk.Label(label=suggestion.goal, xalign=0)
            goal.get_style_context().add_class("help-goal")
            detail = Gtk.Label(
                label=f"{suggestion.app_name} · {suggestion.description}", xalign=0
            )
            detail.set_line_wrap(True)
            detail.get_style_context().add_class("choice-detail")
            copy.pack_start(goal, False, False, 0)
            copy.pack_start(detail, False, False, 0)
            row.pack_start(copy, True, True, 0)
            open_button = Gtk.Button(label=self._suggestion_label(suggestion))
            open_button.connect("clicked", self._open_suggestion, suggestion)
            self.help_buttons[suggestion.app_id] = open_button
            self.help_suggestions[suggestion.app_id] = suggestion
            row.pack_start(open_button, False, False, 0)
            content.pack_start(row, False, False, 0)

        scroll.add(content)
        return scroll

    def _append_detail(self, line: str) -> None:
        buffer = self.details.get_buffer()
        buffer.insert(buffer.get_end_iter(), f"{line}\n")
        mark = buffer.create_mark(None, buffer.get_end_iter(), False)
        self.details.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)

    def _set_running(self, running: bool) -> None:
        self.running = running
        enabled = not running and self.online is not False
        self.suggested_button.set_sensitive(enabled)
        self.bazaar_button.set_sensitive(enabled)
        for row in self.rows.values():
            # Opening an installed app needs no internet.
            row.install_button.set_sensitive(enabled or (not running and getattr(row, "installed", False) is True))
        if running:
            self.spinner.show()
            self.spinner.start()
        else:
            self.spinner.stop()
            self.spinner.hide()

    def _start_suggested_install(self, _button: Gtk.Button) -> None:
        self._start_install("suggested")

    def _start_install(self, selection: str) -> None:
        if self.running:
            return
        if self.online is False:
            self._apply_network(False)
            return
        self.model = ProgressModel()
        selected = self.catalog.default_install() if selection == "suggested" else [self.catalog.get(selection)]
        for app in selected:
            if app.key in self.rows:
                self.rows[app.key].status.set_text("Waiting")
        self.details.get_buffer().set_text("")
        self.status.set_text("Preparing the selected applications…")
        self._set_running(True)
        threading.Thread(target=self._install_worker, args=(selection,), daemon=True).start()

    @staticmethod
    def _installer_command() -> str:
        configured = os.environ.get("SPACED_WELCOME_INSTALLER")
        if configured:
            return configured
        installed = Path("/usr/bin/spaced-welcome-install")
        if installed.is_file():
            return str(installed)
        return str(Path(__file__).resolve().parents[2] / "bin" / "spaced-welcome-install")

    def _warning_hidden(self) -> bool:
        browser = next(
            (app.app_id for app in self.catalog.suggested() if "browser" in app.name.lower()),
            None,
        )
        players = [app.app_id for app in self.catalog.suggested() if "player" in app.description.lower()]
        if browser is None or not players:
            return False
        flatpak = os.environ.get("SPACED_WELCOME_FLATPAK", "/usr/bin/flatpak")
        try:
            check = subprocess.run(
                [flatpak, "info", browser],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=30,
            )
            if check.returncode != 0:
                return False
            for app_id in players:
                check = subprocess.run(
                    [flatpak, "info", app_id],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=30,
                )
                if check.returncode == 0:
                    return True
        except (OSError, subprocess.TimeoutExpired):
            return False
        return False

    def _install_worker(self, selection: str) -> None:
        command = [self._installer_command(), "--install", selection, "--events"]
        environment = os.environ.copy()
        environment["PYTHONUNBUFFERED"] = "1"
        try:
            self.install_process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=environment,
                start_new_session=True,
            )
            assert self.install_process.stdout is not None
            for raw_line in self.install_process.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        raise ValueError
                except (json.JSONDecodeError, ValueError):
                    event = {"event": "detail", "message": line}
                GLib.idle_add(self._apply_event, event)
            returncode = self.install_process.wait()
        except OSError as error:
            GLib.idle_add(
                self._apply_event,
                {"event": "fatal", "message": f"Could not start the installer: {error}"},
            )
            returncode = 2
        finally:
            self.install_process = None
        GLib.idle_add(self._install_finished, returncode)

    def _apply_event(self, event: dict[str, Any]) -> bool:
        old_detail_count = len(self.model.details)
        self.model.apply(event)
        for line in self.model.details[old_detail_count:]:
            self._append_detail(line)
        app_key = str(event.get("app", ""))
        if app_key in self.rows and app_key in self.model.rows:
            self.rows[app_key].status.set_text(self.model.rows[app_key])
        self.status.set_text(self.model.summary)
        if event.get("event") in {"app-failure", "fatal"}:
            self.details_expander.set_expanded(True)
        return False

    def _install_finished(self, returncode: int) -> bool:
        self._set_running(False)
        if returncode == OFFLINE_EXIT:
            self._apply_network(False)
            return False
        self._refresh_help_button_labels()
        self._refresh_bazaar_button()
        for row in self.rows.values():
            row.set_installed(self._flatpak_installed(row.app.app_id))
        pending = self.pending_bazaar
        self.pending_bazaar = None
        if returncode == 0 and pending is not None:
            self._launch_bazaar(pending[0], install_missing=False)
        link, self.pending_link = self.pending_link, None
        if returncode == 0 and link is not None:
            self._open_in_browser(link)
        if returncode != 0 and not self.model.summary.lower().startswith("installed"):
            self.status.set_text("Some applications failed. Open Details for the exact error.")
            self.details_expander.set_expanded(True)
        return False

    def _open_or_install(self, key: str) -> None:
        """A suggested application's button opens it once it is installed."""
        app = self.catalog.get(key)
        if not self._flatpak_installed(app.app_id):
            self._start_install(key)
            return
        flatpak = os.environ.get("SPACED_WELCOME_FLATPAK", "/usr/bin/flatpak")
        try:
            subprocess.Popen(
                [flatpak, "run", app.app_id],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as error:
            self.status.set_text(f"Could not open {app.name}: {error}")
        else:
            self.status.set_text(f"{app.name} is open.")

    def _open_bazaar(self, _button: Gtk.Button) -> None:
        self._launch_bazaar()

    def _open_suggestion(
        self, _button: Gtk.Button, suggestion: AppSuggestion
    ) -> None:
        if self.running:
            self.status.set_text("Please wait for the current installation to finish.")
            return
        self._set_running(True)
        self.status.set_text(f"Checking {suggestion.app_name}…")
        threading.Thread(
            target=self._check_suggestion, args=(suggestion,), daemon=True
        ).start()

    def _flatpak_installed(self, app_id: str) -> bool:
        flatpak = os.environ.get("SPACED_WELCOME_FLATPAK", "/usr/bin/flatpak")
        try:
            check = subprocess.run(
                [flatpak, "info", app_id],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return check.returncode == 0

    def _suggestion_label(self, suggestion: AppSuggestion) -> str:
        action = "Open" if self._flatpak_installed(suggestion.app_id) else "Install"
        return f"{action} {suggestion.app_name}"

    def _bazaar_heading(self) -> str:
        if self._flatpak_installed(BAZAAR_APP_ID):
            return "Open SpacedBazaar and pick your own apps."
        return "Install SpacedBazaar and then pick your own apps."

    def _refresh_bazaar_button(self) -> None:
        self.bazaar_button.heading_label.set_text(self._bazaar_heading())

    def _refresh_help_button_labels(self) -> None:
        for app_id, button in self.help_buttons.items():
            button.set_label(self._suggestion_label(self.help_suggestions[app_id]))

    def _check_suggestion(self, suggestion: AppSuggestion) -> None:
        app_installed = self._flatpak_installed(suggestion.app_id)
        bazaar_installed = None
        if not app_installed:
            bazaar_installed = self._flatpak_installed(BAZAAR_APP_ID)
        GLib.idle_add(self._suggestion_checked, suggestion, app_installed, bazaar_installed)

    def _suggestion_checked(
        self, suggestion: AppSuggestion, app_installed: bool,
        bazaar_installed: bool | None,
    ) -> bool:
        self._set_running(False)
        flatpak = os.environ.get("SPACED_WELCOME_FLATPAK", "/usr/bin/flatpak")
        if app_installed:
            self.status.set_text(f"Opening {suggestion.app_name}…")
            try:
                subprocess.Popen(
                    [flatpak, "run", suggestion.app_id],
                    start_new_session=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as error:
                self.status.set_text(f"Could not open {suggestion.app_name}: {error}")
            else:
                self.status.set_text(f"{suggestion.app_name} is open.")
            return False
        if bazaar_installed:
            message = f"Opening {suggestion.app_name} in SpacedBazaar…"
            self.status.set_text(message)
            try:
                subprocess.Popen(
                    bazaar_command(flatpak, suggestion),
                    start_new_session=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as error:
                self.status.set_text(f"Could not open SpacedBazaar: {error}")
            else:
                self.status.set_text("SpacedBazaar is open.")
            return False
        self.pending_confirm = (suggestion,)
        message = "SpacedBazaar is needed to install apps. Install SpacedBazaar now?"
        self.bazaar_confirm_label.set_text(message)
        self.bazaar_confirm.set_visible(True)
        self.status.set_text(message)
        return False

    def _confirm_bazaar_install(self, _button: Gtk.Button) -> None:
        self.bazaar_confirm.set_visible(False)
        pending = self.pending_confirm
        self.pending_confirm = None
        if pending is None:
            return
        self.pending_bazaar = (pending[0],)
        self.pages.set_visible_child_name("setup")
        self._start_install("spacedbazaar")

    def _cancel_bazaar_install(self, _button: Gtk.Button) -> None:
        self.bazaar_confirm.set_visible(False)
        self.pending_confirm = None
        self.status.set_text("Cancelled. Nothing was installed; choose again whenever you like.")

    def _launch_bazaar(
        self, suggestion: AppSuggestion | None = None, *, install_missing: bool = True
    ) -> None:
        if self.running:
            self.status.set_text("Please wait for the current installation to finish.")
            return
        self._set_running(True)
        self.status.set_text("Checking SpacedBazaar…")
        threading.Thread(
            target=self._check_bazaar, args=(suggestion, install_missing), daemon=True
        ).start()

    def _check_bazaar(self, suggestion: AppSuggestion | None, install_missing: bool) -> None:
        flatpak = os.environ.get("SPACED_WELCOME_FLATPAK", "/usr/bin/flatpak")
        try:
            check = subprocess.run(
                [flatpak, "info", BAZAAR_APP_ID],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            GLib.idle_add(self._bazaar_checked, suggestion, install_missing, False, str(error))
        else:
            GLib.idle_add(
                self._bazaar_checked, suggestion, install_missing, check.returncode == 0, None
            )

    def _bazaar_checked(
        self, suggestion: AppSuggestion | None, install_missing: bool,
        installed: bool, error: str | None,
    ) -> bool:
        self._set_running(False)
        if error is not None:
            self.status.set_text(f"Could not check SpacedBazaar: {error}")
            return False
        if not installed:
            if install_missing:
                self.pending_bazaar = (suggestion,)
                self.pages.set_visible_child_name("setup")
                self._start_install("spacedbazaar")
                return False
            message = "SpacedBazaar installation finished, but the app is still unavailable. Open Details."
            self.status.set_text(message)
            self._append_detail(message)
            self.details_expander.set_expanded(True)
            return False
        if suggestion is None:
            message = "Opening SpacedBazaar…"
        else:
            message = f"Opening {suggestion.app_name} in SpacedBazaar…"
        self.status.set_text(message)
        flatpak = os.environ.get("SPACED_WELCOME_FLATPAK", "/usr/bin/flatpak")
        try:
            subprocess.Popen(
                bazaar_command(flatpak, suggestion),
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as error:
            self.status.set_text(f"Could not open SpacedBazaar: {error}")
        else:
            # Issue #210: the "Opening …" text is a transient launch notice,
            # not a persistent state. A successful fire-and-forget Popen left
            # it on screen forever, so replace it with the completed state.
            self.status.set_text("SpacedBazaar is open.")
        return False

    def _open_nvidia_installer(self, _button: Gtk.Button) -> None:
        command = os.environ.get("SPACED_WELCOME_NVIDIA_INSTALLER", "spaced-nvidia-installer")
        try:
            subprocess.Popen([command], start_new_session=True)
        except OSError as error:
            self.status.set_text(f"Could not open Video Drivers: {error}")

    def _on_delete(self, *_args: object) -> bool:
        if self.running:
            self.status.set_text("Please wait for the current installation to finish before closing Welcome.")
        return self.running

    def _on_destroy(self, _window: Gtk.Window) -> None:
        # Normal window-close requests are blocked while work is active. If
        # the window is destroyed explicitly, stop the owned process group so
        # Flatpak children cannot outlive their installer and lose reporting.
        process = self.install_process
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
        Gtk.main_quit()


def _state_file() -> Path:
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return config_home / "spaced-linux/welcome-shown"


def _is_live_session() -> bool:
    return is_live_session()


def _mark_shown() -> bool:
    state_file = _state_file()
    state_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    state_file.touch(mode=0o600, exist_ok=True)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="spaced-welcome")
    parser.add_argument("--first-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--page", choices=("setup", "help"), default="setup",
                        help="open the setup or Help & Apps page")
    args = parser.parse_args(argv)
    # Else the window calls itself "ui.py" and docks show a question mark for it.
    GLib.set_prgname("spaced-welcome")
    Gdk.set_program_class("spaced-welcome")
    Gtk.Window.set_default_icon_name("io.github.crhy.SpacedWelcome")
    # Autostart in the live installer session stays silent (as before 0.1.23): someone trying Spaced from a USB must
    # not be greeted by a warning. Only a manual launch explains why apps cannot be installed there.
    if args.first_run and _is_live_session():
        return 0
    if _is_live_session():
        dialog = Gtk.MessageDialog(
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.CLOSE,
            text="Restart into your installed system first",
        )
        dialog.format_secondary_text(REBOOT_MESSAGE)
        dialog.run()
        dialog.destroy()
        return 1
    if args.first_run and _state_file().exists():
        return 0
    try:
        window = WelcomeWindow()
    except CatalogError as error:
        print(f"spaced-welcome: {error}", file=sys.stderr)
        return 1
    window.show_all()
    window.pages.set_visible_child_name(args.page)
    window.spinner.hide()
    if args.first_run:
        GLib.idle_add(_mark_shown)
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
