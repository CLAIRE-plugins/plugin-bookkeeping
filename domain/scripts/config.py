"""
Bookkeeping plugin configuration management.

Supports two transaction sources:
  - ynab (default): Personal Access Token via YNAB_TOKEN env var
  - quickbooks: OAuth2 credentials shared with tax-prep plugin

Multi-client: per-client config via env vars or
~/.config/claire/clients/{client}/bookkeeping.yaml
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import yaml

# Paths
QB_CREDENTIALS_PATH = Path.home() / ".claire" / "tax-prep" / "credentials.yaml"
QB_MAPPING_PATH = Path.home() / ".claire" / "tax-prep" / "mapping.yaml"
BOOKKEEPING_CONFIG_PATH = Path.home() / ".claire" / "bookkeeping" / "config.yaml"
VENDOR_HISTORY_PATH = Path.home() / ".claire" / "bookkeeping" / "vendor_history.yaml"
CACHE_DIR = Path.home() / ".claire" / "bookkeeping" / "cache"
OUTPUT_DIR = Path.home() / "Documents" / "bookkeeping"

# Default confidence threshold for auto-categorization
DEFAULT_CONFIDENCE_THRESHOLD = 0.9

# Default bookkeeping category mapping (vendor keyword → category)
DEFAULT_VENDOR_CATEGORIES: dict[str, str] = {
    "amzn": "Office Supplies",
    "amazon": "Office Supplies",
    "office depot": "Office Supplies",
    "staples": "Office Supplies",
    "apple": "Computer/Internet",
    "google": "Computer/Internet",
    "microsoft": "Computer/Internet",
    "github": "Computer/Internet",
    "aws": "Computer/Internet",
    "digitalocean": "Computer/Internet",
    "zoom": "Computer/Internet",
    "slack": "Computer/Internet",
    "stripe": "Bank/Merchant Fees",
    "paypal": "Bank/Merchant Fees",
    "square": "Bank/Merchant Fees",
    "uber": "Travel",
    "lyft": "Travel",
    "delta": "Travel",
    "united": "Travel",
    "southwest": "Travel",
    "marriott": "Travel",
    "hilton": "Travel",
    "airbnb": "Travel",
    "starbucks": "Meals & Entertainment",
    "doordash": "Meals & Entertainment",
    "grubhub": "Meals & Entertainment",
    "netflix": "Personal",
    "spotify": "Personal",
    "hulu": "Personal",
}


# ---------------------------------------------------------------------------
# Path helpers — respect env var overrides for multi-client isolation
# ---------------------------------------------------------------------------


def get_qb_credentials_path() -> Path:
    return Path(os.environ.get("QB_CREDENTIALS_PATH", str(QB_CREDENTIALS_PATH)))


def get_qb_mapping_path() -> Path:
    return Path(os.environ.get("QB_MAPPING_PATH", str(QB_MAPPING_PATH)))


def get_config_path() -> Path:
    return Path(os.environ.get("BOOKKEEP_CONFIG_PATH", str(BOOKKEEPING_CONFIG_PATH)))


def get_vendor_history_path() -> Path:
    return Path(os.environ.get("BOOKKEEP_VENDOR_HISTORY", str(VENDOR_HISTORY_PATH)))


def get_cache_dir(month: str) -> Path:
    base = Path(os.environ.get("BOOKKEEP_CACHE_DIR", str(CACHE_DIR)))
    return base / month


def get_output_dir() -> Path:
    return Path(os.environ.get("BOOKKEEP_OUTPUT_DIR", str(OUTPUT_DIR)))


def get_source() -> str:
    """Return transaction source: 'ynab' or 'quickbooks'."""
    source = os.environ.get("BOOKKEEP_SOURCE", "")
    if source:
        return source.lower()

    config = load_config()
    return config.get("source", "ynab").lower()


# ---------------------------------------------------------------------------
# QuickBooks credentials (shared with tax-prep plugin)
# ---------------------------------------------------------------------------


def load_qb_credentials() -> dict[str, str]:
    """Load QuickBooks credentials (shared with tax-prep plugin)."""
    creds: dict[str, str] = {}

    path = get_qb_credentials_path()
    if path.exists():
        with open(path) as f:
            stored = yaml.safe_load(f) or {}
        creds.update(stored)

    for key in (
        "QB_CLIENT_ID",
        "QB_CLIENT_SECRET",
        "QB_REALM_ID",
        "QB_ACCESS_TOKEN",
        "QB_REFRESH_TOKEN",
        "QB_TOKEN_EXPIRY",
    ):
        val = os.environ.get(key)
        if val:
            creds[key.lower().replace("qb_", "")] = val

    return creds


# ---------------------------------------------------------------------------
# Main config load / save
# ---------------------------------------------------------------------------


def load_config() -> dict[str, Any]:
    """
    Load bookkeeping config with defaults.

    Merge order (last wins):
      built-in defaults → config file → env vars
    """
    config: dict[str, Any] = {
        "source": "ynab",
        "discord": {
            "bot_token": os.environ.get("DISCORD_BOT_TOKEN", ""),
            "channel_id": os.environ.get("DISCORD_CHANNEL_ID", ""),
        },
        "ynab": {
            "token": os.environ.get("YNAB_TOKEN", ""),
            "budget_id": os.environ.get("YNAB_BUDGET_ID", ""),
        },
        "schedule": {
            "day_of_month": 1,
            "time": "09:00",
            "timezone": os.environ.get("BOOKKEEP_TIMEZONE", "America/New_York"),
        },
        "auto_categorize": {
            "confidence_threshold": float(
                os.environ.get(
                    "BOOKKEEP_CONFIDENCE_THRESHOLD",
                    str(DEFAULT_CONFIDENCE_THRESHOLD),
                )
            ),
            "vendor_history": True,
        },
    }

    path = get_config_path()
    if path.exists():
        with open(path) as f:
            stored = yaml.safe_load(f) or {}
        _deep_merge(config, stored)

    # Re-apply env vars after file merge so env always wins
    if os.environ.get("BOOKKEEP_SOURCE"):
        config["source"] = os.environ["BOOKKEEP_SOURCE"].lower()
    if os.environ.get("DISCORD_BOT_TOKEN"):
        config["discord"]["bot_token"] = os.environ["DISCORD_BOT_TOKEN"]
    if os.environ.get("DISCORD_CHANNEL_ID"):
        config["discord"]["channel_id"] = os.environ["DISCORD_CHANNEL_ID"]
    if os.environ.get("YNAB_TOKEN"):
        config["ynab"]["token"] = os.environ["YNAB_TOKEN"]
    if os.environ.get("YNAB_BUDGET_ID"):
        config["ynab"]["budget_id"] = os.environ["YNAB_BUDGET_ID"]

    return config


def save_config(config: dict[str, Any]) -> None:
    """Save bookkeeping config."""
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    with open(path, "w") as f:
        yaml.dump(config, f, default_flow_style=False)

    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    print(f"Config saved to {path}")


def load_mapping() -> dict[str, str]:
    """
    Load vendor → category mapping.

    Merges: default built-in keywords + tax-prep mapping.yaml (QB) + vendor history.
    """
    mapping: dict[str, str] = dict(DEFAULT_VENDOR_CATEGORIES)

    # Load tax-prep QB mapping if available
    mapping_path = get_qb_mapping_path()
    if mapping_path.exists():
        with open(mapping_path) as f:
            tax_mapping = yaml.safe_load(f) or {}
        for keyword, info in tax_mapping.items():
            if isinstance(info, dict) and "description" in info:
                mapping[keyword.lower()] = info["description"]

    return mapping


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> None:
    """Recursively merge override into base in-place."""
    for key, value in override.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
