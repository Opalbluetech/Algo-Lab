# AlgoLab

Forex trading system for MetaTrader 5. The framework runs prop rules and the Bot, and a validation gate replays every enabled strategy on real history before it can trade. It runs on Windows, on an Ubuntu VPS, or on both.

**Current state (Phase 1):** no strategy is enabled. The legacy strategies (scalp, engulfing, OCL) and the legacy autotune path are retired to `retired/`; see `docs/decisions/2026-12-05_remove_legacy_strategies.md`. New `seq_*` strategies arrive in a later phase.

Dependencies come from PyPI packages only. The broker connection uses the official `MetaTrader5` package directly. No third-party wrapper, and no GitHub repository is needed.

## Install

Pick the environment. Each one needs Python 3.13.

**Windows (native, Windows 10/11 or Server 2019/2022)**
```powershell
# Python 3.13 and the packages only (no Wine, no Xvfb, no scheduled tasks):
powershell -ExecutionPolicy Bypass -File .\scripts\windows\setup.ps1

# Full standalone install (adds the MT5 terminal and the scheduled tasks):
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Mode Standalone
```
Use `-Mode Vps` with `install_windows.ps1` to also sync data and account state to a VPS.

**Ubuntu 22.04/24.04 VPS**
```bash
sudo bash install_server.sh <YOUR_TRUSTED_IP>
sudo bash deploy/install_ops.sh
```
`install_server.sh` installs WineHQ, winetricks, Xvfb and Docker, then runs `scripts/wine/setup_wine_mt5.sh`
for Windows Python and MT5 inside a Wine prefix.

**GitHub Codespaces**
Create the codespace (or choose **Codespaces: Rebuild Container**). `.devcontainer/post-create.sh` runs once and
installs the packages, the Wine prefix with Windows Python and MT5, then runs `algolab doctor` and `pytest`
and reports their results. Port 6080 is the MT5 screen (noVNC) for the one-time login. Keep `DRY_RUN=true`.

Then, on any machine:
1. Edit `.env` (MT5 login, Ollama URL, Telegram token or webhook). Keep `DRY_RUN=true`.
2. `algolab doctor` (every line should say OK, except possibly the DRY_RUN line)
3. `algolab validate` (every enabled strategy must pass the replay before the live cycle trades; with none enabled it fails on purpose)
4. `algolab dashboard`, then open http://127.0.0.1:8050

## Environments

The live cycle runs on Windows Python, because the `MetaTrader5` package has only Windows builds. The three
environments differ in how they get that Python and a display.

| | Native Windows (PC or Windows VPS) | Ubuntu VPS (`install_server.sh`) | Codespaces (`.devcontainer/`) |
|---|---|---|---|
| OS | Windows 10/11 or Server 2019/2022, x64 | Ubuntu 22.04/24.04, x64 | Debian bookworm devcontainer, x64 |
| Python 3.13 | Windows Python, installed by `install_windows.ps1` (winget) | Linux Python in `/opt/algolab/.venv` (uv); Windows Python 3.13 in the Wine prefix | Linux Python (image); Windows Python 3.13 in the Wine prefix |
| Compatibility layer | none | WineHQ stable, winetricks, cabextract, p7zip-full | WineHQ stable, winetricks, cabextract, p7zip-full |
| Windows components | already on the system | win10, corefonts, vcrun2019, vcrun2022 (winetricks) | same as Ubuntu |
| Display | native desktop | Xvfb headless (`algolab-mt5.service`); xRDP desktop for the first login | Xvfb `:99` + x11vnc + noVNC on port 6080 |
| MT5 terminal | `terminal64.exe` | Wine prefix `~/.mt5` | Wine prefix `/workspaces/.mt5_wine` (kept across rebuilds) |
| Python packages | `requirements.txt` + `requirements-live.txt` | Linux venv: `requirements.txt`; Wine Python: `requirements.txt` (includes MetaTrader5 on win32) | same as Ubuntu |
| Automation | Task Scheduler (`install_windows.ps1`) | systemd timers + `algolab-mt5.service`; the framework timer runs through `scripts/wine/wine_python.sh` | `postCreateCommand` (setup) and `postStartCommand` (`startup.sh`) |
| Use | 24/7 live, personal and funded accounts | 24/7 live VPS | development, testing, the MT5 login; suspends when idle |

