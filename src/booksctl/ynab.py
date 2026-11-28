"""YNAB's API, read-only, and its answers on booksctl's common output schema (the one QuickBooks will reuse).

Endpoints (`https://api.ynab.com/v1`, kept from legacy `ynab_client.py`): `/budgets`, `/budgets/{b}/settings`, `/budgets/{b}/accounts`,
`/budgets/{b}/categories`, `/budgets/{b}/transactions` and `/budgets/{b}/accounts/{a}/transactions` (`since_date`),
`/budgets/{b}/months/{YYYY-MM-01}`.

Every amount is `money.Currency.amount` (integer minor units and the ISO code); every free text is `text.field`; every id and date is
checked against its form. A list YNAB does not give is a failure naming what is missing, never an empty list; a deleted record is
left out.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Mapping

from . import text
from .errors import Refused
from .http import Client
from .money import Currency

ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _list(data: Mapping, key: str, what: str) -> list[dict]:
    value = data.get(key)
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise Refused(f"YNAB's answer to {what} has no `{key}` list: the call failed, nothing is listed")
    return value


def _id(value: object, where: str) -> str:
    if not isinstance(value, str) or not ID_RE.match(value):
        raise Refused(f"{where}: YNAB's id is not of an id's form: refused")
    return value


def _opt_id(value: object, where: str) -> str | None:
    return None if value is None else _id(value, where)


def is_date(value: object) -> bool:
    if not isinstance(value, str) or not DATE_RE.match(value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _date(value: object, where: str) -> str:
    if not is_date(value):
        raise Refused(f"{where}: YNAB's date is not YYYY-MM-DD: refused")
    return value  # type: ignore[return-value]


def _named(id_: object, name: object, where: str) -> dict | None:
    found = _opt_id(id_, where)
    return None if found is None else {"id": found, "name": text.field(name)}


# ----------------------------------------------------------------------------- budgets (add, check)


def budgets(client: Client, token: str) -> list[dict]:
    """Every budget the token sees: [{id, name, currency: Currency}]."""

    what = "the budget list (GET /budgets)"
    found = []
    for raw in _list(client.get("/budgets", token, what=what), "budgets", what):
        bid = _id(raw.get("id"), "a budget")
        fmt = raw.get("currency_format")
        if not isinstance(fmt, dict):
            raise Refused(f"budget {bid}: YNAB gave no currency format: refused")
        found.append({"id": bid, "name": text.field(raw.get("name")) or "", "currency": Currency(fmt.get("iso_code"), fmt.get("decimal_digits"))})
    return found


def settings(client: Client, token: str, budget_id: str) -> Currency:
    """The budget's currency, read from its settings: what `check` asks, the cheapest call that proves the token and the budget."""

    what = f"budget {budget_id}'s settings"
    found = client.get(f"/budgets/{budget_id}/settings", token, what=what).get("settings")
    fmt = found.get("currency_format") if isinstance(found, dict) else None
    if not isinstance(fmt, dict):
        raise Refused(f"YNAB's answer to {what} has no currency format: the call failed")
    return Currency(fmt.get("iso_code"), fmt.get("decimal_digits"))


# ----------------------------------------------------------------------------- the agent's reads


def accounts(client: Client, token: str, budget_id: str, cur: Currency) -> list[dict]:
    what = f"budget {budget_id}'s accounts"
    items = []
    for raw in _list(client.get(f"/budgets/{budget_id}/accounts", token, what=what), "accounts", what):
        if raw.get("deleted") is True:
            continue
        aid = _id(raw.get("id"), "an account")
        where = f"account {aid}"
        items.append({"id": aid, "name": text.field(raw.get("name")), "type": text.field(raw.get("type")),
                      "on_budget": raw.get("on_budget") is True, "closed": raw.get("closed") is True,
                      "balance": cur.amount(raw.get("balance"), where), "cleared_balance": cur.amount(raw.get("cleared_balance"), where),
                      "uncleared_balance": cur.amount(raw.get("uncleared_balance"), where)})
    return items


def _category(raw: Mapping, cur: Currency, group: object) -> dict:
    cid = _id(raw.get("id"), "a category")
    where = f"category {cid}"
    return {"id": cid, "name": text.field(raw.get("name")), "group": text.field(raw.get("category_group_name") or group),
            "hidden": raw.get("hidden") is True, "budgeted": cur.amount(raw.get("budgeted"), where),
            "activity": cur.amount(raw.get("activity"), where), "balance": cur.amount(raw.get("balance"), where)}


def categories(client: Client, token: str, budget_id: str, cur: Currency) -> list[dict]:
    what = f"budget {budget_id}'s categories"
    items = []
    for group in _list(client.get(f"/budgets/{budget_id}/categories", token, what=what), "category_groups", what):
        if group.get("deleted") is True:
            continue
        for raw in _list(group, "categories", what):
            if raw.get("deleted") is not True:
                items.append(_category(raw, cur, group.get("name")))
    return items


def transactions(client: Client, token: str, budget_id: str, cur: Currency, *, since: str | None, account_id: str | None) -> list[dict]:
    """The budget's (or one account's) transactions from `since` on, deleted ones left out, each on the common schema with
    `transfer` (null, or the account it moves money to)."""

    path = f"/budgets/{budget_id}" + (f"/accounts/{account_id}" if account_id else "") + "/transactions"
    what = f"budget {budget_id}'s transactions"
    data = client.get(path, token, what=what, query={"since_date": since} if since else None)
    items = []
    for raw in _list(data, "transactions", what):
        if raw.get("deleted") is True:
            continue
        tid = _id(raw.get("id"), "a transaction")
        where = f"transaction {tid}"
        splits = []
        for sub in _list(raw, "subtransactions", where) if raw.get("subtransactions") is not None else []:
            if sub.get("deleted") is True:
                continue
            sid = _id(sub.get("id"), f"{where}: a split")
            splits.append({"id": sid, "amount": cur.amount(sub.get("amount"), f"{where}, split {sid}"), "payee": text.field(sub.get("payee_name")),
                           "memo": text.field(sub.get("memo")), "category": _named(sub.get("category_id"), sub.get("category_name"), where)})
        transfer = _opt_id(raw.get("transfer_account_id"), where)
        items.append({"id": tid, "date": _date(raw.get("date"), where), "amount": cur.amount(raw.get("amount"), where),
                      "payee": text.field(raw.get("payee_name")), "memo": text.field(raw.get("memo")),
                      "account": _named(raw.get("account_id"), raw.get("account_name"), where),
                      "category": _named(raw.get("category_id"), raw.get("category_name"), where),
                      "cleared": text.field(raw.get("cleared")), "approved": raw.get("approved") is True,
                      "transfer": None if transfer is None else {"account_id": transfer}, "splits": splits})
    return items


def month(client: Client, token: str, budget_id: str, cur: Currency, month: str) -> tuple[dict, list[dict]]:
    """YNAB's summary of `month` (YYYY-MM): (the totals, the categories)."""

    what = f"budget {budget_id}'s month {month}"
    found = client.get(f"/budgets/{budget_id}/months/{month}-01", token, what=what).get("month")
    if not isinstance(found, dict):
        raise Refused(f"YNAB's answer to {what} has no `month` object: the call failed")
    where = f"month {month}"
    age = found.get("age_of_money")
    summary = {key: cur.amount(found.get(key), where) for key in ("income", "budgeted", "activity", "to_be_budgeted")}
    summary["age_of_money"] = age if type(age) is int else None
    items = [_category(c, cur, None) for c in _list(found, "categories", what) if c.get("deleted") is not True]
    return summary, items
