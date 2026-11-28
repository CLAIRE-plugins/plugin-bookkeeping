"""The one vault-key resolver, and the two writes `add` and `remove` make: by key **name**, the value never in argv or a shell.

`resolve` goes through Claire's one secrets API (`claire_core.secrets.resolve_secret`) in this process; `store` is `claire auth set
KEY` with the value on that command's stdin; `drop` is `claire auth remove KEY`. No text built here holds a value.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable

from .errors import Broken, VaultKeyAbsent

Resolver = Callable[[str], str]


def resolve(key: str) -> str:
    try:
        from claire_core.secrets import resolve_secret  # type: ignore[import-not-found]
    except ImportError:
        raise Broken("claire_core is not importable: booksctl runs from the claire tool environment (README § Install)") from None
    try:
        return resolve_secret(key).reveal()
    except LookupError:  # SecretNotFound
        raise VaultKeyAbsent(f"vault: no value under {key}") from None
    except Exception as exc:  # the secrets API names the key, never a value; its text is not repeated all the same
        raise Broken(f"vault: {key} cannot be read ({type(exc).__name__})") from None


def store(key: str, value: str) -> None:
    try:
        proc = subprocess.run(["claire", "auth", "set", key], input=value, text=True, capture_output=True, check=False)
    except OSError as exc:
        raise Broken(f"claire auth set {key} could not run ({type(exc).__name__}): nothing stored") from None
    if proc.returncode != 0:
        raise Broken(f"claire auth set {key} failed (exit {proc.returncode}): nothing stored")


def drop(key: str) -> str:
    """`removed`, or `already` when the vault has no such key (exit 1 of `claire auth remove`)."""

    try:
        proc = subprocess.run(["claire", "auth", "remove", key], text=True, capture_output=True, check=False)
    except OSError as exc:
        raise Broken(f"claire auth remove {key} could not run ({type(exc).__name__})") from None
    if proc.returncode == 0:
        return "removed"
    if proc.returncode == 1:
        return "already"
    raise Broken(f"claire auth remove {key} failed (exit {proc.returncode})")
