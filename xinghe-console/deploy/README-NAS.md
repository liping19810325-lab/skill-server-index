# 星核总控台 · NAS Docker 部署（入口 manflows.com/control）

总控台 = 前端控制台网页 + Python 后端，必须带后端运行。三个静态工作台（编导台/画布/剪辑台）继续放 Cloudflare Pages，总控台后端放 NAS Docker，通过 Cloudflare Tunnel 挂到 `manflows.com/control`。

## 架构

```
浏览器
  ├─ manflows.com/index.html      ─┐
  ├─ manflows.com/canvas.html      ├─ Cloudflare Pages（纯静态，三个工作台）
  └─ manflows.com/editor.html     ─┘
  └─ manflows.com/control/dashboard ─→ Cloudflare Tunnel → NAS:8800 → 容器:8000
                                        （manflows.com/control/* 全部转发到后端）
```

- 总控台页面从后端 `/dashboard` 提供，路径前缀由 `XINGHE_PATH_PREFIX=/control` 在后端自动剥离。
- 页面里的 API / WebSocket 请求由前端自动补 `/control` 前缀，所以浏览器看到的全是 `manflows.com/control/...`。
- 三个工作台通过 `mf-bridge.js` 带 `mfApi=https://manflows.com/control` 跨域回写，CORS 已放行 manflows.com 及子域。

## 一、在 NAS 上起容器

部署目录已复制到绿联 NAS 的 `skill_api/xinghe-console/`（SMB 共享，即你访问 `\\192.168.31.114\skill_api` 看到的那个）。两种方式二选一：

### 方式 1：绿联 Docker 管理界面（不用 SSH，推荐）

1. 打开绿联 NAS 的 Docker 管理应用 → **Compose / 容器编排**。
2. 新建 Compose 项目，项目名填 `xinghe-console`，工作目录指向 `skill_api/xinghe-console/deploy`。
3. 把 `docker-compose.xinghe.yaml` 的内容粘进去，先 `mkdir` 一个 `data` 子目录（在文件管理的同一级建即可）。
4. 点「构建并启动」。它会自动用 `../deploy/Dockerfile` 构建镜像，容器名为 `xinghe-console`。
5. 容器日志出现 `Uvicorn running on 0.0.0.0:8000` 即成功。

> 与现有的 `skill-api` 容器（5000 端口，五个技能包）完全独立，不会互相影响。

### 方式 2：SSH 命令行

```bash
ssh seleven@192.168.31.114
cd /Volume1/skill_api/xinghe-console/deploy   # 绿联常见挂载点 /Volume1 或 /volume1，按实际调整
mkdir -p data
docker compose -f docker-compose.xinghe.yaml up -d --build
docker logs -f xinghe-console                  # 看到 Uvicorn running on 0.0.0.0:8000 即成功
```

自检（在 NAS 上）：

```bash
curl http://127.0.0.1:8800/control/health      # 应返回 {"ok":true,...}
curl http://127.0.0.1:8800/health              # 不带前缀也能通（本地直连兼容）
```

数据全在 `deploy/data/`，容器重建不丢。

### 升级代码（v0.8.2 起：改代码免重建镜像）

根目录 `docker-compose.yaml` 已把 `./api`、`./core`、`./web` 三个代码目录**只读挂载**进容器。因此：

- **改 Python / 前端代码**：把新文件覆盖到 NAS 共享对应目录后，在绿联 Docker 界面点**「重启」容器**即可生效，不用重新构建镜像（省去 pip 联网构建那一步）。绿联界面里「停止→启动」若只是换状态、需点**「重新部署」**才重建。`config/` 不在挂载内（后端会写 `runtime.yaml`），不要改成只读。
- **改 `requirements.txt` / Dockerfile / compose 本身**：才需要「重新部署」重建镜像。

> 首次从旧版升到 v0.8.2 需要点一次「重新部署」让新卷挂载生效；之后改代码只需重启。

## 二、Cloudflare Tunnel 配置（把 manflows.com/control 接过来）

前提：manflows.com 已接入你的 Cloudflare 账号。当前 `/control` 还没有路由，需要在 Cloudflare 侧加一条。二选一：

### 方式 A：Cloudflare Dashboard 图形界面（推荐）

1. **Zero Trust → Networks → Tunnels → Create a tunnel**，类型选 Cloudflared，命名如 `nas-xinghe`。
2. 复制安装命令，在 NAS 上跑 `cloudflared` 容器（和总控台同一 Compose 或单独），确认 tunnel 显示 HEALTHY。
3. 该 tunnel 的 **Public Hostname** 添加路由：
   - Domain: `manflows.com`
   - Path: `control/*`（关键：填 Path，不是子域）
   - Service: `HTTP` → `xinghe-console:8000`（同一 docker 网络）或 `127.0.0.1:8800`（宿主机网络，取决于 cloudflared 跑在哪）
4. 再添加一条 Path 为 `control` 的路由（无斜杠），同样指向后端，用于访问入口页。
5. 保存后访问 `https://manflows.com/control/dashboard`。

### 方式 B：CLI/配置文件

`tunnel 配置为 ingress`：

```yaml
ingress:
  - hostname: manflows.com
    path: ^/control(/.*)?$
    service: http://127.0.0.1:8800
  - service: http_status:404
```

> 注意：Cloudflare Tunnel 的 path 路由是精确匹配前缀，`control/*` 和 `control` 都要配；WebSocket（`/control/ws/tasks`）走同一条路由，Tunnel 原生支持，无需额外配置。

## 三、管理员与安全

- **开放试用模式**：`XINGHE_AUTH_TOKEN` 留空 → 人人可用，靠浏览器匿名 `client_id` 隔离数据，每人自填算力 Key，互不覆盖。这是你众测要的模式。
- **管理员视图**：要看全局（所有租户任务、前端报错），设置一个随机串到 `XINGHE_AUTH_TOKEN` 并重启，然后用 `Authorization: Bearer <token>` 访问 `/admin/overview`。注意：一旦设了它，全站会进入保护模式，普通用户需要带 token 或有 `X-Client-Id` 头——前端会自动带上，所以不影响试用。
- **签名身份**：`XINGHE_TENANT_SECRET` 建议设一个随机串，防止有人伪造 `client_id` 冒充他人。设了之后老浏览器的身份会失效（重新生成，无害）。
- **算力 Key**：不入库、不写死；每个使用者在总控台参数面板自填，按 `client_id` 隔离存在服务端 `data/`。

## 四、验证清单

```
[ ] NAS 上 curl /control/health 与 /health 都 200
[ ] 浏览器打开 https://manflows.com/control/dashboard 能看到控制台
[ ] 提交一单，实时通道（WebSocket）正常连上
[ ] 从总控台点开编导台/画布，能拉到该单产物
[ ] 画布「↩ 回写总控台」后，总控台能看到更新
[ ] 两个不同浏览器（无痕窗口）各自提交，互相看不到对方任务
[ ] /admin/overview 只有管理员 token 能看
```
