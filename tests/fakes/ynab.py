"""A loopback fake of YNAB's API (`/v1/…`): never YNAB. Every request is recorded; answers are scripted per request, or served
from the budgets the test builds.

`FakeYnab.token()` makes a token that sees the budgets given; `revoke` forgets it (YNAB then answers 401). A 401's `detail` echoes
the token on purpose, as a hostile or careless server might: booksctl must never repeat it. `env()` is the `BOOKSCTL_YNAB_BASE`
that sends booksctl here instead of `https://api.ynab.com`.
"""

from __future__ import annotations

import http.server
import json
import secrets
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field


@dataclass
class Scripted:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    delay_s: float = 0.0


@dataclass
class Seen:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]


@dataclass
class Budget:
    id: str
    name: str
    iso_code: str = "USD"
    decimal_digits: int = 2
    accounts: list[dict] = field(default_factory=list)
    groups: list[dict] = field(default_factory=list)
    transactions: list[dict] = field(default_factory=list)
    months: dict[str, dict] = field(default_factory=dict)

    def summary(self) -> dict:
        return {"id": self.id, "name": self.name, "last_modified_on": "2026-11-27T10:00:00+00:00",
                "currency_format": {"iso_code": self.iso_code, "decimal_digits": self.decimal_digits, "decimal_separator": ".",
                                    "symbol_first": True, "group_separator": ",", "currency_symbol": "$", "display_symbol": True}}

    def account(self, name: str, *, balance: int = 0, type_: str = "checking", **extra) -> str:
        aid = str(uuid.uuid4())
        self.accounts.append({"id": aid, "name": name, "type": type_, "on_budget": True, "closed": False, "note": None,
                              "balance": balance, "cleared_balance": balance, "uncleared_balance": 0, "transfer_payee_id": str(uuid.uuid4()),
                              "deleted": False, **extra})
        return aid

    def category(self, group: str, name: str, *, budgeted: int = 0, activity: int = 0, balance: int = 0, **extra) -> str:
        found = next((g for g in self.groups if g["name"] == group), None)
        if found is None:
            found = {"id": str(uuid.uuid4()), "name": group, "hidden": False, "deleted": False, "categories": []}
            self.groups.append(found)
        cid = str(uuid.uuid4())
        found["categories"].append({"id": cid, "category_group_id": found["id"], "category_group_name": group, "name": name,
                                    "hidden": False, "budgeted": budgeted, "activity": activity, "balance": balance, "deleted": False,
                                    **extra})
        return cid

    def transaction(self, account_id: str, date: str, amount: int, *, payee: str | None = "Shop", memo: str | None = None,
                    category_id: str | None = None, **extra) -> str:
        tid = extra.pop("id", None) or str(uuid.uuid4())
        account = next(a for a in self.accounts if a["id"] == account_id)
        category = next((c for g in self.groups for c in g["categories"] if c["id"] == category_id), None)
        self.transactions.append({"id": tid, "date": date, "amount": amount, "memo": memo, "cleared": "cleared", "approved": True,
                                  "flag_color": None, "account_id": account_id, "account_name": account["name"], "payee_id": None,
                                  "payee_name": payee, "category_id": category_id, "category_name": category["name"] if category else None,
                                  "transfer_account_id": None, "transfer_transaction_id": None, "matched_transaction_id": None,
                                  "import_id": None, "deleted": False, "subtransactions": [], **extra})
        return tid

    def month(self, month: str, **values) -> None:
        cats = [c for g in self.groups for c in g["categories"]]
        self.months[month] = {"month": month, "note": None, "income": 0, "budgeted": 0, "activity": 0, "to_be_budgeted": 0,
                              "age_of_money": None, "deleted": False, "categories": cats, **values}


class FakeYnab:
    def __init__(self) -> None:
        self.budgets: dict[str, Budget] = {}
        self.tokens: dict[str, set[str]] = {}
        self.requests: list[Seen] = []
        self.script: list[Scripted] = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D102 - quiet
                pass

            def do_GET(self) -> None:  # noqa: N802
                parts = urllib.parse.urlsplit(self.path)
                fake.requests.append(Seen(self.command, parts.path, urllib.parse.parse_qs(parts.query), dict(self.headers)))
                if fake.script:
                    s = fake.script.pop(0)
                    if s.delay_s:
                        time.sleep(s.delay_s)
                    return self._send(s.status, s.body, s.headers)
                status, doc = fake._serve(parts.path, urllib.parse.parse_qs(parts.query), self.headers.get("Authorization") or "")
                return self._send(status, json.dumps(doc).encode())

            def _send(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
                try:
                    self.send_response(status)
                    for k, v in (headers or {}).items():
                        self.send_header(k, v)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):  # the client hung up (the timeout and read-cap tests)
                    pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda request, address: None
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    # -- building

    def budget(self, name: str = "My Budget", **kw) -> Budget:
        b = Budget(str(uuid.uuid4()), name, **kw)
        self.budgets[b.id] = b
        return b

    def token(self, *budgets: Budget) -> str:
        value = secrets.token_urlsafe(32)
        self.tokens[value] = {b.id for b in budgets}
        return value

    def revoke(self, token: str) -> None:
        self.tokens.pop(token)

    def then(self, status: int, body: object = b"", headers: dict[str, str] | None = None, delay_s: float = 0.0) -> "FakeYnab":
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.script.append(Scripted(status, data, headers or {}, delay_s))
        return self

    def env(self) -> dict[str, str]:
        return {"BOOKSCTL_YNAB_BASE": f"http://127.0.0.1:{self.port}"}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # -- serving

    def _serve(self, path: str, query: dict, auth: str) -> tuple[int, dict]:
        token = auth.removeprefix("Bearer ")
        if token not in self.tokens:
            return 401, {"error": {"id": "401", "name": "unauthorized", "detail": f"Unauthorized: token {token} is not valid"}}
        seen = self.tokens[token]
        segs = path.split("/")[1:]
        if segs[:1] != ["v1"]:
            return 404, {"error": {"id": "404.1", "name": "not_found", "detail": "Not found"}}
        segs = segs[1:]
        if segs == ["budgets"]:
            return 200, {"data": {"budgets": [self.budgets[b].summary() for b in sorted(seen)], "default_budget": None}}
        if len(segs) < 2 or segs[0] != "budgets" or segs[1] not in seen:
            return 404, {"error": {"id": "404.2", "name": "resource_not_found", "detail": "Resource not found"}}
        b = self.budgets[segs[1]]
        rest = segs[2:]
        since = (query.get("since_date") or [""])[0]
        if rest == ["settings"]:
            return 200, {"data": {"settings": {"currency_format": b.summary()["currency_format"], "date_format": {"format": "YYYY-MM-DD"}}}}
        if rest == ["accounts"]:
            return 200, {"data": {"accounts": b.accounts, "server_knowledge": 10}}
        if rest == ["categories"]:
            return 200, {"data": {"category_groups": b.groups, "server_knowledge": 10}}
        if rest == ["transactions"]:
            return 200, {"data": {"transactions": [t for t in b.transactions if t["date"] >= since], "server_knowledge": 10}}
        if len(rest) == 3 and rest[0] == "accounts" and rest[2] == "transactions":
            txns = [t for t in b.transactions if t["account_id"] == rest[1] and t["date"] >= since]
            return 200, {"data": {"transactions": txns, "server_knowledge": 10}}
        if len(rest) == 2 and rest[0] == "months" and rest[1] in b.months:
            return 200, {"data": {"month": b.months[rest[1]]}}
        return 404, {"error": {"id": "404.2", "name": "resource_not_found", "detail": "Resource not found"}}
