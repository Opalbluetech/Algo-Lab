# `src/algolab/memory/`

Agent memory: three append-only JSON-lines stores.

## Stores (`store.py`)
- `working`: what the agents are doing now (current hypothesis, open questions, last sync).
- `calibration`: predicted vs realised outcomes, used to check how well predictions hold.
- `mistake`: recorded errors, for future reference.

## Contracts
- Append-only. Never rewrite or delete entries.
- Memory is advisory. It must not drive orders.
- Do not write secrets or account numbers here.
