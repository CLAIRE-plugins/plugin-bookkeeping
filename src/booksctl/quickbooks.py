"""QuickBooks Online, read-only (#2), on booksctl's common output schema (the one `ynab.py` writes).

- **The credential** is one JSON object `{realm_id, client_id, client_secret, refresh_token}` (the operator's own Intuit app and a
  refresh token from Intuit's consent page), kept in the vault under the key the profile names. **One profile is one company**: a
  credential whose `realm_id` is not the profile's is refused before any call (`Session._bind`).
- **The refresh** (`Session.refresh`) runs under a lock per vault key held across vault read → `POST /oauth2/v1/tokens/bearer` →
  `claire auth set` (`store_secret`, the value on stdin), and always persists the newest refresh token: Intuit may rotate it on each
  use, and two calls that refreshed with the same one would burn it. The access token lives in this process's memory only, refreshed
  `REFRESH_MARGIN_S` before it expires.
- **The allow-list** (`checked_url`): https to `quickbooks.api.intuit.com`, `sandbox-quickbooks.api.intuit.com` (a `--sandbox`
  profile), `oauth.platform.intuit.com` (token) and `developer.api.intuit.com` (revoke), and nothing else, checked before any socket;
  `BOOKSCTL_INTUIT_BASE` may name one loopback origin instead, for a test's fake. The transport and its bounds are `http.Client`'s.
- **Reads**: `companyinfo` (check), `preferences` (the home currency), `Account` (accounts; the income and expense ones are
  `categories`), the nine transaction entities of legacy `qb_client.py` (`STARTPOSITION`/`MAXRESULTS 1000`, at most `MAX_PAGES` pages
  each; one failed entity fails the call, naming it), and `reports/ProfitAndLoss` (report). Dates are judged before a query is built.
  Amounts are read as `Decimal` and made integer minor units, refused when not exact; free text is `text.field`.
- **No text built here holds a secret** or Intuit's free-text `Detail` / `error_description`: statuses, Intuit's fault `type` and
  `code` and its OAuth `error` when each is a plain word, field names, entity names, realm ids.
"""

from __future__ import annotations

import base64
import calendar
import contextlib
import fcntl
import json
import os
import re
import time
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path

from . import text
from .errors import BooksError, NeedsSetup, NotFound, Refused, Transient, UsageError, VaultKeyAbsent
from .http import MAX_READ, Answer, Client, _is_loopback, _retried
from .money import ISO_RE, Currency, digits_of
from .ynab import is_date

API_HOSTS = {False: "quickbooks.api.intuit.com", True: "sandbox-quickbooks.api.intuit.com"}
OAUTH_HOST = "oauth.platform.intuit.com"
REVOKE_HOST = "developer.api.intuit.com"
HOSTS = frozenset({*API_HOSTS.values(), OAUTH_HOST, REVOKE_HOST})
BASE_ENV = "BOOKSCTL_INTUIT_BASE"
TOKEN_PATH = "/oauth2/v1/tokens/bearer"
REVOKE_PATH = "/v2/oauth2/tokens/revoke"
MINOR_VERSION = "75"
ENTITIES = ("Purchase", "Bill", "BillPayment", "JournalEntry", "Invoice", "Payment", "SalesReceipt", "Deposit", "Transfer")
MAX_RESULTS = 1000
MAX_PAGES = 20
REFRESH_MARGIN_S = 300
MAX_EXPIRES_S = 24 * 3600
LOCK_WAIT_S = 60.0
CREDENTIAL_KEYS = ("realm_id", "client_id", "client_secret", "refresh_token")
_FORMS = {"realm_id": re.compile(r"^\d{1,32}$"), "client_id": re.compile(r"^[A-Za-z0-9]{8,128}$"),
          "client_secret": re.compile(r"^[A-Za-z0-9]{8,128}$"), "refresh_token": re.compile(r"^[A-Za-z0-9._~+/=-]{8,1024}$")}
