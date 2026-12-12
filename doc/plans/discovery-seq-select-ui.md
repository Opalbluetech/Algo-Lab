# Plan: Discovery page, Seq select tab (items 1–6)

Status: implemented on branch `discovery-seq-ui` (see the commit log). Items 7 and 8 from the request are
covered as described below.

## What the owner asked for
1. A Seq select tab on the Discovery page: the best candidates (strategy, symbol, MTF/HTF/LTF, PF) with Validate and Live buttons.
2. A full table of every result (5 strategies × symbols × 4 triples), with the reason each one did not pass.
3. Checkbox dropdowns for symbols, strategies and timeframes (no filters, per the owner's earlier decision).
4. Wire the page to live data (journal numbers and framework state per candidate).
5. The same live wiring for the existing Discovery view.
6. Remove the symbols list from Trade setup; symbols are chosen on Discovery.
7. Add the MTF/HTF/LTF and symbol choices to the Discovery page.
8. Fix the main dashboard layout (blocks shifting and collapsing).

## Decisions taken (owner did not answer; these are defaults, change them if wrong)
- Filters are not on the Seq select tab.
- Live flips one entry's `enabled` flag, only after its own validation passes and its symbol is enabled. It never
  changes `DRY_RUN`. A confirmation prompt is shown first.
- Symbol choices come from the bot list, the ops list, and `config/symbols.json` when it exists. A symbol with no
  CSV for every timeframe of a triple is shown but cannot be chosen.
- Triples are generated from the chosen timeframes (ltf must be the lowest). The four configured triples are
  ticked by default.
- A run saves results to `state/seq_select_results.json` only. It never writes `framework.json`.

## Fix found while building Live (validation key)
The strategy validation record was keyed on type and params only. Validating `seq_ocl` on EURUSD would have
passed `seq_ocl` on GBPUSD, and every triple of one type shared one record. Keyed (`seq_*`) entries now include
the symbol and triple in their key and fingerprint. Legacy entries without a symbol keep their old key.
Consequence: keyed entries staged before this change need validating again before they can be enabled.

## Phases and files
| Phase | Change | Files |
|---|---|---|
| 1 | Layout: rows size to content; list panels scroll inside a fixed max height; header no longer stretches | templates/live.html |
| 2 | Selection saves every result; choice checks; job runner; find-or-stage; read-only view | framework/seq_select.py, dashboard/seq_jobs.py, dashboard/seq_view.py |
| 3 | Seq select tab and its tables | templates/discovery.html |
| 4 | Checkbox dropdowns; triple generation | templates/discovery.html |
| 5 | Live numbers from the journal per strategy and symbol; job polling | dashboard/seq_view.py, discovery.html |
| 6 | Symbols removed from Trade setup; symbol add on Discovery | dashboard/trade_setup.py, live.html, api.py |
| Key fix | Per-symbol, per-triple validation key | framework/scope.py |

## Routes added
`GET /api/seq/options`, `GET /api/seq/results`, `GET /api/seq/job`, `POST /api/seq/run`,
`POST /api/seq/validate`, `POST /api/seq/enable`, `POST /api/scope/symbol/{symbol}/add`.
Writes need `DASH_ALLOW_WRITES=true`.

## Known limits
- Live numbers are per strategy and symbol, across all triples: the journal does not record the triple of a closed trade.
- The layout was checked in headless Chromium with mocked API responses, not with live data. Shifting caused by
  a real 5-second refresh still needs a check on the running dashboard.
- The Seq select tab's run takes minutes on real history; it runs in a child process and the page polls it.
- Six tests fail on `main` before these changes (autotune refusals, fixed-seed replay, and one seq_* config test). They are unchanged.

## Tests
`tests/test_seq_select_ui.py` (new, 24 tests), `tests/test_trade_setup.py` (symbols removed from the setup
tests). The existing seq_select, scope, discovery and dashboard tests pass.
