# Discovery Factory: Symbol Gene Upgrade - Implementation Plan

Status: PHASES 0-7 DONE on feature/discovery-symbol-gene-phase1 (not pushed). This file is updated at the end of every phase, before each commit.

Last updated: 2026-12-09

## 1. Goal

Today the Discovery Factory runs one genetic search per (symbol, timeframe) file. The symbol is not a gene.
The goal is to make the symbol a gene inside the same genome as the strategy family and parameters, so one
search decides which symbol, which family and which parameters work best together.

Nothing here makes a strategy live. Discovery stays REPORT ONLY. A person still promotes a candidate (disabled),
runs `algolab validate`, and enables it by hand.

## 2. Current genome (confirmed from `src/algolab/discovery_factory.py`)

```
{ fam: str,  p: {family params},      # 21 families
  flt: str,  fp: {filter params},     # 8 filters
  sl: float (0.8-4.0 ATR), tp: float (0.8-6.0 ATR),
  hold: int (fixed 500), dir: 0 | 1 | -1 }
```

- There is no `symbol` gene. Symbol and timeframe belong to the dataset (`Data`, one `Engine` per file).
- Splits are 60/20/20 by bar index inside each file's first 90%. The last 10% is SEALED per file.
- `run_bt_loop` (Numba) works on raw arrays and does not know about symbols.
- `numeric_keys` only returns `p`, `fp` and the exits, so nudge and hill climb never change `fam` or `flt`.

## 3. Decisions (defaults, change only if the owner says so)

1. **Weights panel uses real data.** The Family weights panel and the canvas in `discovery.html` are a simulation.
   Add `GET /api/discovery/weights` that reads the real gene bank and show both Family and Symbol weights from it.
   The mock stays only as a labelled fallback.
2. **No hold-out leakage into breeding.** Symbol weights are updated from (a) the train top-share inside a run
   (same as families) and (b) candidates that passed the nudge gate, which is BEFORE hold-out. Hold-out results
   never steer the next search. Every symbol keeps a minimum weight of 5% so the weights cannot collapse.
3. **One evolution per timeframe.** The symbol gene spans every symbol that has a file for that timeframe.
   Timeframe is not a gene.
4. **Sealed data stays sealed.** The shared split cutoff is the EARLIEST per-file 90% timestamp. No bar that any
   per-file rule seals is ever read. Checked against `optimize/autotune.py` before coding.
5. **No gate is loosened.** More symbols means more trials, so selection bias grows. The hold-out ledger counts
   uses per (symbol, timeframe, window).
6. **Single-symbol runs behave as today.** The symbol gene is then a constant.

## 4. Files to change

| File | Change |
|---|---|
| `src/algolab/discovery_factory.py` | Symbol gene, multi-symbol `Market` container, routing, aligned splits, symbol weights, atomic writes, legacy gene-bank migration |
| `src/algolab/discovery_promote.py` | Read symbol from the genome, handle legacy candidates without it |
| `src/algolab/dashboard/api.py` | Harden `/api/bank`, add `/api/discovery/weights` |
| `src/algolab/dashboard/templates/discovery.html` | Symbol on bank rows, Symbol weights panel, safe fetch |
| `src/algolab/framework/strategies/discovered.py` | Optional check: `genome["symbol"] == only_symbol` |
| `tests/test_discovery_symbol_gene.py` (new) | Tests for every phase below |
| `tests/test_discovery_live_wiring.py` | Small update to the `_genome` helper |
| `docs/DISCOVERY_SYMBOL_GENE_PLAN.md` (this file) | Status updates |
| `doc/agent/dashboard.md` | Note about the new weights endpoint |

Not touched: `run_bt_loop`, `run_bt_vec` (the oracle), the live adapter, `cli.py`.

## 5. Phases

Each phase ends with: run tests, review the diff, update this file, commit, push, verify the remote.

### Phase 0 - Plan and baseline (done)
- [x] Inspect the repo, confirm the genome schema, list files.
- [x] Write this plan.
- [x] Install `numba` in the workspace and record the baseline: all existing discovery tests pass.