ACCESS_RE = re.compile(r"^[A-Za-z0-9._~+/=-]{8,8192}$")
ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_WORD_RE = re.compile(r"^[A-Za-z_]{1,40}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")
PAYEE_REFS = ("EntityRef", "VendorRef", "CustomerRef")
ACCOUNT_REFS = ("AccountRef", "DepositToAccountRef", "FromAccountRef")
LEDGER_REFS = ("APAccountRef", "ARAccountRef")  # the payable or receivable: the account only when no account paid or received
OUTFLOWS = frozenset({"Purchase", "Bill", "BillPayment", "Transfer"})
ON_BUDGET_TYPES = frozenset({"Bank", "Credit Card"})
CATEGORY_CLASSES = frozenset({"Revenue", "Expense"})
SKIPPED_LINES = frozenset({"SubTotalLineDetail"})
REPORT_GROUPS = {"income": "Income", "cost_of_goods_sold": "COGS", "expenses": "Expenses", "net_income": "NetIncome"}


# ----------------------------------------------------------------------------- the allow-list


def origin(host: str, env: Mapping[str, str]) -> str:
    override = str(env.get(BASE_ENV, "")).strip().rstrip("/")
    return override or f"https://{host}"


def api_origin(sandbox: bool, env: Mapping[str, str]) -> str:
    return origin(API_HOSTS[bool(sandbox)], env)


def checked_url(url: str, env: Mapping[str, str]) -> str:
    """`url` when it is one of Intuit's four hosts over https, or under a loopback `BOOKSCTL_INTUIT_BASE`; `UsageError` otherwise."""

    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        port = -1
    clean = not (parts.username or parts.password or parts.fragment)
    if clean and parts.scheme == "https" and parts.hostname in HOSTS and port is None:
        return url
    override = str(env.get(BASE_ENV, "")).strip().rstrip("/")
    if (clean and override and parts.scheme in ("http", "https") and _is_loopback(parts.hostname or "") and port not in (None, -1)
            and url.startswith(override + "/")):
        return url
    raise UsageError(f"booksctl talks to Intuit over https only ({', '.join(sorted(HOSTS))}; {BASE_ENV}: a loopback origin, for a fake): "
                     "refused before any socket")


# ----------------------------------------------------------------------------- the credential


@dataclass(frozen=True)
class Credential:
    realm_id: str
    client_id: str
    client_secret: str
    refresh_token: str

    def dumps(self) -> str:
        return json.dumps({k: getattr(self, k) for k in CREDENTIAL_KEYS}, separators=(",", ":"))

    def basic(self) -> str:
        return "Basic " + base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()

    def __repr__(self) -> str:  # never a value
        return f"Credential(realm_id={self.realm_id!r}, …)"


def parse_credential(value: object, what: str, error: type[BooksError]) -> Credential:
    """The credential in `value` (its JSON text), or `error` naming what is wrong — never a value of it."""

    try:
        doc = json.loads(value.strip()) if isinstance(value, str) else None
    except ValueError:
        doc = None
    shape = "one JSON object {" + ", ".join(CREDENTIAL_KEYS) + "} of strings"
    if not isinstance(doc, dict) or set(doc) != set(CREDENTIAL_KEYS) or not all(isinstance(doc[k], str) for k in CREDENTIAL_KEYS):
        raise error(f"{what} is not a QuickBooks credential ({shape}): refused, not repeated here")
    wrong = [k for k in CREDENTIAL_KEYS if not _FORMS[k].match(doc[k])]
    if wrong:
        raise error(f"{what}: {', '.join(wrong)} is not of its form ({shape}): refused, not repeated here")
    return Credential(*(doc[k] for k in CREDENTIAL_KEYS))


def lock_path(store_file: Path, key: str) -> Path:
    """The refresh lock of the credential under `key`: beside the profile store, one per vault key (so per profile, and shared by
    two profiles that would name one key)."""

    return store_file.parent / f".refresh-{key}.lock"


@contextlib.contextmanager
def refresh_lock(path: Path, wait_s: float = LOCK_WAIT_S) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise Transient(f"another booksctl has held the refresh lock {path.name} for {wait_s:g} s: try again later") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


# ----------------------------------------------------------------------------- Intuit's answers


def _decimal_json(answer: Answer) -> object:
    if answer.overflow:
        return None
    try:
        return json.loads(answer.body.decode("utf-8"), parse_float=Decimal)
    except (UnicodeDecodeError, ValueError):
        return None


