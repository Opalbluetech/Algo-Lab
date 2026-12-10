<#
AlgoLab native Windows setup: Python 3.13 and the project packages, with no Wine and no Xvfb.

  powershell -ExecutionPolicy Bypass -File .\scripts\windows\setup.ps1

It creates .venv in the repo, installs requirements.txt (which includes MetaTrader5 on Windows), installs the
package, the Chromium browser for the Sign in check, creates .env and the encryption key (never overwrites an
existing .env), then runs `algolab doctor`. It does NOT install the MT5 terminal, the scheduled tasks or WinSCP:
use install_windows.ps1 for the full standalone or VPS install.

Safe to re-run: each step is skipped or repeated harmlessly.
#>
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Venv = Join-Path $Root ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"

function Step([string]$msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

function Run {
  param([Parameter(ValueFromRemainingArguments = $true)] $Cmd)
  & $Cmd[0] @($Cmd[1..($Cmd.Count - 1)])
  if ($LASTEXITCODE -ne 0) { throw "Command failed ($LASTEXITCODE): $($Cmd -join ' ')" }
}

Step "Python 3.13"
& py -3.13 --version *> $null
if ($LASTEXITCODE -ne 0) {
  winget install --id Python.Python.3.13 -e --silent --accept-package-agreements --accept-source-agreements
  # winget does not update this session's PATH, so reload it.
  $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
  & py -3.13 --version *> $null
  if ($LASTEXITCODE -ne 0) { throw "Python 3.13 was installed. Open a NEW PowerShell window and run this script again." }
}
Write-Host "Python 3.13 found."

Step "Virtual environment (.venv)"
if (-not (Test-Path $Py)) { Run py -3.13 -m venv $Venv }

Step "Python packages (requirements.txt includes MetaTrader5 on Windows)"
Run $Py -m pip install --upgrade pip
Run $Py -m pip install -r (Join-Path $Root "requirements.txt")
Run $Py -m pip install -e $Root
Run $Py -m playwright install chromium
Run $Py (Join-Path $Root "scripts\check_deps.py")

Step "Folders and setup files (.env and encryption key)"
foreach ($d in @("data", "reports", "logs", "state")) {
  New-Item -ItemType Directory -Force -Path (Join-Path $Root $d) | Out-Null
}
Run $Py (Join-Path $Root "scripts\bootstrap.py") --profile local

Step "algolab doctor (FAIL lines are expected until strategies are validated and .env is filled in)"
$env:PYTHONPATH = Join-Path $Root "src"
& $Py -m algolab.cli doctor
Write-Host "`nSetup finished. Next: fill in .env (keep DRY_RUN=true), log in to the MT5 terminal, then run 'algolab validate'."
