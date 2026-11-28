"""On a fresh process (`python -m booksctl`, as `uv run booksctl` starts it): booksctl resolves its key itself through
`claire_core.secrets` (a stand-in on PYTHONPATH here), reads from the loopback fake, and the token is in no argv (`ps` scanned while
it runs, with a control that a planted argv word is seen), no environment, no stdout and no stderr."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from booksctl import store

STUB = '''
import json, os
class Secret:
    def __init__(self, name, value):
        self.name, self._v = name, value
    def __repr__(self):
        return f"Secret(name={self.name!r}, value=****)"
    def reveal(self):
        return self._v
class SecretNotFound(LookupError):
    pass
def resolve_secret(name, *, scope=None):
    with open(os.environ["STUB_VAULT"]) as f:
        values = json.load(f)
    if name not in values:
        raise SecretNotFound(f"no value for {name} in the vault")
    return Secret(name, values[name])
'''


def _scan(needle: str, marker: str, stop: threading.Event, seen: dict) -> None:
    while not stop.is_set():
        out = subprocess.run(["ps", "-axwwo", "args"], capture_output=True, text=True).stdout
        for line in out.splitlines():
            if marker in line and "ps -axwwo" not in line:
                seen["running"] = True
            if needle in line and "ps -axwwo" not in line:
                seen["leak"] = True
        time.sleep(0.05)


def _env(tmp_path: Path, fake, values: dict) -> dict:
    pkg = tmp_path / "stub" / "claire_core"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "secrets.py").write_text(STUB)
    vault = tmp_path / "vault.json"
    vault.write_text(json.dumps(values))
    src = str(Path(__file__).parents[1] / "src")
    return {"PYTHONPATH": os.pathsep.join([str(tmp_path / "stub"), src]), "STUB_VAULT": str(vault), "PATH": os.environ.get("PATH", ""),
            "BOOKSCTL_PROFILES": str(tmp_path / "profiles.json"), **fake.env()}


def _books(fake):
    budget = fake.budget("Home")
    token = fake.token(budget)
    checking = budget.account("Checking", balance=1_000_000)
    food = budget.category("Everyday", "Groceries", budgeted=400_000, activity=-12_340, balance=387_660)
    budget.transaction(checking, "2026-11-01", -12_340, payee="Corner Shop", memo="milk", category_id=food, id="t-0001")
    budget.transaction(checking, "2026-11-02", 2_500_000, payee="Employer", id="t-0002")
    budget.month("2026-11-01", income=2_500_000, budgeted=400_000, activity=-12_340, to_be_budgeted=2_100_000, age_of_money=12)
    return budget, token


def _run(env: dict, needle: str, *argv: str) -> tuple[subprocess.CompletedProcess, dict]:
    stop, seen = threading.Event(), {}
    scanner = threading.Thread(target=_scan, args=(needle, f"-m booksctl {argv[0]}", stop, seen))
    scanner.start()
    try:
        proc = subprocess.run([sys.executable, "-m", "booksctl", *argv], env=env, capture_output=True, text=True, timeout=60)
    finally:
        stop.set()
        scanner.join()
    return proc, seen


def _slow(fake, budget, path_suffix: str) -> None:
    """Script the command's one request to answer as the fake would, 0.6 s late."""

    status, doc = fake._serve(f"/v1/budgets/{budget.id}/{path_suffix}", {}, f"Bearer {next(iter(fake.tokens))}")
    fake.then(status, doc, delay_s=0.6)


def test_fresh_process_transactions_and_report_read_the_fake_and_leak_the_token_nowhere(tmp_path, fake):
    budget, token = _books(fake)
    env = _env(tmp_path, fake, {"BOOKS_YNAB_HOME": token})
    store.put(env, "home", store.Record("BOOKS_YNAB_HOME", False, budget.id, "Home", "USD", 2))
    assert token not in json.dumps(env)
    _slow(fake, budget, "transactions")
    proc, seen = _run(env, token, "transactions", "--profile", "home")
    assert proc.returncode == 0, proc.stderr
    doc = json.loads(proc.stdout)
    assert [(t["id"], t["amount"]) for t in doc["items"]] == [("t-0001", {"minor": -1234, "currency": "USD"}),
                                                               ("t-0002", {"minor": 250000, "currency": "USD"})]
    assert seen.get("running") and not seen.get("leak")
    _slow(fake, budget, "months/2026-11-01")
    report, seen = _run(env, token, "report", "--profile", "home", "--month", "2026-11")
    assert report.returncode == 0, report.stderr
    assert json.loads(report.stdout)["summary"]["to_be_budgeted"] == {"minor": 210000, "currency": "USD"}
    assert seen.get("running") and not seen.get("leak")
    for p in (proc, report):
        assert token not in p.stdout and token not in p.stderr
    assert all(r.headers["Authorization"] == f"Bearer {token}" for r in fake.requests)