def _fault(answer: Answer) -> str:
    """Intuit's fault `type` and first error `code`, or its OAuth `error`, each only when it is a plain word."""

    doc = answer.json()
    words: list[str] = []
    if isinstance(doc, dict):
        fault = doc.get("Fault") if isinstance(doc.get("Fault"), dict) else doc.get("fault")
        if isinstance(fault, dict):
            errors = fault.get("Error") or fault.get("error")
            first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
            words += [w for w in (fault.get("type"), first.get("code")) if isinstance(w, str) and _CODE_RE.match(w)]
        if isinstance(doc.get("error"), str) and _WORD_RE.match(doc["error"]):
            words.append(doc["error"])
    return f" ({' '.join(words)})" if words else ""


def _status(answer: Answer, what: str) -> None:
    """Raise for a status that is not a 2xx: 401 `NeedsSetup`, 404 `NotFound`, a redirect or another 4xx `Refused`, a 429/5xx after
    the retry `Transient`."""

    status, fault = answer.status, _fault(answer)
    if 200 <= status < 300:
        return
    if status == 401:
        raise NeedsSetup(f"Intuit answered HTTP 401{fault} to {what}: the app's access to the company is revoked or its keys are wrong")
    if status == 404:
        raise NotFound(f"Intuit answered HTTP 404{fault} to {what}")
    if _retried(status):
        raise Transient(f"Intuit answered HTTP {status}{fault} to {what}: try again later")
    if 300 <= status < 400:
        raise Refused(f"Intuit answered a redirect (HTTP {status}) to {what}: not followed")
    raise Refused(f"Intuit refused {what}: HTTP {status}{fault}")


def _overflow(answer: Answer, what: str) -> None:
    if answer.overflow:
        raise Refused(f"Intuit's answer to {what} is over {MAX_READ // (1024 * 1024)} MiB: refused, not parsed (transactions: narrow it with --since)")


def _token_answer(answer: Answer) -> tuple[str, str, int]:
    what = "the token refresh"
    if answer.status in (400, 401):
        error = _fault(answer).strip(" ()")
        if error.split(" ")[-1] in ("invalid_grant", "invalid_client", "unauthorized_client"):
            raise NeedsSetup(f"Intuit refused the refresh ({error}): the refresh token is revoked or expired (100 days unused), or the app's keys changed")
    _status(answer, what)
    _overflow(answer, what)
    doc = answer.json()
    access, refresh, expires = (doc.get(k) for k in ("access_token", "refresh_token", "expires_in")) if isinstance(doc, dict) else (None,) * 3
    if (not isinstance(access, str) or not ACCESS_RE.match(access) or not isinstance(refresh, str) or not _FORMS["refresh_token"].match(refresh)
            or type(expires) is not int or not 0 < expires <= MAX_EXPIRES_S):
        raise Refused("Intuit's answer to the token refresh is not an access token, a refresh token and its expires_in: the call failed")
    return access, refresh, expires


# ----------------------------------------------------------------------------- one profile's session


