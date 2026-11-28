"""Red-then-green, replayed: each bound of `test_bounds.py` is re-run on a copy of `src/booksctl` with that one bound removed, and
must turn red; on an unmutated copy (the control) the same tests are green, and the copy — not the installed package — is what they
import. A mutation whose text is not found once in its file fails here: the mutant would prove nothing. A test named without a file is
`test_bounds.py`'s; `QB` names `test_quickbooks.py`'s (#2)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
BOUNDS = "tests/test_bounds.py::"
QB = "tests/test_quickbooks.py::"

# bound → (file, the text removed, what replaces it, the tests that must turn red)
MUTANTS = {
    "allow-list": ("http.py",
                   '    raise UsageError(f"booksctl talks to https://{HOST} only ({BASE_ENV}: a loopback origin, for a fake): refused before any socket")',
                   "    return url",
                   ["test_allow_list_accepts_api_ynab_com_over_https_only", "test_allow_list_refuses_a_non_loopback_override_before_any_socket"]),
    "redirect": ("http.py", "urllib.request.ProxyHandler({}), _NoRedirect())", "urllib.request.ProxyHandler({}))",
                 ["test_redirect_is_refused_and_not_followed", QB + "test_intuit_redirect_is_refused_and_not_followed"]),
    "timeout": ("http.py", "self._opener.open(req, timeout=self.timeout)", "self._opener.open(req, timeout=None)",
                ["test_timeout_is_ten_seconds_and_a_slow_answer_is_transient", QB + "test_intuit_timeout_is_transient"]),
    "retry-cap": ("http.py", "    return min(value, MAX_RETRY_DELAY_S)", "    return value",
                  ["test_retry_once_honouring_retry_after_capped_at_ten_seconds_then_exit_75",
                   QB + "test_intuit_retry_once_honouring_retry_after_capped_at_ten_seconds_then_exit_75"]),
    "read-cap": ("http.py", "    data = stream.read(limit + 1)\n    return data[:limit], len(data) > limit", "    return stream.read(), False",
                 ["test_an_answer_over_8_mib_is_refused_not_parsed", QB + "test_intuit_an_answer_over_8_mib_is_refused_not_parsed"]),
    "integer-money": ("money.py", '{"minor": milli // factor,', '{"minor": milli / factor,',
                      ["test_money_is_integer_minor_units_with_an_iso_code"]),
    "token-absent": ("http.py", "        name = _ynab_name(answer)\n", '        name = " " + answer.body.decode("utf-8", "replace")\n',
                     ["test_the_token_is_never_printed_nor_written_outside_the_vault", "test_a_wrong_token_is_not_echoed"]),
    "control-chars": ("text.py", '    return "".join(out)[:MAX_FIELD]', "    return str(value)[:MAX_FIELD]",
                      ["test_payee_memo_and_names_lose_control_characters_and_are_capped_at_500"]),
    "no-empty-list": ("ynab.py", "    value = data.get(key)\n", "    value = data.get(key, [])\n",
                      ["test_an_answer_without_its_list_fails_naming_what_failed"]),
    # the quickbooks kind (#2)
    "qb-realm-binding": ("quickbooks.py", "        if credential.realm_id != self.realm_id:\n", "        if False:\n",
                         [QB + "test_a_credential_for_another_realm_is_refused_before_any_call"]),
    "qb-refresh-lock": ("quickbooks.py", "                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n", "                pass\n",
                        [QB + "test_two_concurrent_refreshes_persist_each_rotation_once_and_burn_no_token"]),
    "qb-failed-entity": ("quickbooks.py",
                         '            raise type(exc)(f"QuickBooks {entity}: {exc} — the whole call failed, nothing is listed") from None\n',
                         "            continue\n", [QB + "test_a_failed_entity_fails_the_whole_call_naming_the_entity"]),
    "qb-dates-before-query": ("quickbooks.py", "        if value is not None and not is_date(value):\n", "        if False:\n",
                              [QB + "test_dates_are_validated_before_any_query_is_built"]),
    "qb-allow-list": ("quickbooks.py", '    raise UsageError(f"booksctl talks to Intuit over https only',
                      '    return url\n    raise UsageError(f"booksctl talks to Intuit over https only',
                      [QB + "test_intuit_allow_list_accepts_its_four_hosts_over_https_only",
                       QB + "test_intuit_allow_list_refuses_a_non_loopback_override_before_any_socket"]),
    "qb-page-cap": ("quickbooks.py", "    for _page in range(MAX_PAGES):\n", "    while True:\n", [QB + "test_intuit_page_cap"]),
    "qb-token-absent": ("quickbooks.py", """    return f" ({' '.join(words)})" if words else ""\n""", """    return " " + answer.body.decode("utf-8", "replace")\n""",
                        [QB + "test_no_secret_of_the_credential_and_no_token_is_ever_printed"]),
}


def _copy(tmp_path: Path, mutant: str | None) -> Path:
    src = tmp_path / "src"
    shutil.copytree(ROOT / "src" / "booksctl", src / "booksctl", ignore=shutil.ignore_patterns("__pycache__"))
    if mutant is not None:
        name, old, new, _ = MUTANTS[mutant]
        target = src / "booksctl" / name
        body = target.read_text(encoding="utf-8")
        assert body.count(old) == 1, f"mutant {mutant}: its text is not found once in {name}"
        target.write_text(body.replace(old, new, 1), encoding="utf-8")
    return src


def _env(src: Path) -> dict:
    return {**os.environ, "PYTHONPATH": os.pathsep.join([str(src), os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep),
            "PYTHONDONTWRITEBYTECODE": "1"}


def _pytest(src: Path, tests: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "-x",
                           *[t if "::" in t else BOUNDS + t for t in tests]], cwd=ROOT, env=_env(src), capture_output=True, text=True, timeout=300)


def test_control_the_unmutated_copy_is_what_is_imported_and_is_green(tmp_path):
    src = _copy(tmp_path, None)
    where = subprocess.run([sys.executable, "-c", "import booksctl; print(booksctl.__file__)"], cwd=ROOT, env=_env(src),
                           capture_output=True, text=True, timeout=60)
    assert where.stdout.strip() == str(src / "booksctl" / "__init__.py"), where
    proc = _pytest(src, [t for *_, tests in MUTANTS.values() for t in tests])
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-2000:]


@pytest.mark.parametrize("mutant", sorted(MUTANTS))
def test_each_bound_removed_turns_its_test_red(tmp_path, mutant):
    proc = _pytest(_copy(tmp_path, mutant), MUTANTS[mutant][3])
    assert proc.returncode == 1, f"mutant {mutant} survived:\n" + proc.stdout[-3000:] + proc.stderr[-2000:]
    assert " failed" in proc.stdout, proc.stdout[-2000:]
