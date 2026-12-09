@echo off
chcp 65001 >nul
setlocal EnableExtensions
title Manflows Launcher - Strata + Relay
cd /d "%~dp0"
echo ============================================================
echo   Manflows One-Click Launcher
echo   Start Strata(8080) + Relay(8788) with ONE double-click
echo   Two service windows will pop up. Keep BOTH open.
echo ============================================================
echo.

rem ---- 0. Find Python (relay script needs zero pip packages) ----
rem Prefer Strata's own Python (guaranteed to work), system PATH last
set "PY="
if exist "%~dp0terminal\.venv\Scripts\python.exe" set "PY=%~dp0terminal\.venv\Scripts\python.exe"
if not defined PY if exist "%~dp0python\python.exe" set "PY=%~dp0python\python.exe"
if not defined PY for /f "delims=" %%p in ('where python 2^>nul') do if not defined PY set "PY=%%p"
if not defined PY (
  echo [ERROR] Python 3 not found. Install from https://www.python.org/downloads/
  pause
  exit /b 1
)
echo [OK] Python: %PY%

rem ---- 1. Ensure relay core script exists ----
set "CORE=manflows-local-service.py"
if not exist "%CORE%" (
  echo [DOWNLOAD] First run: fetching %CORE% ...
  powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $u='https://raw.githubusercontent.com/liping19810325-lab/skill-server-index/main/manflows-local-service.py'; try { Invoke-WebRequest -Uri $u -OutFile '%CORE%' -TimeoutSec 90 } catch { Invoke-WebRequest -Uri 'https://cdn.jsdelivr.net/gh/liping19810325-lab/skill-server-index@main/manflows-local-service.py' -OutFile '%CORE%' -TimeoutSec 90 }"
  if not exist "%CORE%" (
    echo [ERROR] Download failed. Check network, or manually download %CORE% from:
    echo   https://github.com/liping19810325-lab/skill-server-index
    pause
    exit /b 1
  )
  echo [OK] Downloaded %CORE%
)

rem ---- 2. Start Relay 8788 (skip if already running) ----
set "SRV="
for /f "delims=" %%i in ('powershell -NoProfile -Command "try{$r=Invoke-RestMethod -Uri 'http://127.0.0.1:8788/api/ping' -TimeoutSec 2; if($r.ok){'RUNNING'}}catch{}" 2^>nul') do set "SRV=%%i"
if "%SRV%"=="RUNNING" (
  echo [SKIP] Relay 8788 already running.
) else (
  echo [START] Relay 8788 in a new window...
  start "Relay8788" cmd /k ""%PY%" "%CORE%""
)

rem ---- 3. Start Strata (START-HERE.bat in same folder) ----
if exist "%~dp0START-HERE.bat" (
  echo [START] Strata in a new window...
  start "StrataAI" cmd /c ""%~dp0START-HERE.bat""
) else (
  echo [NOTE] START-HERE.bat not found in this folder.
  echo   Put this .bat in the Strata root folder, next to START-HERE.bat.
)

rem ---- 4. Probe status ----
echo.
echo [WAIT] Waiting 10s for services and tunnel to be ready...
powershell -NoProfile -Command "Start-Sleep -Seconds 10"

echo.
echo ============================================================
echo   STATUS
echo ============================================================
powershell -NoProfile -Command "try{$r=Invoke-RestMethod -Uri 'http://127.0.0.1:8788/api/ping' -TimeoutSec 3; '  Relay  local 8788   : OK (v'+$r.version+')'}catch{'  Relay  local 8788   : NOT READY - see Relay8788 window'}"
powershell -NoProfile -Command "try{$null=Invoke-RestMethod -Uri 'http://127.0.0.1:8080/v1/models' -TimeoutSec 3; '  Strata local 8080   : OK'}catch{'  Strata local 8080   : NOT READY - see Strata window'}"
powershell -NoProfile -Command "try{$null=Invoke-RestMethod -Uri 'https://mf-svc.manflows.com/api/ping' -TimeoutSec 6; '  Relay  public mf-svc : OK'}catch{'  Relay  public mf-svc : OFF - check cloudflared tunnel'}"
powershell -NoProfile -Command "try{$null=Invoke-RestMethod -Uri 'https://llama.manflows.com/v1/models' -TimeoutSec 6; '  Strata public llama : OK'}catch{'  Strata public llama : OFF - check cloudflared tunnel'}"
echo.
echo ============================================================
echo   DONE. Keep Strata + Relay windows open.
echo   If public lines show OFF, cloudflared tunnel is not running.
echo ============================================================
echo.
pause
