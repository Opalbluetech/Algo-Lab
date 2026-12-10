To update AlgoLab’s discovery model into a dynamic N × M cross-matrix engine—using only your core strategies, Hilega Milega, and 3-layer timeframes (without extra trend/momentum filters)—follow this 4-phase implementation plan.

Phase 1: Simplify the Discovery Genome & Strategy Template

Strip out the extra trend, momentum, and custom trailing-exit parameters so discovery breeds leaner, faster-validating candidates:
1. Update Strategy Parameters (src/algolab/framework/strategies/):
	• Ensure your active seq_* strategy classes (and base MultiTimeframeStrategy inputs) accept only:
		• symbol
		• 3-layer timeframes: htf, timeframe, ltf
		• Hilega Milega parameters (use_hm: true + core HM levels from indicators/hm.py)
		• Fixed stop/target multipliers (handled natively by backtest/engine.py).
	• Remove or hard-disable legacy trend filters, momentum filters, and trailing stops in the search space so algolab optimize never wastes cycles tuning them.
2. Clean config/autotune.json:
	• Restrict the parameter search grid in config/autotune.json to your 3-layer timeframe combinations and core strategy/HM thresholds.

Phase 2: Build the Dynamic Matrix Registry (config/framework.json)

Replace any fixed 5-slot structure with a dynamic N Strategies × M Symbols roster where every active strategy pairs with every active symbol:
1. Define Active Pools:
	• Maintain two clean lists (either as metadata keys in config/framework.json or a dedicated config/matrix.json synced to framework.json):
		• active_strategies: [S1, S2, ..., Sn]
		• active_symbols: [SYM1, SYM2, ..., SYMm]
2. Auto-Generate Matrix Entries:
	• Every (Strategy_i, Symbol_j) pair becomes an independent entry in config/framework.json with "enabled": true.
	• Independent Kill/Disable Rule:
		• If Strategy_k fails algolab select across the matrix, disable only Strategy_k's row (M entries) while all M symbols remain live on the remaining N - 1 strategies.
		• If Symbol_p fails across the matrix, disable only Symbol_p's column (N entries) while all N strategies remain live on the remaining M - 1 symbols.

Phase 3: Upgrade Discovery to Cross-Validate Against the Active Roster

Modify the discovery and promotion workflow (algolab optimize / algolab promote) so candidates are never judged on a single pair in isolation:
1. Gate A — New Strategy Discovery (Test Across All Active Symbols):
	• When breeding a new strategy candidate S_new, run algolab optimize + holdout replay across all M active symbols ({SYM}_HTF.csv, {SYM}_TF.csv, {SYM}_LTF.csv in data/).
	• Promotion Criteria: S_new only qualifies for algolab promote if it passes the replay gate across your active symbol pool (e.g., ≥ 80%–100% of active symbols pass the breakeven RR win-rate bound).
	• Once promoted and validated (algolab validate), S_new expands the live matrix from N to N + 1 strategies.
2. Gate B — New Symbol Discovery (Test Across All Active Strategies):
	• Export candidate symbols via scripts/export_symbols.py into config/symbols.json and sync their 3-timeframe CSVs into data/.
	• Run replay across all N active strategies for each candidate symbol SYM_new.
	• Promotion Criteria: SYM_new is staged as DISABLED via algolab promote only if all active strategies pass the replay gate on SYM_new's history.
	• Once enabled and validated (algolab validate), SYM_new expands the live matrix from M to M + 1 symbols.

Phase 4: Risk Scaling & Rollout Checklist

Because an unbounded N × M matrix increases concurrent open trades as it grows:
1. Dynamic Risk Scaling (config/risk.json & live/sizing.py):
	• Scale per-trade risk inversely with active matrix size (base_risk / sqrt(N × M) or capped max_margin_use) so simultaneous Hilega Milega signals across correlated symbols cannot breach your prop firm's daily drawdown limit.
2. Step-by-Step Verification Before Going Live:
	• Step 1: Export 3-timeframe CSVs (htf, timeframe, ltf) for your initial symbol pool into data/.
	• Step 2: Run algolab optimize with the stripped-down parameter space to seed your initial passing N × M matrix.
	• Step 3: Run algolab validate to lock the settings fingerprint and confirm every active entry passes on real history.
	• Step 4: Run algolab doctor and verify algolab dashboard (http://127.0.0.1:8050) with DRY_RUN=true for 1–2 weeks before switching DRY_RUN=false.
