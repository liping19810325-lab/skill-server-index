# 漫流星核 AI 自动化总控台 v0.8（Xinghe Base）

一句话定位：**一句话下发，AI 逐个工位干完，人只在工位上审一眼。底座管调度、状态、资源、接口；行业包管业务，工位也是 yaml 里配出来的。**

这是「通用底座 + 可插拔行业包」的可运行版本，已跑通三种行业包（漫剧、服装、漫流自动化），并在 Windows 真机 Strata + ComfyUI 上端到端跑通一集 1 分钟。v0.8 起支持**开放试用（多租户）**：单台云服务器、无需登录、每人自填算力、隔离且限流。

---

## 零之前、v0.8 新增：开放试用（多租户地基）

面向「几百人拿网址就能试、各自填自己的 Strata / ComfyUI / 第三方 API」的场景。核心是**不让任何人看到或影响别人**。

**用户无需登录。** 浏览器首次打开自动生成匿名 `client_id`（存 localStorage），之后每个请求自动带 `X-Client-Id`。换浏览器/清缓存 = 新身份，旧任务看不到（试用期可接受）。

**隔离是服务端强制的，不是前端隐藏。**
- 任务列表、详情、步骤、日志、取消/续跑、产物文件（`/files`）、数据回写（`/studio/inbox`）、WebSocket 事件流，全部按身份过滤。A 用户猜到 B 的 run_id 也会被 403。
- 客户端传的 `tenant_id` 参数一律忽略，只认服务端解析的身份。
- 配置签名：设置环境变量 `XINGHE_TENANT_SECRET` 后，client_id 带 HMAC 签名，防止伪造他人身份（强烈建议上公网时设置）。

**每人填的 key 和地址各自独立。** 你在面板「连接器」填的 Strata key / ComfyUI 地址写进该租户的私有配置（SQLite `tenant_config` 表），绝不会覆盖别人；回显时 key 只显示 `__set__`（已设置），不明文。打包文件里始终不含任何 key。

**只限流、不限量。** 匿名租户默认同时跑 1 个任务、最多排 3 个（共 4 个在途），第 5 个提交会收到 429 并提示等待；全局并发由 `max_concurrent_runs` 控制。参数在 `config/base.yaml` 的 `default_tenant_concurrency` / `max_queue_per_tenant`。一个人开再多任务也饿不死别人。

**独立部署的工作台（编导台 / 导演画布 / AI 剪辑台，如 `manflows.com`）跨域可用。**
- CORS 默认放行 `*.manflows.com` / `*.manflows.cn`（可用 `XINGHE_CORS_REGEX` 覆盖）。
- 总控台打开工作台时把 API 根地址（`mfApi`）和身份（`mfCid`）带在 URL 上，桥接脚本 `mf-bridge.js` 读取后给所有 inbox 读写请求带上，回写不会串到别人那单。

**众测可观测（你能看到几百人测出的 bug）。**
- 前端未捕获异常 / Promise 拒绝自动上报到 `/api/client-error`，按租户入库。
- 设置 `XINGHE_AUTH_TOKEN` 后，管理员用 `GET /admin/overview`（带 `Authorization: Bearer <token>`）看全部租户的用量、任务状态、失败原因、前端报错。普通用户访问该接口 403。
- 全局管理接口（配置、行业包、记忆、代理）只有管理员 token 能改，试用者动不了底座。

**单台云服务器部署要点：**
```bash
# 1. 装依赖（Python 3.11+）
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
# 2. 设环境变量（公网必设）
export XINGHE_AUTH_TOKEN="你的管理员令牌"      # 管理员看 /admin/overview
export XINGHE_TENANT_SECRET="一段随机密钥"      # client_id 签名，防伪造
# 3. 启动（绑 0.0.0.0，前面挂 TLS 反代如 Cloudflare / Nginx）
.venv/bin/uvicorn api.server:app --host 0.0.0.0 --port 8100
```
- 公网务必走 HTTPS（Cloudflare 等），WebSocket 反代要加 upgrade 头。
- `data/xinghe.db` 是全部状态（任务、队列、租户配置、错误），单文件备份即可；别把它或 `runtime.yaml` 传 GitHub。
- 日后要上分布式（多机/PostgreSQL）时，业务 LangGraph 图不用重写，换底座那层即可。

---

## 零之前、v0.7i 新增：产物可见 + 三端同步 + 行业包管理

**1. 十工位产物现在点开就能看。** 之前的工位面板只认旧 8 步包，总纲/大纲/设定/分集大纲/资产生图词/资产生图这几格点开是空的；现在按十工位真实字段逐个展示：总纲卡片、大纲起承转合、C01/S01/P01 设定表、分集钩子、剧本 scenes/shots、逐条编号资产生图词（含负向词）、资产图缩略图、E01S01T01 视频词（带 `[资产:C01]` 锚点）、镜头视频、成品清单。本单指令压成一行，鼠标悬停看全文。

**2. 总控台 ⇄ 编导台 / 导演画布双向同步。** `/studio/inbox/<run_id>` 现在返回十工位全量产物 + `rev` 版本号；新增 `POST /studio/inbox/<run_id>` 白名单回写，写回 `state.json` 并广播 `inbox_update`，总控台工位面板看到这一单就立刻刷新。点顶栏「导演画布」进入后：
- 画布按编号自动建好有序节点链：每条资产生图词（C01/S01/P01）一组「提示词 → 参考图 → 生成」，每条视频词（E01S01T01）一组「提示词 → 参考视频 → 生成」，按编号从左到右排好并连线。
- 改节点提示词、给参考图 / 声音参考 / 视频参考节点换素材后，点画布顶栏「↩ 回写总控台」，改动就同步回这一单；在哪边干活由你定，两边看到同一份产物。