Setup:
- Windows: `powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Mode Standalone`
- Ubuntu: `sudo bash install_server.sh <TRUSTED_IP>`, then `sudo bash deploy/install_ops.sh`. The first MT5 login is in the xRDP desktop (`mt5-gui`); after that the headless service keeps the terminal running.
- Codespaces: create a Codespaces secret `VNC_PASSWORD`, then create the codespace. Open port 6080 (noVNC), log in to MT5 once, keep `DRY_RUN=true`.

Run, stop and status commands for each environment: [doc/agent/runit.md](doc/agent/runit.md).

Notes: the project requires Python 3.13 (`pyproject.toml`). The MT5 terminal must be running and logged in for the live cycle to connect; if it is not, the cycle fails closed. Codespaces stops when idle, so MT5 has to be started again after a resume (`startup.sh` does this).

## Schedule

| Job | Command | Every |
|---|---|---|
| Framework cycle (enabled strategies, prop rules) | `python -m algolab.live.pipeline --framework` | 5 min |
| Alert-only scan (VPS) | `python -m algolab.ops.pipeline` | 15 min |

Both live jobs run only after the same guards pass: kill switch, validation, fresh account state, and loss limits.

## Daily commands

| Command | What it does |
|---|---|
| `algolab status` | Kill switch, last cycle, health, token use |
| `algolab select` | Strategy ranking (report only). `algolab select --apply` enables or disables strategies after your review |
| `algolab validate` | Gate on real history: replays every enabled framework strategy. Fails when none is enabled. Required before live trading. Re-run after any settings change |
| `algolab optimize` | Autotune for the target strategy (`strategy_type` in `config/autotune.json`): search, holdout gate, report only. `algolab optimize --apply` commits an approved candidate; the gate and the formal validation still decide. Needs real history in `data/` |
| `algolab sealed` | One-time test of the current settings on the sealed tail. `--force` runs it again (weakens the seal) |
| `algolab promote` | List discovery candidates. `algolab promote --rank N` adds candidate N to `framework.json` as a DISABLED `discovered` entry (backup kept). Enable it by hand after `validate` |
| `algolab kill` | Block new entries (open positions are still managed and exited) |
| `algolab resume` | Allow trading again after you have reviewed the cause |
| `algolab dashboard` | FastAPI dashboard: trade setup, prop rules, discovery, and the Monitor popup (status, positions, trades, risk, signals, equity, alerts, tokens, validate). Writes need `DASH_ALLOW_WRITES=true` |
| `algolab doctor` | Setup checks (install, config files, data, validation, DRY_RUN) |

## How the safety works

- **Fail closed.** The live cycle trades only if the kill switch is off, the strategy validation passed and is recent, the account state is fresh, the market data is fresh, and the loss limits are not hit.
- **Kill switch.** `algolab kill` or create `state/KILL`. Drawdown beyond the limit engages it automatically.
- **Entry gate.** Framework entries need the lower bound of the recent win rate (closed trades in `state/journal.jsonl`) to clear the breakeven level for the target RR. A bounded warm-up lets the first trades happen before any closes exist.
- **LLM token control.** A daily token budget, a cache per candidate, and compact payloads. When the budget is spent, the analyst skips trades. Usage is on the dashboard.
- **Settings are bound to validation.** `validate` records a fingerprint of every setting that affects trading. A changed strategy, parameter, cost or enabled set makes the report stale, and trading stops until you validate again.
- **Every enabled framework strategy must be replayed.** The replay runs the live code path on real data for every timeframe the strategy names in `config/framework.json` (`timeframe`, `htf`, `ltf`), never synthetic data. A strategy the replay cannot test fails the gate, so it cannot trade.
- **Discovered candidates exit like their backtest.** A promoted candidate closes at the broker's stop or target, or after its fixed hold, counted in bars of its own timeframe, as the discovery backtest does. No trailing stop or breakeven is applied, because the backtest does not model them.
- **Broker P&L only.** Closed trades are booked at the broker's realised profit (commission and swap included). Unknown P&L is recorded as unknown and excluded from the entry gate and from strategy selection. It is never estimated.
- **Fills are recorded at once.** Each fill is tracked and journaled the moment it happens. A position the broker holds that nothing tracks blocks new entries and raises a CRITICAL alert.
- **One cycle at a time.** A lock file stops overlapping runs from trading together. Traded signal keys persist, so a restart cannot trade the same bar twice.
- **Margin and volume.** Lots are snapped to the broker's volume step, and an order is skipped if its margin exceeds `max_margin_use` of free margin.
- **Deposits are not losses.** Money moved in or out is removed before the drawdown and daily-loss limits are measured.
- **No unattended changes.** The selector never changes live settings on its own. Approval is explicit (`--apply`).
- **DRY_RUN.** Alerts only, no orders, until you set `DRY_RUN=false`.

