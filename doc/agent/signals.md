# `src/algolab/signals/`

Back-compatibility shim. Implementations moved to `framework/`.

| Old import | Now in |
|---|---|
| `engulfing`, `fib_entry_level` | `framework/strategies/engulfing_strategy.py` |
| HM indicator (RSI/EMA gate) | `framework/strategies/indicators/hm.py` |
| `scan_frame`, `scan_all` | `framework/scanner.py` |

## Contracts
- Add new code in `framework/`, not here.
- Keep the re-exports working for existing callers.
