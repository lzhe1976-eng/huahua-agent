# restart-agent.ps1 -- restart the HuaHuaAgent scheduled task.
# One-click agent update helper. Pure ASCII, PowerShell 5.1 safe.
# Run detached (Start-Process -WindowStyle Hidden); the agent dies
# mid-restart, so this must run in its own process.
$logDir = Join-Path $PSScriptRoot "logs"
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$log = Join-Path $logDir "agent-restart.log"
function Log($msg) {
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    "$ts $msg" | Out-File -FilePath $log -Append -Encoding ascii
}
Log "restart-agent.ps1 start"
Start-Sleep -Seconds 3
Log "stopping HuaHuaAgent"
schtasks /end /tn HuaHuaAgent | Out-Null
Start-Sleep -Seconds 2
Log "starting HuaHuaAgent"
schtasks /run /tn HuaHuaAgent | Out-Null
Log "restart-agent.ps1 done"
