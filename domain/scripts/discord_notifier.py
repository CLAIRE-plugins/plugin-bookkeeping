"""
Discord notifications for monthly bookkeeping.

Posts:
1. Monthly summary (revenue, expenses, P&L, auto-categorized count)
2. Review thread with flagged transactions (user reacts or replies to categorize)

Reads replies to update vendor history.
"""

from __future__ import annotations

import sys
import time
from datetime import datetime
from typing import Any

from categorizer import CategorizedTransaction, summarize_by_category
from config import load_config
from vendor_history import record_decision

# Category reaction emojis for quick user responses
CATEGORY_EMOJIS: dict[str, str] = {
    "🏢": "Office Supplies",
    "💻": "Computer/Internet",
    "✈️": "Travel",
    "🍽️": "Meals & Entertainment",
    "🏠": "Personal",
    "💰": "Loan Payment",
    "📤": "Owner Distribution",
    "🎯": "Advertising",
    "👥": "Payroll",
    "📋": "Professional Services",
    "❓": "Other",
}


def _get_discord_client() -> Any:
    """Lazy-load the Discord client to avoid import issues."""
    try:
        # Try loading from claire_py if available in PYTHONPATH
        from claire.discord.client import DiscordClient  # type: ignore[import]
    except ImportError:
        # Inline minimal Discord client for plugin isolation
        import requests as _requests

        class DiscordClient:  # type: ignore[no-redef]
            API = "https://discord.com/api/v10"

            def __init__(self, bot_token: str) -> None:
                self._headers = {
                    "Authorization": f"Bot {bot_token}",
                    "Content-Type": "application/json",
                }

            def send_message(self, channel_id: str, content: str) -> str | None:
                resp = _requests.post(
                    f"{self.API}/channels/{channel_id}/messages",
                    headers=self._headers,
                    json={"content": content},
                    timeout=10,
                )
                if not resp.ok:
                    print(
                        f"Discord error: {resp.status_code} {resp.text}",
                        file=sys.stderr,
                    )
                    return None
                return resp.json()["id"]

            def get_messages(self, channel_id: str, after_id: str) -> list[dict]:
                resp = _requests.get(
                    f"{self.API}/channels/{channel_id}/messages",
                    headers=self._headers,
                    params={"after": after_id, "limit": 100},
                    timeout=10,
                )
                if not resp.ok:
                    return []
                return resp.json()  # type: ignore[no-any-return]

            def verify_channel(self, channel_id: str) -> bool:
                resp = _requests.get(
                    f"{self.API}/channels/{channel_id}",
                    headers=self._headers,
                    timeout=10,
                )
                return resp.ok

    config = load_config()
    bot_token = config["discord"].get("bot_token", "")
    if not bot_token:
        raise RuntimeError(
            "Discord bot token not configured.\n"
            "Run 'claire bookkeep configure' or set DISCORD_BOT_TOKEN env var."
        )
    return DiscordClient(bot_token)


def get_discord_client() -> Any:
    """Public factory — returns a configured Discord client."""
    return _get_discord_client()


def post_monthly_summary(
    month: str,
    auto_categorized: list[CategorizedTransaction],
    needs_review: list[CategorizedTransaction],
    previous_month_totals: dict[str, float] | None = None,
) -> str | None:
    """
    Post the monthly bookkeeping summary to Discord.

    Returns the message ID of the posted summary.
    """
    config = load_config()
    channel_id = config["discord"].get("channel_id", "")
    if not channel_id:
        print(
            "Discord channel not configured — skipping notification.", file=sys.stderr
        )
        return None

    client = _get_discord_client()

    if not client.verify_channel(channel_id):
        print(f"Cannot reach Discord channel {channel_id}", file=sys.stderr)
        return None

    # Build summary
    all_txns = auto_categorized + needs_review
    by_category = summarize_by_category(all_txns)

    revenue = sum(
        amt
        for cat, amt in by_category.items()
        if any(k in cat.lower() for k in ["income", "revenue", "sales"])
    )
    expenses = sum(
        amt
        for cat, amt in by_category.items()
        if not any(k in cat.lower() for k in ["income", "revenue", "sales"])
    )
    net_income = revenue - expenses

    # Format month name
    month_name = datetime.strptime(month, "%Y-%m").strftime("%B %Y")

    lines = [
        f"📊 **Bookkeeping — {month_name}**",
        "",
        f"Revenue:    ${revenue:>10,.2f}",
        f"Expenses:   ${expenses:>10,.2f}",
        f"Net Income: ${net_income:>10,.2f}",
        "",
        f"✅ {len(auto_categorized)} transactions auto-categorized",
    ]

    if needs_review:
        lines.append(f"❓ {len(needs_review)} need your review (see thread below)")

    # Flag unusual spending vs previous month
    if previous_month_totals:
        for category, amount in by_category.items():
            prev = previous_month_totals.get(category, 0)
            if prev > 0 and amount > 0:
                change_pct = ((amount - prev) / prev) * 100
                if change_pct >= 50:
                    lines.append(
                        f"📈 {category} up {change_pct:.0f}% vs last month — verify?"
                    )

    message = "\n".join(lines)
    return client.send_message(channel_id, message)