### Phase 1 - Symbol gene in the genome (done, branch feature/discovery-symbol-gene-phase1)
Result: 13 new tests in tests/test_discovery_symbol_gene.py pass. Discovery suite: 63 passed (50 baseline + 13).
Python 3.12 in the workspace; pyproject requires 3.13 (not yet verified on 3.13).
Scope: only genome functions changed. Engine, breed and run_gates are not wired yet (Phase 2).
- [x] Add `symbol` to `random_genome`, `_pinned_genome`, `repair`, `valid_genome`.
- [x] `mutate`: change symbol with probability `rate * 0.15`, drawn from the symbol weights.
- [x] `crossover`: symbol and strategy parameters swap independently.
- [x] `random_genome(rng, fw)` keeps working without symbols (backward compatible for existing tests).
- [x] Confirm `nudge`, `local_opt` and `--pin` never change `symbol`, `fam` or `flt`.

Acceptance: 1000-genome population has valid symbols only. After 500 nudges and 500 hill-climb steps,
`symbol`, `fam` and `flt` are unchanged. Crossover can produce a child with parent A's symbol and parent B's params.

### Phase 2 - Multi-symbol data and routing (done)
Result: tests/test_discovery_multisymbol.py, 12 tests pass. Discovery suite: 75 passed.
Built: Engine holds one SymbolView per symbol and routes each genome by its symbol gene. Shared window by time:
end = earliest per-file seal, start = latest first bar. One search per timeframe, breed wires the symbol gene
only when there is more than one symbol (single-symbol runs are unchanged).
Open: decision 4 said to check optimize/autotune.py for the seal rule; that file was not read (outside the
scope set for this phase). Benchmark is only a 1-family sanity check on synthetic data (about 0.1 ms per
evaluation, both paths); a proper evaluations-per-second benchmark on real CSVs is still needed.
Ledger key is per market (EURUSD+GBPUSD|M15|window); Phase 3 refines it.
- [x] Load every symbol file for the timeframe at startup, one `Ind` per symbol, indexed by symbol.
- [x] Shared date cutoffs for TRAIN 60 / VAL 20 / TEST 20 / SEALED 10 (decision 4).
- [x] `Engine.trades` and `sig_fill` pick the arrays and the cost of `g["symbol"]`.
- [x] Per-symbol cost is always used (spread, commission, slippage as already configured).
- [x] Benchmark: evaluations per second vs the single-symbol baseline. No visible slowdown.

Acceptance: genome on symbol B produces exactly the trades a single-symbol run on B produces.
No bar after the shared sealed cutoff is read (test checks the maximum timestamp used).

### Phase 3 - Gates stay protected (done)
Result: tests/test_discovery_gates_symbol.py, 4 tests pass. Discovery suite: 79 passed.
Built: nudge and hill climb skip fixed genes (the hold cap), so they never draw for it. A spy test checks that every
gate call (validation, random baseline, Monte Carlo, nudge, hold-out) uses the candidate's own symbol arrays.
Hold-out ledger is per symbol: key SYM|TF|window (same as the old key for one symbol). A symbol that reached the
hold-out is counted; if any symbol is used up, the whole market is refused (fail closed).
Limits: (a) the shared window starts at the latest first bar, so changing the symbol set changes the window and
resets the hold-out count for that market. A clean fix needs a fixed window per symbol (decide with owner).
(b) nudge no longer draws for the hold gene, so the random sequence of nudge runs differs from before Phase 3.
(c) Gate thresholds are unchanged. Routing is verified on synthetic data only.
- [x] NUDGE +/-15%: only numeric `p`, `fp`, `sl`, `tp`. `symbol`, `fam`, `flt` locked.
- [x] BEAT RANDOM >= 90%: the random baseline uses the same symbol arrays, cost and exits as the candidate.
- [x] MONTE CARLO and HOLD-OUT use the candidate's own symbol slices.
- [x] OPTIMIZE (hill climb): numeric parameters only.
- [x] Hold-out ledger counted per (symbol, timeframe, window).

Acceptance: a test with a strongly trending symbol shows the random baseline on that symbol is as strong as the
candidate's drift would suggest (no false pass from a baseline on another symbol).

