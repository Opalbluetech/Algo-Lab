# Run it: install, start, stop

How to install, start, stop and check AlgoLab in each environment. For what the system is and its safety rules, read [agent.md](../../agent.md) and the [README](../../README.md).

**Safe defaults:** `DRY_RUN=true` (setup never changes it), `config/framework.json` `"enabled": false`, and automation off until you press Start. Nothing places an order until you turn on live trading yourself (see "Turning on live trading").

## At a glance

| | One command (install / create) | Then | Start | Stop |
|---|---|---|---|---|
| Windows PC or VPS | `powershell -ExecutionPolicy Bypass -File .\install_windows.ps1 -Mode Standalone` | open http://127.0.0.1:8050, sign up as owner (first visit), then Sign in | Dashboard → **Cycle → Start** | Dashboard → **Cycle → Stop** |
| Ubuntu VPS | `sudo bash install_server.sh <TRUSTED_IP>` (from a clone) | SSH tunnel to the dashboard, sign up as owner (first visit) | Dashboard → **Cycle → Start** | Dashboard → **Cycle → Stop** |
| Codespaces | create the codespace (setup runs by itself) | open port 8050, sign up as owner (first visit) | Dashboard → **Cycle → Start** | Dashboard → **Cycle → Stop** |

The dashboard is the control panel everywhere. The command-line `status` and `stop` below are for when the dashboard itself is down.

## Owner account and credentials (every environment)

Setup creates `.env` from the template and the encryption key outside the repo. It does not ask for a password. The owner account is made in the browser:

1. Open the dashboard. The first visit goes to **/signup**: choose a username and a password (at least 12 characters).
2. You are signed in. Next, turn on 2FA (below). It is the only way to reset a forgotten password in the browser, so set it up before you need it.
3. You are signed in. A session lasts 12 hours (`session_hours` in `config/dashboard.json`) and ends when the dashboard restarts.

Later visits go to **/login**. The owner can also:
- **Forgot password:** on the sign-in page choose *Forgot password?*, enter the 6-digit code from the authenticator app and a new password. This works only when 2FA is on. Every browser is then signed out. Without 2FA, run `python -m algolab.cli owner reset-password` on the machine (the way back in needs the machine itself).
- **Two-factor sign-in (optional):** **Account → Two-factor sign-in → Set up 2FA** shows a QR code for an authenticator app. Confirm with a code from the app to turn it on. From then on sign-in also asks for the 6-digit code. While 2FA is on, scripts that use HTTP Basic with the owner login are refused.
- **Account:** change the password (the current password is always needed, and the 2FA code too when 2FA is on), or sign out.

Then, in the dashboard, under **Settings**, enter everything else:
- MT5 login and server, and the MT5 password (encrypted).
- Depth feed key, Forex Factory login and password, Telegram chat ID and bot token, Anthropic key, Ollama URL, model and key.

Press **Sign in** (top bar) to check the MT5 login and the Forex Factory login. It only checks: it starts the MT5 terminal if needed, reads the account, and reports the result. It never trades. The Forex Factory check opens the site's login page in a headless browser: the site's terms apply, and a change to its page breaks the check until its selectors in `config/connect.json` are updated.

A saved secret is never shown again. New values apply from the next cycle: each cycle reads `.env` when it starts, so no restart is needed.

Start, Reset and saving need `DASH_ALLOW_WRITES=true` (the default in `.env`, after you sign in). Set it to `false` in `.env` to make the dashboard read-only.

---

## Dashboard controls

- **Cycle → Start:** automation on, kill switch cleared, MT5 started if it is not running, one cycle now. From then on a cycle runs every 5 minutes, automatically, until you press Stop.
- **Cycle → Stop:** automation off (no more cycles) and kill switch on (no orders). It works even when writes are disabled.
- **Cycle → Reset:** archives the last-cycle reports into `state/archive/` and clears a stale lock. Refused while a cycle is running. It never touches the kill switch, the journal, open positions or settings.
- **Settings:** the credentials listed above.
- The top-bar STOP button does the same as Cycle → Stop.

Start can place orders. With `DRY_RUN=true` a cycle only reports. Place orders only after the validation and demo checks below.

Plain HTTP sends the owner password at sign-in and the session cookie with every request. Keep the dashboard on localhost, behind an SSH tunnel or a private VPN, never open to the internet.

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

Use `-Mode Vps` on a PC that also syncs data and account state to a VPS. The installer installs Python 3.13, the MT5 terminal and the packages, creates `.env` and the key, registers the scheduled tasks and starts them, dashboard included.

Then open http://127.0.0.1:8050, sign up as owner on the first visit, enter the MT5 login and password under Settings, and press Cycle → Start.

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

The installer copies the project to `/opt/algolab`, installs Chrome, WineHQ, winetricks, the desktop, Docker, the firewall, the Python venv, Windows Python and MT5 in the Wine prefix, the timers and the services, and runs the setup (`.env` and the key; the owner account is made in the browser).

Then open the dashboard through an SSH tunnel, sign up as owner on the first visit, enter the MT5 credentials under Settings, and press Cycle → Start:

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
1. Optional: the Codespaces secret `VNC_PASSWORD` for the noVNC screen. Without it a random password is made once and kept in `~/.cache/algolab-vnc/vnc_password` (the startup log prints the path).
2. Create the codespace: `gh codespace create --repo Ravindhu/algo-lab --machine basicLinux32gb`, or use the Code → Codespaces button. Use at least 4 cores and 16 GB.

Setup runs by itself: the Python packages, the encryption key (under `/workspaces/.algolab`, so it survives rebuilds), `.env`, Windows Python and MT5 in the Wine prefix. The first setup takes a long time.

Then, once: open the **Ports** tab, open port **8050** (dashboard). For the MT5 screen, open the **direct link** that `codespace.sh start` prints (also saved in `~/.cache/algolab-vnc/mt5_link.txt`): it fills in the VNC password and opens straight to the MT5 terminal. The link contains the password, so treat it as a secret; `VNC_PASSWORD` is used as typed but only its first 8 characters count.  sign up as owner on the first visit , enter the MT5 credentials under Settings, press Cycle → Start. If MT5 asks you to log in, do it once in the 6080 screen.

**Start without the dashboard:** `bash scripts/codespace.sh start`. It runs on every start and resume.

**Status:** `bash scripts/codespace.sh status`.

**Stop without the dashboard:** `bash scripts/codespace.sh stop`. Codespaces also suspends after an idle timeout.

---

## Known gaps

- Not run end to end on any environment yet: the Wine and MT5 download hosts were not reachable from the build sandbox. Run each install once and check Cycle → Start before relying on it.
- The MT5 terminal must be able to log in with the credentials you enter. If your broker requires a manual step (2FA, a terminal update), the terminal window asks for it once.
- Forgot password works with a 2FA code (2FA must be on) or `algolab owner reset-password` on the machine. The owner account is created by whoever reaches the dashboard first: sign up right after install, and keep the dashboard off the public internet until you have.
- The Forex Factory login selectors in `config/connect.json` are unverified: they were written without seeing the live login page. Run **Sign in** once and adjust the selectors if it reports the layout changed.
- The strategy selection and optimization timers are not enabled on Ubuntu. Windows runs the selection task daily, which writes `framework.json`; review it before relying on it.
