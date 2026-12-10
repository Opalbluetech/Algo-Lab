# `src/algolab/agent/`

Advisory analysis. `AnalystAgent` produces verdicts for candidate signals. `Orchestrator` combines them into recommendations and alerts.

## Files
- `multi_agent.py`: `AnalystAgent.run()`, `Orchestrator.run()`.

## Contracts
- Agents recommend only. They never place orders (`agent.md` rule 1 at the root).
- A verdict is schema-checked before use. A parse failure becomes SKIP, never an exception.
- The same skill-based flow is documented in `skills/multi-agent-frontline/`.

## Open audit items (not re-verified against the code)
- **H5**: `Orchestrator.run()` calls `float()` on the confidence without a guard. Use the validated verdict from `llm/budget.py`.