## What you need

- Real history CSVs in `data/`: `{SYMBOL}_{TF}.csv` for every timeframe your enabled framework strategies use. Export them with the Windows sync or from your broker. Without them, `validate` fails on purpose.
- MT5 and a **demo** account for the live adapter: a Windows machine, or a Linux machine with the Wine setup (see Environments). Check the broker's filling modes and volume steps in the terminal first.
- `config/symbols.json` (export with `scripts/export_symbols.py`), or the symbol list in `config/ops.json`.
- Optional: Ollama for the LLM analyst, a Telegram token or webhook for alerts, and `ANTHROPIC_API_KEY` for the advisor.

## Accuracy, honestly

No system guarantees accuracy or profit. The validation gate reduces the chance of trading parameters that only worked on past data. It does not predict the future. Run on a demo account for several weeks, read the dashboard daily, and only then consider `DRY_RUN=false`.

## Layout

```
src/algolab/
  cli.py                 `algolab` command (doctor, validate, dashboard, status, kill, resume, select, promote)
  profile.py             loads config/profiles and .env
  hilega_milega.py       legacy HM math (kept for live/positions.py); strategies use indicators/hm
  signals/               back-compat shim only (scanner + engulfing helpers re-exported)
  framework/scanner.py   HTF engulfing + Hilega-Milega scanner (scan_frame / scan_all)
  framework/strategies/  Strategy and MultiTimeframeStrategy bases, plugin registry, indicators/hm.py,
                         engulfing() helpers. No strategy class is enabled (Phase 1)
  framework/             Bot, prop rules, protect, Monte Carlo, e2e replay
  backtest/engine.py     bar simulation with spread, commission, ATR stops (used by the replay)
  backtest/validate.py   replay gate -> reports/validation.json
  memory/store.py        agent memory (working, calibration, mistake)
  llm/budget.py          token budget and cache
  llm/ollama_client.py   remote Ollama client (URL + key)
  agent/multi_agent.py   signal scan -> risk -> analyst pipeline (alert-only path)
  live/adapter.py        the only module that talks to MetaTrader5 (official package)
  live/pipeline.py       live framework cycle (guards, Bot, orders behind DRY_RUN)
  live/sizing.py         shared account-currency conversion and lot sizing
  live/framework_runner.py  connects the framework bot to the live cycle
  bridge/windows_sync.py Windows -> VPS data and account sync
  mcp/                   MCP server (runs in Docker, reached through an SSH tunnel)
  ops/                   state, alerts, health, notifications, risk limits, trade journal
  dashboard/             FastAPI and Dash dashboards (writes only when DASH_ALLOW_WRITES=true)
retired/                 removed code and tests, kept for reference (not imported, not collected by pytest)
config/                  backtest, validation, live, llm, ops, risk settings, profiles
deploy/                  systemd units, installer for timers
scripts/                 installers helpers, backup, WinSCP upload
tests/                   pytest suite (testpaths = tests)
```
