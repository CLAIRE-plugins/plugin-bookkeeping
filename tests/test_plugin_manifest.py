"""The installation manifest, `src/booksctl/plugin.yaml`, version 2 (Claire's ADR-049 on ADR-043), as plugin-discord tests its own.

Always: the entry point names the manifest; executables, `runs_on`, readiness and the kind's check are what `pyproject.toml` and
`booksctl` say; the commands are the issue's table and each argv is one `booksctl` reads. With a `claire` that reads version 2: the
real validator, on a fresh process, accepts the manifest and refuses its broken copies (skipped, saying so, where none is found;
`BOOKSCTL_TEST_CLAIRE` names another command).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

import booksctl
from booksctl.cli import _parser
from booksctl.errors import NeedsSetup, Transient

ROOT = Path(__file__).parents[1]
MANIFEST = ROOT / "src" / "booksctl" / "plugin.yaml"
PROFILE = "{profile}"
SECRET_NAME = re.compile(r"pass(word|phrase)?|secret|token|api_?key|credential", re.I)
COMMANDS = {  # name → (execution, effect, actor; None = absent = operator)
    "add": ("profile_owner", "configure", None),
    "add-quickbooks": ("profile_owner", "configure", None),
    "check": ("profile_owner", "read", None),
    "list": ("selected_node", "read", None),
    "remove": ("profile_owner", "revoke", None),
    "accounts": ("profile_owner", "read", "agent"),
    "categories": ("profile_owner", "read", "agent"),
    "transactions": ("profile_owner", "read", "agent"),
    "report": ("profile_owner", "read", "agent"),
}


def text() -> str:
    return MANIFEST.read_text(encoding="utf-8")


def manifest() -> dict:
    return yaml.safe_load(text())


def words(command: dict, values: dict[str, object], profile: str = "home") -> list[str]:
    """ADR-049 decision 2: an option given is one word `--name=value` (a flag the bare word), at the end."""

    options = []
    for name, spec in (command.get("params") or {}).items():
        if name in values:
            options += [spec["option"]] if spec["type"] == "flag" else [f"{spec['option']}={values[name]}"]
    return [profile if w == PROFILE else w for w in command["run"]] + options


def test_the_entry_point_names_the_manifest_by_an_absolute_path_in_the_package():
    path = Path(booksctl.INFO["manifest"])
    assert path.is_absolute() and path == MANIFEST.resolve() and Path(booksctl.INFO["docs_dir"]).is_dir()
    eps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["entry-points"]["claire.plugins"]
    assert eps == {"bookkeeping": "booksctl:INFO"} and booksctl.INFO["name"] == "bookkeeping"


def test_version_2_named_bookkeeping_alias_books_on_operator_machines_only():
    doc = manifest()
    assert doc["schema_version"] == 2 and (doc["name"], doc["alias"]) == ("bookkeeping", "books")
    assert doc["runs_on"] == {"require": ["personal"], "forbid": ["rented"]}
    assert "secrets" not in doc and "mcp" not in doc and "jobs" not in doc
    assert doc["executables"] == list(tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["scripts"]) == ["booksctl"]


def test_the_kinds_are_ynab_and_quickbooks_by_secret_input_checked_by_booksctl_check_and_readiness_is_its_exit_codes():
    doc = manifest()
    assert set(doc["profile_kinds"]) == {"ynab", "quickbooks"}
    for kind in doc["profile_kinds"].values():
        assert kind["auth"] == {"method": "secret_input", "target": "profile_owner"}
        assert kind["check"] == ["booksctl", "check", "--profile", PROFILE]
    kind = doc["profile_kinds"]["quickbooks"]
    assert doc["readiness"] == {"ready": [0], "needs_setup": [NeedsSetup.exit_code], "retry": [Transient.exit_code]} == {
        "ready": [0], "needs_setup": [1], "retry": [75]}
    args = _parser().parse_args([w.replace(PROFILE, "home") for w in kind["check"][1:]])
    assert (args.verb, args.profile) == ("check", "home")


def test_the_commands_are_the_issues_table():
    commands = manifest()["commands"]
    assert {n: (c["execution"], c["effect"], c.get("actor")) for n, c in commands.items()} == COMMANDS
    for name, command in commands.items():
        if name == "list":
            assert command["run"] == ["booksctl", "list"]
        elif name == "add-quickbooks":
            assert command["run"] == ["booksctl", "add", "--profile", PROFILE, "--kind", "quickbooks"]
        else:
            assert command["run"] == ["booksctl", name, "--profile", PROFILE], name


def test_each_configure_command_says_its_one_kind_so_the_kind_is_never_typed_twice():
    commands = manifest()["commands"]
    assert {n: c.get("kinds") for n, c in commands.items() if c["effect"] == "configure"} == {
        "add": ["ynab"], "add-quickbooks": ["quickbooks"]}
    assert all("kinds" not in c for c in commands.values() if c["effect"] != "configure")


def test_no_command_takes_stdin_and_no_parameter_is_a_secret():
    for name, command in manifest()["commands"].items():
        assert "stdin" not in command, name
        for param, spec in (command.get("params") or {}).items():
            assert not SECRET_NAME.search(param) and spec["type"] in ("string", "flag", "choice"), (name, param)


def test_each_parameter_reaches_booksctl():
    commands = manifest()["commands"]
    args = _parser().parse_args(words(commands["transactions"], {"since": "2026-11-01", "until": "2026-11-30", "account": "Checking",
                                                                 "limit": "50", "cursor": "2026-11-02.t-1", "include_transfers": True})[1:])
    assert (args.since, args.until, args.account, args.limit, args.cursor, args.include_transfers) == (
        "2026-11-01", "2026-11-30", "Checking", "50", "2026-11-02.t-1", True)
    bare = _parser().parse_args(words(commands["transactions"], {})[1:])
    assert (bare.since, bare.until, bare.account, bare.limit, bare.cursor, bare.include_transfers) == (None, None, None, None, None, False)
    assert _parser().parse_args(words(commands["report"], {"month": "2026-11"})[1:]).month == "2026-11"
    assert commands["report"]["params"]["month"]["required"] is True
    add = _parser().parse_args(words(commands["add"], {"budget": "Home", "vault_key": "YNAB_PAT", "rotate": True})[1:])
    assert (add.budget, add.vault_key, add.rotate, add.kind) == ("Home", "YNAB_PAT", True, None)  # None: the record's kind, else ynab
    qb = _parser().parse_args(words(commands["add-quickbooks"], {"vault_key": "QB_ACME", "rotate": True, "sandbox": True})[1:])
    assert (qb.verb, qb.kind, qb.vault_key, qb.rotate, qb.sandbox) == ("add", "quickbooks", "QB_ACME", True, True)
    bare = _parser().parse_args(words(commands["add-quickbooks"], {})[1:])
    assert (bare.kind, bare.vault_key, bare.rotate, bare.sandbox) == ("quickbooks", None, False, False)
    for name in ("check", "remove", "accounts", "categories", "list"):
        assert _parser().parse_args(words(commands[name], {})[1:]).verb == name


# -- the real validator, on a fresh process ---------------------------------------------------------------------------------------

CLEAN_ENV = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR")


def _run(command: list[str], *argv: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k in CLEAN_ENV}
    return subprocess.run([*command, "plugin", "validate", *argv], capture_output=True, text=True, env=env, timeout=300, check=False)


@pytest.fixture(scope="module")
def claire() -> list[str]:
    override = os.environ.get("BOOKSCTL_TEST_CLAIRE", "").strip()
    found = shutil.which("claire")
    command = shlex.split(override) if override else ([found] if found else None)
    if command is None:
        pytest.skip("`claire` is not on PATH: the validator is claire-core's (run on a node where Claire is installed)")
    if _run(command, "--schema").returncode != 0:
        pytest.skip(f"`{' '.join(command)}` reads manifest version 1 only: name one that reads version 2 in BOOKSCTL_TEST_CLAIRE")
    return command


def copy_root(tmp_path: Path, mutate) -> Path:
    root = tmp_path / "bookkeeping"
    (root / "src" / "booksctl").mkdir(parents=True)
    shutil.copy(ROOT / "pyproject.toml", root / "pyproject.toml")
    (root / "src" / "booksctl" / "plugin.yaml").write_text(mutate(text()), encoding="utf-8")
    return root


def test_claire_plugin_validate_accepts_the_manifest(claire):
    proc = _run(claire, str(ROOT), "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    doc = json.loads(proc.stdout)
    assert doc["ok"] is True and doc["version"] == 2 and doc["problems"] == []
    judged = doc["manifest"]
    assert judged["executables"] == ["booksctl"] and judged["readiness"] == {"ready": [0], "needs_setup": [1], "retry": [75]}
    assert {n: (c["execution"], c["effect"], c["actor"]) for n, c in judged["commands"].items()} == {
        n: (e, f, a or "operator") for n, (e, f, a) in COMMANDS.items()}


@pytest.mark.parametrize("old,new,where", [
    ("    effect: revoke\n", "    effect: revoke\n    actor: agent\n", "commands.remove"),
    ("    effect: configure\n    kinds: [ynab]\n", "    effect: configure\n    kinds: [ynab]\n    actor: agent\n", "commands.add"),
    ("    effect: configure\n    kinds: [quickbooks]\n", "    effect: configure\n    kinds: [quickbooks]\n    actor: agent\n",
     "commands.add-quickbooks"),
    ("      budget:\n", "      api_token:\n        type: string\n        option: --api-token\n      budget:\n", "commands.add.params.api_token"),
    ("    kinds: [quickbooks]\n", "    kinds: [quickbooks, freshbooks]\n", "commands.add-quickbooks"),
    ("  require: [personal]\n", "  require: [personnal]\n", "runs_on"),
])
def test_the_validator_refuses_each_broken_copy_naming_the_place(claire, tmp_path, old, new, where):
    assert text().count(old) == 1, old
    proc = _run(claire, str(copy_root(tmp_path, lambda t: t.replace(old, new, 1))), "--json")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    found = json.loads(proc.stdout)["problems"]
    assert any(p["where"].startswith(where) for p in found), found
