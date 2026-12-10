# CLAUDE.md

Entry point for coding agents in this repo. Read this, then [agent.md](agent.md) (hard rules and strategy model), then the folder doc for what you are changing in [doc/agent/](doc/agent/).

## What this system is

An MT5 forex trading system with two account modes:

- **Funded (prop) account.** Rules in `config/prop.json`, enforced by `src/algolab/framework/prop.py`: daily and total loss limits, lot caps, entry blocks, weekend close, and a FAILED state that flattens positions. Separately enabled.
- **Personal account.** No prop rules. Risk budget in `config/live.json` and `config/framework.json`.

Profiles (`config/profiles/local.json`, `vps.json`) choose the environment. `DRY_RUN` comes from the profile and the environment.

## Folder docs

| Folder | Doc |
|---|---|
| `src/algolab/live/` (adapter, positions, pipeline, framework runner, sizing) | [live.md](doc/agent/live.md) |
| `src/algolab/ops/` (state, risk, alerts, pipeline, health, journal) | [ops.md](doc/agent/ops.md) |
| `src/algolab/framework/` (Bot, prop, protect, replay, scanner, strategies) | [framework.md](doc/agent/framework.md) |
| `src/algolab/backtest/` (engine, validate) | [backtest.md](doc/agent/backtest.md) |
| `src/algolab/optimize/` (autotune, selection) | [optimize.md](doc/agent/optimize.md) |
| `src/algolab/llm/` (budget cache, Ollama client) | [llm.md](doc/agent/llm.md) |
| `src/algolab/agent/` (analyst and orchestrator) | [agent.md](doc/agent/agent.md) |
| `src/algolab/dashboard/` (FastAPI and Dash pages) | [dashboard.md](doc/agent/dashboard.md) |
| `src/algolab/mcp/` (read-only MCP server) | [mcp.md](doc/agent/mcp.md) |
| `src/algolab/ml/` (trade-quality model) | [ml.md](doc/agent/ml.md) |
| `src/algolab/memory/` (agent memory stores) | [memory.md](doc/agent/memory.md) |
| `src/algolab/bridge/` (Windows sync) | [bridge.md](doc/agent/bridge.md) |
| `src/algolab/signals/` (back-compat shim) | [signals.md](doc/agent/signals.md) |
| `src/algolab/cli.py` | [cli.md](doc/agent/cli.md) |
| `config/` | [config.md](doc/agent/config.md) |
| `scripts/`, `tests/`, `skills/` | [scripts-tests-skills.md](doc/agent/scripts-tests-skills.md) |

## Rules for every change

1. Read [agent.md](agent.md) and the folder doc first. Inspect existing code before editing.
2. Agents recommend. Only `live/pipeline.py` and `live/adapter.py` place orders, and only when `DRY_RUN=false`. Keep `DRY_RUN=true` by default. Do not change it in code, config, or tests.
3. The framework stays off (`config/framework.json` `"enabled": false`) until its backtest and e2e replay pass. Say so in any change that enables a strategy.
4. Put new thresholds in `config/*.json`, not in code.
5. Fail closed. Unknown positions, unknown margin, and unpersisted signal keys block trades.
6. Run the tests before committing: `PYTHONPATH=src python -m pytest -q`. Tests must not write to the real `state/`.
7. Keep changes focused. No unrelated edits in one commit.

## Open audit items

Tracked in `claude/Algo-Lab-audit-fix-list.md` in the Algo Lab project. The folder docs list the items per folder. The three Critical items (C1 stale tick, C2 lock stealing, C3 orphan positions on prop FAILED flatten) block live trading in any account mode until fixed.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- When graphify-out/graph.json exists, use the graph before your first grep, search or source-file read for a codebase question, and put this rule in every subagent prompt that explores code. For a precise structural lookup, run a terse `file:line` command — `graphify def NAME`, `graphify callers NAME` / `graphify callees NAME` (add `--depth 3` for callers of callers), `graphify chain FROM TO`, `graphify importers FILE`, `graphify tests NAME`, or `graphify outline FILE`; `callers` already cross-checks with rg, so do not grep again to confirm. Use `graphify query "<question>"` for a broad question about how a feature spans files. Read raw files only for the lines these commands point to. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. When the answer is under a Markdown heading, `graphify section "<heading>"` prints that section's text, so the .md need not be opened. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- A committed graphify-out/graph.json is rewritten whole on every build, so a large diff to it in a pull request is expected. Do not flag it as churn or suggest skipping the graph rebuild or its hooks.

## Subagent Token-Saving & Graphify Protocol (STRICT)
Whenever you spawn subagents (via the Task/Agent tool), you MUST include these instructions in EVERY subagent prompt:
1. **Read `graphify-out/GRAPH_REPORT.md` first** before running any `Grep`, `Glob`, or broad `Read` calls.
2. **Never read full files blindly**—use `graphify` node line numbers to read only the exact functions assigned to your task.
3. **Do not run full test suites inside parallel subagents**; only run targeted unit tests for your specific files, and leave the full E2E replay test to the main thread once all subagents finish.