**3. 行业包可增 / 删 / 复制 / 导入导出。** 基座后台新增「行业包」页签：新建（填包 ID + 工位，自动生成可运行的骨架代码）、复制、设为主力、导出 JSON、导入 JSON、删除（自动备份到 `data/deleted_packs`）。内置三个包受保护不能删，可复制后改造。这才是「通用底座 + 可插拔行业包」该有的样子。

---

## 零、v0.7 重点：漫流自动化包（一集 1 分钟，真机跑通）

**v0.7 新增 `manju_auto` 包**，把你要的 AI 员工工位链完整串起来（10 个工位）：

> 总纲 → 大纲 → 设定 → 分集大纲 → 剧本正文 → 资产生图提示词 → 资产逐项生图 → 生视频提示词拆分（按集/场/分镜编号 + 资产锚点）→ 逐条参考生视频 → 成品打包

开箱直接用：

1. 双击 `start-mac.command` 启动，打开 `http://127.0.0.1:8100/dashboard`。
2. 下单区「行业包」选 **漫流自动化包 (manju_auto)**。
3. 指令里写你的整段需求，例如实测用过的：
   `《魔都往事》四川青年刘大东1985年到上海，从街头小工打拼成服装厂老板，partner 背叛与初恋重逢，冷调年代质感，一集 1 分钟。`
4. 提交后大屏逐格看 10 个工位跑，产物在 `data/runs/manju_auto-<时间>/`，完成有 `preview.html`，可直接打开看资产图和视频。

真机验证记录（2026-12-05，Strata `qwen3.8-flash-next-iq3_s` + Windows ComfyUI）：

- 生图：Qwen-Image 2.1，1024×1024 PNG，约 39 秒/张，`[资产:C01]/[资产:S01]/[资产:P01]` 编号与美术 Skill 台账一致。
- 生视频：MiniMax H3 r2v，参考图走 `ref_images.ref_image_N`，1376×768 / 5.17 秒 / 24fps；实测两条镜头片 `E01S01T01.mp4`、`E01S01T02.mp4` 均真 MP4。
- 视频工作流 `packs/manju/workflows/h3_ref2v.json` 是从你给的 ComfyUI「保存（API 格式）」JSON 原样纳入的，**按 `class_type` 识别节点，不依赖节点 ID**。你要换 / 加 / 减工作流：把新导出的 API JSON 放进 `packs/manju/workflows/`，下单时在 `manju_auto` 选项里把 `video_workflow` 指过去即可；提示词 / 时长 / 种子 / 参考图槽 / 输出节点会自动识别，参考图槽自动增长。

默认参数（在 `packs/manju_auto/pack.yaml` 的 `options`）：`max_assets: 4`、`max_videos: 2`、`video_duration: 5`、`asset_prompt_mode: general`。想多出资产 / 多出镜头改这两个数即可；MJ 专用词模式 `mj` 只出词、不生图。

工位全部支持审核断点与单格重跑：下单时勾「人工审核」会在剧本后停；跑完用 `POST /runs/<id>/redo` 指定 `station` 从该格往下重跑。

### 下单区交互（build 2026-12-05g）

- **提示词指令**：原来叫「需求」的单行输入框已改名。**双击输入框**或点右边的 ⤢ 按钮，展开完整编辑弹窗——多行输入、字数统计、自动存草稿（刷新页面不丢），保存后回填下单区。长指令随便写，不用再挤在一行里。
- **提交按钮四态**：按钮只跟踪「本面板最近提交的那一单」（并发的其它单不受影响，上方一行小字显示跟踪单号和状态）：
  | 状态 | 按钮显示 | 点下去 |
  |---|---|---|
  | 空闲 / 已完成 | 提交任务 | 提交新任务 |
  | 排队中 / 运行中 | 停止任务 | 二次确认后终止；已跑完工位的产物和快照保留 |
  | 已停止 / 失败 | 从断点续跑 | 从最后成功工位的快照开新单接着跑（不是从头跑） |
  | 待审核 | 待审核（禁用） | 放行请到工位矩阵卡片，主按钮不抢这个职责 |

  停止和续跑都有二次确认，避免误点。审核挂起期间不能从主按钮停单，防止把等审批的任务误杀。

---

## 一、目录结构

```
xinghe-base/
├── config/base.yaml           # 全局配置：连接器地址、资源池、租户
├── core/                      # ★ 底座（所有客户共用，不含任何行业字眼）
│   ├── config.py              # 配置加载 + 租户深合并覆盖
│   ├── state.py               # BaseState 公共状态
│   ├── runtime.py             # RunContext：连接器/资源池/目录/日志/产物
│   ├── decorators.py          # @step：超时、重试、资源池、日志一次搞定
│   ├── pool.py                # GPU/CPU/网络资源池（防显存打架）
│   ├── registry.py            # 行业包自动发现
│   ├── storage.py             # runs 台账（SQLite，WAL）
│   ├── engine.py              # 提交/执行/断点续跑/查询
│   └── connectors/            # 统一能力网关：LLM / ComfyUI / TTS / Sink
├── packs/                     # ★ 行业包（按客户/行业交付的那一层）
│   ├── manju/                 # 漫剧：剧本→提示词→出图→视频→配音→合成→发布（9 工位）
│   └── apparel/               # 服装：设计说明→款式图→工艺单→推仓储
├── api/server.py              # HTTP 服务（FastAPI）
├── cli.py                     # 命令行入口
├── start-mac.command          # macOS 双击启动器（自建 venv）
├── start.bat                  # Windows 双击启动器
├── start.sh                   # Linux 启动脚本
├── web/creative/              # 漫流编导创作台 / 导演画布（真页面，同源挂载）
│   └── mf-bridge.js           # 与总控台的接续脚本（唯一的自定义文件）
├── scripts/smoke_test.py      # 端到端自测（离线可跑）
├── scripts/stub_services.py   # 一个端口模拟 LLM/ComfyUI/TTS，联调用
├── scripts/capture_console.py # 大屏截图自检
├── scripts/new_pack.py        # 一键生成新行业包骨架
└── data/                      # 运行时产物：runs/<run_id>/、台账、checkpoint
```

