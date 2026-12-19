"""
tests/conftest.py
Global pytest configuration and fixtures.
"""

import faulthandler
import os
import sys
import threading
import pytest


@pytest.fixture(autouse=True)
def patch_dataset_skip_unresolved():
    """Ensure the Dataset class does not drop unresolved IDs during tests so we can verify pipeline tracking."""
    from src.dataset import Dataset

    original = Dataset.skip_unresolved_ids
    Dataset.skip_unresolved_ids = False
    yield
    Dataset.skip_unresolved_ids = original


@pytest.fixture(autouse=True)
def isolate_dataset_index(tmp_path, monkeypatch):
    """Keep the persisted dataset index (Temp/dataset_index.json) out of tests:
    a mocked filename that matches a real file in Sets/ would otherwise be served
    from the real index instead of the test's mocked contents."""
    import src.utils as utils

    monkeypatch.setattr(utils, "_index_path", lambda: str(tmp_path / "dataset_index.json"))
    yield
