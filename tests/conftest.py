"""Shared test fixtures.

Every test runs with its own state folder. Traded-signal keys, journal, positions and kill switch are
persisted by design, so without this they leak between tests and between runs (and into the real state/)."""
import pytest

from algolab.ops import journal
from algolab.ops import pipeline
from algolab.ops import state as ops_state


@pytest.fixture(autouse=True)
def isolated_reports(tmp_path, monkeypatch):
    """Cycle reports go to a temp folder: the dashboard scanner log reads them, so test runs must not write to reports/."""
    monkeypatch.setattr(pipeline, "REPORT_DIR", tmp_path / "reports")


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(ops_state, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(journal, "STATE_DIR", None)
    return tmp_path / "state"


OWNER_USER = "owner"
OWNER_PASSWORD = "correct-horse"  # 13 characters: at least the 12 the owner account requires


@pytest.fixture
def owner_account(tmp_path, monkeypatch):
    """An owner account in a temp state folder, with a temp owner-only encryption key. Returns the password.
    Tests never touch the real state/ folder."""
    from cryptography.fernet import Fernet
    from algolab.dashboard import owner, sessions
    from algolab.ops import state as st
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    key = tmp_path / "key"
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    monkeypatch.setattr(st, "STATE_DIR", state_dir)
    monkeypatch.setattr(owner.S, "_key_path", lambda: key)
    sessions.store.drop_all()
    owner.create(OWNER_USER, OWNER_PASSWORD)
    yield OWNER_PASSWORD
    sessions.store.drop_all()



@pytest.fixture(autouse=True)
def fresh_login_state():
    """The login lockout and the browser sessions are process-wide. Reset both so one test's wrong
    passwords cannot lock out the next."""
    from algolab.dashboard import security, sessions
    security._limiter = None
    sessions.store.drop_all()
    yield
    security._limiter = None
    sessions.store.drop_all()