### Phase 4 - Symbol weights feedback loop (done)
Result: tests/test_discovery_symbol_weights.py, 10 tests pass. Discovery suite: 89 passed.
Built: symbol weights in the gene bank (bank["symbol_weights"], keyed by symbol, shared across timeframes).
In-run: 0.8 old + 0.2 share of the top genomes' symbols each generation, as for families. Post-gate: after the
nudge gate and before the hold-out, 0.5 prior + 0.5 nudge-survivor share (hold-out never feeds it). Floor 5% per
symbol, applied exactly (floor + (1 - n*floor) * p). Old SYM|TF elites are migrated at seed time, injecting the
symbol from the key; the bank is not rewritten.
Converged example: one symbol always winning gives leader 0.6875 and each loser 0.15625 (not the floor), because
the 0.8/0.2 rule keeps losers above the floor. The floor only bites when the share is exactly zero for a long time
and the blend is applied once more.
Limits: (a) weights are keyed by symbol only, so a symbol's weight is shared across timeframes. (b) Nudge survivors
are known only after breeding, so the post-gate weights take effect in the NEXT run, not this one.
(c) Routing and weights are verified on synthetic data only.
- [x] `symbol_weights` stored in the gene bank next to family `weights`.
- [x] In-run update: same 0.8 / 0.2 rule as families, from the train top share.
- [x] Post-gate update from nudge-stage survivors only (decision 2). 5% floor per symbol.
- [x] Legacy gene bank ("SYM|TF" elites) is migrated by injecting the symbol from the key.

Acceptance: weights always sum to 1, never go below the floor, and old gene-bank files load without error.

