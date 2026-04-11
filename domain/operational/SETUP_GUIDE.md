---
domain: bookkeeping
category: operational
name: SETUP_GUIDE
title: "Bookkeeping Plugin — Setup Guide"
keywords: [bookkeeping, setup, install, configure, ynab, quickbooks, discord, multi-client]
updated: 2026-04-11
---

# Bookkeeping Plugin — Setup Guide

Step-by-step setup for personal use or multi-client deployment.

---

## Personal Use (YNAB)

### Step 1: Install the plugin

```bash
claire plugin install CLAIRE-plugins/plugin-bookkeeping
```

### Step 2: Get your YNAB Personal Access Token

1. Log in at https://app.ynab.com
2. Go to **Account Settings → Developer Settings**
3. Click **New Token** → copy the token

### Step 3: Configure

```bash
claire bookkeep configure
```

Interactive prompts will ask for:
- Transaction source: `ynab` or `quickbooks`
- YNAB token (if ynab)
- YNAB budget ID (auto-detected or enter manually)
- Discord bot token
- Discord channel ID

Config is saved to `~/.claire/bookkeeping/config.yaml` (chmod 600).

### Step 4: Run

```bash
# Full bookkeeping cycle (previous month)
claire bookkeep

# Interactive reconciliation loop via Discord
claire bookkeep reconcile
```

---

## Personal Use (QuickBooks)

### Step 1: Authorize QuickBooks (one-time)

```bash
claire tax-prep connect    # shared auth with the tax-prep plugin
```

### Step 2: Configure

```bash
claire bookkeep configure
```

Select `quickbooks` as the source. QuickBooks credentials are read from
`~/.claire/tax-prep/credentials.yaml` (created by `claire tax-prep connect`).

### Step 3: Run

```bash
claire bookkeep --source quickbooks
```

---

## Multi-Client Setup

Each client that wants bookkeeping adds this plugin as a dependency:

```yaml
# client's claire-plugin/plugin.yaml
name: my_client_plugin
version: 1.0.0

deps:
  - CLAIRE-plugins/plugin-bookkeeping
```

Then configures with their own credentials:

```yaml
# ~/.config/claire/clients/my-client/bookkeeping.yaml
# (or set via environment variables — see below)
bookkeeping:
  source: ynab
  ynab_token: YNAB_TOKEN    # env var name
  budget_id: abc-123
  discord_channel: finances-review
  timezone: America/New_York
```

### Environment Variable Isolation

Each client session can be isolated via environment variables:

```bash
export YNAB_TOKEN=<client-ynab-token>
export YNAB_BUDGET_ID=<client-budget-id>
export DISCORD_BOT_TOKEN=<bot-token>
export DISCORD_CHANNEL_ID=<client-channel>
export BOOKKEEP_VENDOR_HISTORY=~/.claire/bookkeeping/client-a/vendor_history.yaml
export BOOKKEEP_CACHE_DIR=~/.claire/bookkeeping/client-a/cache
export BOOKKEEP_OUTPUT_DIR=~/Documents/bookkeeping/client-a

claire bookkeep reconcile
```

This ensures each client's:
- Transactions are fetched from their own budget
- Discord notifications go to their own channel
- Vendor history stays separate (learned categories don't bleed across clients)
- Reports are saved to their own directory

---

## Environment Variable Reference

| Variable | Description | Default |
|----------|-------------|---------|
| `YNAB_TOKEN` | YNAB Personal Access Token | — (required for YNAB) |
| `YNAB_BUDGET_ID` | YNAB budget ID | auto-detected if only one budget |
| `QB_CLIENT_ID` | QuickBooks client ID | from `~/.claire/tax-prep/credentials.yaml` |
| `QB_CLIENT_SECRET` | QuickBooks client secret | from credentials file |
| `QB_REALM_ID` | QuickBooks realm/company ID | from credentials file |
| `DISCORD_BOT_TOKEN` | Discord bot token | from `~/.claire/bookkeeping/config.yaml` |
| `DISCORD_CHANNEL_ID` | Discord channel ID | from config file |
| `BOOKKEEP_SOURCE` | Transaction source override | `ynab` |
| `BOOKKEEP_CONFIDENCE_THRESHOLD` | Auto-accept threshold (0–1) | `0.9` |
| `BOOKKEEP_CONFIG_PATH` | Override config file location | `~/.claire/bookkeeping/config.yaml` |
| `BOOKKEEP_VENDOR_HISTORY` | Override vendor history location | `~/.claire/bookkeeping/vendor_history.yaml` |
| `BOOKKEEP_CACHE_DIR` | Override cache directory | `~/.claire/bookkeeping/cache` |
| `BOOKKEEP_OUTPUT_DIR` | Override report output directory | `~/Documents/bookkeeping` |
| `BOOKKEEP_TIMEZONE` | Timezone for scheduling | `America/New_York` |

---

## Cron / Scheduled Runs

```bash
# Monthly on 1st at 9am (personal)
0 9 1 * * claire bookkeep reconcile --month $(date +\%Y-\%m)

# With env var credentials
0 9 1 * * YNAB_TOKEN=<tok> YNAB_BUDGET_ID=<id> DISCORD_BOT_TOKEN=<tok> DISCORD_CHANNEL_ID=<id> claire bookkeep reconcile
```

Or use `claire schedule` for managed triggers:

```bash
claire schedule create --name bookkeeping-monthly --cron "0 9 1 * *" \
  --command "claire bookkeep reconcile"
```

---

## Troubleshooting

**`YNAB_TOKEN environment variable not set`**
→ Set `YNAB_TOKEN` env var or run `claire bookkeep configure`

**`Multiple YNAB budgets found — set YNAB_BUDGET_ID`**
→ Run `claire bookkeep configure` to select a budget, or set `YNAB_BUDGET_ID` directly

**`Discord channel not configured`**
→ Run `claire bookkeep configure` and set Discord bot token + channel ID

**`No cached YNAB data for YYYY-MM`**
→ Run `claire bookkeep --month YYYY-MM` first to pull and cache transactions,
  then `claire bookkeep reconcile --cache --month YYYY-MM`
