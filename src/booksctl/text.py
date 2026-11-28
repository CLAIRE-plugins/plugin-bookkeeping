"""YNAB's free text — payee, memo, account, category and group names, ids — is untrusted data, read by an agent: made inert here.

`field` keeps one line: a tab, newline, carriage return or line/paragraph separator (U+2028, U+2029) becomes a space, every other
C0/C1 control character goes, and so does every invisible format character (category Cf: the bidi embeddings, overrides, isolates
and marks that make a line read otherwise than it is, zero-width characters, tag characters); the result is capped at `MAX_FIELD`
characters. Nothing here interprets the text.
"""

from __future__ import annotations

import unicodedata

MAX_FIELD = 500
SPACES = frozenset("\t\n\r\x0b\x0c")
BIDI = frozenset("‪‫‬‭‮⁦⁧⁨⁩‎‏؜")


def field(value: object) -> str | None:
    if value is None:
        return None
    out = []
    for ch in str(value):
        category = unicodedata.category(ch)
        if ch in SPACES or category in ("Zl", "Zp"):
            out.append(" ")
        elif ch in BIDI or category in ("Cc", "Cf"):
            continue
        else:
            out.append(ch)
    return "".join(out)[:MAX_FIELD]