### Phase 5 - Dashboard and the empty JSON error (done)
Result: tests/test_discovery_dashboard.py, 12 tests pass (the page's fetch helper runs in Node 22).
Reproduced through the real app: no owner 503 JSON; signed out 401 JSON; corrupt report and no report 200 JSON;
malformed candidate (hold=null) gave a 500 plain-text body 'Internal Server Error'; signed-out page fetch followed
the redirect to HTML. No path inside the app returns an EMPTY 200. 'Unexpected end of JSON input' needs an empty
body, most likely an empty 502/504 from a proxy or tunnel during a restart. The page called .json() without a
status check, so any such body showed that message. Fixed: the page checks the status, reads text first, sends
401 to sign-in, and shows the detail. The app never returns an empty or plain-text body now (bad candidates become
'unreadable' rows). The external cause is NOT fixed by code here: if a proxy returns empty 502s, check the tunnel.
Real weights: /api/discovery/weights reads the gene bank; the family panel is simulated only until real weights exist.
Symbol column was already in the bank table; the bank is a table, not cards, so the symbol is a column.
Atomic writes: gene bank, report, ledger and CSV (temp file then replace).
Open: a corrupt gene bank still resets silently in load_bank() (audit H3 pattern). Not changed in this phase.
- [x] `/api/bank` never returns an empty or non-JSON body, even if `bank_rows` fails.
- [x] `GET /api/discovery/weights` returns real family and symbol weights.
- [x] `discovery.html`: symbol column on the Candidate bank, Symbol weights panel next to Family weights,
      fetch checks `response.ok`, reads text before parsing, guards `rows`, no overlapping polls,
      redirects to `/login` on 401.
- [x] Reproduce the original error with a test client first (no report, corrupt report, wrong JSON type,
      no owner). If the trigger is outside the app (for example a proxy restart) it is reported as such,
      not claimed as fixed.
- [x] Report and gene-bank writes become atomic (write a temp file, then replace).

### Phase 6 - Verification and handover (done)
- [x] Full test run: 1818 passed, 2 skipped, 0 failed. (The first run had 19 failures from packages missing in the
      workspace, `qrcode` and `optuna`, installed and rerun. No code change.)
- [x] Synthetic multi-symbol end-to-end run through the real entry point (`algolab.discovery_factory`, two symbols,
      one H1 search, shared window, sealed cutoff printed). Report: candidate and genome both carry `symbol`.
      Ledger key per symbol (`EURUSD|H1|window`). Gene bank: symbol weights sum to 1 and each is at least 5 %.
- [x] Promote still produces a DISABLED entry with `only_symbol` equal to the genome symbol; framework `enabled` stays false.
- [x] Plan updated, doc/agent/dashboard.md updated.

## 5b. Phase 7 - Three timeframes per genome (MTF / HTF / LTF)

Status: DONE (approved by owner). Hierarchy as the owner set it: MTF > HTF > LTF. MTF is the HIGHEST timeframe
(example MTF = H4, HTF = H1, LTF = M15). The names follow that rule.

Decisions (owner, final):
- A. Alignment: conservative. An MTF or HTF bar is used only if it closed at or before the LTF bar's OPEN.
- B. Pool: `mtf` and `htf` are drawn only from the config `timeframes` list.
- C. Missing files: a symbol is dropped for that (mtf, htf) pair only, and the dropped symbols are printed.
- D. MTF and HTF are both FILTERS: `mflt`/`mfp` and `hflt`/`hfp`. No new signal family.
- E. Numeric parameters `mfp` and `hfp` are nudged (+/-15 %) and hill-climbed. `mtf`, `htf`, `mflt`, `hflt`
      and `symbol` are locked in nudge and hill climb.
- F. Data available: M5, M15, H1, H4, D1. Default `timeframes` becomes that list.

Consequences:
- A run is per LTF. LTF runs with fewer than two timeframes above them in the pool are skipped with a printed reason.
- Every genome of a multi-timeframe run has ltf, mtf, htf, symbol, mflt, mfp, hflt, hfp. Legacy single-timeframe
  genomes stay valid only in single-timeframe runs, which no longer occur by default.
- Hierarchy is enforced in repair() (raises on violation), valid_genome(), and by construction in mutate() and crossover().
- Live cannot run these genomes yet. live_compatible() refuses any genome with mtf set.

Phase 7 steps:
- [x] Schema: ltf, mtf, htf, mflt, mfp, hflt, hfp. Filter sets: MTF and HTF use the same filters as LTF except session.
- [x] TFSpace: valid (mtf, htf) pairs from the pool, and symbols with files for all three timeframes per pair.
- [x] Alignment: align index by completed-bar time (open + delta <= LTF open). AlignedInd exposes the Ind methods.
- [x] Engine: higher-timeframe views per symbol, sealed cutoff across all timeframes, t_start after every first bar.
- [x] Genes: random, pinned, repair, valid, mutate, crossover, nudge, hill climb.
- [x] Gates: beat-random applies the candidate's mflt and hflt to the random baseline.
- [x] Live refusal and tests. Acceptance: 1000 genomes all valid; no lookahead; sealed bars never read.

Result:
- tests/test_discovery_timeframes.py: 15 tests pass. Discovery suite 124 passed. Full suite 1841 passed, 2 skipped on
  Python 3.12 and on Python 3.13.
- Replay of the end-to-end scenario (EURUSD and GBPUSD, pool M15/H1/H4, GBPUSD has no H4 file): prints
  "dropped symbols ['GBPUSD']", skips H1 with a reason (only H4 above it), and banks EURUSD genomes with
  ltf=M15, mtf=H4, htf=H1.
- Signal build cost, warm cache, synthetic: 0.16 ms (3 timeframes) vs 0.17 ms (single timeframe). Not a cold-cache
  or real-data measurement.

Limits, recorded not fixed:
1. Synthetic data produced 0 candidates in the end-to-end replay (validation gate rarely passed). The test checks the
   bred genomes through the gene bank, not candidates, so it cannot show that a 3-timeframe candidate survives.
2. Symbol and timeframe pairing: for multi-timeframe genomes the symbol travels with its (mtf, htf) pair, so the
   Phase 1 rule "symbol swaps independently in crossover" applies only to single-timeframe genomes.
3. Hold-out ledger and symbol weights are still keyed by LTF symbol (decisions 4 and 5, owner-open). The ledger does
   not separate the (mtf, htf) pairs.
4. Live cannot run these genomes. live_compatible() refuses them, so promotion is blocked until live fetches the
   higher-timeframe bars.
5. Default timeframes are now M5, M15, H1, H4, D1. H4 and D1 runs are skipped by design (fewer than two timeframes
   above them). H1 is skipped too, because only H4 is above it in the pool. The only real run is M5 and M15.

## 5c. Revision: promotion model (strategy, symbol, timeframe)

Status: PHASE 8 CODE COMPLETE. Timeframe replay wired. Validation runs as background jobs. NOT yet run on real CSVs. Done: framework.json symbols with enabled flags, one-time seed, enabled-only live and health reads, atomic writes, item validation records with fingerprints, enable gate. Not done: see 'Phase 8 remaining'.

Discovery produces three kinds of candidate, all bred and ready to promote:
- Strategy: the family and its parameters (`fam`, `p`, `flt`, `fp`, exits).
- Symbol: the instrument (`symbol`).
- Timeframe set: `ltf`, `mtf`, `htf`, with `mtf > htf > ltf`.

Promotion rules (owner):
1. Promote STRATEGY: add one entry to `framework.json`, disabled. It is enabled only after validation passes
   for that strategy alone.
2. Promote SYMBOL: add the symbol to `framework.json`, disabled. It is enabled only after validation passes.
3. Promote TIMEFRAME: the `ltf`, `mtf`, `htf` set applies to every strategy and symbol, so ALL enabled strategies
   and symbols must validate under that set before any of them is enabled.

Consequences:
- Validation is per (strategy, symbol, timeframe set). A change to any part makes the old report stale.
- A timeframe promotion changes the whole framework, so it is an atomic action: the set is not active until every
  enabled item has a passing report for it.
- "Add to bot" is the enable step. It is refused while any required report is missing, stale, or failing.

Open points to settle before code (not decided here):
a. DECIDED (owner): `framework.json` is the single source of truth for what is actively traded. It holds:
   - the strategy entries (with enabled flags),
   - the active and pending timeframe set (ltf, mtf, htf),
   - the enabled symbols list (`symbols`).
   All three change in ONE atomic file write (temp file, then replace), so there is no second config to sync.
   Migration (one time): on load, if `framework.json` has no `symbols` key, seed it once from `config/ops.json`
   (fall back to ops.json if the seed is unavailable). A marker (`symbols_seeded: true`) is written at the same time,
   so later edits to ops.json never change what trades. Without the seed, an upgraded deployment would fail closed
   with an empty list. If both sources are empty, the cycle still refuses to trade (fail closed).
   Separation: `config/ops.json` keeps operational and runtime infrastructure settings (data feed, freshness checks,
   alerts, MT5 profile). It is not the trading scope.
   DECIDED (owner): data-freshness and health checks read the framework `symbols` list, checking ENABLED symbols
   only. If `framework.json` has no `symbols` key yet, they fall back to `config/ops.json`. A promoted symbol that is
   still disabled (waiting for validation) is not checked, so it cannot raise a false stale-data alert.
b. Live blockers still apply: a three-timeframe candidate cannot run live until live fetches higher-timeframe bars,
   and the framework runs one cycle interval, so enabled strategies must share one execution timeframe.
c. Hold-out and symbol-weight decisions 4 and 5 stay open (see Phase 7 limits).

Phase 8 - done in this step (commit: see git log):
- [x] `src/algolab/framework/scope.py`: symbols in framework.json with `enabled`; one-time seed from ops.json with
      `symbols_seeded` marker in the same write; enabled-only reads; atomic writes; promote_symbol (disabled);
      enable_symbol / disable_symbol; validation records keyed by item and fingerprint; check_enable.
- [x] Live cycle `load_symbols` and health `_symbols` read enabled framework symbols, fall back to ops.json only
      when the key is missing. config/symbols.json is no longer a trading list.
- [x] Tests: tests/test_discovery_scope.py, 16 pass. Full suite 1857 passed, 2 skipped on 3.12 and 3.13.

Phase 8 - validation runner (done in this step):
- [x] `src/algolab/backtest/item_validate.py`: `validate_symbol(sym)` replays the enabled strategies on that one
      symbol; `validate_strategy(index)` replays one framework.json strategy alone on the enabled symbols. Each writes
      one record through the scope gate. CLI: `python -m algolab.backtest.item_validate symbol EURUSD` or
      `... strategy 3`.
- [x] `validate.framework_replay(cfg, symbols=None, only_strategy=None)`: narrowing arguments. Defaults unchanged.
- [x] `scope.enable_strategy(root, index, base)`: strategy enable through the same gate.
- [x] Refusals (fail closed): symbol not listed exactly once; strategy type appears more than once (one replay
      cannot be attributed to one entry); no symbols to replay; missing real data writes a failing record.
- [x] Tests: tests/test_discovery_item_validation.py, 10 tests; scope tests updated to the explicit base.
      Full suite 1867 passed, 2 skipped on 3.12 and 3.13.

NOT yet run on real data. The replay needs your CSVs under data/. Until a real run passes for an item, the gate
refuses to enable it.
Expected: a single symbol produces fewer trades than the whole profile, so the trade-count gate may fail it. That is
the gate working as designed, not a bug. Review the reasons in the record before changing any threshold.

Known issue (recorded, not changed): the base fingerprint (validate.config_fingerprint) includes each strategy's
enabled flag. Enabling one strategy therefore makes the other items' records stale. This fails closed (the other
item must be re-validated), but it couples items more than the owner's per-item rule intends. Fix options for the
owner: (a) base excludes enabled flags and covers only parameters and costs, or (b) keep as is and re-validate after
each enable. Decide before relying on per-item records in production.

