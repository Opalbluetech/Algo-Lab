# Run it: install, run, stop

How to install, start, stop and check AlgoLab in each environment. For what the system is and its safety rules, read [agent.md](../../agent.md) and the [README](../../README.md).

**Safe defaults in every environment:** `DRY_RUN=true` in `.env`, `config/framework.json` `"enabled": false`. Nothing places an order. Trading is also gated by the kill switch (below).

## At a glance

| | Install (one command) | Start | Stop | Status |
|---|---|---|---|---|
| Windows PC or Windows VPS | `powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Mode Standalone` | `-Action start` | `-Action stop` | `-Action status` |
| Ubuntu VPS | `sudo bash install_server.sh <TRUSTED_IP>` (from a clone) | `sudo bash deploy/ctl.sh start` | `sudo bash deploy/ctl.sh stop` | `sudo bash deploy/ctl.sh status` |
| Codespaces | Create the codespace (setup runs by itself) | `bash scripts/codespace.sh start` (also runs on resume) | `bash scripts/codespace.sh stop` | `bash scripts/codespace.sh status` |

## Trading on and off (all environments)

- **Stop trading:** `algolab kill`. The next cycle places no orders. Windows: `.\.venv\Scripts\algolab.exe kill`. Ubuntu: `sudo -u <app user> /opt/algolab/.venv/bin/algolab kill`. Codespaces: `python -m algolab.cli kill`.
- **Allow trading again:** `algolab resume` (same path). `start` does not clear the kill switch on purpose: a restart must not resume trading by itself.
- **Check it:** `algolab status` shows `kill_switch`, and the last cycle.
- The dashboard's Stop button also engages the kill switch and is always allowed.

Stopping the services (below) does not turn trading back on. The kill switch is the safety net; the service stop is the operational one.

---

## Windows (PC or Windows VPS)

