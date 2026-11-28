"""The one HTTP client, with the bounds of the issue's decision 6, whatever the caller asks.

- **The allow-list** (`checked_url`): `https://api.ynab.com` and nothing else — no other scheme, host, port or user — checked on the
  full URL **before any socket**. `BOOKSCTL_YNAB_BASE` may name a loopback origin instead (`http(s)://127.0.0.1:<port>`, `localhost`,
  `[::1]`), for a test's fake: the token still comes from the vault alone, and the override can send it nowhere but this machine.
- **The client** sends GETs only, through no proxy (the environment's and the system's are ignored), follows no redirect, waits `TIMEOUT_S` at most, reads at most `MAX_READ` bytes of an answer (more is
  refused, never parsed), and retries once a 429 or a 5xx after `Retry-After` capped at `MAX_RETRY_DELAY_S`; a second one is
  `Transient` (exit 75).
- **No text built here holds the token or YNAB's free-text `detail`**: statuses, YNAB's error `name` when it is a plain word, and
  exception class names only, never `from` the `urllib` exception.
- **`exchange`** is the same transport for another service's caller (Intuit's, `quickbooks.py`, which judges its own allow-list and
  statuses): any method, a body, the same timeout, read cap, no redirect, no proxy and one retry.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .errors import NeedsSetup, NotFound, Refused, Transient, UsageError

HOST = "api.ynab.com"
API = "/v1"
BASE_ENV = "BOOKSCTL_YNAB_BASE"
TIMEOUT_S = 10.0
MAX_READ = 8 * 1024 * 1024
MAX_ERROR_READ = 64 * 1024
MAX_RETRY_DELAY_S = 10.0
DEFAULT_RETRY_DELAY_S = 1.0
USER_AGENT = "booksctl/0.1.0 (+https://github.com/CLAIRE-plugins/plugin-bookkeeping)"
_NAME_RE = re.compile(r"^[a-z_]{1,40}$")


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def origin(env: Mapping[str, str]) -> str:
    """`https://api.ynab.com`, or the origin `BOOKSCTL_YNAB_BASE` names (judged by `checked_url`, like every URL)."""

    override = str(env.get(BASE_ENV, "")).strip().rstrip("/")
    return override or f"https://{HOST}"


def checked_url(url: str, env: Mapping[str, str]) -> str:
    """The allow-list: `url` when it is YNAB's API over https, or under a loopback `BOOKSCTL_YNAB_BASE`; `UsageError` otherwise."""

    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        port = -1
    clean = not (parts.username or parts.password or parts.fragment)
    if clean and parts.scheme == "https" and parts.hostname == HOST and port is None:
        return url
    override = str(env.get(BASE_ENV, "")).strip()
    if (clean and override and parts.scheme in ("http", "https") and _is_loopback(parts.hostname or "") and port not in (None, -1)
            and url.startswith(origin(env) + "/")):
        return url
    raise UsageError(f"booksctl talks to https://{HOST} only ({BASE_ENV}: a loopback origin, for a fake): refused before any socket")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 - never follow
        return None


@dataclass
class Answer:
    status: int
    body: bytes
    overflow: bool  # the answer was longer than the cap: what was read is a prefix

    def json(self) -> object:
        if self.overflow:
            return None
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None


def _read(stream, limit: int) -> tuple[bytes, bool]:
    if stream is None:
        return b"", False
    data = stream.read(limit + 1)
    return data[:limit], len(data) > limit


def _ynab_name(answer: Answer) -> str:
    doc = answer.json()
    error = doc.get("error") if isinstance(doc, dict) else None
    name = error.get("name") if isinstance(error, dict) else None
    return f" ({name})" if isinstance(name, str) and _NAME_RE.match(name) else ""


def _retry_delay(headers: Mapping[str, str]) -> float:
    try:
        value = float(headers.get("retry-after", ""))
    except ValueError:
        return DEFAULT_RETRY_DELAY_S
    if value != value or value < 0:  # NaN, negative
        return DEFAULT_RETRY_DELAY_S
    return min(value, MAX_RETRY_DELAY_S)


