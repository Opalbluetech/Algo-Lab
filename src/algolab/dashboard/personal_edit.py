"""Edit the personal-account risk settings (config/personal.json) from the dashboard.

Same rules as the prop editor: every value goes through PersonalRules, so a refused value saves nothing.
A save writes config/personal.json.bak, replaces the file atomically, and appends a line with the before and
after values to state/personal_changes.jsonl. The route that calls this is gated by DASH_ALLOW_WRITES.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from algolab.framework.personal import NULLABLE, TYPES, PersonalError, PersonalRules, coerce, live_blockers
from algolab.ops import state as st


def _cfg_path(root: Path) -> Path:
    return Path(root) / "config" / "personal.json"


def _load(root: Path) -> dict:
    try:
        return json.loads(_cfg_path(root).read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise PersonalError(f"missing {_cfg_path(root)}") from e
    except json.JSONDecodeError as e:
        raise PersonalError(f"invalid JSON in personal.json: {e}") from e


def get_active(root: Path) -> dict:
    cfg = _load(root)
    rules = PersonalRules.from_dict(cfg.get("rules"))
    return {
        "description": cfg.get("description", ""),
        "rules": cfg["rules"],
        "fields": [{"name": k, "type": TYPES[k].__name__, "nullable": k in NULLABLE} for k in TYPES],
        "live_blockers": live_blockers(rules),
    }


def save_settings(root: Path, updates: dict) -> dict:
    """Validate and save changes. Returns the changes made. Raises PersonalError and saves nothing if refused."""
    cfg = _load(root)
    current = dict(cfg["rules"])
    new = dict(current)
    for k, v in updates.items():
        new[k] = coerce(k, v)                             # raises for unknown names and bad values
    PersonalRules.from_dict(new)                          # full range check, including cross-field rules

    changes = {k: {"from": current.get(k), "to": new[k]} for k in TYPES
               if k in new and new[k] != current.get(k)}
    if not changes:
        return {"changes": {}}

    cfg["rules"] = new
    path = _cfg_path(root)
    shutil.copy2(path, path.with_suffix(".json.bak"))
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)

    st.STATE_DIR.mkdir(parents=True, exist_ok=True)
    line = {"ts": datetime.now(timezone.utc).isoformat(), "changes": changes}
    with (st.STATE_DIR / "personal_changes.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")
    return {"changes": changes}
