# SPDX-License-Identifier: LicenseRef-rhY-1.0 OR GPL-3.0-or-later
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from spaced_welcome.catalog import SOURCE_ROOT_CATALOG, CatalogError, load_catalog


class CatalogTests(unittest.TestCase):
    def test_malformed_json_types_fail_with_catalog_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            for payload in ([], None, {"schema_version": 1, "apps": [
                {"key": None, "source": {"type": "flathub"}}
            ]}):
                with self.subTest(payload=payload):
                    path.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(CatalogError):
                        load_catalog(path)

    def test_verified_catalog_ids_and_sources(self):
        # Load the catalog in this checkout explicitly. Without a path,
        # load_catalog() prefers /usr/share/spaced-welcome/catalog.json when
        # Welcome is installed, so this test would silently check the packaged
        # data instead of the change under test and pass on a developer's
        # machine while failing in CI.
        catalog = load_catalog(SOURCE_ROOT_CATALOG)
        expected = {
            "spacedbazaar": "io.github.crhy.SpacedBazaar",
            "spacedrgb": "io.github.crhy.SpacedRGB",
            "rhyciv": "io.github.crhy.rhYciv",
            "voxa": "io.github.crhy.voxa",
            "cards-with-cats": "io.github.crhy.CardsWithCats",
            "brutal-chess": "io.github.crhy.BrutalChess",
        }
        self.assertEqual({key: catalog.get(key).app_id for key in expected}, expected)
        for key in expected:
            self.assertEqual(catalog.get(key).source_type, "spaced-github")
        self.assertFalse(catalog.get("spacedbazaar").preinstalled)
        self.assertTrue(catalog.get("spacedbazaar").suggested)
        self.assertEqual(
            [app.key for app in catalog.suggested()],
            ["spacedbazaar", "spacedrgb", "brave", "libreoffice", "voxa", "audacious", "vlc", "rhyciv", "brutal-chess", "cards-with-cats"],
        )
        self.assertEqual(
            [app.key for app in catalog.default_install()],
            ["spacedbazaar", "brave", "libreoffice", "vlc"],
        )
        self.assertEqual(
            [app.key for app in catalog.suggested() if app.source_type == "spaced-github"],
            ["spacedbazaar", "spacedrgb", "voxa", "rhyciv", "brutal-chess", "cards-with-cats"],
        )
        # Spaced Linux ships Spaced Update natively and its menu entry runs
        # that copy, so the Flatpak was retired rather than offered here.
        with self.assertRaisesRegex(CatalogError, "Unknown application: spaced-update"):
            catalog.get("spaced-update")
        for key in ("audacious", "brave", "libreoffice", "vlc"):
            self.assertEqual(catalog.get(key).branch, "stable")

    def test_catalog_requires_an_explicit_branch(self):
        payload = {
            "schema_version": 1,
            "apps": [{
                "key": "missing-branch",
                "name": "Missing Branch",
                "app_id": "io.example.MissingBranch",
                "source": {"type": "flathub"},
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(CatalogError, "explicit valid Flatpak branch"):
                load_catalog(path)

    def test_catalog_rejects_non_boolean_policy_flags(self):
        payload = {
            "schema_version": 1,
            "apps": [{
                "key": "bad-flag",
                "name": "Bad Flag",
                "app_id": "io.example.BadFlag",
                "branch": "stable",
                "suggested": "yes",
                "source": {"type": "flathub"},
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(CatalogError, "suggested must be true or false"):
                load_catalog(path)

    def test_catalog_rejects_source_coordinates_outside_central_policy(self):
        payload = {
            "schema_version": 1,
            "apps": [
                {
                    "key": "unsafe",
                    "name": "Unsafe",
                    "app_id": "io.example.Unsafe",
                    "source": {"type": "spaced-github", "repository": "someone/unsafe"},
                }
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(CatalogError, "source may only define its type"):
                load_catalog(path)

    def test_catalog_rejects_obsolete_direct_release_source(self):
        payload = {
            "schema_version": 1,
            "apps": [
                {
                    "key": "old",
                    "name": "Old",
                    "app_id": "io.example.Old",
                    "source": {"type": "github-release"},
                }
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(CatalogError, "Unsupported source"):
                load_catalog(path)


if __name__ == "__main__":
    unittest.main()