---

## 二、5 分钟跑起来

### macOS（推荐：双击启动器）

1. 解压后把整个 `xinghe-base` 文件夹放到比如 `~/AI/` 下
2. 终端执行一次，补上执行权限（zip 传输偶尔会丢）：
   ```bash
   cd ~/AI/xinghe-base && chmod +x start-mac.command
   ```
3. **双击 `start-mac.command`**
   - 首次：自动建 `.venv`、装依赖（1–2 分钟）、跑自检，然后自动打开浏览器到接口文档
   - 之后：依赖没变就跳过安装，直接启动
   - 停止：在窗口里按 `Control + C`
4. 如果提示「无法打开，因为来自身份不明的开发者」：右键点它 → 打开 → 仍要打开（只需一次）
   或者终端里执行 `xattr -d com.apple.quarantine start-mac.command`

启动器做的事：补齐 PATH → 准备 Python（优先用 uv 下载一份独立的 3.12 到 `~/.local`，不动系统 Python，也不需要密码）→ 建 `.venv` → 装依赖 → 自检 → 起服务 → 开浏览器。所以**你机器上没装 Python、或者只有 3.9，都不影响**。

只有一种情况需要手动介入：网络访问不到 GitHub，自动下载失败。那时脚本会打出 python.org 的 3.12 安装包直链，下载双击装完，再双击一次即可。

端口被占用：`PORT=8200 ./start-mac.command`

> 注：环境是 uv 建的，`.venv` 里可能没有 pip。以后手动装包用
> `uv pip install 包名 --python .venv/bin/python`，或者 `.venv/bin/python -m pip`（已带 pip 时）。

### Windows

双击 `start.bat`：自动装依赖 → 自检 → 起服务，浏览器开 `http://127.0.0.1:8100/docs`。

### Linux / 手动方式

```bash
cd xinghe-base
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 1) 端到端自测：离线 mock，不连任何外部服务，全部产物落盘
python3 scripts/smoke_test.py

# 2) 跑一个漫剧任务（默认 mock）
python3 cli.py run --pack manju --prompt "青瓷复仇短剧，冷青色国风" --shots 3

# 3) 跑服装任务，验证同一底座换行业
python3 cli.py run --pack apparel --prompt "新中式立领短款风衣，都市通勤"

# 4) 启动 API
python3 cli.py serve --port 8100
# 打开 http://127.0.0.1:8100/health 看是否正常
```

产物目录：`data/runs/<run_id>/`，里面 `preview.html` 可直接用浏览器打开，看图听配音。

---

## 三、离线模式 ↔ 真实模式

`config/base.yaml` 里 `app.mock` 控制：

- `mock: true`：不连任何外部服务，出占位图、静音 wav、**内置示例剧本**（你的指令会被丢弃）。只用来验证链路。
- `mock: false`：真连 LLM / ComfyUI / TTS，跑真实业务。**v0.6f 起默认就是 false（真实模式）。**

**v0.6f 默认预设已按创作台 / 导演画布里跑通的两套算力对齐**，开箱即用：

| 档位 | LLM（Strata） | ComfyUI | 模型名 |
|---|---|---|---|
| 本机 / 局域网 | `http://127.0.0.1:8080/v1` | `http://127.0.0.1:8188` | `qwen3.8-flash-next-iq3_s` |
| 私有算力 · 家里算力 | `https://llama.manflows.com/` | `https://comfyui.manflows.com` | `qwen3.8-flash-next-iq3_s` |

默认选「私有算力 · 家里算力」。**API Key 不打包、不内置**——出厂包里 `config/runtime.yaml` 被排除，`api_key` 为空；首次使用请在大屏「基座后台 → 连接器 → 文本模型 LLM → 密钥」填入你自己的 Strata key 并保存（写入 `config/runtime.yaml`，重启不丢，无需重启即可生效）。地址与模型名保持默认即可，不要改。注意 `runtime.yaml` 含明文 key，别发给别人或提交到公开仓库。
`llm.base_url` 写域名或带 `/v1` 都行，连接器会自动补成 `/v1/chat/completions`（与创作台 / 画布一致）。
切回本机档就在参数面板点「本机 / 局域网」，地址/模型会整档替换；**切换档位会整块替换连接器，key 会被清空，切完要重新填一次**。

鉴权失败时（401/403）会在事件流里直接给出中文提示「请到基座后台 → 连接器填 API Key」，「测试连接」也会带 key 探测并给同样的提示。

```yaml
connectors:
  llm:    { base_url: https://llama.manflows.com/, model: qwen3.8-flash-next-iq3_s }  # Strata / llama-server
  comfy:  { base_url: https://comfyui.manflows.com, workflow: ./packs/manju/workflows/qwen_image_21.json }
  tts:    { base_url: "", voice: zh_CN-huayan-medium }  # 没配音网关就留空，工位自动跳过
  sink:   { base_url: "" }   # 留空=只落本地；填 URL=推送客户系统
```

改完先体检，别一上来就跑整条流程：

```bash
# 把 app.mock 改成 false 之后
python3 scripts/check_connectors.py
```

