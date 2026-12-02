param(
    [switch]$Uninstall,
    [ValidateRange(1, 60)][int]$IntervalMinutes = 1
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$taskName = 'Ngrok Reverse Proxy Recovery'
$startupFolder = [Environment]::GetFolderPath('Startup')
$shortcutPath = Join-Path $startupFolder 'Ngrok Reverse Proxy.lnk'

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $shortcutPath) {
        Remove-Item -LiteralPath $shortcutPath -ErrorAction Stop
    }
    Write-Output "Removed '$taskName' task and sign-in shortcut. Running processes are unchanged."
    exit 0
}

$pythonw = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw)) {
    throw "Project virtual environment missing at $pythonw"
}

$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction `
    -Execute $pythonw `
    -Argument '-m ngrok_reverse_proxy.recovery' `
    -WorkingDirectory $projectRoot
$triggers = @(
    (New-ScheduledTaskTrigger -AtLogOn -User $identity),
    (New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes($IntervalMinutes) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes))
)
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2)

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $triggers `
    -Principal $principal `
    -Settings $settings `
    -Description 'Recover the standalone ngrok tunnel, reverse proxy, and shared upstream listeners during owner sessions.' `
    -Force | Out-Null

New-Item -ItemType Directory -Force -Path $startupFolder | Out-Null
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = '-m ngrok_reverse_proxy.tunnel watch'
$shortcut.WorkingDirectory = $projectRoot
$shortcut.WindowStyle = 7
$shortcut.Description = 'Standalone ngrok reverse proxy and tunnel watcher.'
$shortcut.Save()

$runtime = Join-Path $projectRoot '.runtime'
New-Item -ItemType Directory -Force -Path $runtime | Out-Null
@{
    mode = 'owner-sign-in-limited'
    task = $taskName
    interval_minutes = $IntervalMinutes
    shortcut = $shortcutPath
    before_sign_in = $false
} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runtime 'startup.json') -Encoding UTF8

Write-Output "Silent reverse-proxy recovery installed (zero admin elevation): logon + every $IntervalMinutes minute(s)."
