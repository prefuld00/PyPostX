"""Shared pytest fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest

from pypostx.config import Settings
from pypostx.processes import reset_shutdown_for_tests


@pytest.fixture(autouse=True)
def _reset_process_shutdown() -> None:
    reset_shutdown_for_tests()
    yield
    reset_shutdown_for_tests()


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings().with_work_dir(tmp_path)
