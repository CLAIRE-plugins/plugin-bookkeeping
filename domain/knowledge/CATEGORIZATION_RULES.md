---
domain: bookkeeping
category: knowledge
name: CATEGORIZATION_RULES
title: "Bookkeeping — Categorization Rules & Vendor Mapping"
keywords: [bookkeeping, categorization, vendor, mapping, categories, rules]
updated: 2026-04-11
---

# Categorization Rules & Vendor Mapping

How transactions get assigned to bookkeeping categories.

---

## Category Taxonomy

Standard bookkeeping categories used across all clients:

| Category | Description |
|----------|-------------|
| Office Supplies | Paper, printer ink, office furniture, Amazon orders |
| Computer/Internet | Software subscriptions, hosting, domains, cloud services |
| Travel | Flights, hotels, car rentals, rideshare |
| Meals & Entertainment | Restaurants, food delivery, client meals |
| Advertising | Google Ads, Facebook Ads, marketing tools |
| Professional Services | Accountants, lawyers, consultants |
| Payroll | Employee salaries, contractor payments |
| Bank/Merchant Fees | Payment processing, bank charges |
| Loan Payment | Business loan repayments |
| Owner Distribution | Owner draws, distributions |
| Income | Revenue, sales, invoices paid |
| Personal | Non-business expenses (for personal budgets) |
| Other | Miscellaneous — flag for review |
| Needs Review | Could not auto-categorize — awaiting user decision |

---

## Auto-Categorization Priority Chain

```
1. Vendor history   → confidence 0.95  (learned from past decisions)
2. YNAB category    → confidence 0.90  (already set in budget)
3. Keyword mapping  → confidence 0.85  (built-in + custom rules)
4. QB heuristic     → confidence 0.75  (account type, QB only)
5. Uncategorized    → confidence 0.0   (sent to Discord review)
```

Threshold: transactions with confidence ≥ 0.9 are auto-accepted.
Override via `BOOKKEEP_CONFIDENCE_THRESHOLD` env var or config.

---

## Built-in Keyword Mapping

The following vendor keywords are mapped by default:

| Keyword | Category |
|---------|----------|
| amzn, amazon | Office Supplies |
| office depot, staples | Office Supplies |
| apple, google, microsoft, github | Computer/Internet |
| aws, digitalocean, zoom, slack | Computer/Internet |
| stripe, paypal, square | Bank/Merchant Fees |
| uber, lyft, delta, united, southwest | Travel |
| marriott, hilton, airbnb | Travel |
| starbucks, doordash, grubhub | Meals & Entertainment |
| netflix, spotify, hulu | Personal |

---

## Vendor History

User decisions are recorded in `~/.claire/bookkeeping/vendor_history.yaml`:

```yaml
amzn mktp:
  category: Office Supplies
  confidence: 0.95
  last_seen: "2026-04-01"
  count: 12
your custom vendor:
  category: Professional Services
  confidence: 0.95
  last_seen: "2026-03-15"
  count: 3
```

- Entries are created automatically when users reply to Discord review questions
- Lookup is fuzzy: partial vendor name match (lowercase, stripped)
- History takes precedence over all other rules (priority 1)

---

## Adding Custom Rules

To add custom keyword → category rules, edit `~/.claire/bookkeeping/vendor_history.yaml`
directly or just categorize the vendor once via Discord — it will be remembered.

For QuickBooks users, custom mappings can also live in `~/.claire/tax-prep/mapping.yaml`:

```yaml
"my vendor keyword":
  description: "Professional Services"
  category: "Professional Services"
```

---

## Multi-Client Category Isolation

Each client has their own:
- `~/.claire/bookkeeping/vendor_history.yaml` (per-client if using env var paths)
- Discord channel (separate conversations, separate decisions)

To isolate per client, set:
```bash
export BOOKKEEP_VENDOR_HISTORY=~/.claire/bookkeeping/client-a/vendor_history.yaml
export BOOKKEEP_CACHE_DIR=~/.claire/bookkeeping/client-a/cache
export BOOKKEEP_OUTPUT_DIR=~/Documents/bookkeeping/client-a
export DISCORD_CHANNEL_ID=<client-a-channel>
```