Phase 8 - completion step (this commit):
- [x] Option (a), with one deliberate split. Item records use a base WITHOUT strategy enabled flags and WITHOUT the
      symbols list (validate.item_base_fingerprint). The whole-framework gate (validate.config_fingerprint) keeps the
      enabled flags and the enabled symbols. Reason: the whole-framework report decides if the framework as a whole is
      valid. Enabling a strategy therefore still makes that report stale and needs a whole-framework re-run.
- [x] Trading parameters, costs, risk and the active timeframe set stay in every item fingerprint. The timeframe keys
      (htf, mtf, ltf) are not in the strategy payload; the set is fingerprinted once. A hand edit to a live timeframe
      param changes the active set and fails closed.
- [x] Timeframe promotion: propose_timeframe (pending, hierarchy checked), timeframe_blockers (every enabled symbol
      and strategy needs a current pass under the pending set), activate_timeframe (one atomic write: timeframe,
      timeframe_set, cycle interval, seq params). Activation refuses while any blocker remains.
- [x] Discovery candidate items are separate: promotable_items, promote_symbol_item, propose_timeframe_item.
- [x] Trade setup: an added symbol becomes a DISABLED framework entry; a removed one is disabled; the timeframe pair
      becomes PENDING (live params and interval untouched); risk is written and flagged; the change is audited.
      ops.json symbols are no longer written.
