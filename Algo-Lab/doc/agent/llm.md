# `src/algolab/llm/`

Cached analyst calls with a daily budget, and the Ollama client for the remote model.

## Files
- `budget.py`: `CachedAnalyst.run()`. Caches verdicts per UTC day in `state/tokens.json` (key `cache`). Budget limits from `config/llm.json`.
- `ollama_client.py`: client for the remote Ollama host. Base URL and optional API key come from the environment. `httpx` is imported lazily.

## Contracts
- A verdict is valid only if `decision` is TAKE or SKIP and `confidence` is a number in [0, 1]. Check this before caching.
- On an invalid reply, return SKIP and do not cache it.
- No API keys in code or config.

## Open audit items (not re-verified against the code)
- **H5**: A non-dict reply raises in `{**cand, **verdict}`. A non-numeric confidence raises in `agent/multi_agent.py`. Both are cached first, so the same bad verdict replays until UTC midnight.

## Tests to add
- Non-dict reply → SKIP, nothing cached, no exception.
- `confidence: "high"` → SKIP, nothing cached.
