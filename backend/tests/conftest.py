"""Test configuration: isolate data directory before importing app modules."""
from __future__ import annotations

import os
import shutil
import tempfile

_TMP = tempfile.mkdtemp(prefix="tubelens_pytest_")
os.environ["TUBELENS_DATA_DIR"] = _TMP
os.environ["TUBELENS_SEED_DEMO"] = "0"
os.environ["TUBELENS_HOST"] = "127.0.0.1"

import pytest


@pytest.fixture(scope="session")
def data_dir() -> str:
    return _TMP


@pytest.fixture(scope="session", autouse=True)
def _cleanup():
    yield
    shutil.rmtree(_TMP, ignore_errors=True)
