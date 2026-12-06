# Plan 6.11, PC: registers the framework cycle as a Windows scheduled task at the LTF length.
# Run once from PowerShell. The task is NOT started by this script. Enable it after the framework is validated.
#   .\register_framework_task.ps1 -AppDir C:\algolab -Minutes 5
param(
    [string]$AppDir = 'C:\algolab',
    [int]$Minutes = 5
)
$python = Join-Path $AppDir '.venv\Scripts\python.exe'
# The interval is declared to the code through ALGOLAB_CYCLE_MINUTES (must match cycle_interval_minutes).
$cmd = "set ALGOLAB_PROFILE=local&& set ALGOLAB_CYCLE_MINUTES=$Minutes&& `"$python`" -m algolab.live.pipeline"
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument "/c $cmd" -WorkingDirectory $AppDir
# Start 30 seconds after the next whole interval so the bar has closed.
$now = Get-Date
$next = $now.Date.AddMinutes([math]::Ceiling(($now - $now.Date).TotalMinutes / $Minutes) * $Minutes).AddSeconds(30)
$trigger = New-ScheduledTaskTrigger -Once -At $next -RepetitionInterval (New-TimeSpan -Minutes $Minutes)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName 'AlgoLab framework' -Action $action -Trigger $trigger -Settings $settings `
    -Description 'AlgoLab framework cycle at the LTF length' -Force | Out-Null
Write-Output "Registered 'AlgoLab framework' every $Minutes min. It is not started yet."
