# Discovery Factory: Symbol Gene Upgrade - Implementation Plan

Status: PLANNED. No code has been changed yet. This file is updated at the end of every phase, before each commit.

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

### Phase 0 - Plan and baseline (this commit)
- [x] Inspect the repo, confirm the genome schema, list files.
- [x] Write this plan.
- [ ] Install `numba` in the workspace and record the baseline: all existing discovery tests pass.

### Phase 1 - Symbol gene in the genome
- [ ] Add `symbol` to `random_genome`, `_pinned_genome`, `repair`, `valid_genome`.
- [ ] `mutate`: change symbol with probability `rate * 0.15`, drawn from the symbol weights.
- [ ] `crossover`: symbol and strategy parameters swap independently.
- [ ] `random_genome(rng, fw)` keeps working without symbols (backward compatible for existing tests).
- [ ] Confirm `nudge`, `local_opt` and `--pin` never change `symbol`, `fam` or `flt`.

Acceptance: 1000-genome population has valid symbols only. After 500 nudges and 500 hill-climb steps,
`symbol`, `fam` and `flt` are unchanged. Crossover can produce a child with parent A's symbol and parent B's params.

### Phase 2 - Multi-symbol data and routing
- [ ] Load every symbol file for the timeframe at startup, one `Ind` per symbol, indexed by symbol.
- [ ] Shared date cutoffs for TRAIN 60 / VAL 20 / TEST 20 / SEALED 10 (decision 4).
- [ ] `Engine.trades` and `sig_fill` pick the arrays and the cost of `g["symbol"]`.
- [ ] Per-symbol cost is always used (spread, commission, slippage as already configured).
- [ ] Benchmark: evaluations per second vs the single-symbol baseline. No visible slowdown.

Acceptance: genome on symbol B produces exactly the trades a single-symbol run on B produces.
No bar after the shared sealed cutoff is read (test checks the maximum timestamp used).

### Phase 3 - Gates stay protected
- [ ] NUDGE +/-15%: only numeric `p`, `fp`, `sl`, `tp`. `symbol`, `fam`, `flt` locked.
- [ ] BEAT RANDOM >= 90%: the random baseline uses the same symbol arrays, cost and exits as the candidate.
- [ ] MONTE CARLO and HOLD-OUT use the candidate's own symbol slices.
- [ ] OPTIMIZE (hill climb): numeric parameters only.
- [ ] Hold-out ledger counted per (symbol, timeframe, window).

Acceptance: a test with a strongly trending symbol shows the random baseline on that symbol is as strong as the
candidate's drift would suggest (no false pass from a baseline on another symbol).

### Phase 4 - Symbol weights feedback loop
- [ ] `symbol_weights` stored in the gene bank next to family `weights`.
- [ ] In-run update: same 0.8 / 0.2 rule as families, from the train top share.
- [ ] Post-gate update from nudge-stage survivors only (decision 2). 5% floor per symbol.
- [ ] Legacy gene bank ("SYM|TF" elites) is migrated by injecting the symbol from the key.

Acceptance: weights always sum to 1, never go below the floor, and old gene-bank files load without error.

### Phase 5 - Dashboard and the empty JSON error
- [ ] `/api/bank` never returns an empty or non-JSON body, even if `bank_rows` fails.
- [ ] `GET /api/discovery/weights` returns real family and symbol weights.
- [ ] `discovery.html`: symbol column on the Candidate bank, Symbol weights panel next to Family weights,
      fetch checks `response.ok`, reads text before parsing, guards `rows`, no overlapping polls,
      redirects to `/login` on 401.
- [ ] Reproduce the original error with a test client first (no report, corrupt report, wrong JSON type,
      no owner). If the trigger is outside the app (for example a proxy restart) it is reported as such,
      not claimed as fixed.
- [ ] Report and gene-bank writes become atomic (write a temp file, then replace).

### Phase 6 - Verification and handover
- [ ] Full test run, including all existing discovery and dashboard tests.
- [ ] Synthetic multi-symbol end-to-end run: report contains `symbol` on the genome and the candidate.
- [ ] `algolab promote` and the dashboard Promote button still produce a DISABLED entry.
- [ ] Update this file with final status and known limits.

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