它逐项告诉你 LLM / ComfyUI / TTS / 推送是否通，不通的直接给修复方向（端口、/v1 后缀、模型名、voice 名）。

**默认生图工作流就是真机验证过的那一条**：`packs/manju/workflows/qwen_image_21.json`。
2026-12-05 在 liping 的 Windows ComfyUI 上真跑通过（Qwen-Image 2.1 本地链：UNETLoader +
CLIPLoader(qwen_image) + TextEncodeQwenImage21 + KSampler + VAEDecode + SaveImage，1024×1024 约 39 秒）。
占位符：`{{positive}} {{negative}} {{seed}} {{prefix}}`。
要换成你画布里导入的其它工作流：在 ComfyUI 里「保存（API 格式）」导出 JSON，覆盖该文件，
把正向 / 反向 / 种子 / 文件名前缀的位置改成上面四个占位符即可。**注意：顶层只能放数字编号的节点，
不能写 `_note` 之类的说明字段**，否则 ComfyUI `/prompt` 会返回 500。

---

## 四、新增一个行业包（商业化的核心动作）


四步，不动 `core/` 一行代码：

```bash
# 直接生成骨架（3 个线性节点，已带 @step 和占位逻辑）
python3 scripts/new_pack.py --id contract --name "合同审查包" --nodes "parse,review,export"
```

1. 生成的 `packs/contract/` 里改 `pack.yaml`：`id`、`name`、`version`、`options`
2. 改 `state.py`：这个行业的字段（合同原文/风险清单、凭证/科目、商品/库位……）
3. 改 `nodes.py`：把占位逻辑换成真实业务（要循环、分支、人工审核都能加）
4. 改 `graph.py`：节点和连线（线性 / 循环 / 条件边 / 人工断点）

不想用脚本就复制 `packs/apparel/` 改名，效果一样。重启服务，`GET /packs` 就自动多一个包，前端下拉里直接能选。

约定（很重要，破了就失去复用价值）：
- 节点里**不写死任何 URL、密钥**，全部走 `ctx.llm / ctx.comfy / ctx.tts / ctx.sink`
- 节点里**不写重试、超时、并发控制**，全部交给 `@step(ctx, "名字", pool="gpu")`
- 新行业的特殊第三方系统，先在 `core/connectors/` 加一个连接器，再在包里用

新包除了 `stations:`（工位）之外，还可以声明两件小事，大屏会跟着变：

```yaml
# 这个包配了哪些外部工作台：选中它时，顶栏才出现这几个按钮
apps:
  - key: creative
    label: 创作台
    url: /studio/creative/index.html
    desc: 漫流编导创作台，接着改剧本/台词
  - key: canvas
    label: 导演画布
    url: /studio/creative/canvas.html
    desc: 漫流导演画布，排镜头、出图出片
# 主力产线：大屏左栏标「主力」，下发指令和工位矩阵默认选它
is_default: true
```

`apps` 是空的（或者干脆不写），选中这个包时顶栏就是干干净净，没有创作台 / 画布按钮 —— 服装包现在就是这样。

---

## 五、API 清单

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活、mock 状态、资源池占用、已装行业包 |
| GET | `/packs` | 行业包列表（含 `stations` 工位定义，大屏按它画矩阵） |
| POST | `/runs` | 提交任务 `{pack_id, prompt, tenant_id, options}` |
| GET | `/runs?tenant_id=&pack_id=` | 任务列表 |
| GET | `/runs/{run_id}` | 任务详情 + 产物 + 静态目录 |
| GET | `/runs/{run_id}/logs` | 逐节点日志 |
| POST | `/runs/{run_id}/resume` | 人工审核后继续 `{payload:{shots, note}}` |
| POST | `/runs/{run_id}/cancel` | 人工打断，已产出全部保留 |
| POST | `/runs/{run_id}/redo` | 按原参数重开一单 `{station?}`，旧单留着对比 |
| GET | `/files/{run_id}/preview.html` | 直接看成品预览 |
| GET | `/status` | 大屏用全量快照（计数 / 资源池 / 行业包 / 在跑 / 订阅数） |
| GET | `/pools` | 只看资源池 |
| GET | `/dashboard` | 指挥大屏页面 |
| WS | `/ws/tasks` | 实时事件通道，支持 `?tenant_id=` |
| GET | `/config` | 读参数面板全部字段（api_key 打码） |
| PATCH | `/config` | 保存参数（app / pools / connectors），写 runtime.yaml |
| POST | `/config/source` | 切换算力来源 `{source, preset?}`，preset 为空用这一档的默认地址 |
| POST | `/config/presets` | 存一套地址 `{source, id?, name, note, connectors}`，同档可存多套 |
| DELETE | `/config/presets/{source}/{id}` | 删掉一套预设 |
| GET | `/connectors/check` | 连接器体检：LLM / ComfyUI / TTS 逐个探活，返回延迟 |
| GET | `/studio/inbox/{run_id}` | 给创作台/画布取产物：分镜 + 图片 + 音频 |
| GET | `/studio/creative` · `/studio/canvas` | 创作台 / 导演画布页面（同源挂载） |
| GET/POST | `/api/llm-proxy?target=` | 给创作台/画布用的云 API 同源代理，SSE 原样透传 |

提交示例：

```bash
curl -X POST http://127.0.0.1:8100/runs \
  -H 'Content-Type: application/json' \
  -d '{"pack_id":"manju","prompt":"都市异能短剧，霓虹夜景","tenant_id":"demo","options":{"max_shots":6}}'
```

人工审核模式：

