"""
Vendor history — learned vendor → category mappings.

Stores past categorization decisions so the same vendor
is auto-categorized in future runs without user input.
"""

from __future__ import annotations

from typing import Any

import yaml
from config import get_vendor_history_path


def load_vendor_history() -> dict[str, str]:
    """Load vendor → category history from disk."""
    path = get_vendor_history_path()
    if not path.exists():
        return {}

    with open(path) as f:
        data = yaml.safe_load(f) or {}

    return {str(k).lower(): str(v) for k, v in data.items()}


def save_vendor_history(history: dict[str, str]) -> None:
    """Persist vendor → category history to disk."""
    path = get_vendor_history_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    with open(path, "w") as f:
        f.write("# Learned vendor → category mappings\n")
        f.write("# Auto-updated by 'claire bookkeep' — edit with care.\n\n")
        yaml.dump(dict(sorted(history.items())), f, default_flow_style=False)


def record_decision(vendor_name: str, category: str) -> None:
    """Record a user categorization decision for future auto-categorization."""
    history = load_vendor_history()
    key = _normalize_vendor(vendor_name)
    history[key] = category
    save_vendor_history(history)


def lookup_vendor(
    vendor_name: str, history: dict[str, str] | None = None
) -> str | None:
    """
    Look up a vendor in history.

    Returns the category if found, None otherwise.
    """
    if history is None:
        history = load_vendor_history()

    key = _normalize_vendor(vendor_name)

    # Exact match
    if key in history:
        return history[key]

    # Partial match — substring check in both directions, or first word match
    key_first_word = key.split()[0] if key.split() else key
    for hist_key, category in history.items():
        if hist_key in key or key in hist_key:
            return category
        # Match on first significant word (e.g., "starbucks" in "starbucks store 123")
        hist_first_word = hist_key.split()[0] if hist_key.split() else hist_key
        if len(key_first_word) >= 5 and key_first_word == hist_first_word:
            return category

    return None


def _normalize_vendor(name: str) -> str:
    """Normalize vendor name for consistent matching."""
    # Strip common suffixes and normalize whitespace
    name = name.lower().strip()
    for suffix in [" us", " usa", " inc", " llc", " corp", " ltd", " co"]:
        if name.endswith(suffix):
            name = name[: -len(suffix)].strip()
    return name


def get_stats() -> dict[str, Any]:
    """Return stats about the vendor history."""
    history = load_vendor_history()
    categories: dict[str, int] = {}
    for category in history.values():
        categories[category] = categories.get(category, 0) + 1

    return {
        "total_vendors": len(history),
        "categories": categories,
    }
