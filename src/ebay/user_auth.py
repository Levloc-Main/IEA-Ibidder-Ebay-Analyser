"""User-level authentication helpers for eBay APIs."""

from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def load_user_token(account_label: str = "private_1") -> dict:
    """Load a previously saved user token file if present."""
    candidates = [
        ROOT / "secrets" / f"ebay_user_token_{account_label}.json",
        ROOT / f"ebay_user_token_{account_label}.json",
    ]
    for path in candidates:
        if path.exists() and path.stat().st_size > 0:
            return json.loads(path.read_text(encoding="utf-8"))
    return {}
