"""The bounds of the issue's decisions 5–7, one test each; `test_mutants.py` replays each against a copy of booksctl with that bound
removed, which must turn it red.

Allow-list · redirect refused · timeout · retry cap · read cap · integer money · token absent from stdout/stderr/logs · control
characters stripped · a failed call never yields an empty list.
"""

from __future__ import annotations

import json
import time

import pytest

from booksctl import http, text
from booksctl.errors import UsageError


# -- allow-list --------------------------------------------------------------------------------------------------------------------


def test_allow_list_accepts_api_ynab_com_over_https_only():
    assert http.checked_url("https://api.ynab.com/v1/budgets", {}) == "https://api.ynab.com/v1/budgets"
    for url in ("http://api.ynab.com/v1/budgets", "https://api.ynab.com.evil.example/v1/budgets", "https://evil.example/v1/budgets",
                "https://user@api.ynab.com/v1/budgets", "https://api.ynab.com:8443/v1/budgets"):
        with pytest.raises(UsageError):
            http.checked_url(url, {})


def test_allow_list_refuses_a_non_loopback_override_before_any_socket(books, fake):
    node, _, _ = books
    r = node.run("accounts", "--profile", "home", env={"BOOKSCTL_YNAB_BASE": "http://192.0.2.1:9"}, timeout=lambda: 0.5)
    assert r.code == 2 and "loopback" in r.err and r.out == "", r
    assert fake.requests == []


def test_allow_list_a_loopback_override_reaches_the_fake(books, fake):
    node, _, _ = books
    r = node.run("accounts", "--profile", "home")
    assert r.code == 0, r
    assert [s.path for s in fake.requests] == [f"/v1/budgets/{books[1].id}/accounts"]


# -- redirect ----------------------------------------------------------------------------------------------------------------------


def test_redirect_is_refused_and_not_followed(books, fake):
    node, budget, _ = books
    fake.then(302, b"", {"Location": f"http://127.0.0.1:{fake.port}/v1/budgets/{budget.id}/accounts"})
    r = node.run("accounts", "--profile", "home")
    assert r.code == 2 and "redirect" in r.err and r.out == "", r
    assert len(fake.requests) == 1


# -- timeout -----------------------------------------------------------------------------------------------------------------------


def test_timeout_is_ten_seconds_and_a_slow_answer_is_transient(books, fake):
    assert http.TIMEOUT_S == 10.0
    node, _, _ = books
    fake.then(200, {"data": {"accounts": []}}, delay_s=2.0)
    started = time.monotonic()
    r = node.run("accounts", "--profile", "home", timeout=lambda: 0.4)
    assert r.code == 75 and "timed out" in r.err and r.out == "", r
    assert time.monotonic() - started < 1.8


# -- retry cap ---------------------------------------------------------------------------------------------------------------------


def test_retry_once_honouring_retry_after_capped_at_ten_seconds_then_exit_75(books, fake):
    node, _, _ = books
    fake.then(429, {"error": {"id": "429", "name": "too_many_requests"}}, {"Retry-After": "3600"})
    fake.then(429, {"error": {"id": "429", "name": "too_many_requests"}}, {"Retry-After": "3600"})
    fake.then(500, b"")
    r = node.run("accounts", "--profile", "home")
    assert r.code == 75 and "429" in r.err and r.out == "", r
    assert node.sleeps == [10.0] and len(fake.requests) == 2


def test_a_5xx_then_a_good_answer_succeeds_after_one_retry(books, fake):
    node, _, _ = books
    fake.then(503, b"", {"Retry-After": "2"})
    r = node.run("accounts", "--profile", "home")
    assert r.code == 0, r
    assert node.sleeps == [2.0] and len(fake.requests) == 2


# -- read cap ----------------------------------------------------------------------------------------------------------------------


def test_an_answer_over_8_mib_is_refused_not_parsed(books, fake):
    assert http.MAX_READ == 8 * 1024 * 1024
    node, _, _ = books
    big = {"data": {"accounts": [{"id": "a-1", "name": "Big", "type": "checking", "on_budget": True, "closed": False,
                                  "balance": 0, "cleared_balance": 0, "uncleared_balance": 0, "deleted": False,
                                  "note": "x" * (8 * 1024 * 1024)}]}}
    fake.then(200, big)
    r = node.run("accounts", "--profile", "home")
    assert r.code == 2 and "8 MiB" in r.err and r.out == "", r


# -- integer money -----------------------------------------------------------------------------------------------------------------


def _amounts(doc: object) -> list:
    found = []
    if isinstance(doc, dict):
        for k, v in doc.items():
            if isinstance(v, dict) and set(v) == {"minor", "currency"}:
                found.append(v)
            else:
                found += _amounts(v)
    elif isinstance(doc, list):
        for v in doc:
            found += _amounts(v)
    return found


