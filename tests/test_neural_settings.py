"""Neural shell settings: the accounts list and the feedback approval gate. Every file goes to a temp folder."""
import json

import pytest

from algolab.dashboard import neural


@pytest.fixture
def root(tmp_path):
    (tmp_path / "config").mkdir()
    return tmp_path


def test_valid_accounts_are_kept_in_order(root):
    items = [{"name": "Prop 100k", "kind": "prop_challenge"}, {"name": "Demo 40k", "kind": "demo"}]
    assert neural.save_accounts(items, root, allow_writes=True) == items
    assert neural.read_accounts(root) == items


@pytest.mark.parametrize("bad", [
    [{"name": "", "kind": "demo"}],
    [{"name": "-start", "kind": "demo"}],
    [{"name": "Acme/1", "kind": "demo"}],
    [{"name": "Demo", "kind": "crypto"}],
    [{"name": "Demo", "kind": "demo"}, {"name": "demo", "kind": "funded"}],
    [{"name": "x" * 41, "kind": "demo"}],
    [{"name": f"A{i}", "kind": "demo"} for i in range(11)],
    "not a list",
])
def test_bad_accounts_are_refused_and_nothing_is_written(root, bad):
    with pytest.raises(neural.NeuralError):
        neural.save_accounts(bad, root, allow_writes=True)
    assert neural.read_accounts(root) == []


def test_saving_needs_writes_enabled(root):
    with pytest.raises(neural.NeuralError, match="DASH_ALLOW_WRITES"):
        neural.save_accounts([{"name": "Demo", "kind": "demo"}], root, allow_writes=False)


def test_feedback_gate_defaults_on_and_keeps_other_dashboard_keys(root):
    assert neural.read_feedback_gate(root) is True
    (root / "config" / "dashboard.json").write_text(json.dumps({"cycle_pause_seconds": 300}))
    assert neural.save_feedback_gate(False, root, allow_writes=True) is False
    assert neural.read_feedback_gate(root) is False
    saved = json.loads((root / "config" / "dashboard.json").read_text())
    assert saved == {"cycle_pause_seconds": 300, "feedback_approval": False}


def test_feedback_gate_refuses_non_booleans(root):
    with pytest.raises(neural.NeuralError):
        neural.save_feedback_gate("yes", root, allow_writes=True)
