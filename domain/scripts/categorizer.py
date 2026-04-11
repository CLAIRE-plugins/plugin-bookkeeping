"""
Transaction auto-categorizer — source-agnostic (YNAB or QuickBooks).

Uses a priority chain to assign a category to each transaction:
1. Vendor history (learned from past user decisions) — highest confidence
2. YNAB category (if already set in the budget) — high confidence
3. Keyword mapping (mapping.yaml + built-in defaults)
4. Source-specific account type heuristics (QB only)
5. Uncategorized — needs user review
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from config import load_mapping
from vendor_history import load_vendor_history, lookup_vendor


@dataclass
class CategorizedTransaction:
    """A transaction with an assigned category and confidence score."""

    txn_id: str
    date: str
    amount: float
    vendor: str
    description: str
    category: str
    confidence: float  # 0.0 to 1.0
    source: str  # "history", "ynab_category", "mapping", "heuristic", "uncategorized", "user"
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def needs_review(self) -> bool:
        return self.confidence < 0.9

    def to_dict(self) -> dict[str, Any]:
        return {
            "txn_id": self.txn_id,
            "date": self.date,
            "amount": self.amount,
            "vendor": self.vendor,
            "description": self.description,
            "category": self.category,
            "confidence": self.confidence,
            "source": self.source,
        }


def categorize_transactions(
    transactions: list[dict[str, Any]],
    confidence_threshold: float = 0.9,
) -> tuple[list[CategorizedTransaction], list[CategorizedTransaction]]:
    """
    Categorize a list of transactions (YNAB or QuickBooks format).

    Accepts both normalized YNAB format (from ynab_client.normalize_transactions)
    and raw QuickBooks transaction objects.

    Returns:
        (auto_categorized, needs_review) — two separate lists
    """
    mapping = load_mapping()
    history = load_vendor_history()

    auto_categorized: list[CategorizedTransaction] = []
    needs_review: list[CategorizedTransaction] = []

    for txn in transactions:
        categorized = _categorize_one(txn, mapping, history)

        if categorized.confidence >= confidence_threshold:
            auto_categorized.append(categorized)
        else:
            needs_review.append(categorized)

    return auto_categorized, needs_review


def _categorize_one(
    txn: dict[str, Any],
    mapping: dict[str, str],
    history: dict[str, str],
) -> CategorizedTransaction:
    """Categorize a single transaction using the priority chain."""
    txn_id = _extract_id(txn)
    date = _extract_date(txn)
    amount = _extract_amount(txn)
    vendor = _extract_vendor(txn)
    description = _extract_description(txn)
    data_source = txn.get("_source", "quickbooks")

    # 1. Check vendor history (learned from past decisions)
    history_category = lookup_vendor(vendor, history)
    if history_category:
        return CategorizedTransaction(
            txn_id=txn_id,
            date=date,
            amount=amount,
            vendor=vendor,
            description=description,
            category=history_category,
            confidence=0.95,
            source="history",
            raw=txn,
        )

    # 2. YNAB category (if already set in the budget and not generic)
    if data_source == "ynab":
        ynab_category = txn.get("ynab_category", "")
        if ynab_category and ynab_category not in (
            "Uncategorized",
            "Inflow: Ready to Assign",
            "",
        ):
            return CategorizedTransaction(
                txn_id=txn_id,
                date=date,
                amount=amount,
                vendor=vendor,
                description=description,
                category=ynab_category,
                confidence=0.9,
                source="ynab_category",
                raw=txn,
            )

    # 3. Keyword mapping (mapping.yaml + built-in)
    vendor_lower = vendor.lower()
    for keyword, category in mapping.items():
        if keyword in vendor_lower or keyword in description.lower():
            return CategorizedTransaction(
                txn_id=txn_id,
                date=date,
                amount=amount,
                vendor=vendor,
                description=description,
                category=category,
                confidence=0.85,
                source="mapping",
                raw=txn,
            )

    # 4. QuickBooks account type heuristic (QB-specific)
    if data_source == "quickbooks":
        account_name = _extract_account_name(txn)
        if account_name:
            account_lower = account_name.lower()
            if any(k in account_lower for k in ["income", "revenue", "sales"]):
                return CategorizedTransaction(
                    txn_id=txn_id,
                    date=date,
                    amount=amount,
                    vendor=vendor,
                    description=description,
                    category="Income",
                    confidence=0.75,
                    source="heuristic",
                    raw=txn,
                )
            if any(k in account_lower for k in ["payroll", "salary", "wage"]):
                return CategorizedTransaction(
                    txn_id=txn_id,
                    date=date,
                    amount=amount,
                    vendor=vendor,
                    description=description,
                    category="Payroll",
                    confidence=0.75,
                    source="heuristic",
                    raw=txn,
                )

    # 5. Uncategorized — needs user review
    return CategorizedTransaction(
        txn_id=txn_id,
        date=date,
        amount=amount,
        vendor=vendor,
        description=description,
        category="Uncategorized",
        confidence=0.0,
        source="uncategorized",
        raw=txn,
    )


# ---------------------------------------------------------------------------
# Field extractors — handle both YNAB and QB formats
# ---------------------------------------------------------------------------


def _extract_id(txn: dict[str, Any]) -> str:
    return str(txn.get("id", txn.get("Id", "")))


def _extract_date(txn: dict[str, Any]) -> str:
    # YNAB: "date" field (YYYY-MM-DD)
    # QB: "TxnDate" field
    return txn.get("date", txn.get("TxnDate", ""))


def _extract_amount(txn: dict[str, Any]) -> float:
    # Normalized format (from ynab_client.normalize_transactions): TotalAmt
    # Raw QB: TotalAmt or Amount or first Line Amount
    raw: Any = txn.get("TotalAmt") or txn.get("Amount")
    if raw is None and isinstance(txn.get("Line"), list):
        lines = txn["Line"]
        raw = lines[0].get("Amount", 0) if lines else 0
    if raw is None:
        raw = 0
    try:
        return abs(float(raw))
    except (TypeError, ValueError):
        return 0.0


def _extract_vendor(txn: dict[str, Any]) -> str:
    """Extract vendor/payee name from YNAB or QB transaction."""
    # Normalized YNAB format
    if txn.get("vendor"):
        return str(txn["vendor"])

    # Raw QB: EntityRef (vendor/customer)
    entity = txn.get("EntityRef")
    if entity and isinstance(entity, dict):
        return entity.get("name", "")

    # QB fallback: first line account name
    lines = txn.get("Line", [])
    if lines and isinstance(lines, list):
        first_line = lines[0] if lines else {}
        account_based = first_line.get("AccountBasedExpenseLineDetail", {})
        account_ref = account_based.get("AccountRef", {})
        if account_ref.get("name"):
            return account_ref["name"]

    # Memo as last resort
    memo = txn.get("PrivateNote") or txn.get("Memo") or txn.get("memo") or ""
    if memo:
        return str(memo)[:50]

    return "Unknown Vendor"


def _extract_description(txn: dict[str, Any]) -> str:
    """Extract description/memo from transaction."""
    return (
        txn.get("memo")
        or txn.get("PrivateNote")
        or txn.get("Memo")
        or txn.get("DocNumber", "")
        or ""
    )


def _extract_account_name(txn: dict[str, Any]) -> str:
    """Extract QB account name from the first line item."""
    lines = txn.get("Line", [])
    if not lines:
        return ""

    first_line = lines[0] if isinstance(lines, list) else {}

    for detail_key in (
        "AccountBasedExpenseLineDetail",
        "SalesItemLineDetail",
        "JournalEntryLineDetail",
    ):
        detail = first_line.get(detail_key, {})
        account_ref = detail.get("AccountRef", {})
        if account_ref.get("name"):
            return account_ref["name"]

    return ""


def summarize_by_category(
    transactions: list[CategorizedTransaction],
) -> dict[str, float]:
    """Aggregate transaction amounts by category."""
    totals: dict[str, float] = {}
    for txn in transactions:
        totals[txn.category] = totals.get(txn.category, 0.0) + txn.amount
    return dict(sorted(totals.items(), key=lambda x: x[1], reverse=True))
