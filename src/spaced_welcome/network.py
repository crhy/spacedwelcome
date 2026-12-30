# SPDX-License-Identifier: LicenseRef-rhY-1.0 OR GPL-3.0-or-later
"""Is there a working internet connection for installing apps?

Every Spaced Welcome install downloads from Flathub or Spaced GitHub, so the
window checks first and tells the person how to get online instead of letting
every app fail one by one.
"""

from __future__ import annotations

import shutil
import subprocess
import urllib.request

OFFLINE_MESSAGE = (
    "You are not connected to the internet. Connect to Wi-Fi or plug in a "
    "network cable, then choose Try again. Apps are downloaded from Flathub "
    "and Spaced GitHub."
)

PROBE_URLS = (
    "https://dl.flathub.org/repo/summary.idx",
    "https://crhy.github.io/spacedbazaar/flatpak-repo/config",
)


def _networkmanager_state(timeout: float) -> str | None:
    """NetworkManager's own connectivity verdict, or None when it cannot say."""
    nmcli = shutil.which("nmcli")
    if not nmcli:
        return None
    try:
        result = subprocess.run(
            [nmcli, "-t", "-f", "CONNECTIVITY", "general"],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    state = result.stdout.strip().lower()
    return state if result.returncode == 0 and state else None


def _reachable(url: str, timeout: float) -> bool:
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "spaced-welcome"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 400
    except OSError:
        return False


def is_online(timeout: float = 5.0) -> bool:
    """True when the app sources can be reached.

    NetworkManager saying "none" means no network at all: offline without
    waiting on timeouts. Anything else (full, limited, portal, unknown, or no
    NetworkManager) is settled by reaching the real download hosts, so a
    captive portal or a broken DNS counts as offline too.
    """
    if _networkmanager_state(timeout) == "none":
        return False
    return any(_reachable(url, timeout) for url in PROBE_URLS)


def network_settings_command() -> list[str] | None:
    """The command that opens the network settings, if one is installed."""
    for command in (["nm-connection-editor"], ["mate-network-properties"]):
        if shutil.which(command[0]):
            return command
    return None
