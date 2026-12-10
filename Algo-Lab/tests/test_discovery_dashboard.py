"""Phase 5 acceptance: dashboard and the empty-JSON error (docs/DISCOVERY_SYMBOL_GENE_PLAN.md, Phase 5).

The page's fetch helper is run in Node against fake responses (skipped if Node is missing).
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from algolab import discovery_factory as df_mod
from algolab import discovery_promote as dp

pytest.importorskip("httpx")
from cryptography.fernet import Fernet  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from algolab.dashboard import api, owner  # noqa: E402
from algolab.ops import state as st  # noqa: E402

TEMPLATE = Path(__file__).resolve().parents[1] / "src/algolab/dashboard/templates/discovery.html"
PW = "correct-horse"


@pytest.fixture
def client(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    key = tmp_path / "key"
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    monkeypatch.setattr(st, "STATE_DIR", state)
    monkeypatch.setattr(owner.S, "_key_path", lambda: key)
    monkeypatch.setattr(api, "ROOT", tmp_path)
    return TestClient(api.app, raise_server_exceptions=False)


def _signed_in(client):
    assert client.post("/api/auth/signup", json={"username": "owner", "password": PW}).status_code == 200
    return client


def _report(root, candidates):
    rep = root / "reports"
    rep.mkdir(parents=True, exist_ok=True)
    (rep / "discovery.json").write_text(json.dumps({"candidates": candidates}), encoding="utf-8")


def _good_candidate():
    fw = np.ones(len(df_mod.FAM_NAMES)) / len(df_mod.FAM_NAMES)
    g = df_mod.random_genome(np.random.default_rng(1), fw, ["EURUSD"])
    return {"symbol": g["symbol"], "tf": "H1", "score": 5.0, "trades": 40,
            "test": {"pf": 1.3}, "genome": g}


# ---- the bank endpoint: always JSON -----------------------------------------------------------

def test_no_owner_yet_answers_json_503(client):
    r = client.get("/api/bank")
    assert r.status_code == 503 and r.headers["content-type"].startswith("application/json")


def test_signed_out_api_answers_json_401(client):
    _signed_in(client)
    client.cookies.clear()
    r = client.get("/api/bank")
    assert r.status_code == 401 and r.json()["detail"] == "login required"


def test_no_report_and_corrupt_report_both_answer_json_rows(client, tmp_path):
    _signed_in(client)
    r = client.get("/api/bank")
    assert r.status_code == 200 and r.json() == {"rows": []}
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "discovery.json").write_text("{not json", encoding="utf-8")
    r = client.get("/api/bank")
    assert r.status_code == 200 and r.json() == {"rows": []}


def test_malformed_candidate_is_isolated_and_the_rest_still_show(client, tmp_path):
    _signed_in(client)
    bad = {"symbol": "EURUSD", "tf": "H1", "score": 1, "genome": {"fam": "donchian", "hold": None}}
    _report(tmp_path, [bad, _good_candidate()])
    r = client.get("/api/bank")
    assert r.status_code == 200
    rows = r.json()["rows"]
    assert len(rows) == 2
    assert rows[0]["status"].startswith("unreadable") and rows[0]["can_promote"] is False
    assert rows[1]["can_promote"] is True                    # the good one is still promotable


def test_bank_failure_inside_the_app_still_answers_json(client, monkeypatch):
    _signed_in(client)
    monkeypatch.setattr(dp, "bank_rows", lambda root: (_ for _ in ()).throw(RuntimeError("boom")))
    r = client.get("/api/bank")
    assert r.status_code == 500 and r.headers["content-type"].startswith("application/json")
    assert r.json()["detail"] == "bank unreadable: RuntimeError" and r.json()["rows"] == []


# ---- the weights endpoint: real numbers only -----------------------------------------------------

def test_weights_missing_bank_is_empty_not_invented(tmp_path):
    assert dp.weights_view(tmp_path) == {"family": {}, "symbol": {}, "error": None}


def test_weights_come_from_the_gene_bank_sorted_and_cleaned(client, tmp_path):
    _signed_in(client)
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "discovery_gene_bank.json").write_text(json.dumps({
        "weights": {"donchian": 0.2, "hm_cross": 0.5, "bad": "x", "neg": -1},
        "symbol_weights": {"GBPUSD": 0.3, "EURUSD": 0.7}}), encoding="utf-8")
    r = client.get("/api/discovery/weights").json()
    assert list(r["family"]) == ["hm_cross", "donchian"]      # sorted, bad and negative values dropped
    assert r["symbol"] == {"EURUSD": 0.7, "GBPUSD": 0.3}
    assert r["error"] is None


def test_corrupt_or_non_object_gene_bank_reports_an_error_never_numbers(client, tmp_path):
    _signed_in(client)
    (tmp_path / "state").mkdir(exist_ok=True)
    gb = tmp_path / "state" / "discovery_gene_bank.json"
    gb.write_text("{broken", encoding="utf-8")
    r = client.get("/api/discovery/weights").json()
    assert r["family"] == {} and r["symbol"] == {} and r["error"].startswith("gene bank unreadable")
    gb.write_text("[1, 2]", encoding="utf-8")
    assert "not a JSON object" in client.get("/api/discovery/weights").json()["error"]


# ---- atomic writes --------------------------------------------------------------------------------

def test_write_atomic_replaces_and_leaves_no_temp_file(tmp_path):
    target = tmp_path / "bank.json"
    df_mod.write_atomic(target, '{"a": 1}')
    df_mod.write_atomic(target, '{"a": 2}')
    assert json.loads(target.read_text()) == {"a": 2}
    assert not (tmp_path / "bank.json.tmp").exists()


def test_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    target = tmp_path / "bank.json"
    df_mod.write_atomic(target, '{"a": 1}')

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(df_mod.os, "replace", boom)
    with pytest.raises(OSError):
        df_mod.write_atomic(target, '{"a": 2}')
    assert json.loads(target.read_text()) == {"a": 1}       # old, valid file survives


# ---- the page's fetch helper, run in Node ------------------------------------------------------------

def _page_helper():
    html = TEMPLATE.read_text(encoding="utf-8")
    m = re.search(r"/\*BEGIN getJSON\*/(.*?)/\*END getJSON\*/", html, re.S)
    assert m, "getJSON helper markers missing from discovery.html"
    return m.group(1)


NODE_CASES = r"""
const assert = require('assert');
globalThis.window = { location: { href: '' } };
%s
const resp = (status, body) => ({ status, ok: status >= 200 && status < 300, text: async () => body });
(async () => {
  // 200 with JSON
  assert.deepStrictEqual(await getJSON('x', async () => resp(200, '{"rows":[1]}')), { rows: [1] });
  // empty 502 from a proxy: readable message, never "Unexpected end of JSON input"
  await assert.rejects(getJSON('x', async () => resp(502, '')), e => /HTTP 502/.test(e.message) && !/Unexpected end/.test(e.message));
  // HTML page (e.g. a redirect followed to the sign-in page): readable message
  await assert.rejects(getJSON('x', async () => resp(200, '<!doctype html><html>')), e => /no JSON/.test(e.message));
  // error with a JSON detail: the detail is shown
  await assert.rejects(getJSON('x', async () => resp(500, '{"detail":"bank unreadable: TypeError"}')), e => e.message === 'bank unreadable: TypeError');
  // signed out: goes to the sign-in page
  await assert.rejects(getJSON('x', async () => resp(401, '{"detail":"login required"}')), e => e.message === 'signed out');
  assert.strictEqual(window.location.href, 'login');
  console.log('OK');
})().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_page_fetch_helper_handles_empty_html_401_and_error_bodies():
    code = NODE_CASES % _page_helper()
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "OK" in out.stdout


def test_page_never_parses_a_raw_fetch_and_polls_are_guarded():
    html = TEMPLATE.read_text(encoding="utf-8")
    assert "await (await fetch" not in html and ".json()" not in html
    assert "bankBusy" in html and "weightsBusy" in html          # one request at a time per panel
    assert 'id="sw"' in html and 'id="fw-src"' in html           # symbol panel next to family weights
    assert "api/discovery/weights" in html
    assert "'symbol'" in html                                    # symbol column in the bank table header
