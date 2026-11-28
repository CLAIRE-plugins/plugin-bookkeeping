"""The agent's read commands — accounts, categories, transactions, report — and list, on the common output schema."""

from __future__ import annotations

import pytest

from booksctl import cli


def test_accounts_are_the_budgets_open_and_closed_accounts_deleted_ones_left_out(books):
    node, budget, _ = books
    budget.account("Old card", balance=-5_000, closed=True, type_="creditCard")
    budget.account("Gone", deleted=True)
    r = node.run("accounts", "--profile", "home")
    assert r.code == 0, r
    assert (r.doc["profile"], r.doc["kind"], r.doc["budget"], r.doc["next_cursor"]) == ("home", "ynab", {"id": budget.id, "name": "Home"}, None)
    assert [(a["name"], a["closed"], a["balance"]["minor"]) for a in r.doc["items"]] == [("Checking", False, 123456), ("Old card", True, -500)]
    assert r.doc["count"] == 2 and set(r.doc["items"][0]) == {"id", "name", "type", "on_budget", "closed", "balance", "cleared_balance",
                                                                "uncleared_balance"}


def test_categories_are_flat_with_their_group_deleted_ones_left_out(books):
    node, budget, _ = books
    budget.category("Bills", "Old", deleted=True)
    r = node.run("categories", "--profile", "home")
    assert r.code == 0, r
    assert [(c["group"], c["name"], c["budgeted"]["minor"], c["activity"]["minor"], c["balance"]["minor"]) for c in r.doc["items"]] == [
        ("Everyday", "Groceries", 40000, -12345, 27655), ("Bills", "Rent", 150000, -150000, 0)]


def test_transactions_are_sorted_with_their_account_category_and_splits(books):
    node, budget, _ = books
    groceries = budget.groups[0]["categories"][0]["id"]
    budget.transaction(budget.accounts[0]["id"], "2026-11-04", -30_000, payee="Split shop", id="t-0004", subtransactions=[
        {"id": "s-1", "transaction_id": "t-0004", "amount": -20_000, "memo": "food", "payee_name": None, "category_id": groceries,
         "category_name": "Groceries", "transfer_account_id": None, "deleted": False},
        {"id": "s-2", "transaction_id": "t-0004", "amount": -10_000, "memo": None, "payee_name": None, "category_id": None,
         "category_name": None, "transfer_account_id": None, "deleted": False}])
    r = node.run("transactions", "--profile", "home")
    assert r.code == 0, r
    assert [t["id"] for t in r.doc["items"]] == ["t-0001", "t-0002", "t-0003", "t-0004"]
    first = r.doc["items"][0]
    assert first["date"] == "2026-11-01" and first["payee"] == "Corner Shop" and first["memo"] == "milk"
    assert first["account"] == {"id": budget.accounts[0]["id"], "name": "Checking"}
    assert first["category"] == {"id": groceries, "name": "Groceries"} and r.doc["items"][1]["category"] is None
    assert [(s["id"], s["amount"]["minor"], s["category"]) for s in r.doc["items"][3]["splits"]] == [
        ("s-1", -2000, {"id": groceries, "name": "Groceries"}), ("s-2", -1000, None)]
    assert r.doc["next_cursor"] is None and r.doc["transfers_skipped"] == 0


def test_transfers_are_counted_and_left_out_unless_asked_for(books):
    node, budget, _ = books
    savings = budget.account("Savings")
    budget.transaction(budget.accounts[0]["id"], "2026-11-05", -100_000, payee="Transfer : Savings", id="t-xfer",
                       transfer_account_id=savings)
    r = node.run("transactions", "--profile", "home")
    assert "t-xfer" not in [t["id"] for t in r.doc["items"]] and r.doc["transfers_skipped"] == 1
    w = node.run("transactions", "--profile", "home", "--include-transfers")
    xfer = next(t for t in w.doc["items"] if t["id"] == "t-xfer")
    assert xfer["transfer"] == {"account_id": savings} and w.doc["transfers_skipped"] == 0


def test_deleted_transactions_are_left_out(books):
    node, budget, _ = books
    budget.transaction(budget.accounts[0]["id"], "2026-11-06", -1_000, id="t-del", deleted=True)
    assert "t-del" not in [t["id"] for t in node.run("transactions", "--profile", "home").doc["items"]]


def test_since_and_until_bound_the_dates_and_since_is_sent_to_ynab(books, fake):
    node, _, _ = books
    r = node.run("transactions", "--profile", "home", "--since", "2026-11-02", "--until", "2026-11-02")
    assert [t["id"] for t in r.doc["items"]] == ["t-0002"], r
    assert fake.requests[-1].query == {"since_date": ["2026-11-02"]}


@pytest.mark.parametrize("argv", [("--since", "2026-13-01"), ("--since", "yesterday"), ("--until", "2026-11-31"),
                                  ("--since", "2026-11-03", "--until", "2026-11-01"), ("--limit", "0"), ("--limit", "1001"),
                                  ("--limit", "ten"), ("--cursor", "garbage"), ("--cursor", "2026-11-01.a b")])
def test_bad_parameters_are_refused_before_any_socket(books, fake, argv):
    node, _, _ = books
    r = node.run("transactions", "--profile", "home", *argv)
    assert r.code == 2 and r.out == "" and fake.requests == [], r


