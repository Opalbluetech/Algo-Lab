# Run it: install, start, stop

How to install, start, stop and check AlgoLab in each environment. For what the system is and its safety rules, read [agent.md](../../agent.md) and the [README](../../README.md).

**Safe defaults:** `DRY_RUN=true` (setup never changes it), `config/framework.json` `"enabled": false`, and automation off until you press Start. Nothing places an order until you turn on live trading yourself (see "Turning on live trading").

## At a glance

| | One command (install / create) | Then | Start | Stop |
|---|---|---|---|---|
| Windows PC or VPS | `powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Mode Standalone` | open http://127.0.0.1:8050, log in as owner | Dashboard → **Cycle → Start** | Dashboard → **Cycle → Stop** |
| Ubuntu VPS | `sudo bash install_server.sh <TRUSTED_IP>` (from a clone) | SSH tunnel to the dashboard, log in as owner | Dashboard → **Cycle → Start** | Dashboard → **Cycle → Stop** |
| Codespaces | create the codespace (setup runs by itself) | open port 8050, log in as owner | Dashboard → **Cycle → Start** | Dashboard → **Cycle → Stop** |

The dashboard is the control panel everywhere. The command-line `status` and `stop` below are for when the dashboard itself is down.

## Owner login and credentials (every environment)

Setup creates `.env` from the template, the encryption key outside the repo, and the owner dashboard password. The password is the only thing you type during setup: the installer asks for it (at least 12 characters) and never shows it again. On Codespaces it comes from the `DASH_PASSWORD` secret.

Then, in the dashboard, under **Settings**, enter everything else:
- MT5 login and server, and the MT5 password (encrypted).
- Depth feed key, Forex Factory login and password, Telegram chat ID and bot token, Anthropic key, Ollama URL, model and key.

A saved secret is never shown again. New values apply from the next cycle: each cycle reads `.env` when it starts, so no restart is needed.

Start, Reset and saving need `DASH_ALLOW_WRITES=true`. Setup sets it when it creates the owner password; set it to `false` in `.env` to make the dashboard read-only.

---

## Dashboard controls

- **Cycle → Start:** automation on, kill switch cleared, MT5 started if it is not running, one cycle now. From then on a cycle runs every 5 minutes, automatically, until you press Stop.
- **Cycle → Stop:** automation off (no more cycles) and kill switch on (no orders). It works even when writes are disabled.
- **Cycle → Reset:** archives the last-cycle reports into `state/archive/` and clears a stale lock. Refused while a cycle is running. It never touches the kill switch, the journal, open positions or settings.
- **Settings:** the credentials listed above.
- The top-bar STOP button does the same as Cycle → Stop.

Start can place orders. With `DRY_RUN=true` a cycle only reports. Place orders only after the validation and demo checks below.

Plain HTTP sends the dashboard password on every request. Keep the dashboard on localhost, behind an SSH tunnel or a private VPN, never open to the internet.

---

## Automatic operation (what runs by itself)

Each environment's scheduler runs the pipeline every 5 minutes. The pipeline first checks the automation switch and exits at once when it is off, so the schedulers do nothing until you press Start, and they keep running after a restart once it is on.

| | Dashboard | Scheduler | MT5 terminal |
|---|---|---|---|
| Windows | `AlgoLab-Dashboard` task, at logon, restarts on failure | `AlgoLab-Framework` task | Start opens it if it is not running (`ALGOLAB_MT5_EXE` if it is installed elsewhere) |
| Ubuntu VPS | `algolab-dashboard.service` (host, port 8050) | `algolab-framework.timer`; `algolab-app.service` starts the services at boot | `algolab-mt5.service` (headless, always on) |
| Codespaces | `scripts/codespace.sh start`, on every start and resume | `scripts/codespace_scheduler.sh` | started by `codespace.sh start` |

Each cycle still passes every gate: the automation switch, the kill switch, `DRY_RUN`, the enabled strategies, the validation gate, and the prop and risk rules.

## Turning on live trading (your decisions, not automatic)

The installer does not enable trading, and the project does not enable it for you:

1. Put real history CSVs in `data/` and run `algolab validate` until it passes.
2. Enable the validated strategies in `config/framework.json`. Run a demo account first.
3. Set `DRY_RUN=false` in `.env`.

