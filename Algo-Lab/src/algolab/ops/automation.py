"""The automation switch: whether the scheduled live cycle may run at all.

Off by default: a missing or unreadable file means off (fail closed). The dashboard's Start turns it on and
Stop turns it off. It is separate from the kill switch: the kill switch blocks orders, this switch stops the
cycle itself. Either one is enough to stop trading, and both must allow it before an order is placed."""
from __future__ import annotations

from algolab.ops import state as st

FILE = "automation.json"


def is_enabled() -> bool:
    try:
        data = st.read_json(FILE, {}, strict=True)
    except st.StateCorrupt:
        return False
    return isinstance(data, dict) and data.get("enabled") is True


def set_enabled(enabled: bool, by: str) -> dict:
    data = {"enabled": bool(enabled), "ts": st.now_utc().isoformat(), "by": by}
    st.write_json(FILE, data)
    return data
