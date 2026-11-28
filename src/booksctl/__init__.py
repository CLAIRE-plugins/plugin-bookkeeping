"""`booksctl`: the bookkeeping plugin's one tool. One profile, one YNAB budget; a node holds any number of them. Read-only.

The token is a credential: it lives in the vault under a key the profile record names, is resolved by this process on its node, and
is never a parameter, never printed, never handed to a session. Amounts are integer minor units with an ISO currency code.
"""

from pathlib import Path

# The `bookkeeping` plugin (ADR-043): Claire reads this tool's document from `docs_dir` and its installation manifest from
# `manifest`, through the `claire.plugins` entry point `bookkeeping = "booksctl:INFO"`.
INFO = {
    "name": "bookkeeping",
    "docs_dir": str(Path(__file__).parent / "docs"),
    "manifest": str(Path(__file__).with_name("plugin.yaml")),
}
