# 漫流工作台（skill-server-index）

本仓库收录漫流四个网页工作台，统一在此维护、一起迭代：

| 网页 | 文件 | 作用 |
|---|---|---|
| 漫流编导台 | `index.html` | AI 剧本 / 分镜 / 导演创作 |
| 漫流导演画布 | `canvas.html` | 无限画布，提示词→参考→生成节点工作流 |
| 漫流AI剪辑台 | `editor.html` | 时间轴剪辑、字幕、波形 |
| 漫流星核总控台 | [`xinghe-console/`](xinghe-console/README.md) | 一句话下发，AI 逐工位执行；调度/状态/资源/多租户隔离 |

前三个是纯静态网页，直接部署到静态站点即可（当前托管于 manflows.com）。星核总控台是一套 FastAPI 服务 + 控制台网页，四个网页通过 `mf-bridge.js` 双向同步产物。

## 四个网页怎么联动

- 总控台总览 → 打开某单 → 进入编导台 / 画布 / 剪辑台时，URL 带上 `mfRun`（任务号）、`mfApi`（总控台 API 地址）、`mfCid`（匿名租户身份）。
- `mf-bridge.js` 读取这几个参数，从总控台拉取该单产物（`asset_prompts` / `video_prompts` 等十工位字段），在工作台里展示和编辑。
- 画布/编导台里改过的提示词、参考图、时长，点「↩ 回写总控台」写回同一单，总控台实时刷新。
- 每个浏览器首次打开总控台会生成匿名 `client_id`（存 localStorage），之后该浏览器的所有任务、算力配置、产物都按它隔离，互不覆盖。

## 星核总控台

进入 [`xinghe-console/`](xinghe-console/README.md) 看完整说明。快速启动：

```bash
cd xinghe-console
./start-mac.command      # macOS 双击亦可
# 或 Linux/Windows: ./start.sh  /  start.bat
```

打开 `http://127.0.0.1:8000/dashboard`。详细的多租户公网部署、管理员 token、CORS 白名单见该目录 README 的 v0.8 章节。

## 目录约定

- 根目录三个 `*.html` + `mf-bridge.js`：静态工作台，与 manflows.com 线上同源。
- `xinghe-console/`：总控台完整源码（后端 `api/`、引擎 `core/`、行业包 `packs/`、配置 `config/`、脚本、测试）。
- `xinghe-console/web/creative/`：总控台内置的三个工作台副本（供本地单机部署时同源访问）；改动根目录网页时，如涉及联动也需同步这里。
- `*.md`（Skill 候选版）、`*-service.py`、`*.command`/`*.bat`：编导台配套的技能与本机服务。

> 安全：本仓库不含任何 API Key。算力 Key 一律由各使用者在网页参数面板自填，按浏览器身份隔离存储在服务端，不入库。
