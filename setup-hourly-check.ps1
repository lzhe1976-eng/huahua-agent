# setup-hourly-check.ps1 -- create the HuaHuaAgentHourlyCheck scheduled task.
# Run once (double-click; it self-elevates via the task creation prompt if needed).
# Pure ASCII, PowerShell 5.1 safe.
# Creates an hourly task (highest run level, hidden via wscript launcher),
# then allows start on battery and disables stop-on-battery-switch, so a
# laptop switching to battery power does not kill the keep-alive.
$taskName = "HuaHuaAgentHourlyCheck"
$vbs = Join-Path $PSScriptRoot "run-hourly-check-hidden.vbs"
schtasks /delete /tn $taskName /f 2>$null | Out-Null
schtasks /create /tn $taskName /tr "wscript.exe ""$vbs""" /sc hourly /mo 1 /rl HIGHEST /f
$task = Get-ScheduledTask -TaskName $taskName
$task.Settings.DisallowStartIfOnBatteries = $false
$task.Settings.StopIfGoingOnBatteries = $false
Set-ScheduledTask -InputObject $task | Out-Null
$task = Get-ScheduledTask -TaskName $taskName
$task | Select-Object TaskName, State | Format-List
$task.Settings | Select-Object DisallowStartIfOnBatteries, StopIfGoingOnBatteries | Format-List
$task.Triggers | Select-Object Repetition, StartBoundary, Enabled | Format-List
