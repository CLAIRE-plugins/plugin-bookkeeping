"""The `quickbooks` profile kind (#2), against the loopback fake of Intuit: its setup scenarios, the refresh under its lock, the read
commands on #1's output schema, and the bounds. `test_mutants.py` replays the ones marked there against a copy with that rule removed."""

from __future__ import annotations

import json
import threading
import time

import pytest

from booksctl import http, quickbooks, store
from booksctl.errors import Broken, UsageError

ACME_KEY = "BOOKS_QB_ACME"


def typed(credential: dict) -> str:
    return json.dumps(credential)


# -- setup scenarios ---------------------------------------------------------------------------------------------------------------


def test_nothing_exists_check_needs_setup_and_add_stores_the_credential_with_its_newest_refresh_token(qnode, intuit):
    assert qnode.run("check", "--profile", "acme").code == 1
    company = intuit.company("Acme LLC", currency="EUR")
    credential = intuit.credential(company)
    qnode.typed.append(typed(credential))
    r = qnode.run("add", "--profile", "acme", "--kind", "quickbooks")
    assert r.code == 0, r
    assert (r.doc["kind"], r.doc["budget"], r.doc["currency"], r.doc["credentialKey"], r.doc["adopted"], r.doc["vault"]) == (
        "quickbooks", {"id": company.realm, "name": "Acme LLC"}, "EUR", ACME_KEY, False, "stored")
    stored = qnode.credential(ACME_KEY)
    assert set(stored) == {"realm_id", "client_id", "client_secret", "refresh_token"}
    assert stored["refresh_token"] in intuit.live and stored["refresh_token"] != credential["refresh_token"]
    record = store.load(qnode.env)["acme"]
    assert (record.kind, record.budget_id, record.sandbox) == ("quickbooks", company.realm, False)
    assert qnode.claire == [("create", "acme")]
    assert qnode.run("check", "--profile", "acme").code == 0
    again = qnode.run("add", "--profile", "acme", "--kind", "quickbooks")
    assert again.code == 0 and again.doc["already"] is True and qnode.asked == 1, again


def test_a_typed_value_that_is_no_credential_is_refused_before_any_socket_and_not_repeated(qnode, intuit):
    qnode.typed.append('{"realm_id": "1", "client_id": "x", "client_secret": "hunter2-secret"}')
    r = qnode.run("add", "--profile", "acme", "--kind", "quickbooks")
    assert r.code == 2 and "hunter2" not in r.text and "realm_id, client_id, client_secret, refresh_token" in r.err, r
    qnode.typed.append("not json at all; rm -rf /")
    r = qnode.run("add", "--profile", "acme", "--kind", "quickbooks")
    assert r.code == 2 and "rm -rf" not in r.text, r
    assert intuit.requests == [] and qnode.vault.writes == [] and store.load(qnode.env) == {}


def test_an_adopted_key_is_kept_on_remove_and_the_refresh_token_is_revoked_at_intuit(qnode, intuit):
    company = intuit.company("Acme LLC")
    qnode.vault.values["QB_CRED"] = typed(intuit.credential(company))
    r = qnode.run("add", "--profile", "acme", "--kind", "quickbooks", "--vault-key", "QB_CRED")
    assert r.code == 0 and (r.doc["credentialKey"], r.doc["adopted"], r.doc["vault"]) == ("QB_CRED", True, "adopted"), r
    assert qnode.asked == 0
    live = qnode.credential("QB_CRED")["refresh_token"]
    assert live in intuit.live  # the rotation was persisted into the adopted key, or it would be burned
    gone = qnode.run("remove", "--profile", "acme")
    assert gone.code == 0, gone
    assert gone.doc["vaultKey"]["outcome"] == "kept" and "QB_CRED" in qnode.vault.values and qnode.vault.drops == []
    assert gone.doc["intuit"]["outcome"] == "revoked" and intuit.revoked == [live] and live not in intuit.live
    assert store.load(qnode.env) == {}


