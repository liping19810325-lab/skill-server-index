#!/bin/bash
# 星核底座 · macOS 启动器  (build 2026-12-05j)
# 双击运行；PORT=8200 ./start-mac.command 换端口；--setup-only 只装环境
set -o pipefail
cd "$(dirname "$0")" || exit 1

VER="2026-12-05j"
PORT="${PORT:-8100}"
HOST="${HOST:-127.0.0.1}"
SETUP_ONLY=0
if [ "${1:-}" = "--setup-only" ]; then SETUP_ONLY=1; fi

# 双击启动时 PATH 往往只有 /usr/bin:/bin，Homebrew / pyenv 都看不见
export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:$HOME/.local/bin:$HOME/.pyenv/shims:$HOME/miniconda3/bin:$HOME/anaconda3/bin:/usr/bin:/bin:/usr/sbin:/sbin"

MANUAL_PKG="https://www.python.org/ftp/python/3.12.8/python-3.12.8-macos11.pkg"
HAS_UV=0

pause_on_error() {
  printf "\n❌ 出错了。按回车关闭窗口。"
  read -r _ || true
  exit 1
}

manual_hint() {
  echo ""
  echo "❌ 自动准备 Python 失败（多半是网络访问不到 GitHub）。"
  echo "手动装一个，两步："
  echo "  1. 浏览器打开，下载后双击安装（一路继续）："
  echo "     $MANUAL_PKG"
  echo "  2. 装完回到这里，重新双击本文件"
  echo ""
}

echo "======================================"
echo "  星核底座 · macOS 启动  (build $VER)"
echo "  目录：$(pwd)"
echo "  bash：$BASH_VERSION"
echo "======================================"

