"""Errors and their exit codes, the plugin convention (`readiness` of plugin.yaml): 1 needs setup, 2 usage or refused, 75 transient.

No error text ever holds the token, the vault value or YNAB's free-text `detail`: each is raised with a message built here from names,
counts and statuses only, and never `from` an exception that carries a request (`urllib`'s do).
"""


class BooksError(Exception):
    exit_code = 2


class NeedsSetup(BooksError):
    """No profile, no vault key, a token YNAB refuses (401) or a budget it no longer has: `booksctl add` repairs it. Exit 1."""

    exit_code = 1


class UsageError(BooksError):
    """A malformed request or a refused value: nothing sent. Exit 2."""

    exit_code = 2


class Refused(BooksError):
    """An answer of YNAB no setup repairs (a redirect, a 403, another 4xx, an answer over the read cap, malformed, or an amount
    that is not exact in minor units): the call failed and names what failed. Exit 2, never an empty result."""

    exit_code = 2


class NotFound(Refused):
    """YNAB's 404: the caller says what was not found."""


class Transient(BooksError):
    """The network, a timeout, a 429 or a 5xx after the one retry: it passes by itself and asks for no setup. Exit 75."""

    exit_code = 75


class Broken(BooksError):
    """The tool's own environment does not work: claire_core not importable, a vault or a store that cannot be read. Exit 2."""

    exit_code = 2


class VaultKeyAbsent(NeedsSetup):
    """The vault has no value under that key name."""
