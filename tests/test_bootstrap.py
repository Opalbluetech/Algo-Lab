"""First-time setup: .env from the template, the key outside the repo, the owner password. Temp folders only."""
import shutil
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))          # scripts/ is not on the package path; CI sets only PYTHONPATH=src

from algolab.ops import secrets as S  # noqa: E402
from scripts import bootstrap as B  # noqa: E402


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    shutil.copyfile(REPO / ".env.example", root / ".env.example")
    monkeypatch.delenv("ALGOLAB_OWNER_PASSWORD", raising=False)
    monkeypatch.delenv("DASH_PASSWORD", raising=False)
    return root


PW = "correct-horse-battery"


def test_first_run_creates_env_key_and_owner_password(repo, tmp_path):
    B.bootstrap(root=repo, profile="vps", key_dir=tmp_path / "keys", password=PW)
    values = S._parse(repo / ".env")
    assert values["ALGOLAB_PROFILE"] == "vps"
    assert values["DASH_PASSWORD"] == PW
    assert values["DASH_ALLOW_WRITES"] == "true"
    assert values["DRY_RUN"] == "true"
    key = Path(values["ALGOLAB_KEY_FILE"])
    assert key.is_file() and key.parent == (tmp_path / "keys")


def test_a_second_run_changes_nothing_that_is_set(repo, tmp_path):
    B.bootstrap(root=repo, key_dir=tmp_path / "keys", password=PW)
    before = (repo / ".env").read_text()
    key_before = S._parse(repo / ".env")["ALGOLAB_KEY_FILE"]
    B.bootstrap(root=repo, key_dir=tmp_path / "keys", password="another-password-1")
    assert S._parse(repo / ".env")["DASH_PASSWORD"] == PW
    assert S._parse(repo / ".env")["ALGOLAB_KEY_FILE"] == key_before
    assert (repo / ".env").read_text() == before


def test_the_key_must_be_outside_the_repository(repo):
    with pytest.raises(B.BootstrapError, match="inside the repository"):
        B.bootstrap(root=repo, key_dir=repo / "keys", password=PW)


def test_a_short_password_is_refused_and_nothing_is_written_for_it(repo, tmp_path):
    with pytest.raises(B.BootstrapError, match="at least"):
        B.bootstrap(root=repo, key_dir=tmp_path / "keys", password="short")
    assert S._parse(repo / ".env").get("DASH_PASSWORD", "") == ""


def test_no_password_and_no_terminal_means_no_default(repo, tmp_path, monkeypatch):
    with pytest.raises(B.BootstrapError, match="no owner password"):
        B.bootstrap(root=repo, key_dir=tmp_path / "keys", prompt=False)


def test_the_password_can_come_from_the_environment(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("ALGOLAB_OWNER_PASSWORD", PW)
    B.bootstrap(root=repo, key_dir=tmp_path / "keys", prompt=False)
    assert S._parse(repo / ".env")["DASH_PASSWORD"] == PW


def test_dry_run_is_never_turned_off_by_setup(repo, tmp_path):
    (repo / ".env").write_text("DRY_RUN=false\n")
    messages = B.bootstrap(root=repo, key_dir=tmp_path / "keys", password=PW)
    assert S._parse(repo / ".env")["DRY_RUN"] == "false"
    assert any("WARNING: DRY_RUN is not true" in m for m in messages)


def test_the_key_is_not_rewritten_when_it_exists(repo, tmp_path):
    B.bootstrap(root=repo, key_dir=tmp_path / "keys", password=PW)
    key = Path(S._parse(repo / ".env")["ALGOLAB_KEY_FILE"])
    data = key.read_bytes()
    (repo / ".env").write_text((repo / ".env").read_text().replace(f"ALGOLAB_KEY_FILE={key}", ""))
    B.bootstrap(root=repo, key_dir=tmp_path / "keys", password=PW)
    assert key.read_bytes() == data     # a new key would make the stored secrets unreadable