**Install, once.** From the project folder in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Mode Standalone
```

Use `-Mode Vps` on a PC that also syncs data and account state to a VPS. The installer installs Python 3.13, the MT5 terminal, the packages (`requirements.txt`, `requirements-live.txt`), creates `.env`, registers three scheduled tasks and starts them.

Then:
1. Edit `.env`: `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER`. Keep `DRY_RUN=true`.
2. Open the MT5 terminal window once and log in to your broker account.

**Run.** The scheduled tasks run while you are logged in: the sync (every 5 min), the framework cycle (every 5 min, 2 min after the sync) and the strategy selection (daily 03:00). To start them again after a stop: `powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Action start`.

Dashboard: double-click `scripts\windows\run_dashboard.bat`, then open http://127.0.0.1:8050. It needs `DASH_PASSWORD` in `.env`.

**Status:** `powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Action status`. It also prints the last live cycle.

**Stop.** `powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Action stop` disables the three scheduled tasks. Also run `.\.venv\Scripts\algolab.exe kill` to block trading. Close the dashboard window (Ctrl+C) and the MT5 terminal yourself.

**Remove** the scheduled tasks (keeps the project files and `.env`): `... -Action uninstall`.

---

## Ubuntu VPS

**Install, once.** On a fresh server, clone the repo and run the installer from the clone:

```bash
git clone https://github.com/Ravindhu/algo-lab
cd algo-lab
sudo bash install_server.sh <TRUSTED_IP>
```

The installer copies the project to `/opt/algolab`, installs Chrome, WineHQ, winetricks, the desktop (xRDP), Docker, the firewall, the Python 3.13 venv, and in the Wine prefix `~/.mt5` the Windows Python 3.13 with the requirements and the MT5 terminal. It then installs the timers and the headless MT5 service (`deploy/install_ops.sh`). It does not start trading.

Then, once:
1. Edit `/opt/algolab/.env`: MT5 login, `DASH_PASSWORD`, the alert channel. Keep `DRY_RUN=true`.
2. Set a desktop password and log in to MT5 over RDP (port 3389, from the trusted IP): `sudo passwd <app user>`, then in the desktop run `mt5-gui` and log in to your broker. The headless MT5 service restarts every 30 seconds until you do this.

**Run.**

```bash
sudo bash /opt/algolab/deploy/ctl.sh start
```

This starts the dashboard, the headless MT5 service, the framework, pipeline, health and backup timers, and the MCP server. Start does not enable trading.

Dashboard: it listens on `127.0.0.1:8050` on the server only. Open it from your PC through an SSH tunnel: `ssh -L 8050:127.0.0.1:8050 <user>@<server-ip>`, then http://127.0.0.1:8050. (The firewall rule for port 8050 does not expose it, because Docker binds it to localhost.)

**Status:** `sudo bash /opt/algolab/deploy/ctl.sh status`. Logs: `journalctl -u algolab-mt5 -f` and `journalctl -u algolab-pipeline -n 50`.

**Stop.**

```bash
sudo bash /opt/algolab/deploy/ctl.sh stop
```

This turns the kill switch on first, then stops the timers, the MT5 service and the MCP server. The dashboard stays up, so you can still press Start from the browser. To allow trading again later, after `start`: `sudo -u <app user> /opt/algolab/.venv/bin/algolab resume`.

---

## Codespaces

**Install, once.**
1. Add the Codespaces secrets (repository settings, Codespaces secrets): `VNC_PASSWORD` (the noVNC login) and `DASH_PASSWORD` (the dashboard). Without `VNC_PASSWORD` the MT5 screen is not started; without `DASH_PASSWORD` the dashboard is not started.
2. Create the codespace on the repo, with at least 4 cores and 16 GB. From the command line: `gh codespace create --repo Ravindhu/algo-lab --machine basicLinux32gb`. Or use the Code → Codespaces button.

The setup runs by itself on creation: the Python packages, then Windows Python 3.13 and MT5 in the Wine prefix `/workspaces/.mt5_wine`. This takes a long time the first time.

Then, once: open the **Ports** tab, open port **6080** (noVNC), log in to MT5 with your broker account.

**Run.** In the codespace terminal:

```bash
bash scripts/codespace.sh start
```

It starts the virtual screen, VNC/noVNC, the MT5 terminal and, if `DASH_PASSWORD` is set, the dashboard on port **8050** (Ports tab). It also runs on every resume.

To run one live cycle by hand (it still obeys the kill switch and `DRY_RUN`): `bash scripts/wine/wine_python.sh -m algolab.live.pipeline`.

**Status:** `bash scripts/codespace.sh status`.

**Stop.** `bash scripts/codespace.sh stop`. It turns the kill switch on, then stops the dashboard, the MT5 terminal, VNC and the virtual screen. Codespaces also suspends after an idle timeout; the next start runs `codespace.sh start` again.

---

## Dashboard controls (all environments)

Open the dashboard (see the environment sections for the address), then use the top bar:

- **Cycle:** Start cycle clears the kill switch and runs one cycle now through every gate. Stop cycle engages the kill switch. Reset cycle archives the last-cycle reports (to `state/archive/`) and clears a stale lock. Reset is refused while a cycle is running. It never touches the kill switch, the journal, open positions or settings.
- **Settings:** MT5 login and server, MT5 password, depth feed key, Forex Factory login and password, Telegram chat ID and bot token, Anthropic key, Ollama URL, model and key. Secrets are encrypted in `.env` (`ALGOLAB_KEY_FILE` points at the key file, outside the repo). A saved secret is never shown again. Cycles read `.env` when they start, so new values apply from the next cycle.
- **Start, reset and save need `DASH_ALLOW_WRITES=true`** in `.env` (or the environment). Stop is always allowed. Without it the buttons are disabled and say why.

Start can place orders. It runs a real cycle, so with `DRY_RUN=false` and the gates passed it trades. Leave `DRY_RUN=true` until the validation and demo checks below are done.

Plain HTTP sends the dashboard password on every request. Keep the dashboard on localhost, behind an SSH tunnel or a private VPN, not on the open internet.

---

## Automatic operation (what starts by itself)

| | Dashboard | Live cycle (every 5 min) | Starts when |
|---|---|---|---|
| Windows | `AlgoLab-Dashboard` task, http://127.0.0.1:8050 | `AlgoLab-Framework` task (existing) | you log in |
| Ubuntu VPS | `algolab-dashboard.service` (host, port 8050) | `algolab-framework.timer` + `algolab-mt5.service` | the server boots |
| Codespaces | `scripts/codespace.sh` (needs `DASH_PASSWORD`) | `scripts/codespace_scheduler.sh` | the codespace starts or resumes |

Starting these does not place orders by itself. Each cycle still passes every gate:

1. **Kill switch** off (`algolab resume`).
2. **`DRY_RUN=false`** in `.env`. The default `true` only alerts.
3. **Enabled strategies** in `config/framework.json`. The default is off.
4. **Validation gate:** `validation_gate()` blocks new entries on parameters that have not passed the replay on real history.
5. **Prop and risk rules** (`config/prop.json`, `config/risk.json`).

### Turning on live trading (your decisions, not automatic)

Live trading cannot be switched on by the installer, and the project does not switch it on for you:

1. Put real history CSVs in `data/` and run `algolab validate` until it passes.
2. Enable the validated strategies in `config/framework.json`. Run a demo account first.
3. Set `DRY_RUN=false` in `.env`.

Check the state at any time: `algolab status` (kill switch, last cycle, blockers).

---

## Known gaps

- Not run end to end on any environment yet: the Wine and MT5 download hosts were not reachable from the build sandbox. Run the install once on each environment and check `status` before relying on it.
- The MT5 login is manual in every environment, by design: broker credentials stay out of code and config.
- The strategy selection and optimization timers are not enabled on Ubuntu. Windows runs the selection task daily, which writes `framework.json`; review it before relying on it.
- The Codespaces live cycle runs only while the codespace is awake.
- The Ubuntu dashboard is reachable only through an SSH tunnel. There is no TLS proxy in the installer.