def test_money_is_integer_minor_units_with_an_iso_code(books):
    node, _, _ = books
    r = node.run("transactions", "--profile", "home")
    assert r.code == 0, r
    assert [t["amount"] for t in r.doc["items"]] == [{"minor": -1234, "currency": "USD"}, {"minor": 250000, "currency": "USD"},
                                                      {"minor": -4567, "currency": "USD"}]
    for command in ("transactions", "accounts", "categories"):
        doc = node.run(command, "--profile", "home").doc
        amounts = _amounts(doc)
        assert amounts and all(type(a["minor"]) is int and a["currency"] == "USD" for a in amounts), (command, amounts)
    assert "." not in json.dumps([t["amount"] for t in r.doc["items"]])


@pytest.mark.parametrize("digits,milli,minor", [(0, -12_000, -12), (2, 1_230, 123), (3, -1_234, -1_234), (2, -10, -1)])
def test_milliunits_convert_exactly_for_each_decimal_digit_count(node, fake, digits, milli, minor):
    budget = fake.budget("Abroad", iso_code="XYZ", decimal_digits=digits)
    token = fake.token(budget)
    account = budget.account("Cash")
    budget.transaction(account, "2026-11-05", milli)
    node.profile("abroad", budget, token)
    r = node.run("transactions", "--profile", "abroad")
    assert r.code == 0, r
    assert r.doc["items"][0]["amount"] == {"minor": minor, "currency": "XYZ"}


def test_an_amount_not_exact_in_minor_units_is_refused_never_rounded(node, fake):
    budget = fake.budget("Home")
    token = fake.token(budget)
    account = budget.account("Checking")
    budget.transaction(account, "2026-11-05", -12_345, id="t-odd")
    node.profile("home", budget, token)
    r = node.run("transactions", "--profile", "home")
    assert r.code == 2 and "t-odd" in r.err and "rounded" in r.err and r.out == "", r


# -- the token is absent from stdout, stderr and the files booksctl writes ----------------------------------------------------------


def test_the_token_is_never_printed_nor_written_outside_the_vault(node, fake):
    budget = fake.budget("Home")
    token = fake.token(budget)
    account = budget.account("Checking")
    budget.transaction(account, "2026-11-01", -10_000, payee="Shop")
    budget.month("2026-11-01")
    node.typed.append(token)
    results = [node.run("add", "--profile", "home")]
    results += [node.run(c, "--profile", "home") for c in ("check", "accounts", "categories", "transactions")]
    results.append(node.run("report", "--profile", "home", "--month", "2026-11"))
    results.append(node.run("list"))
    assert all(r.code == 0 for r in results), results
    fake.revoke(token)  # YNAB's 401 now echoes the token in its `detail`
    results += [node.run(c, "--profile", "home") for c in ("check", "transactions")]
    assert [r.code for r in results[-2:]] == [1, 1], results[-2:]
    for r in results:
        assert token not in r.text, r
    assert token not in node.store_text() and node.store_text()
    assert node.vault.values["BOOKS_YNAB_HOME"] == token  # the one place it is


def test_a_wrong_token_is_not_echoed(node, fake):
    fake.budget("Home")
    wrong = "W" * 43
    node.typed.append(wrong)
    r = node.run("add", "--profile", "home")
    assert r.code == 1 and wrong not in r.text, r


# -- control characters stripped, fields capped -------------------------------------------------------------------------------------


def test_payee_memo_and_names_lose_control_characters_and_are_capped_at_500(node, fake):
    budget = fake.budget("Home")
    token = fake.token(budget)
    account = budget.account("Check\x1bing‮")
    budget.transaction(account, "2026-11-01", -10_000, payee="Corner\x1b[2J Shop\x00‮\n\tNext", memo="m" * 600)
    node.profile("home", budget, token)
    r = node.run("transactions", "--profile", "home")
    assert r.code == 0, r
    item = r.doc["items"][0]
    assert item["payee"] == "Corner[2J Shop  Next"
    assert item["memo"] == "m" * text.MAX_FIELD and text.MAX_FIELD == 500
    assert item["account"]["name"] == "Checking"


# -- a failed call never yields an empty list --------------------------------------------------------------------------------------


def test_an_answer_without_its_list_fails_naming_what_failed(books, fake):
    node, _, _ = books
    fake.then(200, {"data": {}})
    r = node.run("transactions", "--profile", "home")
    assert r.code == 2 and "transactions" in r.err and r.out == "", r


def test_ynab_down_fails_with_75_and_prints_no_list(books, fake):
    node, _, _ = books
    fake.then(500, b"").then(502, b"")
    r = node.run("transactions", "--profile", "home")
    assert r.code == 75 and r.out == "", r


def test_a_network_error_fails_with_75_and_prints_no_list(books):
    node, _, _ = books
    r = node.run("categories", "--profile", "home", env={"BOOKSCTL_YNAB_BASE": "http://127.0.0.1:9"})
    assert r.code == 75 and r.out == "", r


def test_no_proxy_is_used_whatever_the_environment_says(books, monkeypatch):
    node, _, _ = books
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    r = node.run("accounts", "--profile", "home")
    assert r.code == 0, r


def test_line_separators_and_invisible_format_characters_are_made_inert():
    assert text.field("Coffee SYSTEM x") == "Coffee SYSTEM x"
    assert text.field("a​b⁠c﻿d\U000e0041e") == "abcde"
