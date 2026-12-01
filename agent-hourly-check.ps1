# agent-hourly-check.ps1 -- light hourly keep-alive for the huahua agent.
# Runs once an hour via scheduled task HuaHuaAgentHourlyCheck (hidden, no window).
# Checks the agent port and restarts the HuaHuaAgent task if it is down.
# Logs only when it takes action.
# Pure ASCII, PowerShell 5.1 safe.
$scriptDir = $PSScriptRoot
$logDir = Join-Path $scriptDir "logs"
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$logFile = Join-Path $logDir "agent-hourly-check.log"
function Write-Log($msg) {
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Add-Content -Path $logFile -Value "$ts $msg"
}
function Test-Port($ip, $port, $timeoutMs) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $ar = $client.BeginConnect($ip, $port, $null, $null)
        $ok = $ar.AsyncWaitHandle.WaitOne($timeoutMs, $false)
        if ($ok) { $client.EndConnect($ar); return $true }
        return $false
    } catch { return $false } finally { $client.Close() }
}
# Agent address: read huahua-agent.env next to this script, else localhost.
$bind = "127.0.0.1"
$port = 8901
$envFile = Join-Path $scriptDir "huahua-agent.env"
if (Test-Path $envFile) {
    foreach ($line in (Get-Content $envFile)) {
        if ($line -match '^\s*HUAHUA_AGENT_BIND\s*=\s*(.+?)\s*$') { $bind = $Matches[1] }
        if ($line -match '^\s*HUAHUA_AGENT_PORT\s*=\s*(\d+)\s*$') { $port = [int]$Matches[1] }
    }
}
if (-not (Test-Port $bind $port 2000)) {
    Write-Log "HOURLY AGENT DOWN: ${bind}:${port} no response, restarting HuaHuaAgent"
    schtasks /run /tn HuaHuaAgent | Out-Null
    Write-Log "HOURLY AGENT RESTART issued"
}
