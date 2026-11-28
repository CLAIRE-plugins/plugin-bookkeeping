"""The setup scenarios of the `ynab` kind (the issue's acceptance): nothing exists; a key already in the vault (adopted, kept on
remove); a token revoked at YNAB; a second profile; a wrong token refused before storing; YNAB down. And `add`'s and `remove`'s
other rules."""

from __future__ import annotations

from booksctl import store


def test_nothing_exists_check_says_needs_setup_and_names_add(node, fake):
    r = node.run("check", "--profile", "home")
    assert r.code == 1 and "booksctl add --profile home" in r.err and r.doc == {"profile": "home", "readiness": "needs_setup"}, r
    assert node.run("list").doc["profiles"] == []
    t = node.run("transactions", "--profile", "home")
    assert t.code == 1 and t.out == "", t
    assert fake.requests == []


def test_add_types_the_token_checks_it_then_stores_it_and_the_profile(node, fake):
    budget = fake.budget("Home")
    token = fake.token(budget)
    node.typed.append(token)
    r = node.run("add", "--profile", "home")
    assert r.code == 0, r
    assert r.doc["budget"] == {"id": budget.id, "name": "Home"} and r.doc["currency"] == "USD"
    assert (r.doc["credentialKey"], r.doc["adopted"], r.doc["vault"]) == ("BOOKS_YNAB_HOME", False, "stored")
    assert node.vault.values == {"BOOKS_YNAB_HOME": token} and node.claire == [("create", "home")]
    assert [s.path for s in fake.requests] == ["/v1/budgets"]
    assert fake.requests[0].headers["Authorization"] == f"Bearer {token}"
    assert node.run("check", "--profile", "home").code == 0
    again = node.run("add", "--profile", "home")
    assert again.code == 0 and again.doc["already"] is True and node.asked == 1, again


def test_add_without_a_terminal_refuses_and_reads_no_stdin(node, fake):
    fake.budget("Home")
    r = node.run("add", "--profile", "home", isatty=lambda: False)
    assert r.code == 2 and "terminal" in r.err and "--vault-key" in r.err, r
    assert node.vault.writes == [] and fake.requests == []


def test_a_typed_value_that_is_no_token_is_refused_before_any_socket(node, fake):
    node.typed.append("not a token\n; rm -rf /")
    r = node.run("add", "--profile", "home")
    assert r.code == 2 and "not repeated" in r.err and "rm -rf" not in r.text, r
    assert fake.requests == [] and node.vault.writes == []


def test_a_key_already_in_the_vault_is_adopted_and_kept_on_remove(node, fake):
    budget = fake.budget("Home")
    node.vault.values["YNAB_PAT"] = fake.token(budget)
    r = node.run("add", "--profile", "home", "--vault-key", "YNAB_PAT")
    assert r.code == 0, r
    assert (r.doc["credentialKey"], r.doc["adopted"], r.doc["vault"]) == ("YNAB_PAT", True, "adopted")
    assert node.vault.writes == [] and node.asked == 0
    gone = node.run("remove", "--profile", "home")
    assert gone.code == 0, gone
    assert gone.doc["vaultKey"]["outcome"] == "kept" and node.vault.drops == [] and "YNAB_PAT" in node.vault.values
    assert gone.doc["record"] == "removed" and store.load(node.env) == {}


def test_adopting_a_key_the_vault_does_not_hold_stores_nothing(node, fake):
    r = node.run("add", "--profile", "home", "--vault-key", "YNAB_PAT")
    assert r.code == 1 and "YNAB_PAT" in r.err and store.load(node.env) == {} and fake.requests == [], r


def test_a_token_revoked_at_ynab_check_exits_1_and_names_add_force(node, fake):
    budget = fake.budget("Home")
    token = fake.token(budget)
    node.profile("home", budget, token)
    assert node.run("check", "--profile", "home").code == 0
    fake.revoke(token)
    r = node.run("check", "--profile", "home")
    assert r.code == 1 and "claire books:add --profile home --force" in r.err and r.doc["readiness"] == "needs_setup", r
    fresh = fake.token(budget)
    node.typed.append(fresh)
    repaired = node.run("add", "--profile", "home")
    assert repaired.code == 0 and node.vault.values["BOOKS_YNAB_HOME"] == fresh, repaired
    assert node.run("check", "--profile", "home").code == 0


