"""A loopback fake of Intuit (never Intuit): the QuickBooks Online API (`/v3/company/{realm}/…`), the OAuth token endpoint
(`/oauth2/v1/tokens/bearer`) and the revoke endpoint (`/v2/oauth2/tokens/revoke`), on one origin that `BOOKSCTL_INTUIT_BASE` names.

The token endpoint is **strict**: a refresh token is good once. A grant consumes it and answers a new one (Intuit's rotation), so two
callers that refresh with the same token get one grant and one `invalid_grant` — the burned token a missing lock causes. `token_delay_s`
holds a grant open to make that race certain. A 401's `Fault.Error[].Detail` echoes the bearer on purpose, as a careless server might;
so does the token endpoint's `error_description`: booksctl must repeat neither.
"""

from __future__ import annotations

import base64
import http.server
import json
import re
import secrets
import threading
import time
import urllib.parse
from dataclasses import dataclass, field

QUERY_RE = re.compile(r"^SELECT \* FROM (\w+)(?: WHERE (.*?))?( ORDERBY Id)?(?: STARTPOSITION (\d+))?(?: MAXRESULTS (\d+))?$")
DATE_COND = re.compile(r"TxnDate (>=|<=) '(\d{4}-\d{2}-\d{2})'")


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
    body: bytes


@dataclass
class Company:
    realm: str
    name: str
    currency: str = "USD"
    accounts: list[dict] = field(default_factory=list)
    entities: dict[str, list[dict]] = field(default_factory=dict)
    pnl: dict | None = None

    def account(self, name: str, *, type_: str = "Bank", classification: str = "Asset", balance: str = "0", active: bool = True) -> str:
        aid = str(len(self.accounts) + 1)
        self.accounts.append({"Id": aid, "Name": name, "FullyQualifiedName": name, "AccountType": type_, "Classification": classification,
                              "CurrentBalance": json.loads(balance) if isinstance(balance, str) else balance, "Active": active,
                              "SyncToken": "0"})
        return aid

    def ref(self, aid: str) -> dict:
        found = next(a for a in self.accounts if a["Id"] == aid)
        return {"value": aid, "name": found["Name"]}

    def add(self, entity: str, record: dict) -> dict:
        rows = self.entities.setdefault(entity, [])
        record = {"Id": str(len(rows) + 1), "SyncToken": "0", **record}
        rows.append(record)
        return record


