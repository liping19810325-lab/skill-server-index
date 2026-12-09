@echo off
chcp 65001 >nul
setlocal EnableExtensions
title 漫流 AI - 一键启动 Strata + 中转
cd /d "%~dp0"
echo ============================================================
echo   漫流 AI - 一键启动（Strata 模型 + 中转服务）
echo   双击一次：拉起 Strata(8080) + 中转(8788)
echo   本窗口只做调度；两个服务窗口会另外弹出，都别关。
echo ============================================================
echo.

rem ---------- 0. 找 Python（中转脚本零 pip 依赖，任意 Python 3 即可）----------
rem 优先用 Strata 自带的真 Python（一定是能跑的），最后才找系统 PATH（可能是商店假 stub）
set "PY="
if exist "%~dp0terminal\.venv\Scripts\python.exe" set "PY=%~dp0terminal\.venv\Scripts\python.exe"
if not defined PY if exist "%~dp0python\python.exe" set "PY=%~dp0python\python.exe"
if not defined PY for /f "delims=" %%p in ('where python 2^>nul') do if not defined PY set "PY=%%p"
if not defined PY (
  echo [错误] 没找到 Python 3。请安装 Python 3.10+：https://www.python.org/downloads/ （安装时勾选 Add Python to PATH）
  echo         或把本文件放到 Strata 根目录 ^(那里有自带 python^)。
  pause
  exit /b 1
)
echo [OK] Python: %PY%

rem ---------- 1. 自动补齐中转核心脚本（用户往往只下载了这个启动器）----------
set "CORE=manflows-local-service.py"
if not exist "%CORE%" (
  echo [下载] 首次运行：正在下载中转核心脚本 %CORE% ...
  powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $u='https://raw.githubusercontent.com/liping19810325-lab/skill-server-index/main/manflows-local-service.py'; try { Invoke-WebRequest -Uri $u -OutFile '%CORE%' -TimeoutSec 90 } catch { Invoke-WebRequest -Uri 'https://cdn.jsdelivr.net/gh/liping19810325-lab/skill-server-index@main/manflows-local-service.py' -OutFile '%CORE%' -TimeoutSec 90 }"
  if not exist "%CORE%" (
    echo [错误] 下载失败。请检查网络，或到 https://github.com/liping19810325-lab/skill-server-index 手动下载 %CORE% 放到本文件同一目录。
    pause
    exit /b 1
  )
  echo [OK] 下载完成：%CORE%
)

rem ---------- 2. 拉起中转 8788（先探测，已在跑就跳过，避免端口冲突）----------
set "SRV="
for /f "delims=" %%i in ('powershell -NoProfile -Command "try{$r=Invoke-RestMethod -Uri 'http://127.0.0.1:8788/api/ping' -TimeoutSec 2; if($r.ok){'RUNNING'}}catch{}" 2^>nul') do set "SRV=%%i"
if "%SRV%"=="RUNNING" (
  echo [跳过] 中转 8788 已在运行，无需重复启动。
) else (
  echo [启动] 中转 8788（新窗口）...
  start "漫流-中转8788" cmd /k ""%PY%" "%CORE%""
)

rem ---------- 3. 拉起 Strata（同目录 START-HERE.bat）----------
if exist "%~dp0START-HERE.bat" (
  echo [启动] Strata（新窗口，调用同目录 START-HERE.bat）...
  start "漫流-Strata" cmd /c ""%~dp0START-HERE.bat""
) else (
  echo [提示] 没在同目录找到 START-HERE.bat。
  echo         请把本文件放到 Strata 根目录 ^(和 START-HERE.bat 一起^)，或手动双击 START-HERE.bat。
)

rem ---------- 4. 等待就绪后探测状态 ----------
echo.
echo [等待] 正在等待服务与隧道就绪（约 10 秒，首次加载模型会更久）...
powershell -NoProfile -Command "Start-Sleep -Seconds 10"

echo.
echo ============================================================
echo   状态探测
echo ============================================================
powershell -NoProfile -Command "try{$r=Invoke-RestMethod -Uri 'http://127.0.0.1:8788/api/ping' -TimeoutSec 3; '  中转本机 8788   : OK (v'+$r.version+')'}catch{'  中转本机 8788   : 未就绪 - 看「漫流-中转8788」窗口日志'}"
powershell -NoProfile -Command "try{$null=Invoke-RestMethod -Uri 'http://127.0.0.1:8080/v1/models' -TimeoutSec 3; '  Strata 本机 8080  : OK'}catch{'  Strata 本机 8080  : 未就绪 - 看 Strata 窗口是否加载完模型'}"
powershell -NoProfile -Command "try{$null=Invoke-RestMethod -Uri 'https://mf-svc.manflows.com/api/ping' -TimeoutSec 6; '  中转公网 mf-svc  : OK'}catch{'  中转公网 mf-svc  : 不通 - 检查 cloudflared 隧道是否运行'}"
powershell -NoProfile -Command "try{$null=Invoke-RestMethod -Uri 'https://llama.manflows.com/v1/models' -TimeoutSec 6; '  Strata 公网 llama : OK'}catch{'  Strata 公网 llama : 不通 - 检查 cloudflared 隧道是否运行'}"
echo.
echo ============================================================
echo   完成。Strata 窗口 + 中转窗口都别关。
echo   公网两项若不通：说明 cloudflared 隧道没起（它通常是开机自启服务，
echo   重启 Windows 后会自动恢复；若一直不通需单独启动隧道）。
echo ============================================================
echo.
pause
