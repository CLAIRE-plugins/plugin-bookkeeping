"""booksctl's own profiles, kept on the node that holds them, as plugin-discord keeps its webhooks.

A **profile** is a name (`home`) for one YNAB budget seen through one token, or one QuickBooks company (realm) seen through one
credential; a node holds any number of them. Its record is `{kind: ynab, credentialKey, adopted, budgetId, budgetName, currency,
decimalDigits}` or `{kind: quickbooks, credentialKey, adopted, realmId, companyName, currency, decimalDigits, sandbox}`: the vault
key's **name** (never its value), whether `add` adopted a key that already existed (`--vault-key`: `remove` keeps it) or created it
(`remove` deletes it), and the budget or company pinned at `add` with its currency (`budget_id` / `budget_name` in `Record` either
way: the realm id and the company's name for a QuickBooks one). One file, `<XDG_STATE_HOME>/claire/bookkeeping/profiles.json` (`BOOKSCTL_PROFILES`
overrides the path), version 1, written atomically with mode 0600 under a lock, by booksctl alone.

Claire's record of the same profile (`state_dir()/plugin_profiles/bookkeeping.json`, `claire_core.plugin_profiles`) is written by
`claire books:add` around the command, and by booksctl (`claire_record`) where Claire does not: a direct `add` or `remove`.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import tempfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from .errors import Broken, UsageError

STORE_VERSION = 1
PLUGIN = "bookkeeping"
KIND = "ynab"
QB_KIND = "quickbooks"
KINDS = (KIND, QB_KIND)
PROFILE_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
ISO_RE = re.compile(r"^[A-Z]{3}$")
_KEYS = {KIND: frozenset({"kind", "credentialKey", "adopted", "budgetId", "budgetName", "currency", "decimalDigits"}),
         QB_KIND: frozenset({"kind", "credentialKey", "adopted", "realmId", "companyName", "currency", "decimalDigits", "sandbox"})}
_PREFIX = {KIND: "BOOKS_YNAB_", QB_KIND: "BOOKS_QB_"}


def check_name(name: object) -> str:
    if not isinstance(name, str) or not PROFILE_RE.match(name):
        raise UsageError(f"profile {str(name)[:40]!r}: lowercase letters, digits and '-', starting with a letter (e.g. home)")
    return name


def check_key(key: object) -> str:
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise UsageError(f"vault key {str(key)[:64]!r}: upper-case letters, digits and '_', starting with a letter")
    return key


def own_key(name: str, kind: str = KIND) -> str:
    """The vault key `add` creates for a profile: `BOOKS_YNAB_<PROFILE>`, or `BOOKS_QB_<PROFILE>` for a QuickBooks one."""

    return _PREFIX[kind] + check_name(name).upper().replace("-", "_")


def path(env: Mapping[str, str]) -> Path:
    explicit = str(env.get("BOOKSCTL_PROFILES", "")).strip()
    if explicit:
        return Path(explicit).expanduser()
    base = str(env.get("XDG_STATE_HOME", "")).strip() or str(Path.home() / ".local" / "state")
    return Path(base) / "claire" / "bookkeeping" / "profiles.json"


@dataclass(frozen=True)
class Record:
    credential_key: str
    adopted: bool
    budget_id: str
    budget_name: str
    currency: str
    decimal_digits: int
    kind: str = KIND
    sandbox: bool = False

    def as_dict(self) -> dict:
        common = {"kind": self.kind, "credentialKey": self.credential_key, "adopted": self.adopted}
        if self.kind == QB_KIND:
            return {**common, "realmId": self.budget_id, "companyName": self.budget_name, "currency": self.currency,
                    "decimalDigits": self.decimal_digits, "sandbox": self.sandbox}
        return {**common, "budgetId": self.budget_id, "budgetName": self.budget_name, "currency": self.currency, "decimalDigits": self.decimal_digits}


def _parse(where: str, raw: object) -> Record:
    kind = raw.get("kind") if isinstance(raw, dict) else None
    if not isinstance(kind, str) or kind not in _KEYS or set(raw) != _KEYS[kind]:
        shapes = "; ".join(f"kind {k}: {', '.join(sorted(v))}" for k, v in _KEYS.items())
        raise Broken(f"{where}: not a bookkeeping profile record ({shapes})")
    qb = kind == QB_KIND
    key, adopted = raw["credentialKey"], raw["adopted"]
    budget, name = (raw["realmId"], raw["companyName"]) if qb else (raw["budgetId"], raw["budgetName"])
    currency, digits, sandbox = raw["currency"], raw["decimalDigits"], raw.get("sandbox", False)
    if (not isinstance(key, str) or not KEY_RE.match(key) or not isinstance(adopted, bool) or not isinstance(budget, str)
            or not ID_RE.match(budget) or not isinstance(name, str) or not isinstance(currency, str) or type(digits) is not int
            or not isinstance(sandbox, bool)):
        raise Broken(f"{where}: a field is not of its type (credentialKey a key name, adopted a boolean, budgetId an id, decimalDigits an integer)")
    if not ISO_RE.match(currency) or not 0 <= digits <= 3:
        raise Broken(f"{where}: `currency` is not an ISO code or `decimalDigits` is not 0 to 3")
    return Record(key, adopted, budget, name, currency, digits, kind, sandbox)


def load(env: Mapping[str, str]) -> dict[str, Record]:
    """Every profile of this node, by name; `{}` when there is no store yet; `Broken` for a damaged file (nothing guessed)."""

    where = path(env)
    try:
        text = where.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise Broken(f"bookkeeping profiles {where} cannot be read ({type(exc).__name__})") from None
    try:
        data = json.loads(text)
    except ValueError:
        raise Broken(f"bookkeeping profiles {where} is not JSON") from None
    if not isinstance(data, dict) or data.get("version") != STORE_VERSION or not isinstance(data.get("profiles"), dict):
        raise Broken(f"bookkeeping profiles {where} is not a store of version {STORE_VERSION}")
    found = {}
    for name, raw in data["profiles"].items():
        if not isinstance(name, str) or not PROFILE_RE.match(name):
            raise Broken(f"bookkeeping profiles {where}: {str(name)[:40]!r} is not a profile name")
        found[name] = _parse(f"bookkeeping profiles {where}: profile {name!r}", raw)
    return found


@contextlib.contextmanager
def _changing(env: Mapping[str, str]) -> Iterator[dict[str, Record]]:
    """The records under the lock that serialises every change on this node; what the block leaves in them is saved."""

    where = path(env)
    where.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(where.parent / f".{where.name}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        records = load(env)
        before = dict(records)
        yield records
        if records != before:
            _save(where, records)
    finally:
        os.close(fd)


def _save(where: Path, records: Mapping[str, Record]) -> None:
    document = {"version": STORE_VERSION, "plugin": PLUGIN, "profiles": {n: r.as_dict() for n, r in records.items()}}
    fd, tmp = tempfile.mkstemp(dir=where.parent, prefix=f".{where.name}.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, where)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def put(env: Mapping[str, str], name: str, record: Record) -> str:
    """`written`, or `unchanged` when the store already holds that record."""

    with _changing(env) as records:
        if records.get(check_name(name)) == record:
            return "unchanged"
        records[name] = record
    return "written"


def remove(env: Mapping[str, str], name: str) -> str:
    with _changing(env) as records:
        if records.pop(check_name(name), None) is None:
            return "unchanged"
    return "written"


# ----------------------------------------------------------------------------- Claire's record of the same profile


def claire_record(action: str, name: str, hooks: Mapping[str, Callable] | None = None, kind: str = KIND) -> dict:
    """`create` or `remove` Claire's record of `name`: {outcome: written|already|skipped|failed, detail}. Never raises: the profile
    is booksctl's whatever Claire's store says, and a failure is reported with its repair."""

    hooks = hooks or {}
    try:
        if "claire_record" in hooks:
            changed = hooks["claire_record"](action, name)
        else:
            try:
                from claire_core import plugin_profiles  # type: ignore[import-not-found]
            except ImportError:
                return {"outcome": "skipped", "detail": "claire_core is not importable here: Claire's profile store was not touched"}
            changed = plugin_profiles.create(PLUGIN, name, kind) if action == "create" else plugin_profiles.remove(PLUGIN, name)
    except Exception as exc:
        add = "add-quickbooks" if kind == QB_KIND else "add"  # the configure command of the kind: it says the kind once
        repair = f"claire books:{add} --profile {name}" if action == "create" else f"claire books:remove --profile {name}"
        return {"outcome": "failed", "detail": f"Claire's profile store not changed ({type(exc).__name__}): `{repair}`"}
    if changed == "written":
        return {"outcome": "written", "detail": f"Claire's profile {name} {'created' if action == 'create' else 'removed'}"}
    return {"outcome": "already", "detail": f"Claire's profile {name} {'already there' if action == 'create' else 'already absent'}"}