- [x] Whole-framework validation and its fingerprint read the enabled framework symbols (same file as the gate).
      config/symbols.json is no longer a source of traded symbols.
- [x] Dashboard API: GET /api/scope; POST enable/disable symbol, enable strategy, activate timeframe, validate
      symbol/strategy, promote-symbol and promote-timeframe. All writes need DASH_ALLOW_WRITES=true; every gate refusal
      is HTTP 409.
- [x] Dashboard page: Traded scope panel with Validate / Add to bot / Disable / Activate, and Promote symbol and
      Promote timeframe buttons on each bank row.
- [x] Tests: test_discovery_phase8_items (10), test_discovery_scope_api (9), rewritten trade setup tests, one
      updated fingerprint test. Full suite 1886 passed, 2 skipped on 3.12 and 3.13.

Timeframe replay step (this commit):
- [x] framework_replay(..., timeframe=...): validates against a set in memory only. The framework file is never written.
      run_e2e receives the overlaid config through framework_cfg.
- [x] scope.with_timeframe_set(fw, set): ONE rule for applying a set (top-level timeframe and htf/mtf/ltf of seq_
      entries). Activation writes it; validation under a pending set uses it. They cannot drift apart.
- [x] item_validate.validate_symbol / validate_strategy take pending=True. CLI: `... strategy 0 --pending`.
      Endpoints: POST /api/scope/validate/...?pending=true. The page's Validate buttons pass it while a set is pending.
- [x] A timeframe set always has MTF, HTF and LTF, with mtf > htf > ltf (propose refuses anything else).
- [x] Item base has no top-level timeframe; the set is fingerprinted once per item. Activation therefore keeps the
      records made under the pending set current. The whole-framework gate keeps the full active set, so activation
      makes it stale, as intended.
- [x] Tests: tests/test_discovery_timeframe_activation.py, 10 tests. Full suite 1896 passed, 2 skipped on 3.12 and 3.13.

