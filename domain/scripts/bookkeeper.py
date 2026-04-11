"""
Monthly bookkeeping orchestrator.

Entry point for 'claire bookkeep' — coordinates:
1. Pull transactions from QuickBooks for the target month
2. Auto-categorize via mapping + vendor history
3. Post summary + review questions to Discord
4. Poll for user decisions on flagged transactions
5. Update vendor history with decisions
6. Write accepted categories back to QuickBooks (if --apply)
7. Generate monthly Excel report
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

from categorizer import categorize_transactions
from config import load_config, save_config
from discord_notifier import (
    poll_review_replies,
    post_monthly_summary,
    post_review_questions,
    send_completion_notice,
)
from qb_client import (
    cache_transactions,
    flatten_transactions,
    load_cached_transactions,
    pull_month_transactions,
    write_back_category,
)
from report_generator import generate_monthly_report
from vendor_history import get_stats


def _default_month() -> str:
    """Return the previous month as YYYY-MM."""
    today = date.today()
    if today.month == 1:
        return f"{today.year - 1}-12"
    return f"{today.year}-{today.month - 1:02d}"


def cmd_run(args: argparse.Namespace) -> None:
    """Run full monthly bookkeeping cycle."""
    month = args.month or _default_month()
    apply = args.apply
    no_discord = args.no_discord
    sandbox = getattr(args, "sandbox", False)

    config = load_config()
    confidence_threshold = config["auto_categorize"]["confidence_threshold"]

    print(f"\n{'=' * 60}")
    print(f"  Monthly Bookkeeping — {month}")
    print(
        f"  Mode: {'APPLY (write to QuickBooks)' if apply else 'PREVIEW (no changes)'}"
    )
    print(f"{'=' * 60}\n")

    # Step 1: Pull transactions
    print("Step 1/5: Pulling transactions from QuickBooks...")
    transactions_by_type = pull_month_transactions(month, sandbox=sandbox)
    cache_path = cache_transactions(transactions_by_type, month)
    print(f"  Cached to: {cache_path}")

    all_txns = flatten_transactions(transactions_by_type)
    print(f"  Total transactions: {len(all_txns)}\n")

    # Step 2: Auto-categorize
    print("Step 2/5: Auto-categorizing transactions...")
    auto_categorized, needs_review = categorize_transactions(
        all_txns, confidence_threshold=confidence_threshold
    )
    print(f"  Auto-categorized: {len(auto_categorized)}")
    print(f"  Needs review: {len(needs_review)}\n")

    # Step 3: Post Discord summary
    decisions: dict[str, str] = {}
    summary_msg_id = None
    review_msg_id = None

    if not no_discord:
        print("Step 3/5: Posting to Discord...")
        summary_msg_id = post_monthly_summary(month, auto_categorized, needs_review)
        if summary_msg_id:
            print(f"  Summary posted (message ID: {summary_msg_id})")

        if needs_review:
            review_msg_id = post_review_questions(month, needs_review, summary_msg_id)
            if review_msg_id:
                print(f"  Review questions posted (message ID: {review_msg_id})")
        print()
    else:
        print("Step 3/5: Skipping Discord (--no-discord)\n")

    # Step 4: Poll for user decisions (if Discord enabled and there are flagged items)
    if not no_discord and needs_review and review_msg_id:
        channel_id = config["discord"].get("channel_id", "")
        if channel_id:
            print("Step 4/5: Waiting for Discord review replies (5 minutes)...")
            print("  Reply in Discord with: '<number> <category>'")
            print("  Press Ctrl+C to skip and process without user input\n")
            try:
                decisions = poll_review_replies(
                    channel_id=channel_id,
                    review_message_id=review_msg_id,
                    needs_review=needs_review,
                    timeout_seconds=300,
                )
                print(f"  Received {len(decisions)} decision(s)\n")
            except KeyboardInterrupt:
                print("\n  Skipped Discord polling.\n")
        else:
            print("Step 4/5: Skipping Discord poll (channel not configured)\n")
    else:
        if not needs_review:
            print("Step 4/5: No review needed — all transactions auto-categorized\n")
        else:
            print("Step 4/5: Skipping Discord poll\n")

    # Step 5: Write-back to QuickBooks
    print("Step 5/5: Processing categorizations...")
    # Apply auto-categorizations
    for txn in auto_categorized:
        write_back_category(
            txn_id=txn.txn_id,
            entity_type=txn.raw.get("_entity_type", "Purchase"),
            category=txn.category,
            apply=apply,
            sandbox=sandbox,
        )

    # Apply user decisions for flagged transactions
    for txn in needs_review:
        if txn.txn_id in decisions:
            category = decisions[txn.txn_id]
            write_back_category(
                txn_id=txn.txn_id,
                entity_type=txn.raw.get("_entity_type", "Purchase"),
                category=category,
                apply=apply,
                sandbox=sandbox,
            )

    # Generate Excel report
    print("\nGenerating Excel report...")
    report_path = generate_monthly_report(
        month=month,
        auto_categorized=auto_categorized,
        needs_review=needs_review,
    )

    # Post completion notice to Discord
    if not no_discord:
        send_completion_notice(month, decisions, apply=apply)

    # Save run status
    _save_run_status(month, len(auto_categorized), len(needs_review), len(decisions))

    print(f"\n{'=' * 60}")
    print(f"  Bookkeeping complete for {month}")
    print(f"  Auto-categorized: {len(auto_categorized)} transactions")
    print(f"  Reviewed: {len(decisions)}/{len(needs_review)} flagged transactions")
    print(f"  Report: {report_path}")
    if not apply:
        print("\n  [PREVIEW MODE] Run with --apply to write to QuickBooks")
    print(f"{'=' * 60}\n")


def cmd_configure(args: argparse.Namespace) -> None:
    """Interactive configuration setup."""
    print("\nBookkeeping Plugin Configuration")
    print("=" * 40)

    config = load_config()

    print("\nQuickBooks credentials are shared with tax-prep plugin.")
    print("Run 'claire tax-prep connect' if not already authorized.\n")

    # Discord config
    current_token = config["discord"].get("bot_token", "")
    token_display = (
        f"[configured: ...{current_token[-8:]}]" if current_token else "[not set]"
    )
    token = input(f"Discord bot token {token_display}: ").strip()
    if token:
        config["discord"]["bot_token"] = token

    current_channel = config["discord"].get("channel_id", "")
    channel_display = (
        f"[current: {current_channel}]" if current_channel else "[not set]"
    )
    channel = input(f"Discord channel ID {channel_display}: ").strip()
    if channel:
        config["discord"]["channel_id"] = channel

    # Confidence threshold
    current_threshold = config["auto_categorize"]["confidence_threshold"]
    threshold_input = input(
        f"Auto-categorization confidence threshold [{current_threshold}] (0.0-1.0): "
    ).strip()
    if threshold_input:
        try:
            config["auto_categorize"]["confidence_threshold"] = float(threshold_input)
        except ValueError:
            print("Invalid threshold — keeping current value.")

    save_config(config)
    print("\nConfiguration saved.")
    print("Run 'claire bookkeep' to start monthly bookkeeping.")


def cmd_report(args: argparse.Namespace) -> None:
    """Regenerate report from cached data."""
    month = args.month or _default_month()
    print(f"Generating report for {month} from cached data...")

    try:
        transactions_by_type = load_cached_transactions(month)
    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    config = load_config()
    confidence_threshold = config["auto_categorize"]["confidence_threshold"]

    all_txns = flatten_transactions(transactions_by_type)
    auto_categorized, needs_review = categorize_transactions(
        all_txns, confidence_threshold=confidence_threshold
    )

    report_path = generate_monthly_report(
        month=month,
        auto_categorized=auto_categorized,
        needs_review=needs_review,
    )
    print(f"Report: {report_path}")


def cmd_status(args: argparse.Namespace) -> None:
    """Show status of last bookkeeping run."""
    status_path = Path.home() / ".claire" / "bookkeeping" / "last_run.json"

    if not status_path.exists():
        print("No bookkeeping runs found.")
        print("Run 'claire bookkeep' to start.")
        return

    with open(status_path) as f:
        status = json.load(f)

    print("\nLast bookkeeping run:")
    print(f"  Month:            {status.get('month', 'unknown')}")
    print(f"  Run at:           {status.get('run_at', 'unknown')}")
    print(f"  Auto-categorized: {status.get('auto_categorized', 0)}")
    print(f"  Needs review:     {status.get('needs_review', 0)}")
    print(f"  Reviewed:         {status.get('reviewed', 0)}")

    stats = get_stats()
    print(f"\nVendor history: {stats['total_vendors']} vendors learned")
    if stats["categories"]:
        print("  Top categories:")
        for cat, count in sorted(
            stats["categories"].items(), key=lambda x: x[1], reverse=True
        )[:5]:
            print(f"    {cat}: {count} vendors")

    config = load_config()
    channel = config["discord"].get("channel_id", "")
    token = config["discord"].get("bot_token", "")
    discord_status = "configured ✓" if channel and token else "not configured"
    print(f"\nDiscord: {discord_status}")


def _save_run_status(
    month: str,
    auto_count: int,
    review_count: int,
    reviewed_count: int,
) -> None:
    status = {
        "month": month,
        "run_at": datetime.utcnow().isoformat(),
        "auto_categorized": auto_count,
        "needs_review": review_count,
        "reviewed": reviewed_count,
    }
    status_dir = Path.home() / ".claire" / "bookkeeping"
    status_dir.mkdir(parents=True, exist_ok=True)

    with open(status_dir / "last_run.json", "w") as f:
        json.dump(status, f, indent=2)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Monthly automated bookkeeping via QuickBooks"
    )
    subparsers = parser.add_subparsers(dest="command")

    # run (default)
    run_parser = subparsers.add_parser("run", help="Run monthly bookkeeping cycle")
    run_parser.add_argument(
        "--month", help="Target month YYYY-MM (default: last month)"
    )
    run_parser.add_argument(
        "--apply", action="store_true", help="Write to QuickBooks (preview by default)"
    )
    run_parser.add_argument(
        "--no-discord", action="store_true", help="Skip Discord notifications"
    )
    run_parser.add_argument("--sandbox", action="store_true", help="Use QB sandbox")

    # configure
    subparsers.add_parser("configure", help="Interactive setup")

    # report
    report_parser = subparsers.add_parser(
        "report", help="Generate/regenerate Excel report"
    )
    report_parser.add_argument(
        "--month", help="Target month YYYY-MM (default: last month)"
    )

    # status
    subparsers.add_parser("status", help="Show last run status")

    args = parser.parse_args()

    if args.command == "configure":
        cmd_configure(args)
    elif args.command == "report":
        cmd_report(args)
    elif args.command == "status":
        cmd_status(args)
    else:
        # Default: run
        if not hasattr(args, "month"):
            args.month = None
        if not hasattr(args, "apply"):
            args.apply = False
        if not hasattr(args, "no_discord"):
            args.no_discord = False
        if not hasattr(args, "sandbox"):
            args.sandbox = False
        cmd_run(args)


if __name__ == "__main__":
    main()
