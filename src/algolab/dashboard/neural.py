"""Neural shell settings kept by the dashboard: the trading accounts it shows, and the feedback approval gate.

accounts  config/accounts.json      {"accounts": [{"name": str, "kind": str}]}
gate      config/dashboard.json     feedback_approval: true or false (default true)

Nothing here places an order or applies an optimizer candidate. Applying a candidate stays a manual step
(algolab optimize --apply), and the gate only says whether the feedback loop is shown as waiting for approval.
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


def validate_accounts(items: Any) -> list[dict[str, str]]:
    """Every account needs a name (unique, ignoring case) and one of the four kinds."""
    if not isinstance(items, list):
        raise NeuralError("accounts must be a list")
    if len(items) > MAX_ACCOUNTS:
        raise NeuralError(f"at most {MAX_ACCOUNTS} accounts")
    out: list[dict[str, str]] = []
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
        if name.lower() in seen:
            raise NeuralError(f"duplicate account name: {name}")
        seen.add(name.lower())
        out.append({"name": name, "kind": kind})
    return out


def read_accounts(root: Path = ROOT) -> list[dict[str, str]]:
    path = _accounts_path(root)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise NeuralError(f"config/accounts.json is not valid JSON: {e}") from e
    return validate_accounts(data.get("accounts", []))


def save_accounts(items: Any, root: Path = ROOT, *, allow_writes: bool) -> list[dict[str, str]]:
    if not allow_writes:
        raise NeuralError("Saving is disabled. Set DASH_ALLOW_WRITES=true to allow it.")
    clean = validate_accounts(items)
    _write_json(_accounts_path(root), {"accounts": clean})
    return clean


def read_feedback_gate(root: Path = ROOT) -> bool:
    try:
        cfg = json.loads(_dashboard_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return cfg.get("feedback_approval", True) is not False


def save_feedback_gate(on: Any, root: Path = ROOT, *, allow_writes: bool) -> bool:
    if not allow_writes:
        raise NeuralError("Saving is disabled. Set DASH_ALLOW_WRITES=true to allow it.")
    if not isinstance(on, bool):
        raise NeuralError("on must be true or false")
    path = _dashboard_path(root)
    cfg = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    cfg["feedback_approval"] = on
    _write_json(path, cfg)
    return on
