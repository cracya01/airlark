<#
.SYNOPSIS
    Run airlark in the background on Windows with Task Scheduler.

.DESCRIPTION
    Registers a scheduled task named "airlark" for the current user. It starts at logon with
    pythonw.exe (no console window), and is started again every 5 minutes; while one copy is
    running, those extra starts are ignored, so a bot that has exited comes back within 5 minutes.

    Run it from the repository root in PowerShell:
        powershell -ExecutionPolicy Bypass -File deploy\install-windows-task.ps1

.PARAMETER Root
    The airlark repository, with its .venv. Defaults to the parent of this script's folder.

.PARAMETER Config
    Path to config.toml. Defaults to %APPDATA%\airlark\config.toml.

.PARAMETER LogFile
    Path to the log file. Defaults to %LOCALAPPDATA%\airlark\airlark.log.

.PARAMETER Uninstall
    Stop and remove the task.
#>
param(
    [string]$Root = (Split-Path -Parent $PSScriptRoot),
    [string]$Config = (Join-Path $env:APPDATA "airlark\config.toml"),
    [string]$LogFile = (Join-Path $env:LOCALAPPDATA "airlark\airlark.log"),
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$TaskName = "airlark"

if ($Uninstall) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task '$TaskName'."
    return
}

$Pythonw = Join-Path $Root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $Pythonw)) { throw "Not found: $Pythonw. Create the virtual environment first." }
if (-not (Test-Path $Config)) { throw "Not found: $Config. Create the config file first." }
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $LogFile) | Out-Null

$action = New-ScheduledTaskAction -Execute $Pythonw `
    -Argument "-m airlark -c `"$Config`" --log-file `"$LogFile`"" `
    -WorkingDirectory $Root

$user = "$env:USERDOMAIN\$env:USERNAME"
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$every5min = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)

$settings = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries

$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger @($atLogon, $every5min) `
    -Settings $settings -Principal $principal -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "Registered and started scheduled task '$TaskName'. Log: $LogFile"