def test_remove_drops_the_key_add_created_and_still_removes_when_intuit_is_down(acme, intuit):
    node, _, _ = acme
    intuit.then(503, b"").then(503, b"")
    r = node.run("remove", "--profile", "acme")
    assert r.code == 0, r
    assert r.doc["vaultKey"] == {"outcome": "removed", "key": ACME_KEY} and node.vault.values == {}
    assert r.doc["intuit"]["outcome"] == "not_revoked" and "Disconnect" in r.doc["intuit"]["detail"], r.doc


def test_a_refresh_token_revoked_check_exits_1_and_names_add_force(acme, intuit):
    node, company, _ = acme
    assert node.run("check", "--profile", "acme").code == 0
    intuit.revoke_all()
    r = node.run("check", "--profile", "acme")
    assert r.code == 1 and r.doc == {"profile": "acme", "readiness": "needs_setup"}, r
    assert "--profile acme --force" in r.err and "add" in r.err and "invalid_grant" in r.err, r
    fresh = intuit.credential(company)
    node.typed.append(typed(fresh))
    repaired = node.run("add", "--profile", "acme", "--kind", "quickbooks")
    assert repaired.code == 0 and node.asked == 1, repaired
    assert node.run("check", "--profile", "acme").code == 0


def test_a_second_company_is_a_second_profile_each_reading_its_own_realm(acme, intuit):
    node, first, _ = acme
    second = intuit.company("Beta Inc")
    second.account("Beta Bank", balance="10.00")
    node.typed.append(typed(intuit.credential(second)))
    r = node.run("add", "--profile", "beta", "--kind", "quickbooks")
    assert r.code == 0 and r.doc["budget"]["id"] == second.realm and r.doc["credentialKey"] == "BOOKS_QB_BETA", r
    a = node.run("accounts", "--profile", "acme")
    b = node.run("accounts", "--profile", "beta")
    assert [x["name"] for x in b.doc["items"]] == ["Beta Bank"] and "Beta Bank" not in [x["name"] for x in a.doc["items"]]
    assert {p["profile"]: (p["kind"], p["budget"]["id"]) for p in node.run("list").doc["profiles"]} == {
        "acme": ("quickbooks", first.realm), "beta": ("quickbooks", second.realm)}


def test_a_credential_for_another_realm_is_refused_before_any_call(acme, intuit):
    node, _, _ = acme
    other = intuit.company("Other Corp")
    node.vault.values[ACME_KEY] = typed(intuit.credential(other))
    intuit.requests.clear()
    r = node.run("check", "--profile", "acme")
    assert r.code == 1 and other.realm in r.err and "realm" in r.err and "--force" in r.err, r
    assert intuit.requests == []
    t = node.run("transactions", "--profile", "acme")
    assert t.code == 1 and t.out == "" and intuit.requests == [], t


def test_rotate_with_a_credential_for_another_realm_is_refused_and_nothing_stored(acme, intuit):
    node, _, credential = acme
    other = intuit.company("Other Corp")
    node.typed.append(typed(intuit.credential(other)))
    before = node.vault.values[ACME_KEY]
    r = node.run("add", "--profile", "acme", "--kind", "quickbooks", "--rotate")
    assert r.code == 2 and "realm" in r.err and other.realm in r.err, r
    assert node.vault.values[ACME_KEY] == before and intuit.requests == []


def test_intuit_down_check_exits_75_and_add_stores_nothing(acme, intuit):
    node, company, _ = acme
    intuit.token_status = 503
    r = node.run("check", "--profile", "acme")
    assert r.code == 75 and r.doc == {"profile": "acme", "readiness": "retry"}, r
    node.typed.append(typed(intuit.credential(intuit.company("New Co"))))
    new = node.run("add", "--profile", "newco", "--kind", "quickbooks")
    assert new.code == 75 and "newco" not in store.load(node.env) and "BOOKS_QB_NEWCO" not in node.vault.values, new
    resumed = node.run("add", "--profile", "acme", "--kind", "quickbooks")
    assert resumed.code == 75 and node.asked == 1, resumed  # a transient check never starts a setup (the one typing was newco's)


