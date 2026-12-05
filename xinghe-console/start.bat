@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 星核底座

echo ==== 安装依赖 ====
python -m pip install -q -r requirements.txt
if errorlevel 1 (
  echo 依赖安装失败，请确认已安装 Python 3.10+ 并加入 PATH
  pause & exit /b 1
)

echo.
echo ==== 端到端自检（离线 mock）====
python scripts\smoke_test.py
if errorlevel 1 (
  echo 自检失败，先看上面的报错
  pause & exit /b 1
)

echo.
echo ==== 启动 API ====
echo 接口文档: http://127.0.0.1:8100/docs
echo 健康检查: http://127.0.0.1:8100/health
echo 关闭本窗口即停止服务
echo.
if "%HOST%"=="" set HOST=127.0.0.1
if "%PORT%"=="" set PORT=8100
python -m uvicorn api.server:app --host %HOST% --port %PORT%
pause