# ---------- 1. 系统里 3.10+ 的 Python（兜底用） ----------
find_python() {
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if ! command -v "$c" >/dev/null 2>&1; then continue; fi
    ver=$("$c" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null)
    if [ -z "$ver" ]; then continue; fi
    major=${ver%%.*}
    minor=${ver##*.}
    if [ "$major" -eq 3 ] && [ "$minor" -ge 10 ]; then
      echo "$c"
      return 0
    fi
  done
  return 1
}

# ---------- 2. 装 uv（独立二进制，装在 ~/.local，不需要密码） ----------
if ! command -v uv >/dev/null 2>&1; then
  echo "▶ 安装 uv（独立二进制，只装在 ~/.local）"
  if curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null 2>&1; then
    export PATH="$HOME/.local/bin:$PATH"
  fi
fi
if command -v uv >/dev/null 2>&1; then
  HAS_UV=1
fi

# ---------- 3. 虚拟环境 ----------
# 坏掉的 .venv 先清掉（比如上次中途失败留下的空目录）
if [ -d ".venv" ] && [ ! -x ".venv/bin/python" ]; then
  echo "▶ 清理上次残留的 .venv"
  rm -rf .venv
fi

if [ -x ".venv/bin/python" ]; then
  V=$(.venv/bin/python -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null)
  MAJ=${V%%.*}
  MIN=${V##*.}
  if [ -z "$V" ] || [ "$MAJ" != "3" ] || [ "$MIN" -lt 10 ]; then
    echo "▶ 旧环境版本过低（$V），重建"
    rm -rf .venv
  fi
fi

if [ ! -x ".venv/bin/python" ]; then
  CREATED=0
  if [ "$HAS_UV" = "1" ]; then
    echo "▶ 准备独立 Python 3.12（首次约 30 秒）"
    if uv python install 3.12 >/dev/null 2>&1; then
      if uv venv --python 3.12 .venv >/dev/null 2>&1; then
        CREATED=1
      fi
    fi
  fi
  if [ "$CREATED" = "0" ]; then
    PY=$(find_python)
    if [ -z "$PY" ]; then
      manual_hint
      pause_on_error
    fi
    echo "▶ 用系统 $PY 创建虚拟环境"
    if [ "$HAS_UV" = "1" ]; then
      uv venv --python "$PY" .venv >/dev/null 2>&1
      CREATED=$?
      if [ "$CREATED" != "0" ]; then
        if "$PY" -m venv .venv; then CREATED=0; fi
      fi
    else
      if "$PY" -m venv .venv; then CREATED=0; fi
    fi
    if [ "$CREATED" != "0" ] || [ ! -x ".venv/bin/python" ]; then
      manual_hint
      pause_on_error
    fi
  fi
fi

PYBIN=".venv/bin/python"
if [ ! -x "$PYBIN" ]; then
  echo "❌ 虚拟环境没有建起来：$PYBIN 不存在"
  manual_hint
  pause_on_error
fi
PYVER=$("$PYBIN" -V 2>&1)
echo "▶ 运行环境：${PYVER}"
echo "  解释器：$(pwd)/${PYBIN}"

# ---------- 4. 依赖（requirements 没变就跳过） ----------
STAMP=".venv/.deps-stamp"
WANT=$(shasum requirements.txt | awk '{print $1}')
NEED_INSTALL=1
if [ -f "$STAMP" ] && [ -f requirements.txt ]; then
  OLD=$(cat "$STAMP")
  if [ "$OLD" = "$WANT" ]; then NEED_INSTALL=0; fi
fi

if [ "$NEED_INSTALL" = "1" ]; then
  echo "▶ 安装依赖（首次 1-2 分钟）"
  OK=0
  if [ "$HAS_UV" = "1" ]; then
    if uv pip install -q -r requirements.txt --python "$PYBIN"; then
      OK=1
    else
      echo "  换清华源重试…"
      if uv pip install -q -r requirements.txt --python "$PYBIN" --index-url https://pypi.tuna.tsinghua.edu.cn/simple; then
        OK=1
      fi
    fi
  fi
  if [ "$OK" = "0" ]; then
    "$PYBIN" -m pip install -q --upgrade pip >/dev/null 2>&1
    if "$PYBIN" -m pip install -q -r requirements.txt; then
      OK=1
    else
      echo ""
      echo "依赖装不上，换国内源手动重试："
      echo "  $PYBIN -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple"
      echo "或者："
      echo "  uv pip install -r requirements.txt --python $PYBIN --index-url https://pypi.tuna.tsinghua.edu.cn/simple"
    fi
  fi
  if [ "$OK" != "1" ]; then pause_on_error; fi
  echo "$WANT" > "$STAMP"
else
  echo "▶ 依赖已是最新（跳过）"
fi

# ---------- 5. 离线自检 ----------
echo "▶ 端到端自检（离线 mock，不连任何外部服务）"
"$PYBIN" scripts/smoke_test.py
if [ "$?" != "0" ]; then
  echo ""
  echo "自检失败，看上面哪一项是 ❌"
  pause_on_error
fi

if [ "$SETUP_ONLY" = "1" ]; then
  echo ""
  echo "✅ 环境就绪。以后直接双击本文件即可启动。"
  printf "按回车关闭。"
  read -r _ || true
  exit 0
fi

# ---------- 6. 启动服务 ----------
if curl -s -m 2 "http://$HOST:$PORT/health" >/dev/null 2>&1; then
  echo ""
  echo "▶ 端口 $PORT 上已经有底座在跑了，直接打开大屏。"
  open "http://$HOST:$PORT/dashboard" >/dev/null 2>&1
  echo "  大屏： http://$HOST:$PORT/dashboard"
  echo "  换端口：PORT=8200 ./start-mac.command"
  sleep 1
  exit 0
fi

echo ""
echo "======================================"
echo "  指挥大屏： http://$HOST:$PORT/dashboard"
echo "  接口文档： http://$HOST:$PORT/docs"
echo "  健康检查： http://$HOST:$PORT/health"
echo "  停止服务：在这个窗口按 Control + C"
echo "======================================"
echo ""

(
  sleep 3
  if command -v open >/dev/null 2>&1; then
    open "http://$HOST:$PORT/dashboard" >/dev/null 2>&1
  fi
) &

exec "$PYBIN" -m uvicorn api.server:app --host "$HOST" --port "$PORT"
