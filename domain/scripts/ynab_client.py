"""
YNAB API client for monthly bookkeeping.

Fetches transactions for a specific month (YYYY-MM format).
Auth: Personal Access Token (PAT) via YNAB_TOKEN env var.

Key endpoints used:
  GET  /budgets                                 — list budgets
  GET  /budgets/{id}/transactions               — all transactions
  GET  /budgets/{id}/transactions?since_date=   — filtered by date
  GET  /budgets/{id}/payees                     — payee name lookup
  PATCH /budgets/{id}/transactions/{id}         — update memo/category
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

YNAB_BASE_URL = "https://api.youneedabudget.com/v1"


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


def _get_token() -> str:
    token = os.environ.get("YNAB_TOKEN", "")
    if not token:
        print(
            "YNAB_TOKEN environment variable not set.\n"
            "Get your Personal Access Token at https://app.ynab.com/settings/developer\n"
            "Then run: claire bookkeep configure",
            file=sys.stderr,
        )
        sys.exit(1)
    return token


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {_get_token()}",
        "Content-Type": "application/json",
    }


# ---------------------------------------------------------------------------
# Budget helpers
# ---------------------------------------------------------------------------


def list_budgets() -> list[dict[str, Any]]:
    """Return all YNAB budgets for the authenticated user."""
    resp = requests.get(f"{YNAB_BASE_URL}/budgets", headers=_headers(), timeout=30)
    resp.raise_for_status()
    return resp.json()["data"]["budgets"]  # type: ignore[no-any-return]


def get_budget_id() -> str:
    """Return budget ID from env var or error with helpful message."""
    budget_id = os.environ.get("YNAB_BUDGET_ID", "")
    if not budget_id:
        budgets = list_budgets()
        if len(budgets) == 1:
            return budgets[0]["id"]
        names = ", ".join(f"{b['name']} ({b['id']})" for b in budgets)
        print(
            f"Multiple YNAB budgets found — set YNAB_BUDGET_ID:\n  {names}\n"
            "Or run: claire bookkeep configure",
            file=sys.stderr,
        )
        sys.exit(1)
    return budget_id


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------


def pull_month_transactions(
    month: str,
    budget_id: str | None = None,
) -> list[dict[str, Any]]:
    """
    Fetch all transactions for a specific month (YYYY-MM).

    Returns a flat list of YNAB transaction objects.
    Each transaction has the standard YNAB schema:
      id, date, amount (milliunits), memo, cleared, payee_name,
      account_name, category_name, category_id, subtransactions, ...
    """
    if budget_id is None:
        budget_id = get_budget_id()

    year, mon = month.split("-")
    since_date = f"{year}-{mon}-01"

    # Last day of month
    first_of_next = date(int(year), int(mon), 1) + timedelta(days=32)
    last_day = (first_of_next.replace(day=1) - timedelta(days=1)).strftime("%Y-%m-%d")

    print(f"Pulling YNAB transactions for {month} (since {since_date})...")

    resp = requests.get(
        f"{YNAB_BASE_URL}/budgets/{budget_id}/transactions",
        headers=_headers(),
        params={"since_date": since_date},
        timeout=60,
    )
    resp.raise_for_status()

    all_txns: list[dict[str, Any]] = resp.json()["data"]["transactions"]

    # Filter to the exact month (YNAB returns from since_date onwards)
    txns = [t for t in all_txns if t["date"] <= last_day]
    print(f"  {len(txns)} transactions in {month}")
    return txns


def get_payees(budget_id: str | None = None) -> dict[str, str]:
    """Return {payee_id: payee_name} mapping."""
    if budget_id is None:
        budget_id = get_budget_id()

    resp = requests.get(
        f"{YNAB_BASE_URL}/budgets/{budget_id}/payees",
        headers=_headers(),
        timeout=30,
    )
    resp.raise_for_status()

    payees = resp.json()["data"]["payees"]
    return {p["id"]: p["name"] for p in payees}


# ---------------------------------------------------------------------------
# Normalisation — YNAB → common transaction format
# ---------------------------------------------------------------------------


def normalize_transactions(
    raw_txns: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Normalize YNAB transaction objects to the common bookkeeping format.

    Common format used by categorizer.py:
      id, date, amount_dollars, vendor, description, source_data, _source
    """
    normalized = []

    for txn in raw_txns:
        # YNAB amounts are in milliunits (1000 milliunits = $1.00)
        # Outflows are negative in YNAB; we store as positive expense amounts
        amount_milliunits = txn.get("amount", 0)
        amount_dollars = abs(amount_milliunits) / 1000.0

        # Skip zero-amount or transfer transactions
        if amount_dollars == 0:
            continue
        if txn.get("transfer_account_id"):
            continue  # Internal transfer, not an expense

        vendor = txn.get("payee_name") or txn.get("memo") or "Unknown Vendor"
        description = txn.get("memo") or ""
        category_name = txn.get("category_name") or ""
        account_name = txn.get("account_name") or ""

        normalized.append(
            {
                # Common fields expected by categorizer.py
                "id": txn["id"],
                "TxnDate": txn["date"],
                "TotalAmt": amount_dollars,
                "vendor": vendor,
                "memo": description,
                # YNAB-specific context
                "ynab_category": category_name,
                "ynab_account": account_name,
                "ynab_cleared": txn.get("cleared", "uncleared"),
                "ynab_approved": txn.get("approved", False),
                "is_outflow": amount_milliunits < 0,
                "_source": "ynab",
                "raw": txn,
            }
        )

    return normalized