def post_review_questions(
    month: str,
    needs_review: list[CategorizedTransaction],
    summary_message_id: str | None = None,
) -> str | None:
    """
    Post flagged transactions as a review thread in Discord.

    Format:
        ❓ Transaction Review — March 2026

        1. 03/05 — $1,250.00 — AMZN MKTP US
           React: 🏢 Office | 💻 Tech | 🏠 Personal | ❓ Other
           Reply: "1 Office Supplies" to categorize

    Returns message ID of the review post.
    """
    if not needs_review:
        return None

    config = load_config()
    channel_id = config["discord"].get("channel_id", "")
    if not channel_id:
        return None

    client = _get_discord_client()

    month_name = datetime.strptime(month, "%Y-%m").strftime("%B %Y")

    emoji_legend = " | ".join(
        f"{e} {cat}" for e, cat in list(CATEGORY_EMOJIS.items())[:6]
    )

    lines = [
        f"❓ **Transaction Review — {month_name}**",
        "",
        "Reply with `<number> <category>` to categorize (e.g., `1 Office Supplies`)",
        f"Or react with: {emoji_legend}",
        "",
    ]

    for i, txn in enumerate(needs_review[:20], 1):  # Cap at 20 per message
        date_short = txn.date[5:] if len(txn.date) >= 7 else txn.date  # MM-DD
        lines.append(f"{i}. {date_short} — ${txn.amount:,.2f} — **{txn.vendor}**")
        if txn.description and txn.description != txn.vendor:
            lines.append(f"   _{txn.description[:80]}_")

    if len(needs_review) > 20:
        lines.append(
            f"\n_(+{len(needs_review) - 20} more — run `claire bookkeep status` to see all)_"
        )

    message = "\n".join(lines)
    return client.send_message(channel_id, message)


def poll_review_replies(
    channel_id: str,
    review_message_id: str,
    needs_review: list[CategorizedTransaction],
    timeout_seconds: int = 300,
    poll_interval: int = 10,
) -> dict[str, str]:
    """
    Poll Discord for user replies categorizing flagged transactions.

    Looks for messages of the form: "<number> <category>"
    Returns dict of txn_id → chosen category.
    """
    client = _get_discord_client()
    decisions: dict[str, str] = {}

    # Build index: reply number → transaction
    txn_by_number: dict[int, CategorizedTransaction] = dict(
        enumerate(needs_review[:20], 1)
    )

    print(f"Polling Discord for replies (timeout: {timeout_seconds}s)...")
    start = time.time()
    last_message_id = review_message_id

    while time.time() - start < timeout_seconds:
        messages = client.get_messages(channel_id, after_id=last_message_id)

        for msg in messages:
            last_message_id = msg["id"]
            content = msg.get("content", "").strip()

            # Parse "<number> <category>" pattern
            parts = content.split(None, 1)
            if len(parts) == 2:
                try:
                    num = int(parts[0])
                    category = parts[1].strip()
                    if num in txn_by_number:
                        txn = txn_by_number[num]
                        decisions[txn.txn_id] = category
                        record_decision(txn.vendor, category)
                        print(f"  Recorded: #{num} {txn.vendor} → {category}")
                except (ValueError, KeyError):
                    pass

        if len(decisions) >= len(needs_review[:20]):
            break

        time.sleep(poll_interval)

    return decisions


def send_completion_notice(
    month: str,
    decisions: dict[str, str],
    apply: bool = False,
) -> None:
    """Post a completion notice after processing user replies."""
    config = load_config()
    channel_id = config["discord"].get("channel_id", "")
    if not channel_id:
        return

    client = _get_discord_client()

    month_name = datetime.strptime(month, "%Y-%m").strftime("%B %Y")

    mode = (
        "applied to QuickBooks ✅"
        if apply
        else "saved (preview mode — run with --apply to write to QuickBooks)"
    )

    lines = [
        f"✅ **Bookkeeping complete — {month_name}**",
        "",
        f"{len(decisions)} categorization(s) {mode}",
        "",
        "Report saved to ~/Documents/bookkeeping/",
    ]

    client.send_message(channel_id, "\n".join(lines))
