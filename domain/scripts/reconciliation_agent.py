"""
Monthly reconciliation agent — YNAB transactions → Discord clarification loop.

Workflow:
  1. Pull all YNAB transactions for the target month
  2. Auto-categorize known payees (via vendor history + keyword mapping)
  3. Post each unknown transaction to Discord one at a time
  4. Wait for user reply/reaction to categorize
  5. Record decisions in vendor history
  6. Generate reconciliation report when all resolved

Run via:  claire bookkeep reconcile [--month YYYY-MM] [--no-discord] [--apply]
Cron:     0 9 1 * * claire bookkeep reconcile --month $(date +%Y-%m)
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

from categorizer import CategorizedTransaction, categorize_transactions
from config import load_config, get_output_dir, get_vendor_history_path
from discord_notifier import get_discord_client, CATEGORY_EMOJIS
from report_generator import generate_monthly_report
from vendor_history import load_vendor_history, record_decision
from ynab_client import (
    cache_transactions,
    get_budget_id,
    load_cached_transactions,
    normalize_transactions,
    pull_month_transactions,
    update_transaction_memo,
)


# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------

DEFAULT_TIMEOUT_HOURS = 48
POLL_INTERVAL_SECONDS = 30


def _default_month() -> str:
    """Return the previous month as YYYY-MM."""
    today = date.today()
    if today.month == 1:
        return f"{today.year - 1}-12"
    return f"{today.year}-{today.month - 1:02d}"


# ---------------------------------------------------------------------------
# Discord — per-transaction posting
# ---------------------------------------------------------------------------


def _post_single_transaction(
    client: Any,
    channel_id: str,
    txn: CategorizedTransaction,
    index: int,
    total: int,
) -> str | None:
    """
    Post a single unknown transaction to Discord for clarification.

    Format:
        ❓ [3/12] $47.32 at **AMZN MKTP** on Apr 3
        _office supplies order — what category?_
        React: 🏢 Office | 💻 Tech | ✈️ Travel | 🍽️ Meals | 🏠 Personal | ❓ Other
        Or reply with a category name.
    """
    month_day = txn.date[5:] if len(txn.date) >= 7 else txn.date

    emoji_legend = " | ".join(f"{e} {cat}" for e, cat in CATEGORY_EMOJIS.items())

    lines = [
        f"❓ [{index}/{total}] **${txn.amount:,.2f}** at **{txn.vendor}** on {month_day}",
    ]

    if txn.description and txn.description.lower() != txn.vendor.lower():
        lines.append(f"_{txn.description[:100]}_")

    lines += [
        f"React: {emoji_legend}",
        "Or reply with a category name (e.g., `Office Supplies`)",
    ]

    return client.send_message(channel_id, "\n".join(lines))


def _is_known_category(text: str) -> bool:
    """Return True if text is a known bookkeeping category (case-insensitive)."""
    from config import DEFAULT_VENDOR_CATEGORIES

    known: set[str] = {cat.lower() for cat in DEFAULT_VENDOR_CATEGORIES.values()}
    # Also accept emoji-mapped categories
    known.update(cat.lower() for cat in CATEGORY_EMOJIS.values())
    # Common categories not in keyword defaults
    known.update({
        "uncategorized", "needs review", "income", "payroll",
        "professional services", "advertising", "loan payment",
        "owner distribution", "other",
    })
    return text.lower() in known


def _wait_for_reply(
    client: Any,
    channel_id: str,
    message_id: str,
    timeout_hours: int = DEFAULT_TIMEOUT_HOURS,
) -> str | None:
    """
    Poll Discord until the user replies with a category or reacts with an emoji.

    Safety filters:
    - Skip messages from bot accounts (author.bot == true)
    - Validate free-form text against known categories
    - For unknown category names, prompt for confirmation before accepting

    Returns the chosen category string, or None if timed out.
    """
    timeout_seconds = timeout_hours * 3600
    start = time.time()
    last_message_id = message_id

    print(f"  Waiting for Discord reply (timeout: {timeout_hours}h)...")

    while time.time() - start < timeout_seconds:
        messages = client.get_messages(channel_id, after_id=last_message_id)

        for msg in messages:
            last_message_id = msg["id"]

            # Skip bot messages to avoid stray chatter / other bots
            author = msg.get("author", {})
            if author.get("bot"):
                continue

            content = msg.get("content", "").strip()
            if not content:
                continue

            # Skip claire commands (could be unrelated agent activity in channel)
            if content.startswith("claire ") or content.startswith("/"):
                continue

            # Check for known emoji category shorthand
            for emoji, category in CATEGORY_EMOJIS.items():
                if content == emoji:
                    print(f"  Emoji matched: {emoji} → {category}")
                    return category

            # Validate free-form text against known categories
            if _is_known_category(content):
                # Normalise to title-case for consistent storage
                normalised = content.title()
                print(f"  Category matched: {content!r} → {normalised!r}")
                return normalised

            # Unknown category — post a confirmation request and wait for y/n
            confirmation_id = client.send_message(
                channel_id,
                f"⚠️ `{content}` is not a known category.\n"
                f"Reply `y` to add it as a new category, or `n` to re-enter.",
            )
            if confirmation_id is None:
                continue

            # Wait up to 10 minutes for confirmation
            confirm_start = time.time()
            while time.time() - confirm_start < 600:
                confirm_msgs = client.get_messages(
                    channel_id, after_id=confirmation_id
                )
                for cmsg in confirm_msgs:
                    if cmsg.get("author", {}).get("bot"):
                        continue
                    reply = cmsg.get("content", "").strip().lower()
                    if reply in ("y", "yes"):
                        normalised = content.title()
                        print(f"  New category confirmed: {normalised!r}")
                        return normalised
                    if reply in ("n", "no"):
                        # User wants to re-enter — stop inner loop and re-prompt
                        client.send_message(
                            channel_id,
                            "OK, reply with the correct category name.",
                        )
                        break
                else:
                    time.sleep(POLL_INTERVAL_SECONDS)
                    continue
                break  # break outer for-loop, continue while loop to re-poll

        time.sleep(POLL_INTERVAL_SECONDS)

    print(f"  Timeout after {timeout_hours}h — flagging as 'Needs Review'")
    return None


# ---------------------------------------------------------------------------
# Main reconciliation loop
# ---------------------------------------------------------------------------


def run_reconciliation(
    month: str,
    apply: bool = False,
    no_discord: bool = False,
    timeout_hours: int = DEFAULT_TIMEOUT_HOURS,
    use_cache: bool = False,
) -> None:
    """
    Full monthly reconciliation loop.

    Steps:
      1. Pull/load YNAB transactions
      2. Auto-categorize known payees
      3. For each unknown: post to Discord, wait for reply
      4. Record decisions in vendor history
      5. Optionally write memo back to YNAB
      6. Generate monthly report
    """
    config = load_config()
    channel_id = config["discord"].get("channel_id", "")
    budget_id = get_budget_id()

    # 1. Pull transactions
    if use_cache:
        print(f"Loading cached YNAB transactions for {month}...")
        raw_txns = load_cached_transactions(month)
    else:
        raw_txns = pull_month_transactions(month, budget_id=budget_id)
        cache_transactions(raw_txns, month)

    # Normalize to common format
    transactions = normalize_transactions(raw_txns)
    print(f"Total transactions: {len(transactions)}")

    if not transactions:
        print(f"No transactions found for {month}. Nothing to reconcile.")
        return

    # 2. Auto-categorize known payees
    confidence_threshold = config.get("auto_categorize", {}).get(
        "confidence_threshold", 0.9
    )
    auto_categorized, needs_review = categorize_transactions(
        transactions, confidence_threshold=confidence_threshold
    )

    print(
        f"Auto-categorized: {len(auto_categorized)} | "
        f"Needs review: {len(needs_review)}"
    )

    # 3. Discord reconciliation loop for unknowns
    decisions: dict[str, str] = {}

    if needs_review and not no_discord:
        if not channel_id:
            print(
                "Discord channel not configured — skipping interactive review.\n"
                "Run 'claire bookkeep configure' to set up Discord.",
                file=sys.stderr,
            )
        else:
            client = get_discord_client()
            month_name = datetime.strptime(month, "%Y-%m").strftime("%B %Y")

            # Post intro message
            client.send_message(
                channel_id,
                f"📋 **Reconciliation — {month_name}**\n"
                f"I'll post {len(needs_review)} unknown transaction(s) one at a time.\n"
                f"Reply with a category or react with an emoji for each.",
            )

            for i, txn in enumerate(needs_review, 1):
                msg_id = _post_single_transaction(
                    client, channel_id, txn, index=i, total=len(needs_review)
                )

                if msg_id is None:
                    print(f"  Could not post transaction #{i} to Discord", file=sys.stderr)
                    continue

                category = _wait_for_reply(
                    client, channel_id, msg_id, timeout_hours=timeout_hours
                )

                if category:
                    decisions[txn.txn_id] = category
                    record_decision(txn.vendor, category)

                    # Write memo back to YNAB
                    update_transaction_memo(
                        txn.txn_id,
                        memo=f"[{category}]",
                        budget_id=budget_id,
                        apply=apply,
                    )

                    # Acknowledge in Discord
                    client.send_message(
                        channel_id,
                        f"✅ Recorded: **{txn.vendor}** → {category}",
                    )
                else:
                    decisions[txn.txn_id] = "Needs Review"
                    client.send_message(
                        channel_id,
                        f"⏰ Timed out — **{txn.vendor}** flagged as 'Needs Review'",
                    )

    elif needs_review and no_discord:
        print(
            f"Skipping Discord ({len(needs_review)} transactions flagged as 'Needs Review')"
        )
        for txn in needs_review:
            decisions[txn.txn_id] = "Needs Review"

    # 4. Merge auto-categorized + user decisions into final list
    all_categorized: list[CategorizedTransaction] = list(auto_categorized)
    for txn in needs_review:
        if txn.txn_id in decisions:
            from dataclasses import replace
            final_category = decisions[txn.txn_id]
            all_categorized.append(
                replace(txn, category=final_category, confidence=1.0, source="user")
            )
        else:
            all_categorized.append(txn)

    # 5. Generate report
    output_dir = get_output_dir()
    output_dir.mkdir(parents=True, exist_ok=True)

    report_path = generate_monthly_report(all_categorized, month, output_dir)
    print(f"Report saved → {report_path}")

    # 6. Post completion summary to Discord
    if not no_discord and channel_id:
        client = get_discord_client()
        month_name = datetime.strptime(month, "%Y-%m").strftime("%B %Y")

        decided = sum(1 for v in decisions.values() if v != "Needs Review")
        flagged = sum(1 for v in decisions.values() if v == "Needs Review")

        summary_lines = [
            f"✅ **{month_name} reconciliation complete**",
            "",
            f"{len(auto_categorized)} auto-categorized",
            f"{decided} categorized via Discord",
        ]
        if flagged:
            summary_lines.append(f"{flagged} flagged as 'Needs Review'")

        source_label = "preview" if not apply else "applied to YNAB"
        summary_lines += [
            "",
            f"Decisions {source_label}.",
            f"Report: `{report_path.name}`",
        ]

        client.send_message(channel_id, "\n".join(summary_lines))


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="reconciliation_agent",
        description="Monthly YNAB reconciliation via Discord",
    )
    parser.add_argument(
        "--month",
        default=_default_month(),
        help="Target month YYYY-MM (default: previous month)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write category memos back to YNAB (default: preview only)",
    )
    parser.add_argument(
        "--no-discord",
        action="store_true",
        help="Skip Discord notifications (flag unknowns as Needs Review)",
    )
    parser.add_argument(
        "--timeout-hours",
        type=int,
        default=DEFAULT_TIMEOUT_HOURS,
        help=f"Hours to wait per transaction (default: {DEFAULT_TIMEOUT_HOURS})",
    )
    parser.add_argument(
        "--cache",
        action="store_true",
        help="Use cached transactions instead of pulling from YNAB",
    )

    args = parser.parse_args()

    run_reconciliation(
        month=args.month,
        apply=args.apply,
        no_discord=args.no_discord,
        timeout_hours=args.timeout_hours,
        use_cache=args.cache,
    )


if __name__ == "__main__":
    main()