Check the state any time: the Cycle panel, or `algolab status`.

---

## Windows (PC or Windows VPS)

**Install, once.** From the project folder in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Mode Standalone
```

Use `-Mode Vps` on a PC that also syncs data and account state to a VPS. The installer installs Python 3.13, the MT5 terminal and the packages, creates `.env`, the key and the owner password (it asks for the password), registers the scheduled tasks and starts them, dashboard included.

Then open http://127.0.0.1:8050, log in as owner, enter the MT5 login and password under Settings, and press Cycle → Start.

**Status:** `powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Action status`.

**Stop without the dashboard:** `... -Action stop` disables the tasks. `.\.venv\Scripts\algolab.exe kill` blocks trading. `... -Action start` starts the tasks again (the kill switch stays on until you press Start in the dashboard or run `algolab resume`).

**Remove** the tasks, keeping the project files and `.env`: `... -Action uninstall`.

---

## Ubuntu VPS

**Install, once.** On a fresh server, clone the repo and run the installer from the clone:

```bash
git clone https://github.com/Ravindhu/algo-lab
cd algo-lab
sudo bash install_server.sh <TRUSTED_IP>
```

The installer copies the project to `/opt/algolab`, installs Chrome, WineHQ, winetricks, the desktop, Docker, the firewall, the Python venv, Windows Python and MT5 in the Wine prefix, the timers and the services, and runs the setup (asks for the owner password). Set `ALGOLAB_OWNER_PASSWORD` before running to skip the prompt on a scripted install.

Then open the dashboard through an SSH tunnel, log in as owner, enter the MT5 credentials under Settings, and press Cycle → Start:

```bash
ssh -L 8050:127.0.0.1:8050 <user>@<server-ip>      # then open http://127.0.0.1:8050
```

The dashboard listens on the server's localhost only; the firewall rule for port 8050 does not expose it.

**Status:** `sudo bash /opt/algolab/deploy/ctl.sh status`. Logs: `journalctl -u algolab-mt5 -f`, `journalctl -u algolab-dashboard -n 50`, `journalctl -u algolab-pipeline -n 50`.

**Stop without the dashboard:** `sudo bash /opt/algolab/deploy/ctl.sh stop`. It turns the kill switch on, stops the timers, MT5 and the MCP server, and leaves the dashboard up. The reboot service (`algolab-app`) starts the services again, but it does not turn automation back on: press Start in the dashboard.

**Start without the dashboard:** `sudo bash /opt/algolab/deploy/ctl.sh start`.

---

## Codespaces

**Create, once.**
1. Add the Codespaces secret `DASH_PASSWORD` (the owner password, at least 12 characters). Optional: `VNC_PASSWORD` for the noVNC screen; without it the owner password is used.
2. Create the codespace: `gh codespace create --repo Ravindhu/algo-lab --machine basicLinux32gb`, or use the Code → Codespaces button. Use at least 4 cores and 16 GB.

Setup runs by itself: the Python packages, the encryption key (under `/workspaces/.algolab`, so it survives rebuilds), `.env`, Windows Python and MT5 in the Wine prefix. The first setup takes a long time.

Then, once: open the **Ports** tab, open port **8050** (dashboard) and **6080** (the MT5 screen), log in to the dashboard as owner, enter the MT5 credentials under Settings, press Cycle → Start. If MT5 asks you to log in, do it once in the 6080 screen.

**Start without the dashboard:** `bash scripts/codespace.sh start`. It runs on every start and resume.

**Status:** `bash scripts/codespace.sh status`.

**Stop without the dashboard:** `bash scripts/codespace.sh stop`. Codespaces also suspends after an idle timeout.

---

## Known gaps

- Not run end to end on any environment yet: the Wine and MT5 download hosts were not reachable from the build sandbox. Run each install once and check Cycle → Start before relying on it.
- The MT5 terminal must be able to log in with the credentials you enter. If your broker requires a manual step (2FA, a terminal update), the terminal window asks for it once.
- The owner password cannot be changed from the dashboard yet. Change it by editing `DASH_PASSWORD` in `.env`.
- The strategy selection and optimization timers are not enabled on Ubuntu. Windows runs the selection task daily, which writes `framework.json`; review it before relying on it.
