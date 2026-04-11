# plugin-bookkeeping

Reusable financial bookkeeping agent for Claire. Supports YNAB and QuickBooks as transaction sources with a monthly Discord reconciliation loop.

## Features

- Pull transactions from **YNAB** (Personal Access Token) or **QuickBooks** (OAuth2)
- **Auto-categorize** known payees via vendor history + keyword mapping
- **Discord reconciliation loop**: post unknown transactions one-by-one, wait for user reply
- **Multi-client**: each client gets isolated credentials, Discord channel, vendor history
- **Monthly Excel report**: income, expenses, P&L per category

## Install

```bash
claire plugin install CLAIRE-plugins/plugin-bookkeeping
```

## Quick Start

```bash
claire bookkeep configure   # one-time setup
claire bookkeep             # run monthly cycle
claire bookkeep reconcile   # interactive Discord reconciliation
```

## Multi-Client

Any client can declare this as a dependency:

```yaml
# claire-plugin/plugin.yaml
deps:
  - CLAIRE-plugins/plugin-bookkeeping
```

Then configure with their own YNAB token + Discord channel.

## Documentation

```bash
claire domain read bookkeeping operational SETUP_GUIDE          # Setup & credentials
claire domain read bookkeeping knowledge RECONCILIATION_WORKFLOW # Workflow details
claire domain read bookkeeping knowledge CATEGORIZATION_RULES   # Category rules
```

## Commands

| Command | Description |
|---------|-------------|
| `claire bookkeep` | Run full monthly cycle |
| `claire bookkeep configure` | Interactive setup |
| `claire bookkeep reconcile` | Discord reconciliation loop |
| `claire bookkeep report` | Regenerate report from cache |
| `claire bookkeep status` | Show last run status |
| `claire bookkeep --agent-help` | LLM-optimized help |
