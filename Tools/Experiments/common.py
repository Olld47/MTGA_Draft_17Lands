"""Shared helpers for the offline experiment scripts."""

import gzip
import json


def read(path):
    """Load a .json or .json.gz experiment artifact."""
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f:
        return json.load(f)