```bash
# 提交时开启审核
-d '{"pack_id":"manju","prompt":"...","options":{"human_review":true}}'
# 任务变 waiting_human 后，改完分镜再续跑
curl -X POST http://127.0.0.1:8100/runs/<run_id>/resume \
  -H 'Content-Type: application/json' -d '{"payload":{"note":"分镜已确认"}}'
```

---

## 六、总控台界面（指挥大屏）

![总控台](docs/console-flow.png)


浏览器打开 **http://127.0.0.1:8100/dashboard** 就是总控台。零依赖单文件（`api/dashboard.html`），不用 npm、不用编译，双击启动器后自动打开。

界面五块：

- **顶部计数**：行业包 / 运行中 / 待处理 / 已完成 / 失败（英文小字注在下面），右侧时钟
- **左栏**：行业包班组卡（在跑数、负载条）+ 资源池占用（GPU/CPU/NET，标模拟/真实模式）
- **中栏上**：全息算力拓扑，球体上每个发光节点代表一个 step，链路脉冲跟着事件飞
- **中栏下**：工位矩阵，一张卡一个工位（不是一张卡一个任务），按部门分组、可折叠、超量自动紧凑；亮青在跑、琥珀待审，点开看产物并放行
- **右栏**：吞吐/负载 60 秒双曲线、事件流、下发指令表单（选包 → 填需求 → 提交）
- **顶栏**：算力来源三档切换（本机/局域网 · 私有算力·公网 · 第三方 API）+ 创作台/导演画布 +「⚙ 参数设置」入口（详见第七、十章）

实时链路是 WebSocket，不是轮询：

```
GET /status      → 一次性全量快照（计数、资源池、行业包、在跑任务）
GET /pools       → 只要资源池
WS  /ws/tasks    → 连上先推 {"type":"hello","snapshot":{…}}，之后每条事件实时转发
                    空闲时每 2 秒推 {"type":"tick","counts","pools","active"} 保活
                    支持 ?tenant_id=xxx 只看某个租户
```

事件结构（`core/events.py` 的 EventBus + `@step` 自动上报）：

```json
{"type":"event","event":"step.done","run_id":"manju-…","pack_id":"manju",
 "tenant_id":"demo","step":"render","cost":0.42,"level":"ok","msg":"…"}
```

事件类型：`run.queued` / `run.started` / `run.waiting_human` / `run.done` / `run.failed` / `step.start` / `step.done` / `step.error`。

自己验证通道是否通：

```bash
.venv/bin/python scripts/ws_test.py --port 8100
# 预期：收到 hello 快照 + 一串 step 事件，最后 run.done
```

反向代理到公网时记得给 WebSocket 加 upgrade 头，例如 Nginx：

```nginx
location /ws/ {
  proxy_pass http://127.0.0.1:8100;
  proxy_http_version 1.1;
  proxy_set_header Upgrade $http_upgrade;
  proxy_set_header Connection "upgrade";
  proxy_read_timeout 3600s;
}
```

---

## 七、算力来源预设：三档，每档存多套

![算力来源浮窗](docs/console-sources.png)

**入口：顶栏左边那个「算力 · 当前档 · 当前预设 ▾」按钮**，点开就是浮窗，不是进设置页里翻。

三档对应三种真实处境：

- **本机 / 局域网**：卡就在手边（本机 `127.0.0.1`，或同网段 `192.168.x.x`）。零调用费，并发受显存限制。
- **私有算力·公网**：卡留在公司机房，外面套内网穿透 / 反代（`https://gpu.你域名/v1`）。人在出差、在客户现场、在家，照样指挥同一套机器，数据不出自己家。
- **第三方 API**：不买卡，按 token / 按张付费。`provider=openai` 走 `/images/generations`，火山方舟、即梦、任何 OpenAI 兼容接口都能接。

### 每档可以存好几套地址

同一个档里，用户自己存几套，随时点着换：

| 场景 | 存在哪一档 | 例子 |
|---|---|---|
| 家里 / 工位上的机器 | 本机 / 局域网 | `192.168.1.20:8080` |
| 公司机房走反代 | 私有算力·公网 | `https://gpu-a.manflows.cn/v1` |
| 客户机房的临时环境 | 私有算力·公网 | `https://comfy-client.xxx.cn` |
| 临时用云 API | 第三方 API | 火山方舟 + 即梦 |

![新建预设](docs/console-preset.png)

点「+ 新建预设」填名字（比如「客户机房 A」）、备注、LLM 地址 / 模型 / 密钥、ComfyUI 地址、配音地址 / 音色，保存就进列表；列表里每行都能「编辑 / 删除」，选中一行点「用选中的这套」立刻切换，顶栏按钮上会显示成「私有算力·公网 · 客户机房 A」。

预设写在 `config/runtime.yaml` 里（`compute_sources.<档>.presets`），重启不丢；切换时只替换当前生效的 connectors，正在跑的任务不受影响。

```bash
curl -X POST http://127.0.0.1:8100/config/presets -H 'Content-Type: application/json' -d '{
  "source":"private","name":"客户机房 A","note":"华东客户，反代出公网",
  "connectors":{
    "llm":{"base_url":"https://gpu-a.manflows.cn/v1","model":"qwen3-32b"},
    "comfy":{"base_url":"https://comfy-a.manflows.cn"},
    "tts":{"base_url":"https://tts-a.manflows.cn","voice":"zh_female_shuangkuai"}}}'
curl -X POST http://127.0.0.1:8100/config/source -H 'Content-Type: application/json' -d '{"source":"private","preset":"<上一步返回的 id>"}'
```

---

### 基座后台：顶栏「⚙ 基座后台」

![基座后台](docs/console-config.png)

