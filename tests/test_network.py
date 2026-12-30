# SPDX-License-Identifier: LicenseRef-rhY-1.0 OR GPL-3.0-or-later
"""The internet check, and the installer refusing to start offline."""

from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch

from spaced_welcome import network
from spaced_welcome.cli import main


class IsOnlineTests(unittest.TestCase):
    def test_networkmanager_none_is_offline_without_probing(self):
        with patch.object(network, "_networkmanager_state", return_value="none"), patch.object(
            network, "_reachable"
        ) as reachable:
            self.assertFalse(network.is_online())
            reachable.assert_not_called()

    def test_full_connectivity_still_needs_a_reachable_app_source(self):
        with patch.object(network, "_networkmanager_state", return_value="full"), patch.object(
            network, "_reachable", side_effect=[False, True]
        ):
            self.assertTrue(network.is_online())
        with patch.object(network, "_networkmanager_state", return_value="portal"), patch.object(
            network, "_reachable", return_value=False
        ):
            self.assertFalse(network.is_online())

    def test_without_networkmanager_the_probe_decides(self):
        with patch.object(network.shutil, "which", return_value=None), patch.object(
            network, "_reachable", return_value=True
        ):
            self.assertTrue(network.is_online())

    def test_probe_errors_count_as_unreachable(self):
        with patch.object(network.urllib.request, "urlopen", side_effect=OSError("no route")):
            self.assertFalse(network._reachable("https://example.invalid/", 1))


class CliOfflineTests(unittest.TestCase):
    def test_install_exits_3_with_a_plain_message_when_offline(self):
        with patch("spaced_welcome.cli.is_online", return_value=False), patch(
            "spaced_welcome.cli.Installer"
        ) as installer, patch("builtins.print") as output:
            self.assertEqual(main(["--install", "vlc", "--events"]), 3)
            installer.return_value.install.assert_not_called()
            event = json.loads(output.call_args.args[0])
            self.assertEqual(event["event"], "fatal")
            self.assertIn("No internet connection", event["message"])


if __name__ == "__main__":
    unittest.main()
