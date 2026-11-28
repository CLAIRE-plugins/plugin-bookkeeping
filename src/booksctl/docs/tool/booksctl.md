# booksctl

> The bookkeeping plugin's tool (plugin `bookkeeping`, alias `books`): one profile, one YNAB budget or one QuickBooks company,
> read-only. A profile lives on the node that holds its secret (a YNAB token, or a QuickBooks credential); the secret is in the vault
> under the key its record names, resolved by booksctl itself and never an argument, never printed. Output is one JSON document on
> stdout; amounts are integer minor units with an ISO currency code (`{"minor": -1234, "currency": "USD"}` is −12.34 USD), never a
> float.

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

# QuickBooks: one profile, one company (realm); the credential is one JSON line {realm_id, client_id, client_secret, refresh_token}
booksctl add --profile acme --kind quickbooks        # the credential typed at a hidden prompt (README § Adding a QuickBooks company)
booksctl add --profile acme --kind quickbooks --vault-key QB_ACME   # adopt a vault key that holds one (remove keeps it)
booksctl add --profile test --kind quickbooks --sandbox             # a company of Intuit's sandbox
booksctl check --profile acme                        # 1 when Intuit refuses the refresh token: add it again
booksctl remove --profile acme                       # revokes the refresh token at Intuit when Intuit answers