点顶栏「⚙ 基座后台」弹的是**居中的浮窗**（不是侧边抽屉），四个页签：

| 页签 | 里面有什么 |
|---|---|
| 运行与并发 | 模拟 / 真实模式、GPU·CPU·NET 并发、重试次数、单步超时、默认是否人工审核 |
| 连接器 | 当前生效的 LLM / 生图 / 配音地址（可手改）、密钥、一键「测试连接」 |
| 算力来源 | 三档卡片，点一下就打开上面那个预设浮窗 |
| 说明 | 这里管什么、不管什么；配置文件在哪 |

**总控台不填 ComfyUI 工作流。** 生图 / 生视频的节点怎么连、模板怎么改，全在「漫流导演画布」里维护；总控台只负责指挥、看进度、决定这道工序过不过。所以「连接器 → 生图通道」里那一行「工作流」现在是说明文字，不是输入框，保存时也不会去动它。

保存走 `PATCH /config`，写 `config/runtime.yaml`，重启不丢；`config/base.yaml` 保留出厂值给人看。

## 八、接真机：Strata（llama-server）+ ComfyUI + 配音

底座对这三样只认协议，不认厂商：

| 面板里的区块 | 填什么 | 对应你的环境 |
|---|---|---|
| 文本模型 LLM | `http://127.0.0.1:8080/v1` + 模型名 | Strata / llama-server（OpenAI 兼容 `/chat/completions`） |
| 生图通道 IMAGE | `provider=comfyui` + `http://127.0.0.1:8188` + 工作流 JSON | 本机 ComfyUI（`/prompt → /history → /view`） |
| 配音通道 TTS | `http://127.0.0.1:5000` + 音色名 | Piper / AllTalk（OpenAI 兼容 `/v1/audio/speech`） |

先在面板点一次 **测试连接**（或 `curl /connectors/check`），三个都绿再投单。

**视频生成工位**是可选件：在参数面板「生图通道 → 生视频工作流」填一个 ComfyUI 视频工作流模板路径（占位符 `{{prompt}} {{image}} {{duration}} {{prefix}} {{seed}}`），下单区勾选「生视频」才会真的逐镜生视频；没配就自动跳过并记一条工位记录，不影响出图、配音、合成。

**指令会被采纳吗？** 真实模式下，你写的整段需求会作为 `user_prompt` 送进剧本节点，标题 / 画风 / 分镜都来自它（v0.6f 已实测）。传统 `manju` 包是固定 8 步，指令里额外的复杂结构没有对应工位；要跑「总纲→…→逐条生视频」的完整 10 工位链，请选 **漫流自动化包 (manju_auto)**（见开头「零、v0.7 重点」）。下单区和每个工位的详情面板都会回显「本单指令」，方便核对采纳情况。

### 没有真机也能先跑通：桩服务

```bash
python3 scripts/stub_services.py --port 8000
# 一个端口同时扮演 LLM / ComfyUI / TTS，协议与真机一致
```

三个地址都指向 `127.0.0.1:8000`（LLM 填 `/v1`），投一单，剧本、提示词表、分镜图、配音、manifest 会真的落盘。
出的是 640×640 的渐变棋盘占位图，肉眼一眼能认出是桩服务。

### 联调时踩到的两个真坑（已修）

1. `@step(..., pool="gpu")` 在整个节点期间占住 GPU 名额，节点内部再调 LLM 又去申请同一个池子 —— **真机模式第一步就自锁**，mock 模式因为不占池子完全看不出来。`core/pool.py` 已改成任务内可重入。
2. 进程被杀后重启，旧任务会永远挂在「运行中」。现在引擎启动时把上次没跑完的 `running/queued` 标成 `interrupted`，产物目录原样留着，重新下发即可。

---

## 九、工位矩阵：一个包拆成几十个工位也能看

![工位矩阵](docs/console-flow.png)

工位不是装饰，是**这个包真正的一个处理环节**：一个工位 = 图里的一个节点 = 大屏上的一张卡 = 一个人要审的一道关。

漫剧自动化包现在拆成 9 个工位，按部门分三组：

| 部门 | 工位 | 谁干活 |
|---|---|---|
| 前期 · 剧本 | 剧本创作 → 人工审核 | LLM 写，人改台词后放行 |
| 中期 · 画面 | 图片提示词 → 图片生成 → 视频提示词 → 视频生成 | LLM 写词，ComfyUI / 第三方出图出片 |
| 后期 · 成片 | 配音 → 合成 → 发布 | TTS 配音，合成预览页，推平台 |

工位定义写在行业包的 `pack.yaml` 里（`stations:` 段，含 `id / name / en / group / desc / pool / out`），**加一个工位只是加十行 yaml**：

```yaml
stations:
  - id: image_prompt
    name: 图片提示词
    en: IMAGE PROMPT
    group: 中期 · 画面      # 大屏按这个字段分组，几十个工位也不会糊成一片
    desc: 把每个镜头翻成一句可直接出图的画面提示词
    pool: gpu
    out: 提示词表
```

大企业那种几十个工位的包，靠三件事扛住：

1. **按部门分组 + 折叠**：每组一行，组头写着这组几个工位、几个在跑、几个待审；点组头收起，横向再多也不怕。
2. **超 12 个工位自动紧凑**：卡片收窄、说明收进悬停提示，一屏能看到原来两倍的量；要细看就点开某个工位。
3. **上下滑动**：矩阵区自己滚，组头吸顶，滚到哪都知道自己在哪个部门。

### 做事的人只有工位，做决定的只有你

工位面板底下这排按钮，就是"人只在工位审一眼"的全部动作：

![等审核时可以打断](docs/console-review-hold.png)

