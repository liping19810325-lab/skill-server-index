#!/bin/bash
# 漫流四前端 · 双推镜像脚本（v1，2026-12-13）
# 权威主仓：GitHub origin；镜像：Gitee gitee（私有空仓库起步）
# 用法：
#   tools/push-all.sh              先推 GitHub、再推 Gitee，两端结果独立汇总
#   tools/push-all.sh --check      只查状态/连通性，不推任何东西
#   tools/push-all.sh --github-only / --gitee-only   只推一端（补推用）
# 说明：不使用 origin 多 pushurl（一端失败会造成两边历史不一致且难察觉），
#       改为显式顺序双推，任一失败都单独提示、可用 --gitee-only/--github-only 补推。
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || { echo "✗ 无法进入仓库根目录"; exit 1; }

BR="$(git symbolic-ref --quiet --short HEAD || true)"
if [ -z "$BR" ]; then echo "✗ 当前处于 detached HEAD，请切回分支再推"; exit 1; fi
GO="$(git remote get-url origin 2>/dev/null || true)"
GI="$(git remote get-url gitee  2>/dev/null || true)"
MODE="${1:-push}"

echo "分支          : $BR"
echo "本地 HEAD     : $(git rev-parse --short HEAD)"
echo "origin(GitHub): ${GO:-<未配置>}"
echo "gitee(镜像)   : ${GI:-<未配置>}"

if [ -z "$GI" ]; then
  echo ""
  echo "✗ 尚未配置 gitee 远程。拿到 Gitee 仓库地址后先执行："
  echo "    git remote add gitee git@gitee.com:<用户名>/<仓库名>.git"
  echo "  然后运行：tools/push-all.sh --check"
  [ "$MODE" = "--check" ] && exit 2
  exit 2
fi

if [ "$MODE" = "--check" ]; then
  echo "---- 状态检查（不推送）----"
  DIRTY="$(git status --short | wc -l | tr -d ' ')"
  echo "  工作区未提交项: $DIRTY"
  RC=0
  if git ls-remote --heads origin "$BR" >/dev/null 2>&1; then
    echo "  ✓ GitHub origin 可达"
  else
    echo "  ✗ GitHub origin 不可达（检查网络/代理/凭据）"; RC=1
  fi
  if git -c http.proxy= -c https.proxy= ls-remote --heads gitee "$BR" >/dev/null 2>&1; then
    echo "  ✓ Gitee 镜像可达（SSH 公钥已生效）"
  else
    echo "  ✗ Gitee 镜像不可达（公钥是否已添加？仓库是否为私有且属于该账号？）"; RC=1
  fi
  exit "$RC"
fi

RG=0; RM=0
if [ "$MODE" != "--gitee-only" ]; then
  echo ""
  echo "── 1/2 推送 GitHub origin ──"
  # GitHub 沿用环境里的 https_proxy；如需指定可设 GIT_PROXY 环境变量
  if [ -n "${GIT_PROXY:-}" ]; then
    git -c http.proxy="$GIT_PROXY" -c https.proxy="$GIT_PROXY" push origin "$BR"
  else
    git push origin "$BR"
  fi
  RG=$?
  [ "$RG" -eq 0 ] && echo "  ✓ GitHub 成功" || echo "  ✗ GitHub 失败(rc=$RG)，稍后可用 --github-only 补推"
fi

if [ "$MODE" != "--github-only" ]; then
  echo ""
  echo "── 2/2 推送 Gitee 镜像 ──"
  # Gitee 国内站直连更快，避免海外代理出口触发风控；SSH 方式不受 http.proxy 影响，
  # 这里显式清空是为了兼容将来 remote 改成 HTTPS 的情形。
  git -c http.proxy= -c https.proxy= push gitee "$BR"
  RM=$?
  [ "$RM" -eq 0 ] && echo "  ✓ Gitee 成功" || echo "  ✗ Gitee 失败(rc=$RM)，稍后可用 --gitee-only 补推"
fi

echo ""
if [ "$MODE" = "--github-only" ]; then
  echo "════ 汇总：GitHub=$([ "$RG" -eq 0 ] && echo OK || echo FAIL)（Gitee 本次跳过）════"
elif [ "$MODE" = "--gitee-only" ]; then
  echo "════ 汇总：Gitee=$([ "$RM" -eq 0 ] && echo OK || echo FAIL)（GitHub 本次跳过）════"
else
  echo "════ 汇总：GitHub=$([ "$RG" -eq 0 ] && echo OK || echo FAIL)  Gitee=$([ "$RM" -eq 0 ] && echo OK || echo FAIL) ════"
fi
[ "$RG" -eq 0 ] && [ "$RM" -eq 0 ] || exit 1
