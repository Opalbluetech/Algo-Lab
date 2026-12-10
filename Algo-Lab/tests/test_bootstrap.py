"""First-time setup: .env from the template and the key outside the repo. No password is set here. Temp folders only."""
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
    return root


def test_first_run_creates_env_and_key_but_no_password(repo, tmp_path):
    B.bootstrap(root=repo, profile="vps", key_dir=tmp_path / "keys")
    values = S._parse(repo / ".env")
    assert values["ALGOLAB_PROFILE"] == "vps"
    assert values.get("DASH_PASSWORD", "") == ""
    assert values["DASH_ALLOW_WRITES"] == "true"
    assert values["DRY_RUN"] == "true"
    key = Path(values["ALGOLAB_KEY_FILE"])
    assert key.is_file() and key.parent == (tmp_path / "keys")


def test_a_second_run_changes_nothing_that_is_set(repo, tmp_path):
    B.bootstrap(root=repo, key_dir=tmp_path / "keys")
    before = (repo / ".env").read_text()
    B.bootstrap(root=repo, key_dir=tmp_path / "keys")
    assert (repo / ".env").read_text() == before


def test_the_key_must_be_outside_the_repository(repo):
    with pytest.raises(B.BootstrapError, match="inside the repository"):
        B.bootstrap(root=repo, key_dir=repo / "keys")


def test_dry_run_is_never_turned_off_by_setup(repo, tmp_path):
    (repo / ".env").write_text("DRY_RUN=false\n")
    messages = B.bootstrap(root=repo, key_dir=tmp_path / "keys")
    assert S._parse(repo / ".env")["DRY_RUN"] == "false"
    assert any("WARNING: DRY_RUN is not true" in m for m in messages)


def test_the_key_is_not_rewritten_when_it_exists(repo, tmp_path):
    B.bootstrap(root=repo, key_dir=tmp_path / "keys")
    key = Path(S._parse(repo / ".env")["ALGOLAB_KEY_FILE"])
    data = key.read_bytes()
    (repo / ".env").write_text((repo / ".env").read_text().replace(f"ALGOLAB_KEY_FILE={key}", ""))
    B.bootstrap(root=repo, key_dir=tmp_path / "keys")
    assert key.read_bytes() == data     # a new key would make the stored secrets unreadable
