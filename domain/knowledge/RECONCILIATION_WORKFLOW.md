---
domain: bookkeeping
category: knowledge
name: RECONCILIATION_WORKFLOW
title: "Bookkeeping — Monthly Reconciliation Workflow"
keywords: [bookkeeping, reconciliation, ynab, discord, monthly, workflow, transactions]
updated: 2026-04-11
---

# Monthly Reconciliation Workflow

The monthly reconciliation loop pulls transactions from YNAB (or QuickBooks),
auto-categorizes known payees, and resolves unknowns via Discord.

---

## Overview

```
1st of month (cron) OR on-demand
  → pull YNAB transactions for previous month
  → auto-categorize via vendor history + keyword mapping
  → for each unknown:
      Discord: "❓ $47.32 at 'AMZN MKTP' on Apr 3 — what category?"
      user replies: "office supplies" OR reacts with emoji
      → record decision in vendor history
      → update YNAB memo (optional --apply flag)
  → generate monthly Excel report
  → post summary to Discord: "✅ April reconciled — 47 transactions, 3 flagged"
```

---

## Running the Reconciliation Loop

```bash
# Full cycle (previous month by default)
claire bookkeep reconcile

# Specific month
claire bookkeep reconcile --month 2026-03

# Preview (no YNAB write-back)
claire bookkeep reconcile                     # default is preview

# Apply: write category memos back to YNAB
claire bookkeep reconcile --apply

# No Discord (flag unknowns as Needs Review)
claire bookkeep reconcile --no-discord

# Use cached transactions (skip YNAB pull)
claire bookkeep reconcile --cache
```

---

## Discord Interaction Format

For each unknown transaction, the agent posts:

```
❓ [3/12] $47.32 at **AMZN MKTP** on Apr 3
_prime order confirmation_
React: 🏢 Office | 💻 Tech | ✈️ Travel | 🍽️ Meals | 🏠 Personal | ❓ Other
Or reply with a category name (e.g., `Office Supplies`)
```

The agent waits up to **48 hours** per transaction for a reply. If no reply
arrives within the timeout, the transaction is flagged as `Needs Review`.

---

## Emoji → Category Mapping

| Emoji | Category |
|-------|----------|
| 🏢 | Office Supplies |
| 💻 | Computer/Internet |
| ✈️ | Travel |
| 🍽️ | Meals & Entertainment |
| 🏠 | Personal |
| 💰 | Loan Payment |
| 📤 | Owner Distribution |
| 🎯 | Advertising |
| 👥 | Payroll |
| 📋 | Professional Services |
| ❓ | Other |

---

## Auto-Categorization Priority Chain

1. **Vendor history** (confidence: 0.95) — learned from past user decisions
2. **YNAB category** (confidence: 0.90) — if already set in the budget
3. **Keyword mapping** (confidence: 0.85) — `~/.claire/bookkeeping/vendor_history.yaml` + built-ins
4. **QB account heuristic** (confidence: 0.75) — QuickBooks source only
5. **Uncategorized** (confidence: 0.0) — sent to Discord for review

Transactions with confidence ≥ 0.9 are auto-categorized. Below 0.9 → Discord review.

---

## Monthly Cron Setup

```bash
# Edit crontab
crontab -e

# Run reconciliation on 1st of each month at 9am
0 9 1 * * YNAB_TOKEN=<token> YNAB_BUDGET_ID=<id> DISCORD_BOT_TOKEN=<token> DISCORD_CHANNEL_ID=<id> claire bookkeep reconcile --month $(date +\%Y-\%m)
```

Or use `claire schedule` to set up a managed cron trigger.

---

## Output Files

| File | Description |
|------|-------------|
| `~/Documents/bookkeeping/YYYY-MM-summary.xlsx` | Monthly Excel report |
| `~/.claire/bookkeeping/cache/YYYY-MM/ynab_transactions.json` | Cached YNAB pull |
| `~/.claire/bookkeeping/vendor_history.yaml` | Learned vendor → category decisions |

---

## Troubleshooting

**No transactions found:**
- Verify `YNAB_TOKEN` and `YNAB_BUDGET_ID` are set
- Check YNAB API at `https://api.youneedabudget.com/v1`

**Discord messages not posting:**
- Verify `DISCORD_BOT_TOKEN` and `DISCORD_CHANNEL_ID` are set
- Run `claire bookkeep configure` to re-validate Discord config

**Timeout too short:**
- Use `--timeout-hours 72` for a longer wait window
