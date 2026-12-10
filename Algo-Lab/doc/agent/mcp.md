# `src/algolab/mcp/`

MCP server for AI clients. Read-only and advisory.

## Tools (from `server.py`)
- `scan_forex(htf)`: runs the scanner.
- `run_agents(open_positions)`: runs the advisory agents.
- `ask_llm(prompt)`: asks the configured LLM.

## Contracts
- No order tool. Do not add one (`agent.md` rule 1).
- Transport and host come from the profile (`stdio` by default, `127.0.0.1:8765`).
- Tool outputs must not contain secrets.
