#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
SCRIPTS_DIR="$PLUGIN_DIR/domain/scripts"

PYTHON="${PYTHON:-python3}"

SUBCOMMAND="${1:-help}"
shift || true

case "$SUBCOMMAND" in
    run|"")
        exec "$PYTHON" "$SCRIPTS_DIR/bookkeeper.py" run "$@"
        ;;
    configure)
        exec "$PYTHON" "$SCRIPTS_DIR/bookkeeper.py" configure "$@"
        ;;
    report)
        exec "$PYTHON" "$SCRIPTS_DIR/bookkeeper.py" report "$@"
        ;;
    status)
        exec "$PYTHON" "$SCRIPTS_DIR/bookkeeper.py" status "$@"
        ;;
    reconcile)
        # Monthly Discord reconciliation loop (YNAB source)
        exec "$PYTHON" "$SCRIPTS_DIR/reconciliation_agent.py" "$@"
        ;;
    --agent-help)
        cat <<'HELP'
# bookkeep — LLM Agent Guide

## Purpose
Monthly automated bookkeeping for any client. Supports YNAB and QuickBooks as transaction sources.

## Transaction Sources
- **YNAB** (default): Personal Access Token — all personal/business transactions
- **QuickBooks**: OAuth2 — business accounting via QuickBooks Online

## Workflow (run monthly)
1. `claire bookkeep configure` — One-time setup (source, credentials, Discord)
2. `claire bookkeep [--month YYYY-MM]` — Run full monthly bookkeeping cycle
3. `claire bookkeep reconcile [--month YYYY-MM]` — Interactive Discord reconciliation loop
4. `claire bookkeep report [--month YYYY-MM]` — Regenerate report from cached data

## Multi-Client Support
Each client gets isolated config:
- YNAB token + budget ID
- Discord channel
- Vendor history
- Report output directory

Set per-client config via env vars or `~/.config/claire/clients/{client}/bookkeeping.yaml`.

## Credentials

### YNAB
- `YNAB_TOKEN` — Personal Access Token (required)
- `YNAB_BUDGET_ID` — Budget ID (required; run 'claire bookkeep configure' to select)

### QuickBooks
- Reuses credentials from tax-prep: `~/.claire/tax-prep/credentials.yaml`
- Run `claire tax-prep connect` first if not already authorized

### Discord
- `DISCORD_BOT_TOKEN` env var or in `~/.claire/bookkeeping/config.yaml`
- `DISCORD_CHANNEL_ID` env var or in config

## Config
- `~/.claire/bookkeeping/config.yaml` — source, Discord, thresholds, timezone
- `~/.claire/bookkeeping/vendor_history.yaml` — learned vendor → category mappings

## Output
- Discord: monthly summary + review questions posted to configured channel
- `~/Documents/bookkeeping/YYYY-MM-summary.xlsx` — monthly Excel report

## Environment Variables
- `YNAB_TOKEN` — YNAB Personal Access Token
- `YNAB_BUDGET_ID` — YNAB budget ID
- `QB_CLIENT_ID`, `QB_CLIENT_SECRET`, `QB_REALM_ID` — QuickBooks credentials
- `DISCORD_BOT_TOKEN` — Discord bot token
- `DISCORD_CHANNEL_ID` — Target Discord channel
- `BOOKKEEP_SOURCE` — Override source: ynab | quickbooks
- `BOOKKEEP_CONFIDENCE_THRESHOLD` — Auto-accept threshold (default: 0.9)
- `BOOKKEEP_CONFIG_PATH` — Override config file path
HELP
        ;;
    help|--help|-h)
        cat <<EOF
bookkeep — Financial Bookkeeping Agent (YNAB or QuickBooks)

USAGE:
  claire bookkeep [--month YYYY-MM] [--apply] [--no-discord] [--source ynab|quickbooks]
  claire bookkeep configure
  claire bookkeep reconcile [--month YYYY-MM]
  claire bookkeep report [--month YYYY-MM]
  claire bookkeep status

SUBCOMMANDS:
  (default)             Run full monthly bookkeeping cycle
  configure             Interactive setup (source, credentials, Discord)
  reconcile             Interactive Discord reconciliation loop for unknown transactions
  report [--month]      Generate/regenerate Excel report from cached data
  status                Show status of last bookkeeping run

OPTIONS:
  --month YYYY-MM       Target month (default: previous month)
  --source SOURCE       Transaction source: ynab (default) or quickbooks
  --apply               Write categorizations back to source (preview by default)
  --no-discord          Skip Discord notifications
  --sandbox             Use sandbox/test environment (QuickBooks only)

SETUP:
  1. claire bookkeep configure     # One-time: choose source + credentials + Discord
  2. claire bookkeep               # Run monthly cycle

MULTI-CLIENT:
  # Add to your client's claire-plugin/plugin.yaml:
  deps:
    - CLAIRE-plugins/plugin-bookkeeping
  # Then configure with client-specific YNAB token + Discord channel

CRON (monthly on 1st at 9am):
  0 9 1 * * claire bookkeep --month \$(date +\\%Y-\\%m)

OUTPUT:
  ~/Documents/bookkeeping/YYYY-MM-summary.xlsx

For agent-optimized help: claire bookkeep --agent-help
EOF
        ;;
    *)
        echo "Unknown subcommand: $SUBCOMMAND"
        echo "Run 'claire bookkeep help' for usage"
        exit 1
        ;;
esac
