"""Paths shared by the TinyRig quickstart scripts."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share").expanduser() / "tinyrig"


def state_home() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state").expanduser() / "tinyrig"


def venv_path(override: Path | None) -> Path:
    path = Path(override or os.environ.get("TINYRIG_VENV") or data_home() / "venv").expanduser().resolve()
    if path.is_relative_to(ROOT) or ROOT.is_relative_to(path):
        raise ValueError("Choose a virtual environment outside the TinyRig checkout")
    return path
