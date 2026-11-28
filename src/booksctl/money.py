"""Money as integer minor units plus an ISO currency code, never a float: `{"minor": -1234, "currency": "USD"}` is −12.34 USD.

YNAB counts in milliunits (1/1000 of the currency's unit). A currency with `d` decimal digits (0 to 3) has 10**(3−d) milliunits per
minor unit; an amount that is not a whole number of them is refused, naming where it was, never rounded.

QuickBooks gives a decimal number of the currency's unit (`12.34`, read as a `Decimal`, never a float) or its text (`"12.34"`, in
reports); `exact` turns it into minor units under the same rule. QuickBooks names the currency but not its digits: `digits_of` is
ISO 4217's minor unit (0, 2 or 3).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .errors import Refused

ISO_RE = re.compile(r"^[A-Z]{3}$")
DECIMAL_TEXT_RE = re.compile(r"^-?\d{1,15}(\.\d{1,10})?$")
ZERO_DIGITS = frozenset({"BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF", "UGX", "UYI", "VND", "VUV", "XAF", "XOF", "XPF"})
THREE_DIGITS = frozenset({"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"})


def digits_of(code: str) -> int:
    """ISO 4217's minor unit of `code`: 0, 3, or 2 for every other currency."""

    return 0 if code in ZERO_DIGITS else 3 if code in THREE_DIGITS else 2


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

    def exact(self, value: object, where: str) -> dict:
        """A decimal amount of the currency's unit (`Decimal`, `int`, or its text) as minor units; refused when not exact."""

        if isinstance(value, str) and DECIMAL_TEXT_RE.match(value):
            value = Decimal(value)
        elif type(value) is int:
            value = Decimal(value)
        if not isinstance(value, Decimal) or not value.is_finite():
            raise Refused(f"{where}: QuickBooks's amount is not a decimal number: refused")
        try:
            minor = value.scaleb(self.digits)
            whole = minor == minor.to_integral_value()
        except InvalidOperation:
            whole = False
        if not whole:
            raise Refused(f"{where}: {value} is not a whole number of {self.code} minor units: refused, not rounded")
        return {"minor": int(minor), "currency": self.code}
