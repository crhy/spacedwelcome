# SPDX-License-Identifier: GPL-3.0-or-later
"""Make the source tree shadow an installed spaced_welcome during tests."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))