class FakeIntuit:
    def __init__(self) -> None:
        self.companies: dict[str, Company] = {}
        self.apps: dict[str, str] = {}
        self.live: dict[str, tuple[str, str]] = {}  # refresh token → (client_id, realm)
        self.access: dict[str, str] = {}  # access token → realm
        self.grants = 0
        self.revoked: list[str] = []
        self.requests: list[Seen] = []
        self.script: list[Scripted] = []
        self.fail: dict[str, int] = {}  # entity → the status its queries answer
        self.expires_in = 3600
        self.rotate = True
        self.token_delay_s = 0.0
        self.token_status: int | None = None  # every token request answers this status (Intuit down)
        self.gone: set[str] = set()  # realms whose API answers 404 (a company deleted)
        self._lock = threading.Lock()
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D102 - quiet
                pass

            def _handle(self) -> None:
                parts = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                fake.requests.append(Seen(self.command, parts.path, urllib.parse.parse_qs(parts.query), dict(self.headers), body))
                if fake.script:
                    s = fake.script.pop(0)
                    if s.delay_s:
                        time.sleep(s.delay_s)
                    return self._send(s.status, s.body, s.headers)
                status, doc = fake._serve(self.command, parts.path, urllib.parse.parse_qs(parts.query), dict(self.headers), body)
                return self._send(status, json.dumps(doc).encode())

            do_GET = do_POST = _handle  # noqa: N815

            def _send(self, status: int, body: bytes, headers: dict[str, str] | None = None) -> None:
                try:
                    self.send_response(status)
                    for k, v in (headers or {}).items():
                        self.send_header(k, v)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.handle_error = lambda request, address: None
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    # -- building

    def company(self, name: str = "Acme LLC", **kw) -> Company:
        realm = str(9130000000000000 + len(self.companies) + 1)
        c = Company(realm, name, **kw)
        self.companies[realm] = c
        return c

    def credential(self, company: Company) -> dict:
        """A credential the operator would paste: a new app's id and secret, and a live refresh token for `company`."""

        client_id, client_secret = "AB" + secrets.token_hex(20), secrets.token_hex(20)
        self.apps[client_id] = client_secret
        refresh = "RT1-" + secrets.token_hex(24)
        self.live[refresh] = (client_id, company.realm)
        return {"realm_id": company.realm, "client_id": client_id, "client_secret": client_secret, "refresh_token": refresh}

    def revoke_all(self) -> None:
        self.live.clear()
        self.access.clear()

    def then(self, status: int, body: object = b"", headers: dict[str, str] | None = None, delay_s: float = 0.0) -> "FakeIntuit":
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.script.append(Scripted(status, data, headers or {}, delay_s))
        return self

    def env(self) -> dict[str, str]:
        return {"BOOKSCTL_INTUIT_BASE": f"http://127.0.0.1:{self.port}"}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def api(self) -> list[Seen]:
        return [r for r in self.requests if r.path.startswith("/v3/")]

    def token_requests(self) -> list[Seen]:
        return [r for r in self.requests if r.path == "/oauth2/v1/tokens/bearer"]

    # -- serving

    def _app(self, headers: dict) -> str | None:
        auth = headers.get("Authorization", "")
        if not auth.startswith("Basic "):
            return None
        try:
            client_id, _, secret = base64.b64decode(auth[6:]).decode().partition(":")
        except ValueError:
            return None
        return client_id if self.apps.get(client_id) == secret else None

    def _serve(self, method: str, path: str, query: dict, headers: dict, body: bytes) -> tuple[int, dict]:
        if path == "/oauth2/v1/tokens/bearer" and method == "POST":
            return self._token(headers, body)
        if path == "/v2/oauth2/tokens/revoke" and method == "POST":
            if self._app(headers) is None:
                return 401, {"error": "invalid_client"}
            token = json.loads(body or b"{}").get("token")
            with self._lock:
                self.live.pop(token, None)
            self.revoked.append(token)
            return 200, {}
        bearer = headers.get("Authorization", "").removeprefix("Bearer ")
        segs = path.split("/")[1:]
        if segs[:2] != ["v3", "company"] or len(segs) < 4:
            return 404, {"Fault": {"Error": [{"Message": "not found", "code": "404"}], "type": "SystemFault"}}
        realm, rest = segs[2], segs[3:]
        if realm in self.gone and self.access.get(bearer) == realm:
            return 404, {"Fault": {"Error": [{"Message": "not found", "code": "610"}], "type": "ValidationFault"}}
        if self.access.get(bearer) != realm:
            return 401, {"Fault": {"Error": [{"Message": "message=AuthenticationFailed", "Detail": f"Token {bearer} is not valid", "code": "3200"}],
                                   "type": "AUTHENTICATION"}}
        company = self.companies[realm]
        if rest == ["companyinfo", realm]:
            return 200, {"CompanyInfo": {"Id": "1", "CompanyName": company.name, "Country": "US"}, "time": "2026-11-28T00:00:00Z"}
        if rest == ["preferences"]:
            return 200, {"Preferences": {"CurrencyPrefs": {"HomeCurrency": {"value": company.currency}, "MultiCurrencyEnabled": False}}}
        if rest == ["query"] and method == "GET":
            return self._query(company, (query.get("query") or [""])[0])
        if rest == ["reports", "ProfitAndLoss"]:
            if company.pnl is None:
                return 400, {"Fault": {"Error": [{"Message": "no report", "code": "2020"}], "type": "ValidationFault"}}
            return 200, company.pnl
        return 404, {"Fault": {"Error": [{"Message": "not found", "code": "404"}], "type": "SystemFault"}}

    def _token(self, headers: dict, body: bytes) -> tuple[int, dict]:
        if self.token_status is not None:
            return self.token_status, {}
        client_id = self._app(headers)
        if client_id is None:
            return 401, {"error": "invalid_client"}
        form = urllib.parse.parse_qs(body.decode())
        token = (form.get("refresh_token") or [""])[0]
        if (form.get("grant_type") or [""])[0] != "refresh_token":
            return 400, {"error": "unsupported_grant_type"}
        if self.token_delay_s:
            time.sleep(self.token_delay_s)
        with self._lock:
            holder = self.live.get(token)
            if holder is None or holder[0] != client_id:
                return 400, {"error": "invalid_grant", "error_description": f"Incorrect Token type or clientID; token {token}"}
            realm = holder[1]
            new = token
            if self.rotate:
                del self.live[token]
                new = "RT1-" + secrets.token_hex(24)
                self.live[new] = (client_id, realm)
            self.grants += 1
            access = "eyJ" + secrets.token_hex(32)
            self.access[access] = realm
        return 200, {"access_token": access, "refresh_token": new, "token_type": "bearer", "expires_in": self.expires_in,
                     "x_refresh_token_expires_in": 8_726_400}

    def _query(self, company: Company, text: str) -> tuple[int, dict]:
        m = QUERY_RE.match(text)
        if m is None:
            return 400, {"Fault": {"Error": [{"Message": "QueryParserError", "code": "4000"}], "type": "ValidationFault"}}
        entity, where, ordered, start, maxres = m.group(1), m.group(2) or "", m.group(3), int(m.group(4) or 1), int(m.group(5) or 100)
        if entity in self.fail:
            return self.fail[entity], {"Fault": {"Error": [{"Message": "failed", "code": "6000"}], "type": "SystemFault"}}
        rows = company.accounts if entity == "Account" else company.entities.get(entity, [])
        if entity == "Account" and "Active IN (true, false)" not in where:
            rows = [r for r in rows if r["Active"]]
        for op, day in DATE_COND.findall(where):
            rows = [r for r in rows if (r["TxnDate"] >= day if op == ">=" else r["TxnDate"] <= day)]
        rows = sorted(rows, key=lambda r: int(r["Id"])) if ordered else list(reversed(rows))  # no ORDERBY: no promised order
        page = rows[start - 1:start - 1 + maxres]
        found = {entity: page, "startPosition": start, "maxResults": len(page)} if page else {}
        return 200, {"QueryResponse": found, "time": "2026-11-28T00:00:00Z"}
