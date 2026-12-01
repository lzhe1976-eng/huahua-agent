@echo off
rem ============================================================
rem stop-agent.bat -- kill switch for the huahua agent service.
rem   Stops ALL pythonw.exe processes running huahua-agent-service.py
rem   (not just the first one -- on Windows several processes can
rem   share one port, and killing only the first leaves the rest).
rem   Self-elevates: the service runs elevated (/rl HIGHEST) and an
rem   elevated process's CommandLine is invisible to a non-elevated
rem   session, so this script must run elevated to see it.
rem   Usage: double-click to stop the service now.
rem          stop-agent.bat uninstall  -- also delete the HuaHuaAgent
rem          scheduled task so it does not start again at logon.
rem   ASCII only. Does NOT touch the receiver, the Runner, SSH,
rem   or any other scheduled task.
rem ============================================================

rem --- self-elevate if not admin ---
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

setlocal
powershell -NoProfile -ExecutionPolicy Bypass -Command "$procs = Get-CimInstance Win32_Process -Filter 'Name=''pythonw.exe''' | Where-Object { $_.CommandLine -like '*huahua-agent-service.py*' }; if ($procs) { $count = @($procs).Count; $procs | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; Start-Sleep -Seconds 2; $left = @(Get-CimInstance Win32_Process -Filter 'Name=''pythonw.exe''' | Where-Object { $_.CommandLine -like '*huahua-agent-service.py*' }).Count; Write-Host ('Stopped ' + $count + ' huahua-agent-service process(es). Remaining: ' + $left + '.') } else { Write-Host 'No huahua-agent-service process found.' }"

if /i "%1"=="uninstall" (
  schtasks /delete /tn HuaHuaAgent /f
  if %errorlevel% equ 0 (
    echo Scheduled task HuaHuaAgent deleted. It will not start at logon.
  ) else (
    echo No HuaHuaAgent scheduled task found (or it could not be deleted).
  )
) else (
  echo The scheduled task HuaHuaAgent is still there;
  echo the service will start again at the next logon.
  echo To remove it too, run: stop-agent.bat uninstall
)
pause
endlocal
exit /b 0