class Session:
    """One profile's access to its company: the credential read from the vault (or `typed`, at `add`), bound to `realm_id`; the access
    token in memory. `rotations` counts the refresh tokens persisted."""

    def __init__(self, client: Client, env: Mapping[str, str], *, key: str, realm_id: str, sandbox: bool, lock: Path,
                 resolver: Callable[[str], str], store_secret: Callable[[str, str], None], typed: Credential | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.client, self.env, self.key, self.realm_id, self.sandbox = client, env, key, realm_id, sandbox
        self._lock, self._resolver, self._store, self._typed, self._clock = lock, resolver, store_secret, typed, clock
        self._access: str | None = None
        self._expires = 0.0
        self.rotations = 0

    def _credential(self) -> Credential:
        if self._typed is not None:
            return self._typed
        try:
            value = self._resolver(self.key)
        except VaultKeyAbsent:
            raise NeedsSetup(f"the vault has no value under {self.key}") from None
        return parse_credential(value, f"the value of vault key {self.key}", NeedsSetup)

    def _bind(self, credential: Credential) -> None:
        if credential.realm_id != self.realm_id:
            raise NeedsSetup(f"the credential under {self.key} is for realm {credential.realm_id}, not this profile's realm {self.realm_id} "
                             "(one profile is one company): refused, nothing sent")

    def refresh(self) -> None:
        with refresh_lock(self._lock):
            credential = self._credential()
            self._bind(credential)
            url = checked_url(origin(OAUTH_HOST, self.env) + TOKEN_PATH, self.env)
            body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": credential.refresh_token}).encode()
            answer = self.client.exchange("POST", url, {"Authorization": credential.basic(), "Content-Type": "application/x-www-form-urlencoded"},
                                          body, peer="Intuit", retry_5xx=False)  # a 5xx may follow a rotation: never resent
            access, refresh, expires = _token_answer(answer)
            if refresh != credential.refresh_token:
                newest = replace(credential, refresh_token=refresh)
                try:
                    self._store(self.key, newest.dumps())  # the newest refresh token, always: the one just used may be dead now
                except BooksError as exc:
                    raise NeedsSetup(f"Intuit rotated the refresh token and the new one was not stored ({exc}): the vault's may be "
                                     "dead now") from None
                self.rotations += 1
                if self._typed is not None:
                    self._typed = newest
            self._access, self._expires = access, self._clock() + expires

    def get(self, path: str, what: str, query: Mapping[str, str] | None = None) -> dict:
        """The JSON object of one GET under `/v3/company/{realm}`, the access token refreshed first when it is due."""

        if self._access is None or self._clock() >= self._expires - REFRESH_MARGIN_S:
            self.refresh()
        params = urllib.parse.urlencode({**(query or {}), "minorversion": MINOR_VERSION}, quote_via=urllib.parse.quote)
        url = checked_url(f"{api_origin(self.sandbox, self.env)}/v3/company/{self.realm_id}{path}?{params}", self.env)
        answer = self.client.exchange("GET", url, {"Authorization": f"Bearer {self._access}"}, peer="QuickBooks")
        _status(answer, what)
        _overflow(answer, what)
        doc = _decimal_json(answer)
        if not isinstance(doc, dict):
            raise Refused(f"Intuit's answer to {what} is not a JSON object: the call failed")
        return doc


def revoke(client: Client, env: Mapping[str, str], credential: Credential) -> None:
    """The refresh token revoked at Intuit (`POST /v2/oauth2/tokens/revoke`); raises when Intuit does not say it is."""

    url = checked_url(origin(REVOKE_HOST, env) + REVOKE_PATH, env)
    answer = client.exchange("POST", url, {"Authorization": credential.basic(), "Content-Type": "application/json"},
                             json.dumps({"token": credential.refresh_token}).encode(), peer="Intuit")
    _status(answer, "the revocation")


# ----------------------------------------------------------------------------- reads


def _id(value: object, where: str) -> str:
    if not isinstance(value, str) or not ID_RE.match(value):
        raise Refused(f"{where}: QuickBooks's id is not of an id's form: refused")
    return value


def _ref(value: object, where: str) -> dict | None:
    if not isinstance(value, dict) or value.get("value") is None:
        return None
    return {"id": _id(value.get("value"), where), "name": text.field(value.get("name"))}


def company(session: Session) -> dict:
    what = f"company {session.realm_id}'s info"
    info = session.get(f"/companyinfo/{session.realm_id}", what).get("CompanyInfo")
    if not isinstance(info, dict):
        raise Refused(f"Intuit's answer to {what} has no CompanyInfo: the call failed")
    return {"id": session.realm_id, "name": text.field(info.get("CompanyName")) or ""}


def home_currency(session: Session) -> Currency:
    what = f"company {session.realm_id}'s preferences"
    prefs = session.get("/preferences", what).get("Preferences")
    home = prefs.get("CurrencyPrefs", {}).get("HomeCurrency", {}) if isinstance(prefs, dict) else None
    code = home.get("value") if isinstance(home, dict) else None
    if not isinstance(code, str) or not ISO_RE.match(code):
        raise Refused(f"Intuit's answer to {what} has no home currency of an ISO code's form: refused")
    return Currency(code, digits_of(code))


def where(since: str | None, until: str | None) -> str:
    """The `WHERE` of a transaction query, built only from dates judged first."""

    for value, option in ((since, "--since"), (until, "--until")):
        if value is not None and not is_date(value):
            raise UsageError(f"{option}: a date YYYY-MM-DD: refused, no query built")
    parts = ([f"TxnDate >= '{since}'"] if since else []) + ([f"TxnDate <= '{until}'"] if until else [])
    return " AND ".join(parts)


def query(session: Session, entity: str, condition: str = "") -> list[dict]:
    """Every `entity` record matching `condition`, page by page (`MAXRESULTS 1000`), at most `MAX_PAGES` pages."""

    rows: list[dict] = []
    start = 1
    what = f"the {entity} query"
    for _page in range(MAX_PAGES):
        sql = (f"SELECT * FROM {entity}" + (f" WHERE {condition}" if condition else "")
               + f" ORDERBY Id STARTPOSITION {start} MAXRESULTS {MAX_RESULTS}")  # a stable order, or pages overlap
        response = session.get("/query", what, {"query": sql}).get("QueryResponse")
        if not isinstance(response, dict):
            raise Refused(f"Intuit's answer to {what} has no QueryResponse: the call failed, nothing is listed")
        found = response.get(entity, [])  # QuickBooks leaves the key out of an empty page
        if not isinstance(found, list) or not all(isinstance(r, dict) for r in found):
            raise Refused(f"Intuit's answer to {what} has no {entity} list: the call failed, nothing is listed")
        rows += found
        if len(found) < MAX_RESULTS:
            return rows
        start += MAX_RESULTS
    raise Refused(f"{entity}: more than {MAX_PAGES} pages of {MAX_RESULTS}: over the page cap, refused (narrow it with --since)")


def _account_item(raw: Mapping, cur: Currency) -> dict:
    aid = _id(raw.get("Id"), "an account")
    return {"id": aid, "name": text.field(raw.get("FullyQualifiedName") or raw.get("Name")), "type": text.field(raw.get("AccountType")),
            "on_budget": raw.get("AccountType") in ON_BUDGET_TYPES, "closed": raw.get("Active") is False,
            "balance": cur.exact(raw.get("CurrentBalance", 0), f"account {aid}"), "cleared_balance": None, "uncleared_balance": None}


def accounts(session: Session, cur: Currency) -> list[dict]:
    """The chart of accounts, inactive ones included (as `closed`). QuickBooks keeps no cleared balance: those two are null."""

    return [_account_item(raw, cur) for raw in query(session, "Account", "Active IN (true, false)")]


def categories(session: Session, cur: Currency) -> list[dict]:
    """The accounts a transaction is categorised into (income and expense), on the category schema; QuickBooks has no budget, so
    `budgeted` and `activity` are null and `balance` is the account's."""

    items = []
    for raw in query(session, "Account", "Active IN (true, false)"):
        if raw.get("Classification") in CATEGORY_CLASSES:
            cid = _id(raw.get("Id"), "an account")
            items.append({"id": cid, "name": text.field(raw.get("FullyQualifiedName") or raw.get("Name")), "group": text.field(raw.get("AccountType")),
                          "hidden": raw.get("Active") is False, "budgeted": None, "activity": None,
                          "balance": cur.exact(raw.get("CurrentBalance", 0), f"account {cid}")})
    return items


def _negate(amount: dict) -> dict:
    return {"minor": -amount["minor"], "currency": amount["currency"]}


def _transaction(entity: str, raw: Mapping, cur: Currency) -> dict:
    tid = f"{entity}-{_id(raw.get('Id'), f'a {entity}')}"
    where_ = f"transaction {tid}"
    date = raw.get("TxnDate")
    if not is_date(date):
        raise Refused(f"{where_}: QuickBooks's date is not YYYY-MM-DD: refused")
    amount = cur.exact(raw.get("Amount" if entity == "Transfer" else "TotalAmt"), where_)
    if entity in OUTFLOWS and not (entity == "Purchase" and raw.get("Credit") is True):
        amount = _negate(amount)
    payee = next((text.field(raw[r].get("name")) for r in PAYEE_REFS if isinstance(raw.get(r), dict)), None)
    nested = [(raw.get(p) or {}).get(r) for p, r in (("CheckPayment", "BankAccountRef"), ("CreditCardPayment", "CCAccountRef"))
              if isinstance(raw.get(p), dict)]
    candidates = [raw.get(r) for r in ACCOUNT_REFS] + nested + [raw.get(r) for r in LEDGER_REFS]
    account = next((ref for ref in (_ref(v, where_) for v in candidates) if ref is not None), None)
    splits = []
    lines = raw.get("Line") if raw.get("Line") is not None else []
    if not isinstance(lines, list):
        raise Refused(f"{where_}: its Line is not a list: refused")
    for n, line in enumerate(lines, start=1):
        kind = line.get("DetailType") if isinstance(line, dict) else None
        detail = line.get(kind) if isinstance(kind, str) else None
        if kind in SKIPPED_LINES or not isinstance(detail, dict):
            continue
        lid = line.get("Id") if isinstance(line.get("Id"), str) and ID_RE.match(line["Id"]) else str(n)
        value = cur.exact(line.get("Amount"), f"{where_}, line {lid}")
        if kind == "DiscountLineDetail" or (kind == "JournalEntryLineDetail" and detail.get("PostingType") == "Credit"):
            value = _negate(value)
        splits.append({"id": f"{tid}.{lid}", "amount": value, "payee": None, "memo": text.field(line.get("Description")),
                       "category": _ref(detail.get("AccountRef") or detail.get("ItemRef"), where_)})
    transfer = _ref(raw.get("ToAccountRef"), where_) if entity == "Transfer" else None
    return {"id": tid, "date": date, "amount": amount, "payee": payee, "memo": text.field(raw.get("PrivateNote")), "account": account,
            "category": splits[0]["category"] if len(splits) == 1 else None, "cleared": None, "approved": True,
            "transfer": None if transfer is None else {"account_id": transfer["id"]}, "splits": splits}


def transactions(session: Session, cur: Currency, *, since: str | None, until: str | None) -> list[dict]:
    """Every transaction of the entity set from `since` to `until`, on the common schema; one failed entity fails the call."""

    condition = where(since, until)
    items = []
    for entity in ENTITIES:
        try:
            rows = query(session, entity, condition)
        except BooksError as exc:
            raise type(exc)(f"QuickBooks {entity}: {exc} — the whole call failed, nothing is listed") from None
        items += [_transaction(entity, raw, cur) for raw in rows]
    return items


def _cell(row: Mapping, i: int) -> dict:
    cols = row.get("ColData")
    return cols[i] if isinstance(cols, list) and len(cols) > i and isinstance(cols[i], dict) else {}


def _money(value: object, cur: Currency, where_: str) -> dict:
    return cur.exact("0" if value in ("", None) else value, where_)


def report(session: Session, cur: Currency, month: str) -> tuple[dict, list[dict]]:
    """QuickBooks's ProfitAndLoss of `month` (YYYY-MM): (the totals, one item per account row)."""

    year, mon = (int(p) for p in month.split("-"))
    last = calendar.monthrange(year, mon)[1]
    what = f"the ProfitAndLoss report of {month}"
    doc = session.get("/reports/ProfitAndLoss", what, {"start_date": f"{month}-01", "end_date": f"{month}-{last:02d}"})
    currency = (doc.get("Header") or {}).get("Currency") if isinstance(doc.get("Header"), dict) else None
    if currency is not None and currency != cur.code:
        raise Refused(f"{what} is in {str(currency)[:3]!r}, not the profile's {cur.code}: refused")
    rows = (doc.get("Rows") or {}).get("Row") if isinstance(doc.get("Rows"), dict) else None
    if not isinstance(rows, list):
        raise Refused(f"Intuit's answer to {what} has no rows: the call failed")
    totals: dict[str, dict] = {}
    items: list[dict] = []

    def walk(row: Mapping, group: str) -> None:
        if row.get("type") == "Data":
            name = _cell(row, 0)
            items.append({"id": name.get("id") if isinstance(name.get("id"), str) and ID_RE.match(name["id"]) else None,
                          "name": text.field(name.get("value")), "group": group,
                          "amount": _money(_cell(row, 1).get("value"), cur, f"{what}, row {text.field(name.get('value'))}")})
        inner = (row.get("Rows") or {}).get("Row") if isinstance(row.get("Rows"), dict) else None
        for child in inner if isinstance(inner, list) else []:
            if isinstance(child, dict):
                walk(child, group)

    for row in rows:
        if not isinstance(row, dict):
            continue
        group = row.get("group") if isinstance(row.get("group"), str) else ""
        walk(row, text.field(group) or "")
        if group in REPORT_GROUPS.values() and isinstance(row.get("Summary"), dict):
            totals[group] = _money(_cell(row["Summary"], 1).get("value"), cur, f"{what}, {group}")
    if "NetIncome" not in totals:
        raise Refused(f"Intuit's answer to {what} has no Net Income row: the call failed")
    zero = {"minor": 0, "currency": cur.code}
    return {key: totals.get(group, zero) for key, group in REPORT_GROUPS.items()}, items