- **在跑的**（`running` / `queued`）和**卡在审核的**（`waiting_human`）：有「打断」，一点就停，已经出的图、配的音全部留在目录里，不会删。
- **跑完的 / 失败 / 被打断的**：有「按原参数重做」，同参数重开一单，旧单留着对比。
- **卡在审核的**：还有「通过并继续放行」「按我改的台词放行」——改完台词直接进下一道工序。

![跑完的工位可以重做](docs/console-station-actions.png)

### 点开工位能干什么

![人工审核工位](docs/console-station.png)

- 看这个工位**这一单的产物**：分镜表、提示词、图墙、音频条、预览页、推送回执
- **人工审核**：待审时直接改台词 → 「按我改的台词放行」，改完立刻进下一道工序；也可以只「通过并继续放行」
- **接着干**：一键把这一单甩进创作台接着改剧本，或甩进导演画布排镜头（见下节）
- 工位记录：哪个镜头出图失败、视频为什么跳过，都写在这里，不用翻日志

多单同时在跑时，工位面板默认挑**待审优先、其次最新**的那一单，不用手动找。

---

## 十、创作台 / 导演画布：跟着行业包出现

顶栏那两个按钮是**跟着当前选的包走的**，不是常驻：

| 当前产线 | 顶栏出现 | 为什么 |
|---|---|---|
| 漫剧自动化包（主力） | 创作台 · 导演画布 | 包在 `pack.yaml` 里声明了 `apps:` 这两项 |
| 服装设计生产包 | 什么都没有 | 这个包 `apps: []`，还没配配套工作台 |

![切到服装包，工作台按钮消失](docs/console-noapps.png)

以后给某个包开发了新工作台，只要在它的 `pack.yaml` 里加一段 `apps:`，选中这个包时按钮自己就出来了，不用改大屏代码。切包有两个入口：顶栏下方的产线下拉、左栏的包卡（点一下就切，矩阵和按钮跟着变）。

### 两个页面本身

![内嵌创作台](docs/console-creative.png)

两个页面挂在与总控台**同一个端口**下，所以同源、无跨域、共用 `localStorage` 和 IndexedDB：

- 漫流编导创作台 → `/studio/creative/index.html`
- 漫流导演画布 → `/studio/creative/canvas.html`（`/studio/canvas` 会自动跳过去，旧链接不断）

总控台顶栏的「创作台 / 导演画布」现在是**内嵌打开**（全屏浮层，右上角可「新标签打开」），工位面板底部也有同样两个按钮，会带上当前这一单。

### 怎么把产物递进去

不做自己的协议，直接用这两个页面**本来就认的那套**：

| 页面 | 接法 |
|---|---|
| 创作台 | 把这一单的剧本 + 每镜已出图提示词拼成一段「接着改」的指令，填进输入框，人改完点「开始」 |
| 导演画布 | 按它们的交接协议，往 `IndexedDB manflows_canvas_db / inbox` 投一条 `{id,title,target:"new",text}`，再带 `?mfNewDoc=` 打开，画布自己会建提示词节点并连到生成节点 |

![内嵌导演画布](docs/console-canvas.png)

上面这张就是真跑出来的：画布里那个「星核 · 青瓷复仇」提示词节点，正文就是总控台这一单的产物，下面直接连好了生成节点。

实现只有一个文件 `web/creative/mf-bridge.js`，挂在两个页面尾部，**没改它们任何业务逻辑**。顺带做两件小事：

- 第一次打开时，把总控台当前算力地址写进它们的本机地址（用户自己填过就不动）
- 页面里发起的云商 API 请求统一走 `/api/llm-proxy?target=`，同源转发、流式透传，第三方 API 模式在页面里也能用

### 产物接口（自己的后台也能用）

```bash
curl http://127.0.0.1:8100/studio/inbox/<run_id>
# { title, style, shots:[...], image_prompts:[...], video_prompts:[...],
#   images:["/files/<run_id>/images/shot_01.png",...], audios:[...], videos:[...],
#   preview:"/files/<run_id>/preview.html" }
```

图片、音频、视频都是同源静态路径，`<img src>` / `<audio src>` / `<video src>` 直接用，不用转 base64。

### 截图自检脚本

```bash
python3 scripts/capture_console.py http://127.0.0.1:8100
# 依次拍：工位矩阵 / 人工审核 / 出图 / 配音 / 内嵌创作台 / 内嵌导演画布 / 参数面板
```

---

## 十一、已内置的稳定性能力（客户现场最容易出问题的地方）

1. **资源池**：`pools.gpu=1` 保证 ComfyUI 和 LLM 不会同时抢显存（就是之前 `cudaMalloc out of memory` 那种崩法）
2. **断点续跑**：每步状态写 SQLite checkpoint，跑到第 5 张图崩了，重启后从第 5 张继续，不用重跑前面的
3. **节点级重试 + 超时**：`@step` 统一兜底，业务代码不用写 try/except
4. **租户隔离**：不同客户的连接器配置、产物目录、台账全部按 `tenant_id` 分开
5. **全链路留痕**：`logs/run.jsonl` 记录每步开始/结束/耗时/报错堆栈，`state.json` 存最终状态

---

## 十二、这一版还没做（下一轮）

- 租户鉴权（现在 tenant_id 由调用方传，没有 token 校验）
- 任务队列持久化（进程重启后排队中的任务不会自动续跑）
- 工位面板的批量审核（一次过十单，现在是一单一单过）
- 工位级的重跑（只重跑坏掉的那一格，现在要整单重下）
- 行业包版本锁定（客户锁旧版本不跟随升级）
- 用量计费埋点（按任务数/出图张数/时长）

