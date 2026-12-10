"""The model file is unpickled by joblib, so it loads only when it matches the SHA-256 written at save time."""
import pytest

from algolab.ml import model as M


@pytest.fixture
def model_file(tmp_path, monkeypatch):
    f = tmp_path / "trade_filter.joblib"
    monkeypatch.setattr(M, "MODEL_FILE", f)
    return f


def test_save_then_load_round_trips_when_the_checksum_matches(model_file):
    M.save({"weights": [1, 2, 3]})
    assert M.checksum_file().exists()
    assert M.load() == {"weights": [1, 2, 3]}


def test_a_tampered_model_is_refused(model_file):
    M.save({"weights": [1]})
    model_file.write_bytes(model_file.read_bytes() + b"x")       # someone changed the file after approval
    with pytest.raises(M.ModelIntegrityError, match="does not match"):
        M.load()


def test_a_model_without_a_checksum_is_refused(model_file):
    M.save({"weights": [1]})
    M.checksum_file().unlink()
    with pytest.raises(M.ModelIntegrityError, match="no checksum"):
        M.load()


def test_no_model_file_loads_as_none(model_file):
    assert M.load() is None


def test_remove_takes_the_checksum_with_the_model(model_file):
    M.save({"weights": [1]})
    M.remove()
    assert not model_file.exists() and not M.checksum_file().exists()
    assert M.load() is None