def test_add_on_a_revoked_profile_resumes_by_asking_again(node, fake):
    budget = fake.budget("Home")
    token = fake.token(budget)
    node.profile("home", budget, token)
    fake.revoke(token)
    node.typed.append(fake.token(budget))
    r = node.run("add", "--profile", "home")
    assert r.code == 0 and node.asked == 1 and r.doc["already"] is False, r


def test_a_budget_that_is_gone_check_exits_1(node, fake):
    budget = fake.budget("Home")
    token = fake.token(budget)
    node.profile("home", budget, token)
    fake.tokens[token] = set()
    r = node.run("check", "--profile", "home")
    assert r.code == 1 and "--budget" in r.err and "--force" in r.err, r
    other = fake.budget("Other")
    fake.tokens[token] = {other.id}
    repinned = node.run("add", "--profile", "home", "--budget", "Other")
    assert repinned.code == 0 and repinned.doc["budget"]["id"] == other.id and repinned.doc["vault"] == "kept", repinned
    assert node.asked == 0 and node.vault.writes == [] and node.run("check", "--profile", "home").code == 0


def test_rotate_types_the_token_again_even_when_it_answers(node, fake):
    budget = fake.budget("Home")
    node.profile("home", budget, fake.token(budget))
    fresh = fake.token(budget)
    node.typed.append(fresh)
    r = node.run("add", "--profile", "home", "--rotate")
    assert r.code == 0 and node.asked == 1 and node.vault.values["BOOKS_YNAB_HOME"] == fresh, r


def test_several_budgets_without_budget_refuses_listing_names_and_ids(node, fake):
    home, office = fake.budget("Home"), fake.budget("Office")
    node.typed.append(fake.token(home, office))
    r = node.run("add", "--profile", "home")
    assert r.code == 2 and "Home" in r.err and "Office" in r.err and home.id in r.err and office.id in r.err, r
    assert node.vault.writes == [] and store.load(node.env) == {}


def test_a_second_profile_on_a_second_budget_adopts_the_first_ones_key(node, fake):
    home, office = fake.budget("Home"), fake.budget("Office")
    token = fake.token(home, office)
    node.typed.append(token)
    first = node.run("add", "--profile", "home", "--budget", "Home")
    assert first.code == 0 and first.doc["budget"]["id"] == home.id, first
    second = node.run("add", "--profile", "office", "--budget", office.id, "--vault-key", "BOOKS_YNAB_HOME")
    assert second.code == 0 and second.doc["budget"]["id"] == office.id and second.doc["adopted"] is True, second
    assert node.vault.writes == ["BOOKS_YNAB_HOME"]
    assert {p["profile"]: p["budget"]["name"] for p in node.run("list").doc["profiles"]} == {"home": "Home", "office": "Office"}
    removed_home = node.run("remove", "--profile", "home")
    assert removed_home.doc["vaultKey"]["outcome"] == "kept" and "another profile" in removed_home.doc["vaultKey"]["detail"]
    assert node.run("check", "--profile", "office").code == 0
    removed_office = node.run("remove", "--profile", "office")
    assert removed_office.doc["vaultKey"]["outcome"] == "kept" and node.vault.drops == []


def test_remove_drops_the_key_add_created_and_says_ynab_cannot_revoke(node, fake):
    budget = fake.budget("Home")
    node.typed.append(fake.token(budget))
    assert node.run("add", "--profile", "home").code == 0
    node.registry = {"agents": {"bookkeeper": {"tools": [{"plugin": "bookkeeping", "profile": "home"}]}}}
    r = node.run("remove", "--profile", "home")
    assert r.code == 0, r
    assert r.doc["vaultKey"] == {"outcome": "removed", "key": "BOOKS_YNAB_HOME"} and node.vault.values == {}
    assert "app.ynab.com/settings/developer" in r.doc["ynab"] and "no API" in r.doc["ynab"]
    assert r.doc["agents"]["names"] == ["bookkeeper"] and node.claire[-1] == ("remove", "home")
    again = node.run("remove", "--profile", "home")
    assert again.code == 0 and again.doc["record"] == "already", again