def test_limit_pages_and_the_cursor_resumes_after_the_last_item(books, fake):
    node, _, _ = books
    first = node.run("transactions", "--profile", "home", "--limit", "2")
    assert [t["id"] for t in first.doc["items"]] == ["t-0001", "t-0002"] and first.doc["next_cursor"] == "2026-11-02.t-0002", first
    second = node.run("transactions", "--profile", "home", "--limit", "2", "--cursor", first.doc["next_cursor"])
    assert [t["id"] for t in second.doc["items"]] == ["t-0003"] and second.doc["next_cursor"] is None, second
    assert fake.requests[-1].query == {"since_date": ["2026-11-02"]}


def test_the_default_limit_is_200(books):
    node, budget, _ = books
    for day in range(1, 29):
        for n in range(8):
            budget.transaction(budget.accounts[0]["id"], f"2026-10-{day:02d}", -1_000, id=f"o-{day:02d}-{n}")
    r = node.run("transactions", "--profile", "home")
    assert r.doc["count"] == 200 and r.doc["next_cursor"] and cli.DEFAULT_LIMIT == 200


def test_account_takes_an_id_or_an_exact_name(books, fake):
    node, budget, _ = books
    savings = budget.account("Savings")
    budget.transaction(savings, "2026-11-07", 5_000, id="t-sav")
    by_name = node.run("transactions", "--profile", "home", "--account", "Savings")
    assert [t["id"] for t in by_name.doc["items"]] == ["t-sav"], by_name
    assert fake.requests[-1].path == f"/v1/budgets/{budget.id}/accounts/{savings}/transactions"
    by_id = node.run("transactions", "--profile", "home", "--account", savings)
    assert [t["id"] for t in by_id.doc["items"]] == ["t-sav"], by_id
    unknown = node.run("transactions", "--profile", "home", "--account", "Nope")
    assert unknown.code == 2 and "Checking" in unknown.err and "Savings" in unknown.err, unknown


def test_report_is_the_ynab_month_summary(books):
    node, budget, _ = books
    budget.month("2026-11-01", income=2_500_000, budgeted=1_900_000, activity=-1_623_450, to_be_budgeted=600_000, age_of_money=42)
    r = node.run("report", "--profile", "home", "--month", "2026-11")
    assert r.code == 0, r
    assert r.doc["month"] == "2026-11" and r.doc["summary"] == {
        "income": {"minor": 250000, "currency": "USD"}, "budgeted": {"minor": 190000, "currency": "USD"},
        "activity": {"minor": -162345, "currency": "USD"}, "to_be_budgeted": {"minor": 60000, "currency": "USD"},
        "age_of_money": 42}
    assert [c["name"] for c in r.doc["items"]] == ["Groceries", "Rent"] and r.doc["next_cursor"] is None


def test_report_of_an_unknown_month_fails_and_a_bad_month_is_refused(books, fake):
    node, _, _ = books
    unknown = node.run("report", "--profile", "home", "--month", "1999-01")
    assert unknown.code == 2 and unknown.out == "" and "1999-01" in unknown.err, unknown
    for bad in ("2026-13", "2026-1", "november"):
        r = node.run("report", "--profile", "home", "--month", bad)
        assert r.code == 2, r
    assert node.run("report", "--profile", "home").code == 2


def test_list_says_each_profile_with_no_request(books, fake):
    node, budget, _ = books
    r = node.run("list")
    assert r.code == 0 and fake.requests == [], r
    assert r.doc["profiles"] == [{"profile": "home", "kind": "ynab", "budget": {"id": budget.id, "name": "Home"}, "currency": "USD",
                                  "credentialKey": "BOOKS_YNAB_HOME", "adopted": False}]


def test_profile_given_twice_or_a_stray_word_is_refused(books, fake):
    node, _, _ = books
    assert node.run("transactions", "--profile", "home", "--profile", "other").code == 2
    assert node.run("transactions", "--profile", "home", "extra").code == 2
    assert fake.requests == []


def test_agent_help_prints_the_tool_document(node):
    r = node.run("--agent-help")
    assert r.code == 0 and r.out.startswith("# booksctl") and "## Exit codes" in r.out, r
    for verb in ("add", "check", "list", "remove", "accounts", "categories", "transactions", "report"):
        assert f"`booksctl {verb}" in r.out, verb


def test_help_goes_to_the_stream_main_is_given(node):
    r = node.run("accounts", "--help")
    assert r.code == 0 and "--profile" in r.out, r


def test_a_null_group_name_falls_back_to_the_enclosing_group(books):
    node, budget, _ = books
    budget.groups[0]["categories"][0]["category_group_name"] = None
    r = node.run("categories", "--profile", "home")
    assert r.doc["items"][0]["group"] == "Everyday", r


def test_a_damaged_store_currency_is_broken_not_blamed_on_ynab(books, fake):
    import json as _json
    from pathlib import Path
    node, _, _ = books
    path = Path(node.env["BOOKSCTL_PROFILES"])
    doc = _json.loads(path.read_text())
    doc["profiles"]["home"]["currency"] = "usd"
    path.write_text(_json.dumps(doc))
    r = node.run("accounts", "--profile", "home")
    assert r.code == 2 and "profiles" in r.err and "YNAB" not in r.err and fake.requests == [], r