Still open after this step:
- Nothing has run on real CSVs. The code path to a passing set is complete; a real pass is the first real test.
- Discovery entries keep their own genome timeframes. The set applies to seq_ entries only, the same rule activation
  already used. Decide whether discovery entries should follow the set too.
- The validate endpoints still run the replay inside the HTTP request (see BLOCKERS, item 5).
- framework_replay's data check now uses the pending set's timeframes, so a pending set with no CSV history fails
  closed with that set's name in the reason.

Background validation and discovery locking (this commit):
- [x] Discovery entries are locked to the (ltf, mtf, htf) of their own genome. The global set never rewrites them:
      with_timeframe_set changes only seq_ entries, and the test checks activation leaves a discovered entry unchanged.
- [x] Dashboard validate endpoints are background jobs (src/algolab/dashboard/item_jobs.py), the same pattern as the
      `algolab validate` job: one job at a time (lock plus state file), stale-job recovery after JOB_STALE_MIN (240 min),
      and one child process per replay with a 3 h hard timeout. The request returns at once; GET /api/scope/job reports
      idle, running, passed, failed, refused or error, with the reasons. The page polls it.
- [x] Refusals still come back as 409 BEFORE a job starts (precheck_symbol, precheck_strategy), and start no job.
- [x] The child process imports this package by absolute path, so it does not depend on the caller's working directory
      or PYTHONPATH.
