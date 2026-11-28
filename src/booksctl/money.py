"""Money as integer minor units plus an ISO currency code, never a float: `{"minor": -1234, "currency": "USD"}` is −12.34 USD.

YNAB counts in milliunits (1/1000 of the currency's unit). A currency with `d` decimal digits (0 to 3) has 10**(3−d) milliunits per
minor unit; an amount that is not a whole number of them is refused, naming where it was, never rounded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .errors import Refused

ISO_RE = re.compile(r"^[A-Z]{3}$")


@dataclass(frozen=True)
class Currency:
    code: str
    digits: int

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not ISO_RE.match(self.code) or type(self.digits) is not int or not 0 <= self.digits <= 3:
            raise Refused("YNAB's currency format is not an ISO code with 0 to 3 decimal digits: refused")

    def amount(self, milli: object, where: str) -> dict:
        if type(milli) is not int:
            raise Refused(f"{where}: YNAB's amount is not an integer of milliunits: refused")
        factor = 10 ** (3 - self.digits)
        if milli % factor:
            raise Refused(f"{where}: {milli} milliunits is not a whole number of {self.code} minor units: refused, not rounded")
        return {"minor": milli // factor, "currency": self.code}