def test_sandbox_is_a_property_of_the_profile_and_only_of_a_quickbooks_one(qnode, intuit):
    company = intuit.company("Sandbox Co")
    qnode.typed.append(typed(intuit.credential(company)))
    r = qnode.run("add", "--profile", "sbx", "--kind", "quickbooks", "--sandbox")
    assert r.code == 0 and r.doc["sandbox"] is True and store.load(qnode.env)["sbx"].sandbox is True, r
    assert quickbooks.api_origin(True, {}) == "https://sandbox-quickbooks.api.intuit.com"
    assert quickbooks.api_origin(False, {}) == "https://quickbooks.api.intuit.com"
    assert qnode.run("add", "--profile", "home", "--sandbox").code == 2
    assert qnode.run("add", "--profile", "acme2", "--kind", "quickbooks", "--budget", "X").code == 2


# -- the refresh ---------------------------------------------------------------------------------------------------------------------


def test_two_concurrent_refreshes_persist_each_rotation_once_and_burn_no_token(acme, intuit):
    node, _, _ = acme
    intuit.token_delay_s = 0.4  # both calls are in their refresh at once
    results: list = [None, None]

    def call(i: int) -> None:
        results[i] = node.run("accounts", "--profile", "acme")

    threads = [threading.Thread(target=call, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [r.code for r in results] == [0, 0], results
    assert intuit.grants == 2 and node.vault.writes == [ACME_KEY, ACME_KEY]
    assert node.credential(ACME_KEY)["refresh_token"] in intuit.live and len(intuit.live) == 1


def test_the_access_token_is_kept_in_memory_and_refreshed_five_minutes_before_expiry(acme, intuit):
    node, _, _ = acme
    r = node.run("transactions", "--profile", "acme")
    assert r.code == 0 and intuit.grants == 1, r  # nine entity queries, one refresh
    assert "access_token" not in node.vault.values[ACME_KEY] and "eyJ" not in node.store_text()
    intuit.expires_in = quickbooks.REFRESH_MARGIN_S - 10  # inside the margin from the start: every request refreshes first
    grants, api = intuit.grants, len(intuit.api())
    r = node.run("transactions", "--profile", "acme")
    assert r.code == 0 and len(intuit.api()) - api == len(quickbooks.ENTITIES) and intuit.grants - grants == len(quickbooks.ENTITIES), r
    assert quickbooks.REFRESH_MARGIN_S == 300


def test_a_refresh_that_does_not_rotate_writes_nothing(acme, intuit):
    node, _, _ = acme
    intuit.rotate = False
    assert node.run("check", "--profile", "acme").code == 0
    assert node.vault.writes == []


# -- the read commands, on #1's schema ---------------------------------------------------------------------------------------------


def test_accounts_are_the_chart_of_accounts_inactive_ones_closed(acme, intuit):
    node, company, _ = acme
    company.account("Old card", type_="Credit Card", classification="Liability", balance="-50.00", active=False)
    r = node.run("accounts", "--profile", "acme")
    assert r.code == 0, r
    assert (r.doc["profile"], r.doc["kind"], r.doc["budget"], r.doc["next_cursor"]) == (
        "acme", "quickbooks", {"id": company.realm, "name": "Acme LLC"}, None)
    by = {a["name"]: a for a in r.doc["items"]}
    assert set(by) == {"Checking", "Sales", "Supplies", "Old card"}
    assert set(by["Checking"]) == {"id", "name", "type", "on_budget", "closed", "balance", "cleared_balance", "uncleared_balance"}
    assert (by["Checking"]["balance"], by["Checking"]["on_budget"], by["Checking"]["closed"]) == ({"minor": 123456, "currency": "USD"}, True, False)
    assert (by["Old card"]["closed"], by["Old card"]["balance"]["minor"], by["Sales"]["on_budget"]) == (True, -5000, False)
    assert [q for s in intuit.api() for q in s.query.get("query", [])] == [
        "SELECT * FROM Account WHERE Active IN (true, false) ORDERBY Id STARTPOSITION 1 MAXRESULTS 1000"]


def test_categories_are_the_income_and_expense_accounts(acme):
    node, _, _ = acme
    r = node.run("categories", "--profile", "acme")
    assert r.code == 0, r
    assert [(c["name"], c["group"], c["budgeted"], c["activity"], c["balance"]["minor"]) for c in r.doc["items"]] == [
        ("Sales", "Income", None, None, 500000), ("Supplies", "Expense", None, None, 32110)]


def test_transactions_cover_the_entity_set_on_the_common_schema(acme, intuit):
    node, company, _ = acme
    r = node.run("transactions", "--profile", "acme")
    assert r.code == 0, r
    queried = [q.split(" FROM ")[1].split(" ")[0] for s in intuit.api() for q in s.query.get("query", [])]
    assert queried == list(quickbooks.ENTITIES) == ["Purchase", "Bill", "BillPayment", "JournalEntry", "Invoice", "Payment",
                                                     "SalesReceipt", "Deposit", "Transfer"]
    assert all("STARTPOSITION 1 MAXRESULTS 1000" in q for s in intuit.api() for q in s.query.get("query", []))
    first, second = r.doc["items"]
    assert set(first) == {"id", "date", "amount", "payee", "memo", "account", "category", "cleared", "approved", "transfer", "splits"}
    assert (first["id"], first["date"], first["amount"], first["payee"], first["memo"]) == (
        "Purchase-1", "2026-11-01", {"minor": -1234, "currency": "USD"}, "Office Depot", "paper")
    assert first["account"]["name"] == "Checking" and first["category"]["name"] == "Supplies"
    assert (second["id"], second["amount"]["minor"], second["payee"], second["category"]) == (
        "SalesReceipt-1", 250000, "Client Co", {"id": "1", "name": "Services"})
    assert [s["amount"]["minor"] for s in second["splits"]] == [250000]  # the subtotal line is no split


def test_transactions_page_by_startposition_and_maxresults_1000(acme, intuit):
    node, company, _ = acme
    bank = company.accounts[0]["Id"]
    for n in range(1001):
        company.add("Deposit", {"TxnDate": "2026-10-01", "TotalAmt": 1.0, "DepositToAccountRef": company.ref(bank), "Line": []})
    r = node.run("transactions", "--profile", "acme", "--limit", "1000")
    assert r.code == 0 and r.doc["count"] == 1000 and r.doc["next_cursor"], r
    deposits = [q for s in intuit.api() for q in s.query.get("query", []) if "FROM Deposit" in q]
    assert [q.rsplit("STARTPOSITION ", 1)[1] for q in deposits] == ["1 MAXRESULTS 1000", "1001 MAXRESULTS 1000"]


def test_a_failed_entity_fails_the_whole_call_naming_the_entity(acme, intuit):
    node, _, _ = acme
    intuit.fail["Bill"] = 400
    r = node.run("transactions", "--profile", "acme")
    assert r.code == 2 and "Bill" in r.err and r.out == "", r


def test_dates_are_validated_before_any_query_is_built(acme, intuit):
    node, _, _ = acme
    for bad in ("2026-11-01' OR '1'='1", "2026-02-30", "yesterday"):
        with pytest.raises(UsageError):
            quickbooks.where(bad, None)
        with pytest.raises(UsageError):
            quickbooks.where(None, bad)
    assert quickbooks.where("2026-11-01", "2026-11-30") == "TxnDate >= '2026-11-01' AND TxnDate <= '2026-11-30'"
    assert quickbooks.where(None, None) == ""
    intuit.requests.clear()
    r = node.run("transactions", "--profile", "acme", "--since", "2026-11-01'")
    assert r.code == 2 and intuit.requests == [], r


def test_since_and_until_reach_the_query(acme, intuit):
    node, _, _ = acme
    r = node.run("transactions", "--profile", "acme", "--since", "2026-11-02", "--until", "2026-11-30")
    assert [t["id"] for t in r.doc["items"]] == ["SalesReceipt-1"], r
    assert all("WHERE TxnDate >= '2026-11-02' AND TxnDate <= '2026-11-30' ORDERBY Id STARTPOSITION" in q for s in intuit.api() for q in s.query["query"])


def test_transfers_are_counted_and_left_out_unless_asked_for(acme):
    node, company, _ = acme
    savings = company.account("Savings")
    company.add("Transfer", {"TxnDate": "2026-11-05", "Amount": 100.0, "FromAccountRef": company.ref(company.accounts[0]["Id"]),
                             "ToAccountRef": company.ref(savings)})
    r = node.run("transactions", "--profile", "acme")
    assert "Transfer-1" not in [t["id"] for t in r.doc["items"]] and r.doc["transfers_skipped"] == 1, r
    w = node.run("transactions", "--profile", "acme", "--include-transfers")
    xfer = next(t for t in w.doc["items"] if t["id"] == "Transfer-1")
    assert xfer["transfer"] == {"account_id": savings} and xfer["amount"]["minor"] == -10000


def test_an_amount_not_exact_in_minor_units_is_refused_never_rounded(acme):
    node, company, _ = acme
    company.entities["Purchase"][0]["TotalAmt"] = 12.345
    r = node.run("transactions", "--profile", "acme")
    assert r.code == 2 and "Purchase-1" in r.err and "rounded" in r.err and r.out == "", r


def pnl(currency: str = "USD") -> dict:
    def section(group: str, title: str, total: str, rows: list[tuple[str, str, str]]) -> dict:
        return {"type": "Section", "group": group, "Header": {"ColData": [{"value": title}, {"value": ""}]},
                "Rows": {"Row": [{"type": "Data", "ColData": [{"value": n, "id": i}, {"value": v}]} for n, i, v in rows]},
                "Summary": {"ColData": [{"value": f"Total {title}"}, {"value": total}]}}
    return {"Header": {"ReportName": "ProfitAndLoss", "StartPeriod": "2026-11-01", "EndPeriod": "2026-11-30", "Currency": currency},
            "Columns": {"Column": [{"ColTitle": "", "ColType": "Account"}, {"ColTitle": "Total", "ColType": "Money"}]},
            "Rows": {"Row": [section("Income", "Income", "2500.00", [("Sales", "2", "2500.00")]),
                             section("COGS", "Cost of Goods Sold", "100.00", [("Materials", "9", "100.00")]),
                             section("Expenses", "Expenses", "12.34", [("Supplies", "3", "12.34")]),
                             {"type": "Section", "group": "NetIncome", "Summary": {"ColData": [{"value": "Net Income"}, {"value": "2387.66"}]}}]}}


def test_report_is_profit_and_loss_for_the_month(acme, intuit):
    node, company, _ = acme
    company.pnl = pnl()
    r = node.run("report", "--profile", "acme", "--month", "2026-02")
    assert r.code == 0, r
    seen = [s for s in intuit.api() if s.path.endswith("/reports/ProfitAndLoss")][-1]
    assert (seen.query["start_date"], seen.query["end_date"]) == (["2026-02-01"], ["2026-02-28"])
    assert r.doc["month"] == "2026-02" and r.doc["summary"] == {
        "income": {"minor": 250000, "currency": "USD"}, "cost_of_goods_sold": {"minor": 10000, "currency": "USD"},
        "expenses": {"minor": 1234, "currency": "USD"}, "net_income": {"minor": 238766, "currency": "USD"}}
    assert [(i["name"], i["group"], i["amount"]["minor"]) for i in r.doc["items"]] == [
        ("Sales", "Income", 250000), ("Materials", "COGS", 10000), ("Supplies", "Expenses", 1234)]


def test_a_report_without_net_income_fails(acme):
    node, company, _ = acme
    company.pnl = {"Header": {"Currency": "USD"}, "Rows": {"Row": []}}
    r = node.run("report", "--profile", "acme", "--month", "2026-11")
    assert r.code == 2 and "Net" in r.err and r.out == "", r


# -- bounds ------------------------------------------------------------------------------------------------------------------------


def test_intuit_allow_list_accepts_its_four_hosts_over_https_only():
    for host in ("quickbooks.api.intuit.com", "sandbox-quickbooks.api.intuit.com", "oauth.platform.intuit.com", "developer.api.intuit.com"):
        assert quickbooks.checked_url(f"https://{host}/x", {}) == f"https://{host}/x"
    for url in ("http://quickbooks.api.intuit.com/x", "https://quickbooks.api.intuit.com.evil.example/x", "https://intuit.com/x",
                "https://user@oauth.platform.intuit.com/x", "https://quickbooks.api.intuit.com:8443/x", "https://api.ynab.com/v1/x"):
        with pytest.raises(UsageError):
            quickbooks.checked_url(url, {})


def test_intuit_allow_list_refuses_a_non_loopback_override_before_any_socket(acme, intuit):
    node, _, _ = acme
    r = node.run("accounts", "--profile", "acme", env={"BOOKSCTL_INTUIT_BASE": "http://192.0.2.1:9"}, timeout=lambda: 0.5)
    assert r.code == 2 and "loopback" in r.err and r.out == "", r
    assert intuit.requests == []


def test_intuit_redirect_is_refused_and_not_followed(acme, intuit):
    node, company, _ = acme
    intuit.then(302, b"", {"Location": f"http://127.0.0.1:{intuit.port}/oauth2/v1/tokens/bearer"})
    r = node.run("accounts", "--profile", "acme")
    assert r.code == 2 and "redirect" in r.err and r.out == "", r
    assert len(intuit.requests) == 1


def test_intuit_timeout_is_transient(acme, intuit):
    node, _, _ = acme
    intuit.then(200, {}, delay_s=2.0)
    started = time.monotonic()
    r = node.run("check", "--profile", "acme", timeout=lambda: 0.4)
    assert r.code == 75 and "timed out" in r.err, r
    assert time.monotonic() - started < 1.8


def test_intuit_retry_once_honouring_retry_after_capped_at_ten_seconds_then_exit_75(acme, intuit):
    node, _, _ = acme
    intuit.then(429, b"", {"Retry-After": "3600"}).then(429, b"", {"Retry-After": "3600"}).then(500, b"")
    r = node.run("check", "--profile", "acme")
    assert r.code == 75 and "429" in r.err and r.out.strip() == '{"profile": "acme", "readiness": "retry"}', r
    assert node.sleeps == [10.0] and len(intuit.requests) == 2


def test_intuit_an_answer_over_8_mib_is_refused_not_parsed(acme, intuit):
    node, _, _ = acme
    node.run("check", "--profile", "acme")
    intuit.then(200, {"access_token": "eyJ" + "x" * (8 * 1024 * 1024), "refresh_token": "RT1-x", "expires_in": 3600})
    r = node.run("accounts", "--profile", "acme")
    assert r.code == 2 and "8 MiB" in r.err and r.out == "", r


def test_intuit_page_cap(acme, intuit, monkeypatch):
    node, company, _ = acme
    monkeypatch.setattr(quickbooks, "MAX_PAGES", 1)
    bank = company.accounts[0]["Id"]
    for n in range(1000):
        company.add("Deposit", {"TxnDate": "2026-10-01", "TotalAmt": 1.0, "DepositToAccountRef": company.ref(bank), "Line": []})
    r = node.run("transactions", "--profile", "acme")
    assert r.code == 2 and "Deposit" in r.err and "page" in r.err and "--since" in r.err and r.out == "", r


def test_no_secret_of_the_credential_and_no_token_is_ever_printed(qnode, intuit):
    company = intuit.company("Acme LLC")
    company.account("Checking")
    company.pnl = pnl()
    credential = intuit.credential(company)
    qnode.typed.append(typed(credential))
    results = [qnode.run("add", "--profile", "acme", "--kind", "quickbooks")]
    results += [qnode.run(c, "--profile", "acme") for c in ("check", "accounts", "categories", "transactions")]
    results += [qnode.run("report", "--profile", "acme", "--month", "2026-11"), qnode.run("list")]
    assert all(r.code == 0 for r in results), results
    secrets = {credential["client_secret"], credential["refresh_token"], qnode.credential(ACME_KEY)["refresh_token"], *intuit.access}
    intuit.access.clear()  # the next API call answers 401 echoing the bearer in its Detail
    intuit.then(200, {"access_token": "eyJ-echoed-access", "refresh_token": qnode.credential(ACME_KEY)["refresh_token"], "expires_in": 3600})
    results.append(qnode.run("accounts", "--profile", "acme"))
    assert results[-1].code == 1 and "3200" in results[-1].err, results[-1]
    intuit.revoke_all()  # the token endpoint's error_description now echoes the refresh token
    results.append(qnode.run("check", "--profile", "acme"))
    assert results[-1].code == 1, results[-1]
    for r in results:
        for s in (*secrets, "eyJ-echoed-access"):
            assert s not in r.text, r
    for s in secrets:
        assert s not in qnode.store_text()


def test_http_bounds_are_the_same_numbers():
    assert (http.TIMEOUT_S, http.MAX_READ, http.MAX_RETRY_DELAY_S, quickbooks.MAX_RESULTS) == (10.0, 8 * 1024 * 1024, 10.0, 1000)


# -- the edges the pre-push review found -------------------------------------------------------------------------------------------


def test_remove_revokes_nothing_while_another_profile_names_the_same_credential(acme, intuit):
    node, company, _ = acme
    record = store.load(node.env)["acme"]
    store.put(node.env, "acme2", store.Record(ACME_KEY, False, company.realm, company.name, "USD", 2, kind=store.QB_KIND))
    r = node.run("remove", "--profile", "acme")
    assert r.code == 0 and r.doc["vaultKey"]["outcome"] == "kept", r
    assert r.doc["intuit"]["outcome"] == "not_revoked" and "acme2" in r.doc["intuit"]["detail"] and intuit.revoked == [], r.doc
    assert node.run("check", "--profile", "acme2").code == 0 and record.credential_key == ACME_KEY


def test_a_rotated_refresh_token_that_cannot_be_stored_needs_setup_and_names_the_repair(acme, intuit):
    node, _, _ = acme

    def refuse(key: str, value: str) -> None:
        raise Broken("`claire auth set` failed: nothing stored")

    r = node.run("check", "--profile", "acme", store_secret=refuse)
    assert r.code == 1 and r.doc == {"profile": "acme", "readiness": "needs_setup"}, r
    assert "not stored" in r.err and "add-quickbooks --profile acme --force" in r.err, r


def test_the_token_refresh_is_not_retried_after_a_5xx_it_may_have_rotated(acme, intuit):
    node, _, _ = acme
    intuit.then(502, b"")
    r = node.run("check", "--profile", "acme")
    assert r.code == 75 and len(intuit.token_requests()) == 1 and node.sleeps == [], r
    assert "twice" not in r.err, r


def test_a_bill_payments_account_is_the_one_that_paid_not_accounts_payable(acme):
    node, company, _ = acme
    bank = company.accounts[0]["Id"]
    ap = company.account("Accounts Payable", type_="Accounts Payable", classification="Liability")
    company.add("BillPayment", {"TxnDate": "2026-11-03", "TotalAmt": 40.0, "PayType": "Check", "APAccountRef": company.ref(ap),
                                "CheckPayment": {"BankAccountRef": company.ref(bank)}, "Line": []})
    r = node.run("transactions", "--profile", "acme", "--account", "Checking")
    paid = [i for i in r.doc["items"] if i["id"] == "BillPayment-1"]
    assert r.code == 0 and len(paid) == 1 and paid[0]["account"]["name"] == "Checking" and paid[0]["amount"]["minor"] == -4000, r


def test_a_company_intuit_no_longer_has_needs_setup_and_names_the_repair(acme, intuit):
    node, company, _ = acme
    intuit.gone.add(company.realm)
    r = node.run("check", "--profile", "acme")
    assert r.code == 1 and r.doc == {"profile": "acme", "readiness": "needs_setup"}, r
    assert "add-quickbooks --profile acme --force" in r.err, r


def test_pages_are_read_in_a_stable_order(acme, intuit):
    node, _, _ = acme
    assert node.run("transactions", "--profile", "acme").code == 0
    queries = [q for s in intuit.api() for q in s.query.get("query", [])]
    assert queries and all(" ORDERBY Id STARTPOSITION " in q for q in queries), queries


def test_a_discount_line_is_a_negative_split(acme):
    node, company, _ = acme
    bank = company.accounts[0]["Id"]
    company.add("SalesReceipt", {"TxnDate": "2026-11-04", "TotalAmt": 90.0, "DepositToAccountRef": company.ref(bank),
                                 "Line": [{"Id": "1", "Amount": 100.0, "DetailType": "SalesItemLineDetail",
                                           "SalesItemLineDetail": {"ItemRef": {"value": "1", "name": "Services"}}},
                                          {"Id": "2", "Amount": 10.0, "DetailType": "DiscountLineDetail",
                                           "DiscountLineDetail": {"PercentBased": False}}]})
    r = node.run("transactions", "--profile", "acme")
    item = next(i for i in r.doc["items"] if i["id"] == "SalesReceipt-2")
    assert [s["amount"]["minor"] for s in item["splits"]] == [10000, -1000] and item["amount"]["minor"] == 9000, item


def test_a_record_whose_kind_is_not_a_string_is_refused_not_a_crash(acme):
    node, _, _ = acme
    path = node.env["BOOKSCTL_PROFILES"]
    doc = json.loads(open(path).read())
    doc["profiles"]["acme"]["kind"] = ["quickbooks"]
    open(path, "w").write(json.dumps(doc))
    r = node.run("check", "--profile", "acme")
    assert r.code == 2 and "not a bookkeeping profile record" in r.err, r


# -- the edges the gatekeeper's first round found ----------------------------------------------------------------------------------


def test_a_failed_claire_record_names_the_add_command_of_the_profiles_own_kind(qnode, intuit):
    company = intuit.company("Acme LLC")
    qnode.typed.append(typed(intuit.credential(company)))

    def broken(action: str, name: str) -> str:
        raise OSError("Claire's store is read-only")

    r = qnode.run("add", "--profile", "acme", "--kind", "quickbooks", claire_record=broken)
    assert r.code == 0 and r.doc["claire"]["outcome"] == "failed", r
    assert "`claire books:add-quickbooks --profile acme`" in r.doc["claire"]["detail"], r.doc["claire"]
    assert store.claire_record("create", "home", {"claire_record": broken})["detail"].endswith("`claire books:add --profile home`")


def test_a_transfer_into_the_account_is_listed_for_it(acme):
    node, company, _ = acme
    savings = company.account("Savings")
    company.add("Transfer", {"TxnDate": "2026-11-05", "Amount": 100.0, "FromAccountRef": company.ref(company.accounts[0]["Id"]),
                             "ToAccountRef": company.ref(savings)})
    into = node.run("transactions", "--profile", "acme", "--account", "Savings", "--include-transfers")
    assert into.code == 0 and [t["id"] for t in into.doc["items"]] == ["Transfer-1"], into
    out = node.run("transactions", "--profile", "acme", "--account", "Checking", "--include-transfers")
    assert "Transfer-1" in [t["id"] for t in out.doc["items"]], out
