"""Trading accounts shown in the Neural shell, kept in config/accounts.json as
{"accounts": [{"name", "kind", "enabled"}]}.

"enabled" is a per-account flag (default false). It only changes what the shell shows. Nothing here places
an order, and the live pipeline does not read this flag yet: it still trades the single MT5 login in .env.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from algolab.profile import ROOT

KINDS = {"prop_challenge": "Prop challenge", "funded": "Funded", "personal": "Personal", "demo": "Demo"}
MAX_ACCOUNTS = 10
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,39}$")


class NeuralError(ValueError):
    """A refused value. Nothing is written when it is raised."""


def _accounts_path(root: Path) -> Path:
    return Path(root) / "config" / "accounts.json"


def _dashboard_path(root: Path) -> Path:
    return Path(root) / "config" / "dashboard.json"


def _write_json(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def validate_accounts(items: Any) -> list[dict[str, Any]]:
    """Every account needs a name (unique, ignoring case), one of the four kinds, and an optional bool "enabled"."""
    if not isinstance(items, list):
        raise NeuralError("accounts must be a list")
    if len(items) > MAX_ACCOUNTS:
        raise NeuralError(f"at most {MAX_ACCOUNTS} accounts")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise NeuralError("each account needs a name and a kind")
        name = str(item.get("name", "")).strip()
        kind = str(item.get("kind", "")).strip()
        if not _NAME.match(name):
            raise NeuralError("account name: 1 to 40 letters, digits, spaces, _ . - (start with a letter or digit)")
        if kind not in KINDS:
            raise NeuralError("kind must be one of: " + ", ".join(KINDS))
        enabled = item.get("enabled", False)
        if not isinstance(enabled, bool):
            raise NeuralError("enabled must be true or false")
        if name.lower() in seen:
            raise NeuralError(f"duplicate account name: {name}")
        seen.add(name.lower())
        out.append({"name": name, "kind": kind, "enabled": enabled})
    return out


def read_accounts(root: Path = ROOT) -> list[dict[str, Any]]:
    path = _accounts_path(root)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise NeuralError(f"config/accounts.json is not valid JSON: {e}") from e
    return validate_accounts(data.get("accounts", []))


def save_accounts(items: Any, root: Path = ROOT, *, allow_writes: bool) -> list[dict[str, Any]]:
    if not allow_writes:
        raise NeuralError("Saving is disabled. Set DASH_ALLOW_WRITES=true to allow it.")
    clean = validate_accounts(items)
    _write_json(_accounts_path(root), {"accounts": clean})
    return clean