这些都在底座侧，行业包不用动。

---

## 十三、v0.6 新增：从流水线到准总控台

> 这一版保留了 v0.5 的全部使用方式，重点补了「能续、能审、能路由、能复盘」四件事。

### 1. 真正可用的持久化执行

- `POST /runs` 先写 `queue` 表，后台 worker 按优先级取单；**全局并发** `app.max_concurrent_runs` 与**租户并发** `tenants.<id>.limits.concurrent_runs` 都真正生效（v0.5 里这个字段是摆设）。
- 每个 step 有账本：输入哈希、输出 delta、完整状态快照、耗时、尝试次数，写在 `data/xinghe.db` 的 `steps` 表。
- 输入哈希没变且该 step 成功过 → 直接跳过，不重复烧卡；输入变了（比如人工改了台词）→ 下游自动重跑。
- 进程重启后，排队和在跑的单子**重新入队并从 checkpoint 续跑**，不再一律判成 failed。
- `GET /runs/{id}/steps` 可以看每一步的账本。

### 2. 审核开放到任意工位

`options.review_steps` 是工位 id 列表，例如：

```bash
curl -X POST http://127.0.0.1:8100/runs -H 'Content-Type: application/json' -d '{
  "pack_id":"manju", "prompt":"青瓷复仇短剧",
  "options":{"review_steps":["script","render","voice"],"max_shots":3}
}'
```

到点即挂起，`POST /runs/<id>/resume` 带 `{"payload":{"note":"...","shots":[...]}}` 放行。
旧的 `human_review: true` 仍然可用，等价于只审剧本。
**选项优先级**：全局 → 行业包 `pack.yaml` → 单次请求，逐级覆盖（v0.5 里包级和全局默认是失效的）。

### 3. 单工位重做

```bash
curl -X POST http://127.0.0.1:8100/runs/<run_id>/redo \
  -H 'Content-Type: application/json' -d '{"station":"render"}'
```

新单会从 `render` 成功后的状态快照开跑，只执行 render 及其下游；旧单和产物保留可对比。

### 4. 质量门禁

出图缺张、配音缺条、剧本无镜头 → 对应工位失败；任何降级都会记录到 `quality.degraded`，**发布工位会直接拒绝执行**，不再带病出街。
规则在 `core/verifier.py`，按 `(pack_id, step)` 注册，新行业加规则不用改引擎。

### 5. 规划器 / 能力路由 / 资产库 / 记忆 / 晨报

- `POST /plan`：一句话先出计划（选包、工位链、审核点、理由）。大屏「下发指令」区新增「生成计划」，看完再提交；把计划一起 POST 到 `/runs` 即按计划执行。
- `core/capabilities.py`：同一能力多个实现按 `routing.policy`（`local_first` / `cost_first` / `quality_first`）选，主实现失败自动降级。节点统一走 `ctx.generate_image()`。
- `core/artifacts.py`：产物内容寻址存到 `data/artifacts/`，`index.jsonl` 记录 sha256 / 上下游血缘 / 提示词 / 种子；`GET /artifacts/stats`。
- `core/memory.py`：审核意见、偏好写进记忆；`GET/POST /memory`。
- `GET /report?date=YYYY-MM-DD`：晨报（完成/失败/待审/降级/告警一页看完）；`GET /alerts`。大屏有「晨报」按钮。

### 6. 安全加固

- 默认只监听 `127.0.0.1`（`XINGHE_HOST` 可改）；CORS 白名单来自 `security.allowed_origins`，不再是 `*`。
- `XINGHE_AUTH_TOKEN` 或 `security.auth_token` 一设置，所有写接口和 `/files` 都要 `Authorization: Bearer ...`；大屏自动注入 token，WebSocket 用 `?token=`。
- `/api/llm-proxy?target=` 增加私网地址拦截与 `security.proxy_allow_hosts` 后缀白名单，堵住 SSRF。
- 上公网前请务必设置 token、收紧白名单、给 API 加 TLS 反代。

### 7. 新增 API

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/plan` | 一句话生成计划（不执行） |
| GET | `/runs/{id}/steps` | step 账本 |
| GET | `/report?date=` | 晨报 |
| GET | `/alerts` | 告警列表 |
| GET | `/artifacts/stats` | 资产库统计 |
| GET/POST | `/memory` | 记忆读写 |
| PATCH | `/config` | 额外支持 `app.max_concurrent_runs`、`routing.policy`、`security.allowed_origins/proxy_allow_hosts` |

### 8. 测试

```bash
# 端到端自检（离线 mock）
.venv/bin/python scripts/smoke_test.py

# v0.6 能力测试（7 项）
mkdir -p .pytest_tmp
.venv/bin/python -m pytest tests/test_v06.py -q --basetemp=.pytest_tmp/run
```

测试覆盖：选项优先级、step 幂等账本、质量门禁、完整跑单与资产落库、单工位重做、规划器、HTTP 接口与鉴权。
已实测通过：smoke_test 全绿、7 项 pytest 全绿；真实 HTTP 服务验证 `/health`、`/plan`、`/runs` 入队、worker 跑到 `waiting_human`、审核续跑到 `done`、从 `render` 单格重做只跑下游。

### 9. 仍有的边界

- Planner 在 mock 下是关键词规则；真机模式才调用 LLM 规划，输出仍是人可读的 JSON 计划。
- Durability 目前基于 SQLite step log + checkpoint，不是 Temporal 级分布式编排；单机够用，跨机迁移需另做。
- 未提供图形化 DAG 编辑器；计划以 JSON / 大屏文本预览呈现。
- 安全是「可用级」而非「企业级」：没有 RBAC、密钥保险箱和完整审计签名。
