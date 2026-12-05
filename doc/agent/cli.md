# `src/algolab/cli.py`

The `algolab` command.

## Optimizer commands
- `algolab optimize`: search and gate the target strategy. Reports only. `--apply` applies an approved candidate, and the gate and formal validation still decide.
- `algolab sealed`: one-time test of the current settings on the sealed tail. `--force` runs it again (weakens the seal).

## Commands noted in the audit
- `algolab status`: prints the state of cycles, tokens, and positions. Currently reads the wrong files (see L1 below).
- `algolab kill`: blocks new entries. It does not close positions. Its help text should say so.
- `algolab dashboard`: starts the FastAPI dashboard.

## Open audit items (not re-verified against the code)
- **L1**: `cmd_status()` reads `live_last_cycle.json`, but the live cycle writes `framework_last_cycle.json`. It reads `cached` from `tokens.json`, but the key is `cache`. `open_positions` is always null.
- **L3**: "Stop all trading now" overstates `kill`. Reword to "block new entries". Add a separate flatten command if an emergency close is wanted.

## Contracts
- Status commands are read-only.
- Any command that changes trading state prints exactly what it changed.
