@echo off
rem ============================================================
rem install-agent.bat -- install the huahua resident agent service
rem   Creates a scheduled task "HuaHuaAgent" that starts the service
rem   at logon in the user's desktop session (/it, /rl HIGHEST).
rem   Run by double-clicking. Self-elevates (UAC prompt).
rem   ASCII only.
rem
rem   Bind address: tries the Tailscale IPv4 address first
rem   (so a remote controller on the same tailnet can reach it);
rem   falls back to 127.0.0.1 (local only). Override by editing
rem   huahua-agent.env after install (HUAHUA_AGENT_BIND) and
rem   restarting the task.
rem ============================================================

rem --- self-elevate if not admin ---
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)

setlocal
set SVC_DIR=%~dp0
if "%SVC_DIR:~-1%"=="\" set SVC_DIR=%SVC_DIR:~0,-1%
set SVC_PY=%SVC_DIR%\huahua-agent-service.py
set SVC_ENV=%SVC_DIR%\huahua-agent.env

if not exist "%SVC_PY%" (
  echo [FAIL] Service script not found: %SVC_PY%
  echo Put this .bat in the same folder as huahua-agent-service.py
  echo and run it again.
  pause
  exit /b 1
)

rem --- find the Python interpreter (needs pywinauto for UIA endpoints) ---
set PYW=
for /f "delims=" %%p in ('where pythonw.exe 2^>nul') do if not defined PYW set PYW=%%p
if not defined PYW (
  echo [FAIL] pythonw.exe not found on PATH.
  echo Install Python 3.11+ and pywinauto (pip install pywinauto),
  echo then run this installer again.
  pause
  exit /b 1
)
echo Using interpreter: %PYW%

rem --- pick the bind address: Tailscale IPv4 if present, else localhost ---
set BIND=127.0.0.1
for /f "tokens=1" %%a in ('tailscale ip -4 2^>nul') do if not defined TSIP set TSIP=%%a
if defined TSIP set BIND=%TSIP%
echo Bind address: %BIND%

rem --- write the service config ---
> "%SVC_ENV%" echo # huahua-agent-service config (written by install-agent.bat)
>>"%SVC_ENV%" echo HUAHUA_AGENT_BIND=%BIND%
>>"%SVC_ENV%" echo HUAHUA_AGENT_PORT=8901
>>"%SVC_ENV%" echo # To allow other machines on your tailnet, add their IPs:
>>"%SVC_ENV%" echo # HUAHUA_AGENT_ALLOWED_IPS=127.0.0.1,::1,100.x.x.x
echo Config written: %SVC_ENV%

rem --- if the service already answers, nothing to install ---
for /f %%a in ('curl -s -o nul -w "%%{http_code}" http://%BIND%:8901/health 2^>nul') do set CODE=%%a
if "%CODE%"=="200" (
  echo [OK] Service is already running on %BIND%:8901. Nothing to do.
  pause
  exit /b 0
)

rem --- if something else holds port 8901, stop and tell the user ---
netstat -ano | findstr /C:":8901" | findstr LISTENING >nul
if %errorlevel% equ 0 (
  echo [FAIL] Port 8901 is already in use by something else,
  echo but the agent service is not answering on it.
  echo Check the output of: netstat -ano ^| findstr :8901
  pause
  exit /b 1
)

rem --- create the scheduled task (logon, interactive, highest) ---
schtasks /create /tn HuaHuaAgent /tr "\"%PYW%\" \"%SVC_PY%\"" /sc onlogon /it /rl highest /f
if %errorlevel% neq 0 (
  echo [FAIL] Could not create the scheduled task HuaHuaAgent.
  pause
  exit /b 1
)
echo Scheduled task HuaHuaAgent created.

rem --- start it now and verify ---
schtasks /run /tn HuaHuaAgent
timeout /t 4 /nobreak >nul
set CODE=
for /f %%a in ('curl -s -o nul -w "%%{http_code}" http://%BIND%:8901/health 2^>nul') do set CODE=%%a
if "%CODE%"=="200" (
  echo [OK] Service is up: http://%BIND%:8901/health
  echo The token file is %SVC_DIR%\huahua-agent.token
  echo (copy it to your controller; never paste it in chat or commit it)
) else (
  echo [WARN] Task started but /health did not answer (HTTP %CODE%).
  echo It may need a few seconds, or Tailscale may be off.
  echo Wait a minute and run: curl http://%BIND%:8901/health
)
pause
endlocal
exit /b 0
