"""A12 step 3: inside a replay run, a state write whose text equals the last text this run wrote to the same file
is skipped. Outside a replay run every write happens, as before (live trading never skips)."""
import pytest

from algolab.ops import state as S


@pytest.fixture
def writes(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "STATE_DIR", tmp_path)
    calls = []
    real = S.atomic_write_text

    def counting(path, text):
        calls.append(path.name)
        real(path, text)

    monkeypatch.setattr(S, "atomic_write_text", counting)
    return calls


def test_inside_a_replay_run_an_unchanged_write_is_skipped(writes, tmp_path):
    with S.skip_unchanged_writes():
        S.write_json("risk.json", {"peak": 10000})
        S.write_json("risk.json", {"peak": 10000})
        S.write_json("risk.json", {"peak": 10050})
    assert writes == ["risk.json", "risk.json"]
    assert S.read_json("risk.json") == {"peak": 10050}


def test_outside_a_replay_run_every_write_happens(writes):
    S.write_json("risk.json", {"peak": 10000})
    S.write_json("risk.json", {"peak": 10000})
    assert writes == ["risk.json", "risk.json"]


def test_the_skip_ends_with_the_replay_run(writes):
    with S.skip_unchanged_writes():
        S.write_json("a.json", {"x": 1})
    S.write_json("a.json", {"x": 1})
    assert writes == ["a.json", "a.json"]


def test_a_file_deleted_inside_the_run_is_written_again(writes, tmp_path):
    with S.skip_unchanged_writes():
        S.write_json("a.json", {"x": 1})
        (tmp_path / "a.json").unlink()
        S.write_json("a.json", {"x": 1})
    assert writes == ["a.json", "a.json"]
    assert S.read_json("a.json") == {"x": 1}
