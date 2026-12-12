"""Shared test storage for local profiles."""

import sys
from pathlib import Path

import pytest

from telegram_mcp.adapters.private_paths import prepare_private_directory


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    if sys.platform != "win32":
        return tmp_path
    # Windows runners can inherit shared write access from TEMP. Give each
    # profile a private root without changing pytest's own directory ACL.
    root = tmp_path / "private"
    prepare_private_directory(root)
    return root
