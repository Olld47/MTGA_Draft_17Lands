"""Shared helpers for the offline experiment scripts."""

import gzip
import json


def read(path):
    """Load a .json or gzip-compressed experiment artifact.

    Detect gzip by its magic bytes rather than the filename: early.py's
    outputs are gzip-compressed files written without a .gz suffix.
    """
    with open(path, "rb") as f:
        is_gzip = f.read(2) == b"\x1f\x8b"
    opener = gzip.open if is_gzip else open
    with opener(path, "rt", encoding="utf-8") as f:
        return json.load(f)
