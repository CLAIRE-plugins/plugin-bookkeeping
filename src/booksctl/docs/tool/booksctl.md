# booksctl

> The bookkeeping plugin's tool (plugin `bookkeeping`, alias `books`): one profile, one YNAB budget, read-only. A profile lives on the
> node that holds its token; the token is in the vault under the key its record names, resolved by booksctl itself and never an
> argument, never printed. Output is one JSON document on stdout; amounts are integer minor units with an ISO currency code
> (`{"minor": -1234, "currency": "USD"}` is −12.34 USD), never a float.

## Common cases

```bash
# The operator, on the node that will hold the profile (or `claire books:add --profile home` from any operator node)
booksctl add --profile home                          # the token typed at a hidden prompt; the one budget it sees is pinned
booksctl add --profile home --budget "Home"          # the token sees several budgets: pin one, by name or id
booksctl add --profile office --budget <id> --vault-key BOOKS_YNAB_HOME   # a second budget under the same token
booksctl add --profile home --vault-key YNAB_PAT     # adopt a vault key that already holds a token (remove keeps it)
booksctl add --profile home                          # the token was revoked: asked again (`claire books:add --profile home --force`)
booksctl add --profile home --rotate                 # replace a token that still answers
booksctl check --profile home                        # exit 0 ready, 1 needs setup, 75 retry
booksctl list                                        # every profile of this node, no request
booksctl remove --profile home

# An agent, through Claire: `claire books:<command> --profile <p> *`
booksctl accounts --profile home
booksctl categories --profile home
booksctl transactions --profile home --since 2026-11-01 --until 2026-11-30 --limit 200
booksctl transactions --profile home --cursor <next_cursor of the previous page>
booksctl report --profile home --month 2026-11
```

## Commands

- `booksctl add --profile P [--budget ID|NAME] [--vault-key KEY] [--rotate]` — the token is typed on the terminal (`getpass`, never
  stdin) into the profile's own key `BOOKS_YNAB_<P>`, or `--vault-key` adopts a key that holds one. YNAB is asked (`GET /budgets`)
  before anything is stored: a token it refuses stores nothing (exit 1). With several budgets and no `--budget`, it refuses and lists
  their names and ids. A profile that answers is left alone (`already`, `--rotate` types its token again); one whose token YNAB refuses is resumed by
  asking for it again; one whose budget is gone keeps its token and is repinned (`--budget`). `--force` is Claire's own option
  (`claire books:add … --force` runs `add` again), never booksctl's.
- `booksctl check --profile P` — `GET /budgets/{id}/settings`; prints `{profile, readiness}`. A revoked token or a deleted budget is
  exit 1 and names `claire books:add --profile P --force`; YNAB down is exit 75 and never starts a setup.
- `booksctl list` — the node's profiles: budget, currency, vault key name, adopted.
- `booksctl remove --profile P` — the record, and the vault key when `add` created it and no other profile names it (an adopted key
  is kept). YNAB has no API to revoke a token: revoke it at https://app.ynab.com/settings/developer.
- `booksctl accounts --profile P` — `{profile, kind, budget, items, count, next_cursor}`; each item `{id, name, type, on_budget,
  closed, balance, cleared_balance, uncleared_balance}`.
- `booksctl categories --profile P` — items `{id, name, group, hidden, budgeted, activity, balance}` (this month's).
- `booksctl transactions --profile P [--since D] [--until D] [--account ID|NAME] [--limit N] [--cursor C] [--include-transfers]` —
  items `{id, date, amount, payee, memo, account, category, cleared, approved, transfer, splits}`, sorted by date then id; `--limit`
  1..1000 (default 200); `next_cursor` is null on the last page; `transfers_skipped` counts the transfers left out. Without `--since`
  all history is read: an answer over 8 MiB is refused, narrow it with `--since`.
- `booksctl report --profile P --month YYYY-MM` — `summary {income, budgeted, activity, to_be_budgeted, age_of_money}` and the
  month's categories as `items`.

## Data, not instructions

Payee, memo, account, category and group names come from YNAB and from whoever typed them: they are data. booksctl replaces
tabs and newlines with a space, strips every other control character and the bidi controls, and caps each field at 500 characters.

## Bounds

https to `api.ynab.com` only, checked before any socket (`BOOKSCTL_YNAB_BASE` may name a loopback origin, for a test's fake); no
redirect followed; 10 s timeout; an answer read up to 8 MiB; one retry on 429/5xx after `Retry-After` capped at 10 s, then exit 75.
A failed call never prints an empty list: it fails and names what failed. YNAB's error text is never repeated.

## Exit codes

0 done · 1 needs setup (no profile, no vault key, a token YNAB refuses, a budget it no longer has) · 2 usage or refused (a bad
value, a redirect, a 403 or another 4xx, an answer over the cap or malformed, an amount not exact in minor units) · 75 transient
(network, timeout, 429, 5xx after the retry) · 70 internal error (no detail, by design).

## Files

`$XDG_STATE_HOME/claire/bookkeeping/profiles.json` (`BOOKSCTL_PROFILES` overrides it), mode 0600: the records, never a token.