# ---------------------------------------------------------------------------
# Write-back
# ---------------------------------------------------------------------------


def update_transaction_memo(
    txn_id: str,
    memo: str,
    budget_id: str | None = None,
    apply: bool = False,
) -> bool:
    """
    Update the memo field of a YNAB transaction.

    Used to store the bookkeeping category in the memo for reference.
    In preview mode (apply=False), prints what would be done.
    """
    if budget_id is None:
        budget_id = get_budget_id()

    if not apply:
        print(f"  [preview] Would update YNAB transaction {txn_id[:8]}... memo → {memo!r}")
        return True

    payload = {
        "transaction": {
            "memo": memo,
        }
    }

    resp = requests.patch(
        f"{YNAB_BASE_URL}/budgets/{budget_id}/transactions/{txn_id}",
        headers=_headers(),
        json=payload,
        timeout=30,
    )

    if not resp.ok:
        print(
            f"  Warning: Could not update transaction {txn_id[:8]}: "
            f"{resp.status_code} {resp.text}",
            file=sys.stderr,
        )
        return False

    return True


# ---------------------------------------------------------------------------
# Cache helpers (shared pattern with qb_client.py)
# ---------------------------------------------------------------------------


def cache_transactions(transactions: list[dict[str, Any]], month: str) -> Path:
    """Save YNAB transactions to local cache."""
    from config import get_cache_dir  # local import to avoid circular

    cache_dir = get_cache_dir(month)
    cache_dir.mkdir(parents=True, exist_ok=True)

    path = cache_dir / "ynab_transactions.json"
    with open(path, "w") as f:
        json.dump(transactions, f, indent=2, default=str)

    print(f"Cached {len(transactions)} YNAB transactions → {path}")
    return path


def load_cached_transactions(month: str) -> list[dict[str, Any]]:
    """Load cached YNAB transactions for a month."""
    from config import get_cache_dir

    path = get_cache_dir(month) / "ynab_transactions.json"
    if not path.exists():
        raise FileNotFoundError(
            f"No cached YNAB data for {month}. "
            f"Run 'claire bookkeep --month {month}' first."
        )
    with open(path) as f:
        return json.load(f)  # type: ignore[no-any-return]
