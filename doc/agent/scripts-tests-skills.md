# `scripts/`, `tests/`, `skills/`

## `scripts/`
- `run_optimize.py`: runs autotune.
- `run_dashboard.py`: Docker dashboard service.
- `check_mt5.py`, `check_anthropic.py`: connection checks. Do not print secrets.
- `export_symbols.py`: exports the symbol list.
- `backup.sh`: backup. Verify restores as well.
- `windows/`: Windows helper scripts (`run_dashboard.bat`, `upload_env.bat`).

## `tests/`
- Run the suite: `PYTHONPATH=src python -m pytest -q` (280 passed, 1 skipped at last count).
- `conftest.py` gives each test its own state folder. Tests must not write to the real `state/`.
- Audit items need a regression test each. Several audit-named test files already exist (`test_audit_fixes.py`, `test_round2_fixes.py`, `test_fixes_1_to_8.py`). Check them before adding new ones.

## `skills/`
- `multi-agent-frontline/`: skill for the advisory multi-agent flow. Advisory only, same rules as `agent/`.