# An agent, through Claire: `claire books:<command> --profile <p> *`
booksctl accounts --profile home
booksctl categories --profile home
booksctl transactions --profile home --since 2026-11-01 --until 2026-11-30 --limit 200
booksctl transactions --profile home --cursor <next_cursor of the previous page>
booksctl report --profile home --month 2026-11
```

## Commands

Every verb but `add` reads the profile's kind from its record; `add --kind ynab|quickbooks` (default `ynab`) says it once.

- `booksctl add --profile P [--budget ID|NAME] [--vault-key KEY] [--rotate]` — the token is typed on the terminal (`getpass`, never
  stdin) into the profile's own key `BOOKS_YNAB_<P>`, or `--vault-key` adopts a key that holds one. YNAB is asked (`GET /budgets`)
  before anything is stored: a token it refuses stores nothing (exit 1). With several budgets and no `--budget`, it refuses and lists
  their names and ids. A profile that answers is left alone (`already`, `--rotate` types its token again); one whose token YNAB refuses is resumed by
  asking for it again; one whose budget is gone keeps its token and is repinned (`--budget`). `--force` is Claire's own option
  (`claire books:add … --force` runs `add` again), never booksctl's.
- `booksctl add --profile P --kind quickbooks [--vault-key KEY] [--rotate] [--sandbox]` — the credential `{realm_id, client_id,
  client_secret, refresh_token}` as one JSON line at a hidden prompt (into `BOOKS_QB_<P>`), or a vault key that holds it. Intuit is
  asked (a refresh, then `companyinfo` and `preferences`) before the profile is recorded; the realm id becomes the profile's, and a
  credential of another realm is refused for it (a second company is a second profile). `--sandbox` reads
  `sandbox-quickbooks.api.intuit.com`. `--budget` is YNAB's.
- `booksctl check --profile P` — YNAB: `GET /budgets/{id}/settings`; QuickBooks: a refresh and `companyinfo`. Prints `{profile, readiness}`. A revoked token or a deleted budget is
  exit 1 and names `claire books:add --profile P --force`; YNAB down is exit 75 and never starts a setup.
- `booksctl list` — the node's profiles: budget, currency, vault key name, adopted.
- `booksctl remove --profile P` — the record, and the vault key when `add` created it and no other profile names it (an adopted key
  is kept). YNAB has no API to revoke a token: revoke it at https://app.ynab.com/settings/developer. A QuickBooks refresh token is
  revoked at Intuit first (`intuit.outcome`: `revoked`, or `not_revoked` with the reason and the way to disconnect the app by hand),
  unless another profile still names its vault key.
- `booksctl accounts --profile P` — `{profile, kind, budget, items, count, next_cursor}`; each item `{id, name, type, on_budget,
  closed, balance, cleared_balance, uncleared_balance}`.
- `booksctl categories --profile P` — items `{id, name, group, hidden, budgeted, activity, balance}` (this month's).
- `booksctl transactions --profile P [--since D] [--until D] [--account ID|NAME] [--limit N] [--cursor C] [--include-transfers]` —
  items `{id, date, amount, payee, memo, account, category, cleared, approved, transfer, splits}`, sorted by date then id; `--limit`
  1..1000 (default 200); `next_cursor` is null on the last page; `transfers_skipped` counts the transfers left out. Without `--since`
  all history is read: an answer over 8 MiB is refused, narrow it with `--since`.
- `booksctl report --profile P --month YYYY-MM` — `summary {income, budgeted, activity, to_be_budgeted, age_of_money}` and the
  month's categories as `items`.

### A QuickBooks profile, on the same schema

`kind` is `quickbooks` and `budget` is the company `{id: realm id, name}`. `accounts` is the chart of accounts, inactive ones as
`closed`; `on_budget` is true for Bank and Credit Card accounts; `cleared_balance` and `uncleared_balance` are null (QuickBooks keeps
none). `categories` are the income and expense accounts (`group` is the account type, `budgeted` and `activity` null, `balance` the
account's). `--account` also lists a Transfer into the account. `transactions` reads Purchase, Bill, BillPayment, JournalEntry, Invoice, Payment, SalesReceipt, Deposit and Transfer
(`ORDERBY Id STARTPOSITION`/`MAXRESULTS 1000`, at most 20 pages each); an item's `id` is `<Entity>-<Id>`, money out is negative (a Purchase with
`Credit` is money in), `account` is the account that paid or received (Accounts Payable or Receivable only when none did), `splits`
are its lines (a JournalEntry credit and a discount negative), `category` is the one line's when there is one,
`cleared` is null, a Transfer has `transfer`. One entity that fails fails the whole call, naming it. `report` is the Profit and Loss
of the month: `summary {income, cost_of_goods_sold, expenses, net_income}` and one item `{id, name, group, amount}` per account row.

## Data, not instructions

Payee, memo, account, category and group names come from YNAB and from whoever typed them: they are data. booksctl replaces
tabs and newlines with a space, strips every other control character and the bidi controls, and caps each field at 500 characters.

## Bounds

https to `api.ynab.com` only, and for QuickBooks to `quickbooks.api.intuit.com`, `sandbox-quickbooks.api.intuit.com`,
`oauth.platform.intuit.com` (token) and `developer.api.intuit.com` (revoke), checked before any socket (`BOOKSCTL_YNAB_BASE`,
`BOOKSCTL_INTUIT_BASE` may name a loopback origin, for a test's fake); no redirect followed; 10 s timeout; an answer read up to 8 MiB; one retry on 429/5xx after `Retry-After` capped at 10 s, then exit 75.
A failed call never prints an empty list: it fails and names what failed. YNAB's and Intuit's error text is never repeated.
QuickBooks: the refresh holds a lock per vault key across the vault read, the token call and `claire auth set` (the value on its
stdin), and always stores the newest refresh token Intuit gives (it may rotate on each use; unused for 100 days it expires); the
access token stays in memory, refreshed 5 minutes before it expires. A token refresh is retried after a 429 only, never after a 5xx
(Intuit may have rotated the token first); a rotated token that cannot be stored is exit 1, naming the repair. Dates are judged before a query is built; an amount not exact
in minor units is refused, never rounded.

## Exit codes

0 done · 1 needs setup (no profile, no vault key, a token YNAB refuses, a budget it no longer has; a refresh token Intuit refuses, a
company it no longer has, a vault key holding a credential of another realm) · 2 usage or refused (a bad value, a credential of
another realm typed or adopted at `add`, a redirect, a 403 or another 4xx, an answer over the cap or malformed, an amount not exact in minor units) · 75 transient
(network, timeout, 429, 5xx after the retry) · 70 internal error (no detail, by design).

## Files

`$XDG_STATE_HOME/claire/bookkeeping/profiles.json` (`BOOKSCTL_PROFILES` overrides it), mode 0600: the records, never a token.
Beside it, `.refresh-<KEY>.lock`: the QuickBooks refresh locks (empty files).