def _retried(status: int) -> bool:
    return status == 429 or 500 <= status < 600


class Client:
    """The one HTTP client. `calls` counts every request sent, the retry included."""

    def __init__(self, env: Mapping[str, str], *, sleep: Callable[[float], None] = time.sleep, timeout: float | None = None) -> None:
        self.env = env
        self.sleep = sleep
        self.timeout = TIMEOUT_S if timeout is None else timeout
        self.calls = 0
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())  # no proxy, ever

    def _once(self, req: urllib.request.Request, peer: str = "YNAB") -> tuple[Answer, Mapping[str, str]]:
        self.calls += 1
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                data, overflow = _read(resp, MAX_READ)
                return Answer(resp.status, data, overflow), {k.lower(): v for k, v in resp.headers.items()}
        except urllib.error.HTTPError as exc:
            try:
                data, overflow = _read(exc, MAX_ERROR_READ)
            except (OSError, http.client.HTTPException):
                data, overflow = b"", False
            return Answer(exc.code, data, overflow), {k.lower(): v for k, v in (exc.headers or {}).items()}
        except (urllib.error.URLError, http.client.HTTPException, OSError, socket.timeout) as exc:
            reason = getattr(exc, "reason", None)
            if isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError):
                raise Transient(f"{peer} did not answer within {self.timeout:g} s: timed out, try again later") from None
            kind = type(reason).__name__ if isinstance(reason, BaseException) else type(exc).__name__
            raise Transient(f"network: the request to {peer} failed ({kind}): try again later") from None

    def exchange(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None = None, *, peer: str,
                 retry_5xx: bool = True) -> Answer:
        """One request to a URL the caller has already judged, its 429/5xx retried once after `Retry-After` (capped); the answer,
        whatever its status — the caller reads it. A network error or a timeout is `Transient`. `retry_5xx=False` retries a 429
        only: a request that may have taken effect before its 5xx (a refresh that rotated) is not sent twice."""

        def request() -> urllib.request.Request:
            return urllib.request.Request(url, data=body, method=method, headers={"User-Agent": USER_AGENT, "Accept": "application/json", **headers})

        answer, got = self._once(request(), peer)
        if _retried(answer.status) and (retry_5xx or answer.status == 429):
            self.sleep(_retry_delay(got))
            answer, got = self._once(request(), peer)
        return answer

    def get(self, path: str, token: str, *, what: str, query: Mapping[str, str] | None = None) -> dict:
        """YNAB's `data` object for one GET under `/v1`, its 429/5xx retried once. The status decides: 2xx → the `data` object (an
        answer over `MAX_READ` or without one is `Refused`); 401 `NeedsSetup`; 404 `NotFound`; a redirect or another 4xx `Refused`;
        a 429/5xx twice, a network error or a timeout `Transient`."""

        url = origin(self.env) + API + path + (f"?{urllib.parse.urlencode(query)}" if query else "")
        url = checked_url(url, self.env)
        answer = self.exchange("GET", url, {"Authorization": f"Bearer {token}"}, peer="YNAB")
        status = answer.status
        if 200 <= status < 300:
            if answer.overflow:
                raise Refused(f"YNAB's answer to {what} is over {MAX_READ // (1024 * 1024)} MiB: refused, not parsed "
                              "(transactions: narrow it with --since)")
            doc = answer.json()
            data = doc.get("data") if isinstance(doc, dict) else None
            if not isinstance(data, dict):
                raise Refused(f"YNAB's answer to {what} is not JSON with a `data` object: the call failed")
            return data
        name = _ynab_name(answer)
        if status == 401:
            raise NeedsSetup(f"YNAB answered HTTP 401{name} to {what}: the token is revoked or wrong")
        if status == 404:
            raise NotFound(f"YNAB answered HTTP 404{name} to {what}")
        if _retried(status):
            raise Transient(f"YNAB answered HTTP {status} twice{name} to {what}: try again later")
        if 300 <= status < 400:
            raise Refused(f"YNAB answered a redirect (HTTP {status}) to {what}: not followed")
        raise Refused(f"YNAB refused {what}: HTTP {status}{name}")
