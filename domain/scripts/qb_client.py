"""
QuickBooks API client for monthly bookkeeping.

Fetches transactions for a specific month (YYYY-MM format).
Reuses OAuth2 auth from tax-prep plugin.
Write-back operations are stubbed — requires #1391 to be merged.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests
import yaml
from config import get_cache_dir, get_qb_credentials_path, load_qb_credentials

QB_BASE_URL = "https://quickbooks.api.intuit.com/v3/company"
QB_SANDBOX_URL = "https://sandbox-quickbooks.api.intuit.com/v3/company"

QB_TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"


def _api_headers(access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
    }


def _get_base_url(sandbox: bool = False) -> str:
    return QB_SANDBOX_URL if sandbox else QB_BASE_URL


def _get_valid_token() -> tuple[str, str]:
    """Return (access_token, realm_id), refreshing if needed."""
    creds = load_qb_credentials()

    required = ["client_id", "client_secret", "realm_id", "refresh_token"]
    missing = [k for k in required if not creds.get(k)]
    if missing:
        print(
            f"Missing QuickBooks credentials: {', '.join(missing)}\n"
            "Run 'claire tax-prep connect' to authorize QuickBooks.",
            file=sys.stderr,
        )
        sys.exit(1)

    expiry_str = creds.get("token_expiry", "")
    if expiry_str:
        expiry = datetime.fromisoformat(expiry_str)
        if datetime.utcnow() < expiry - timedelta(minutes=5):
            return creds["access_token"], creds["realm_id"]

    # Refresh expired token
    print("Refreshing QuickBooks access token...")
    resp = requests.post(
        QB_TOKEN_URL,
        auth=(creds["client_id"], creds["client_secret"]),
        data={
            "grant_type": "refresh_token",
            "refresh_token": creds["refresh_token"],
        },
        headers={"Accept": "application/json"},
        timeout=30,
    )
    resp.raise_for_status()
    token_data = resp.json()

    expiry = datetime.utcnow() + timedelta(seconds=token_data.get("expires_in", 3600))
    creds.update(
        {
            "access_token": token_data["access_token"],
            "refresh_token": token_data.get("refresh_token", creds["refresh_token"]),
            "token_expiry": expiry.isoformat(),
        }
    )

    # Save updated tokens back to tax-prep credentials file
    path = get_qb_credentials_path()
    with open(path, "w") as f:
        yaml.dump(dict(creds), f, default_flow_style=False)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)

    return creds["access_token"], creds["realm_id"]


def _fetch_query(
    realm_id: str,
    access_token: str,
    query: str,
    sandbox: bool = False,
) -> dict[str, Any]:
    """Execute a QuickBooks SQL-like query."""
    url = f"{_get_base_url(sandbox)}/{realm_id}/query"
    resp = requests.get(
        url,
        headers=_api_headers(access_token),
        params={"query": query},
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()  # type: ignore[no-any-return]


def _fetch_all_pages(
    realm_id: str,
    access_token: str,
    entity: str,
    where_clause: str,
    sandbox: bool = False,
) -> list[dict[str, Any]]:
    """Fetch all records for an entity with optional WHERE clause, handling pagination."""
    results = []
    start = 1
    page_size = 1000

    while True:
        query = f"SELECT * FROM {entity} WHERE {where_clause} STARTPOSITION {start} MAXRESULTS {page_size}"
        data = _fetch_query(realm_id, access_token, query, sandbox)

        query_response = data.get("QueryResponse", {})
        items = query_response.get(entity, [])
        results.extend(items)

        if len(items) < page_size:
            break
        start += page_size

    return results


def pull_month_transactions(
    month: str,
    sandbox: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """
    Pull all transactions for a specific month (YYYY-MM).

    Returns a dict with transaction type → list of transactions.
    """
    access_token, realm_id = _get_valid_token()

    # Build date range for the month
    year, mon = month.split("-")
    start_date = f"{year}-{mon}-01"
    # Last day of month
    first_of_next = datetime(int(year), int(mon), 1) + timedelta(days=32)
    last_day = (first_of_next.replace(day=1) - timedelta(days=1)).day
    end_date = f"{year}-{mon}-{last_day:02d}"

    print(f"Pulling transactions for {month} ({start_date} → {end_date})...")
    where_clause = f"TxnDate >= '{start_date}' AND TxnDate <= '{end_date}'"

    transactions: dict[str, list[dict[str, Any]]] = {}

    entities = [
        "Purchase",
        "Bill",
        "BillPayment",
        "JournalEntry",
        "Invoice",
        "Payment",
        "SalesReceipt",
        "Deposit",
        "Transfer",
    ]

    for entity in entities:
        print(f"  Pulling {entity}...")
        try:
            records = _fetch_all_pages(
                realm_id, access_token, entity, where_clause, sandbox
            )
            transactions[entity] = records
            print(f"    {len(records)} records")
        except requests.HTTPError as e:
            print(f"    Warning: Could not fetch {entity}: {e}")
            transactions[entity] = []

    return transactions


def cache_transactions(transactions: dict[str, Any], month: str) -> Path:
    """Save pulled transactions to local cache."""
    cache_dir = get_cache_dir(month)
    cache_dir.mkdir(parents=True, exist_ok=True)

    path = cache_dir / "transactions.json"
    with open(path, "w") as f:
        json.dump(transactions, f, indent=2, default=str)

    return path


def load_cached_transactions(month: str) -> dict[str, list[dict[str, Any]]]:
    """Load cached transactions for a month."""
    path = get_cache_dir(month) / "transactions.json"
    if not path.exists():
        raise FileNotFoundError(
            f"No cached data for {month}. Run 'claire bookkeep --month {month}' first."
        )
    with open(path) as f:
        return json.load(f)


def flatten_transactions(
    transactions: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Flatten multi-type transaction dict into a single list."""
    all_txns = []
    for entity_type, records in transactions.items():
        for record in records:
            record["_entity_type"] = entity_type
            all_txns.append(record)
    return all_txns


def write_back_category(
    txn_id: str,
    entity_type: str,
    category: str,
    apply: bool = False,
    sandbox: bool = False,
) -> bool:
    """
    Write a category back to QuickBooks.

    NOTE: This is a stub. Full implementation requires #1391 (write operations).
    In preview mode (apply=False), just prints what would be done.
    """
    if not apply:
        print(f"  [preview] Would update {entity_type} #{txn_id} → {category}")
        return True

    # TODO: Implement write-back when #1391 is merged
    # The QB API requires a full object read-modify-write pattern:
    # 1. GET /v3/company/{realm_id}/{entity}/{id} to get current object + SyncToken
    # 2. PATCH or POST /v3/company/{realm_id}/{entity} with updated AccountRef
    print(
        f"  Write-back not yet implemented (requires #1391). "
        f"Would update {entity_type} #{txn_id} → {category}"
    )
    return False