- [x] framework_replay always replays the file of the root it was given (never the profile's default framework file).
- [x] Tests: the replay runs for real in the background child with no CSVs, fails closed, and writes a failing record.
      Lock, stale recovery, refusals-start-nothing and the pending path are all tested. Full suite 1901 passed, 2 skipped,
      on 3.12 and 3.13.

DECISION TO CONFIRM (changed in this step): symbol validation judges each entry's OWN enabled flag, not the framework's
top-level `enabled` switch. Before, a symbol could never pass on its own, because the top-level switch is off until the
whole framework is validated. The whole-framework gate still uses the top-level switch.

Known limits of the job:
- A dashboard restart does not stop a running child process. The child finishes and writes its record, but the job
  state stays "running" until JOB_STALE_MIN passes. Then a new job may start.
- Only one item job runs at a time, so a long symbol pass delays the next one.

BLOCKERS AND LIMITS, stated plainly (not fixed in this step):
1. Nothing has run on real data. Records and enables are real code, but no record from a real replay exists yet.
2. RESOLVED IN CODE (see the timeframe replay step): framework_replay takes a timeframe. The path is tested with
   fakes and with the real replay's fail-closed branch. It still needs one real run on your CSVs.
3. Items are independent, as chosen, but a symbol's record was validated against the strategies enabled at that time.
   Enabling another strategy later does not re-run it. This is the accepted trade-off of option (a).
4. Whole-framework report still goes stale when any strategy is enabled. Confirm this is the intended split.
5. RESOLVED: the validate endpoints are background jobs with a lock (see the background validation step).
6. Trade setup keeps removed symbols as disabled entries, so the editor still lists them. Label or hide them in the UI.
7. The profile scanner htf (config/profiles/*.json) is no longer written by trade setup. Check that the live profile
   does not depend on it before enabling a new timeframe set.
8. The page was checked statically and by the Node helper test only. It has not been opened in a browser.

Phase 8 list as it stood before this completion step (kept for history):
- [ ] Discovery report lists strategy, symbol and timeframe set as separate promotable items.
- [ ] Timeframe-set promotion: pending set, validation of every enabled item under it, atomic activation.
- [ ] Trade setup (dashboard/trade_setup.py) still edits ops.json symbols. It must edit framework.json symbols instead.
- [ ] Validation of the whole framework (validate.run_validation) still reads config/symbols.json then ops.json.
- [ ] Dashboard: Promote panel, validation status per item, Add to bot button.
- [ ] Discovery report lists strategy, symbol and timeframe set as separate promotable items.
- [ ] Trade setup (dashboard/trade_setup.py) still edits ops.json symbols. It must edit framework.json symbols instead.
- [ ] Validation replay (backtest/validate.py) still reads config/symbols.json then ops.json. It should use the
      enabled framework symbols.
- [ ] Dashboard: Promote panel and Add to bot button.

Behaviour change to acknowledge: if an owner ran scripts/export_symbols.py on Windows, the live cycle previously
traded the broker's full forex list from config/symbols.json. It now trades only the enabled framework symbols.

Phase 8 steps (original plan):
- [ ] Discovery report lists strategy, symbol and timeframe set as three separate promotable items.
- [ ] Promote writes disabled entries only: a strategy entry, a symbol entry in the `framework.json` `symbols` list,
      or the timeframe set as a pending change.
- [ ] Framework `symbols` list is read by the live cycle; a symbol outside it cannot trade (fail closed).
- [ ] Atomic write: strategies, timeframe set and symbols saved together (temp file, then replace).
- [ ] One-time migration: seed `symbols` from ops.json when the key is missing; write `symbols_seeded: true`;
      never re-seed. Test: an old framework.json loads, gets seeded once, and a second load changes nothing.
- [ ] Health and freshness checks read the framework `symbols` list, enabled entries only; fall back to ops.json only
      when the key is missing. Test: a disabled symbol is not checked; a missing key falls back; an enabled symbol
      with stale data raises an alert.
- [ ] Per-item validation report keyed by (strategy, symbol, timeframe set) and fingerprint.
- [ ] Timeframe promotion: refuse to activate until all enabled strategies and symbols pass for that set.
- [ ] Add to bot: enable only when the report for that item is current and passing; refuse otherwise.
- [ ] Dashboard: show strategy, symbol and LTF/MTF/HTF per candidate, and Promote / Add to bot buttons.

## Final status

Branch `feature/discovery-symbol-gene-phase1`, commits: 5633383 (P1), 1c7df55 (P2), 87ce426 (P3), 08759bd (P4),
1a0acc8 (P5), plus this P6 commit. Not pushed: the workspace has no GitHub credentials.

Open items after the open-item pass (plan owner decisions kept OPEN, not changed):
1. Benchmark. HARNESS DONE (`scripts/bench_discovery.py`). One synthetic run, 18k bars, 150 genomes: single 447
   evals/s, two-symbol market 342 evals/s (ratio 0.77). Rough signal only. REAL NUMBERS STILL OPEN: run it on your CSVs
   with `--root <repo> --symbols ... --tf ...`.
2. Autotune seal rule. FIXED. Discovery now reads nothing at or after the autotune `window_dates.holdout_end` when it is
   pinned (`autotune_cap`). Before, a pinned holdout_end earlier than the file's own 90 % mark would have let discovery
   read autotune's sealed tail. A bad pin fails closed. Single-symbol runs are affected too (intended).
3. Python 3.13. VERIFIED. Python 3.13.14 with the project's requirements.txt and requirements-dev.txt: full suite
   1826 passed, 2 skipped. Python 3.12 also 1826 passed, 2 skipped.
4. OPEN, OWNER DECISION: the hold-out window depends on the symbol set (Phase 3 limit 1). Not changed.
5. OPEN, OWNER DECISION: symbol weights are keyed by symbol only, shared across timeframes (Phase 4 limit 3). Not changed.
6. Corrupt gene bank. FIXED. `load_bank` raises `GeneBankError`; the run stops with a message and the file is not
   overwritten. A missing file is still a first run. Old banks without the new keys still load.
7. Empty-body dashboard error. NOT A CODE FIX. The page shows it readably; the source is outside this code (proxy or
   tunnel). OPEN until the tunnel or proxy is checked.
8. Synthetic results. NOT A CODE ISSUE. Synthetic runs are pipeline tests only, not trading evidence. Real-data runs
   and forward tests on demo are still required before any candidate is trusted.

## 6. Risks and limits

- Real CSV history is not in the repo (`data/` is ignored), so tests use synthetic multi-symbol data.
  Real-data behaviour must be checked on the owner's machine with `algolab discover`.
- More symbols raise the chance that a lucky candidate passes. A backtest pass is not proof of an edge.
  Forward-test on demo for 4 to 8 weeks before any promotion.
- A short-history symbol shortens the shared window for all symbols. The run prints the shared window.
- The Phase 5 error cause may be outside the application code. That will be stated plainly.

## 7. Rollback

Each phase is its own commit. Revert the phase commit to undo it. Old reports and gene banks stay readable
because genomes without `symbol` are migrated on load, never rewritten in place.
