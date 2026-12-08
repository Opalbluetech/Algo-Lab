"""DRY_RUN: only an explicit "false" turns dry run off. A typo keeps dry run on (fail closed)."""
import pytest

from algolab import profile


@pytest.mark.parametrize("value, live", [("false", True), ("False", True), (" FALSE ", True),
                                          ("true", False), ("True", False), ("Flase", False),
                                          ("no", False), ("0", False), ("", False)])
def test_only_an_explicit_false_turns_dry_run_off(monkeypatch, value, live):
    monkeypatch.setenv("DRY_RUN", value)
    assert profile.load_profile("local")["dry_run"] is (not live)


def test_without_the_variable_the_profile_value_is_used(monkeypatch):
    monkeypatch.delenv("DRY_RUN", raising=False)
    assert profile.load_profile("local")["dry_run"] is True
