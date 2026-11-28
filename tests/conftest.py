from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fakes.intuit import Company, FakeIntuit  # noqa: E402
from fakes.ynab import Budget, FakeYnab  # noqa: E402

from booksctl.cli import main  # noqa: E402
from booksctl.errors import VaultKeyAbsent  # noqa: E402


class FakeVault:
    """The vault as booksctl sees it: key → value; reads, writes and removals recorded."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.reads: list[str] = []
        self.writes: list[str] = []
        self.drops: list[str] = []

    def resolve(self, key: str) -> str:
        self.reads.append(key)
        if key not in self.values:
            raise VaultKeyAbsent(f"vault: no value under {key}")
        return self.values[key]

    def store(self, key: str, value: str) -> None:
        self.writes.append(key)
        self.values[key] = value

    def drop(self, key: str) -> str:
        self.drops.append(key)
        return "removed" if self.values.pop(key, None) is not None else "already"


class Result:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code, self.out, self.err = code, out, err
        try:
            self.doc = json.loads(out.splitlines()[-1]) if out.strip() else {}
        except ValueError:
            self.doc = {}

    @property
    def text(self) -> str:
        return self.out + self.err

    def __repr__(self) -> str:
        return f"Result({self.code}, out={self.out[:400]!r}, err={self.err[:400]!r})"


class Node:
    """One node: its profile store under tmp, its vault, the fake as YNAB, and what `sleep` was asked."""

    def __init__(self, tmp: Path, fake: FakeYnab, name: str = "node-a") -> None:
        self.tmp, self.fake, self.name = tmp, fake, name
        self.vault = FakeVault()
        self.sleeps: list[float] = []
        self.claire: list[tuple[str, str]] = []
        self.registry: dict = {}
        self.typed: list[str] = []
        self.asked = 0
        self.env = {"BOOKSCTL_PROFILES": str(tmp / name / "profiles.json"), **fake.env()}

    def hooks(self, **extra) -> dict:
        def getpass(prompt: str) -> str:
            self.asked += 1
            return self.typed.pop(0)

        hooks = {"resolver": self.vault.resolve, "store_secret": self.vault.store, "drop_secret": self.vault.drop,
                 "sleep": self.sleeps.append, "claire_record": lambda a, n: self.claire.append((a, n)) or "written",
                 "registry": lambda: self.registry, "node": lambda: self.name}
        if self.typed:
            hooks["getpass"] = getpass
        hooks.update(extra)
        return hooks

    def run(self, *argv: str, env: dict | None = None, **hooks) -> Result:
        out, err = io.StringIO(), io.StringIO()
        code = main(list(argv), env={**self.env, **(env or {})}, stdin=io.StringIO(""), stdout=out, stderr=err, hooks=self.hooks(**hooks))
        return Result(code, out.getvalue(), err.getvalue())

    def profile(self, name: str, budget: Budget, token: str, *, key: str | None = None, adopted: bool = False) -> str:
        """Profile `name` written into this node's store as `add` writes it, its token in the vault; the vault key."""

        from booksctl import store

        key = key or store.own_key(name)
        self.vault.values[key] = token
        store.put(self.env, name, store.Record(key, adopted, budget.id, budget.name, budget.iso_code, budget.decimal_digits))
        return key

    def qb_profile(self, name: str, company: Company, credential: dict, *, key: str | None = None, adopted: bool = False,
                   sandbox: bool = False) -> str:
        """QuickBooks profile `name` written into this node's store as `add --kind quickbooks` writes it, its credential JSON in the
        vault; the vault key."""

        from booksctl import store

        key = key or store.own_key(name, store.QB_KIND)
        self.vault.values[key] = json.dumps(credential)
        store.put(self.env, name, store.Record(key, adopted, company.realm, company.name, company.currency, 2, kind=store.QB_KIND,
                                               sandbox=sandbox))
        return key

    def credential(self, key: str) -> dict:
        return json.loads(self.vault.values[key])

    def store_text(self) -> str:
        path = Path(self.env["BOOKSCTL_PROFILES"])
        return path.read_text() if path.exists() else ""


@pytest.fixture
def fake():
    server = FakeYnab()
    yield server
    server.close()


@pytest.fixture
def node(tmp_path, fake):
    return Node(tmp_path, fake)


@pytest.fixture
def books(node, fake):
    """One ready profile `home` on one budget with one account, two categories and three transactions; (node, budget, token)."""

    budget = fake.budget("Home")
    token = fake.token(budget)
    checking = budget.account("Checking", balance=1_234_560)
    groceries = budget.category("Everyday", "Groceries", budgeted=400_000, activity=-123_450, balance=276_550)
    budget.category("Bills", "Rent", budgeted=1_500_000, activity=-1_500_000, balance=0)
    budget.transaction(checking, "2026-11-01", -12_340, payee="Corner Shop", memo="milk", category_id=groceries, id="t-0001")
    budget.transaction(checking, "2026-11-02", 2_500_000, payee="Employer", memo="salary", id="t-0002")
    budget.transaction(checking, "2026-11-03", -45_670, payee="Market", category_id=groceries, id="t-0003")
    node.profile("home", budget, token)
    return node, budget, token


@pytest.fixture
def intuit():
    server = FakeIntuit()
    yield server
    server.close()


@pytest.fixture
def qnode(node, intuit):
    """A node that reaches both fakes: YNAB's and Intuit's."""

    node.env.update(intuit.env())
    return node


@pytest.fixture
def acme(qnode, intuit):
    """One ready QuickBooks profile `acme`: a company with a bank account, two income/expense accounts and a few transactions;
    (node, company, the credential as pasted)."""

    company = intuit.company("Acme LLC")
    bank = company.account("Checking", balance="1234.56")
    sales = company.account("Sales", type_="Income", classification="Revenue", balance="5000.00")
    supplies = company.account("Supplies", type_="Expense", classification="Expense", balance="321.10")
    company.add("Purchase", {"TxnDate": "2026-11-01", "TotalAmt": 12.34, "AccountRef": company.ref(bank), "PrivateNote": "paper",
                             "EntityRef": {"value": "7", "name": "Office Depot", "type": "Vendor"}, "PaymentType": "Cash",
                             "Line": [{"Id": "1", "Amount": 12.34, "Description": "paper", "DetailType": "AccountBasedExpenseLineDetail",
                                       "AccountBasedExpenseLineDetail": {"AccountRef": company.ref(supplies)}}]})
    company.add("SalesReceipt", {"TxnDate": "2026-11-02", "TotalAmt": 2500.0, "DepositToAccountRef": company.ref(bank),
                                 "CustomerRef": {"value": "3", "name": "Client Co"},
                                 "Line": [{"Id": "1", "Amount": 2500.0, "DetailType": "SalesItemLineDetail",
                                           "SalesItemLineDetail": {"ItemRef": {"value": "1", "name": "Services"}}},
                                          {"Amount": 2500.0, "DetailType": "SubTotalLineDetail", "SubTotalLineDetail": {}}]})
    credential = intuit.credential(company)
    qnode.qb_profile("acme", company, credential)
    return qnode, company, credential
