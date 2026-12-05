<#
.SYNOPSIS
  Register (or remove) a per-user logon task that keeps Reference Studio running on :8199.

.DESCRIPTION
  Creates the scheduled task "ChromaticReferenceStudio": starts at user logon, hidden window,
  restarts up to 3 times (1 min apart) if it exits, never time-limited. No admin rights needed.

  Usage:
    powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1            # install
    powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Remove    # uninstall
    powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Port 8199 -Status

  written_by: cursor-agent | source_evidence: user request 2026-11-29 |
  confidence_tier: verified_cpu | supersedes: null
#>
param(
  [int]$Port = 8199,
  [switch]$Remove,
  [switch]$Status
)

$ErrorActionPreference = "Stop"
$TaskName = "ChromaticReferenceStudio"
$Repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonW = Join-Path $Repo ".venv\Scripts\pythonw.exe"
$Exe = Join-Path $Repo ".venv\Scripts\ref-studio.exe"

if ($Status) {
  $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  if ($t) { $t | Get-ScheduledTaskInfo | Format-List TaskName, LastRunTime, LastTaskResult, NextRunTime }
  else { Write-Host "Task $TaskName is not installed." }
  try {
    $r = Invoke-WebRequest "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 3
    Write-Host "http://127.0.0.1:$Port/ -> $($r.StatusCode)"
  } catch { Write-Host "http://127.0.0.1:$Port/ is not responding." }
  return
}

if ($Remove) {
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
  Write-Host "Removed task $TaskName."
  return
}

if (-not (Test-Path $PythonW)) { throw "Missing $PythonW. Create the venv first: python -m venv .venv; .venv\Scripts\pip install -e .[dev,triage]" }

$action = New-ScheduledTaskAction -Execute $PythonW -Argument "-m reference_studio.cli serve --port $Port" -WorkingDirectory $Repo
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
  -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -Hidden
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
  -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "Installed task $TaskName (runs hidden at logon): $PythonW -m reference_studio.cli serve --port $Port"
Write-Host "Start now with: Start-ScheduledTask -TaskName $TaskName   (stop any manual :$Port server first)"
