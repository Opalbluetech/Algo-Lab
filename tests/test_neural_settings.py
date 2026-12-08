"""Neural shell settings: the accounts list. Every file goes to a temp folder."""
import json

import pytest

from algolab.dashboard import neural


@pytest.fixture
def root(tmp_path):
    (tmp_path / "config").mkdir()
    return tmp_path


def test_valid_accounts_are_kept_in_order(root):
    items = [{"name": "Prop 100k", "kind": "prop_challenge"}, {"name": "Demo 40k", "kind": "demo"}]
    saved = neural.save_accounts(items, root, allow_writes=True)
    assert saved == [{**items[0], "enabled": False}, {**items[1], "enabled": False}]
    assert neural.read_accounts(root) == saved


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


def test_enabled_defaults_to_false_and_is_kept(root):
    items = [{"name": "Prop 100k", "kind": "prop_challenge"}, {"name": "Demo 40k", "kind": "demo", "enabled": True}]
    saved = neural.save_accounts(items, root, allow_writes=True)
    assert saved == [{"name": "Prop 100k", "kind": "prop_challenge", "enabled": False},
                     {"name": "Demo 40k", "kind": "demo", "enabled": True}]
    assert neural.read_accounts(root) == saved


@pytest.mark.parametrize("flag", ["yes", 1, None])
def test_enabled_must_be_a_bool(root, flag):
    with pytest.raises(neural.NeuralError, match="enabled"):
        neural.save_accounts([{"name": "Demo", "kind": "demo", "enabled": flag}], root, allow_writes=True)
    assert neural.read_accounts(root) == []