def test_control_the_scan_sees_a_word_planted_in_argv():
    stop, seen = threading.Event(), {}
    scanner = threading.Thread(target=_scan, args=("PLANTED-ARGV-TOKEN", "PLANTED-ARGV-TOKEN", stop, seen))
    scanner.start()
    try:
        subprocess.run([sys.executable, "-c", "import time; time.sleep(0.6)", "PLANTED-ARGV-TOKEN"], timeout=30, check=True)
    finally:
        stop.set()
        scanner.join()
    assert seen.get("leak"), "the ps scan did not see a word in argv: it would prove nothing"


def test_fresh_process_a_revoked_token_is_exit_1_and_not_echoed(tmp_path, fake):
    budget, token = _books(fake)
    env = _env(tmp_path, fake, {"BOOKS_YNAB_HOME": token})
    store.put(env, "home", store.Record("BOOKS_YNAB_HOME", False, budget.id, "Home", "USD", 2))
    fake.revoke(token)
    proc = subprocess.run([sys.executable, "-m", "booksctl", "check", "--profile", "home"], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and "add --profile home --force" in proc.stderr, proc.stderr
    assert token not in proc.stdout + proc.stderr


def test_fresh_process_a_missing_key_is_exit_1_and_nothing_is_sent(tmp_path, fake):
    budget, _ = _books(fake)
    env = _env(tmp_path, fake, {})
    store.put(env, "home", store.Record("BOOKS_YNAB_HOME", False, budget.id, "Home", "USD", 2))
    proc = subprocess.run([sys.executable, "-m", "booksctl", "accounts", "--profile", "home"], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and "BOOKS_YNAB_HOME" in proc.stderr and fake.requests == [], proc.stderr


def test_fresh_process_agent_help(tmp_path, fake):
    env = _env(tmp_path, fake, {})
    proc = subprocess.run([sys.executable, "-m", "booksctl", "--agent-help"], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and proc.stdout.startswith("# booksctl"), proc.stderr


# -- the quickbooks kind (#2): `booksctl check` exits 0, 1 and 75 against the fake's three modes ----------------------------------

CLAIRE_STUB = '''#!{python}
"""A stand-in for `claire auth set|remove KEY` (the value on stdin) over the stub vault: never the operator's vault."""
import json, os, sys
path = os.environ["STUB_VAULT"]
args = sys.argv[1:]
values = json.load(open(path))
if args[:2] == ["auth", "set"] and len(args) == 3:
    values[args[2]] = sys.stdin.read()
elif args[:2] == ["auth", "remove"] and len(args) == 3:
    if values.pop(args[2], None) is None:
        sys.exit(1)
else:
    sys.exit(2)
json.dump(values, open(path, "w"))
'''


def _qb_env(tmp_path: Path, yfake, intuit, values: dict) -> dict:
    env = _env(tmp_path, yfake, values)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "claire"
    stub.write_text(CLAIRE_STUB.format(python=sys.executable))
    stub.chmod(0o755)
    return {**env, **intuit.env(), "PATH": os.pathsep.join([str(bin_dir), env["PATH"]])}


def test_fresh_process_quickbooks_check_exits_0_1_and_75_against_the_fakes_three_modes(tmp_path, fake, intuit):
    company = intuit.company("Acme LLC")
    credential = intuit.credential(company)
    env = _qb_env(tmp_path, fake, intuit, {"BOOKS_QB_ACME": json.dumps(credential)})
    store.put(env, "acme", store.Record("BOOKS_QB_ACME", False, company.realm, "Acme LLC", "USD", 2, kind=store.QB_KIND))
    intuit.token_delay_s = 0.6  # long enough for the ps scan to see the process
    ready, seen = _run(env, credential["client_secret"], "check", "--profile", "acme")
    assert ready.returncode == 0 and json.loads(ready.stdout)["readiness"] == "ready", ready.stderr
    assert seen.get("running") and not seen.get("leak")
    persisted = json.loads(json.loads(Path(env["STUB_VAULT"]).read_text())["BOOKS_QB_ACME"])
    assert persisted["refresh_token"] in intuit.live and persisted["refresh_token"] != credential["refresh_token"]
    intuit.token_delay_s = 0.0
    intuit.token_status = 503
    down = subprocess.run([sys.executable, "-m", "booksctl", "check", "--profile", "acme"], env=env, capture_output=True, text=True, timeout=60)
    assert down.returncode == 75 and json.loads(down.stdout) == {"profile": "acme", "readiness": "retry"}, down.stderr
    intuit.token_status = None
    intuit.revoke_all()
    revoked = subprocess.run([sys.executable, "-m", "booksctl", "check", "--profile", "acme"], env=env, capture_output=True, text=True, timeout=60)
    assert revoked.returncode == 1 and "add-quickbooks --profile acme --force" in revoked.stderr, revoked.stderr
    for p in (ready, down, revoked):
        for secret in (credential["client_secret"], credential["refresh_token"], persisted["refresh_token"]):
            assert secret not in p.stdout + p.stderr