def test_a_wrong_token_is_refused_before_anything_is_stored(node, fake):
    fake.budget("Home")
    node.typed.append("W" * 43)
    r = node.run("add", "--profile", "home")
    assert r.code == 1 and "nothing stored" in r.err, r
    assert node.vault.writes == [] and store.load(node.env) == {} and node.claire == []


def test_ynab_down_check_exits_75_and_add_stores_nothing(node, fake):
    budget = fake.budget("Home")
    token = fake.token(budget)
    node.profile("home", budget, token)
    fake.then(503, b"").then(503, b"")
    r = node.run("check", "--profile", "home")
    assert r.code == 75 and r.doc == {"profile": "home", "readiness": "retry"}, r
    fake.then(503, b"").then(503, b"")
    resumed = node.run("add", "--profile", "home")
    assert resumed.code == 75 and node.asked == 0, resumed  # a transient check never starts a setup
    node.typed.append(token)
    fake.then(500, b"").then(500, b"")
    new = node.run("add", "--profile", "other")
    assert new.code == 75 and "nothing stored" in new.err and "other" not in store.load(node.env), new


def test_a_profile_name_that_is_a_prefix_of_another_is_refused(node, fake):
    budget = fake.budget("Home")
    node.profile("home", budget, fake.token(budget))
    r = node.run("add", "--profile", "home-two", "--vault-key", "BOOKS_YNAB_HOME")
    assert r.code == 2 and "prefix" in r.err, r


def test_a_profile_whose_key_another_adopted_is_still_repaired(node, fake):
    home, office = fake.budget("Home"), fake.budget("Office")
    token = fake.token(home, office)
    node.typed.append(token)
    assert node.run("add", "--profile", "home", "--budget", "Home").code == 0
    assert node.run("add", "--profile", "office", "--budget", "Office", "--vault-key", "BOOKS_YNAB_HOME").code == 0
    fake.revoke(token)
    fresh = fake.token(home, office)
    node.typed.append(fresh)
    r = node.run("add", "--profile", "home")
    assert r.code == 0 and node.vault.values["BOOKS_YNAB_HOME"] == fresh, r
    assert node.run("check", "--profile", "office").code == 0


def test_re_adopting_its_own_created_key_keeps_it_created(node, fake):
    budget = fake.budget("Home")
    node.typed.append(fake.token(budget))
    assert node.run("add", "--profile", "home").code == 0
    r = node.run("add", "--profile", "home", "--vault-key", "BOOKS_YNAB_HOME")
    assert r.code == 0 and r.doc["adopted"] is False, r
    assert node.run("remove", "--profile", "home").doc["vaultKey"]["outcome"] == "removed"


def test_remove_without_claire_on_path_reports_the_key_left_behind(node, fake, monkeypatch):
    budget = fake.budget("Home")
    node.profile("home", budget, fake.token(budget))
    monkeypatch.setenv("PATH", "/nonexistent")
    from booksctl import vault
    r = node.run("remove", "--profile", "home", drop_secret=vault.drop)
    assert r.code == 0 and r.doc["vaultKey"]["outcome"] == "failed", r
    assert "claire auth remove BOOKS_YNAB_HOME" in r.doc["vaultKey"]["detail"]


def test_a_malformed_currency_format_is_refused_with_readiness_not_a_crash(node, fake):
    budget = fake.budget("Home")
    node.profile("home", budget, fake.token(budget))
    fake.then(200, {"data": {"settings": {"currency_format": {}}}})
    r = node.run("check", "--profile", "home")
    assert r.code == 2 and r.doc == {"profile": "home", "readiness": "error"}, r
