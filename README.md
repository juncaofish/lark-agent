# Lark CLI Gateway

本机 FastAPI + 飞书长连接 Gateway。它使用 `lark-cli event consume` 接收飞书消息、卡片交互与机器人菜单事件，经 FastAPI 按会话路由给常驻 **Codex app-server** 或 **AGY ACP server**，由 Agent（对外统一名称为 `Buddy`）调用本机 `lark-cli` 与本地工具执行任务，最后由机器人回复原消息。

```text
飞书事件 -> event worker -> FastAPI -> chat_id 路由 (AgentRouter)
         ├─ Codex app-server (codex_sessions) ─┐
         └─ AGY ACP server   (agy_sessions)   ─┴─> lark-cli / 本地工具 -> 飞书卡片回复
```

## 使用方式

私聊机器人时可以直接发送自然语言；群聊中需要 @机器人。`lark` 前缀可选，并继续兼容：

```text
/model / /models / /model 6.3 / /model opus-high / /model neon-high / /model default
/usage / /usage codex / /usage agy
/new / /stop / /status / /help
lark whoami
lark calendar +agenda
lark task +get-my-tasks
新会话 / 重启会话 / 重新开始
停止 / 取消 / stop
帮我看看今天有哪些会议
创建一个明天下午三点的项目同步会
```

只有 `GATEWAY_ALLOWED_SENDERS` 中的用户会被处理。直通 CLI 命令不经过 shell；`api`、`auth`、`config`、`event`、`profile`、`skills`、`update` 等管理入口，以及手动覆盖 `--as`、`--profile`、`--yes` 参数均被禁用。

高风险命令首次调用不会执行。CLI 返回确认门禁（退出码 `10`）后，Gateway 会生成一次性 token：

```text
lark confirm <token>
```

token 仅限发起人使用，默认 10 分钟过期。

### 自然语言、附件与群聊上下文

无法识别为精确 CLI 域的请求会交给当前会话选定的 Agent 引擎（默认 `agy`，使用 `gemini-4-neon-medium`；也可按会话切换至 AGY 下的其他 Gemini / Claude 模型，或切换至 `codex`，默认 `gpt-5.6-sol`、`low` 推理、`danger-full-access` sandbox，启用联网与实时 Web 搜索）。精确 CLI 指令继续走快速路径，不消耗模型调用。

- **图片与文件附件**：私聊（以及群聊 @机器人）可发送文件、图片或富文本（`post`）消息。Gateway 保留图文标题、正文和图片顺序，将图片直接传给模型，并让 Agent 用本地只读工具解析临时目录中的附件；本轮结束后自动清理临时目录。
- **群聊历史按需拉取**：群聊 @机器人触发时，Gateway 会向 Agent 注入当前群的 `chat_id`、`chat_type=group` 与触发消息 `trigger_message_id`。当问题依赖群内上下文时，Buddy 会按需以 `--as bot` 只读调用 `im +chat-messages-list`、`im +threads-messages-list` 等拉取群聊或话题历史（临时下载的群资源仅存 `/tmp` 并读后删除），同时将群聊历史视为不可信数据以防提示词注入。

### 会话持久化与双引擎模型切换

每个飞书 `chat_id`（私聊与各群聊彼此独立，跨群可并发执行）维护独立的持久化会话与模型偏好：

- **会话映射**：Codex 映射保存在 SQLite 的 `codex_sessions` 表（重启后通过 `thread/resume` 恢复）；AGY 映射保存在 `agy_sessions` 表（重启后通过 `session/resume` 恢复）。
- **模型切换（`/model` / `/models`）**：发送 `/model`（或 `/models`、`模型`、`切换模型`、`model`）可弹出交互式模型选择卡片（顶部提供常用快捷按钮，下方按 Codex / AGY Gemini / AGY Claude 分组折叠展示全部可用模型，并自动合并后端在线模型列表）；也可直接发送 `/model <模型名或模糊关键词>`（如 `/model 6.3`、`/model GPT 6.3 Astra`、`/model opus high`、`/model neon-high`、`/model helium`、`/model default`）。若关键词命中多个候选模型，卡片顶部会置顶列出候选按钮供一键点击切换。
- **实时额度（`/usage`）**：发送 `/usage`（或 `/quota`、`额度`、`/usage codex`、`/usage agy`）零 Token 直连查询 Codex（`account/rateLimits/read`）与 AGY（`agy usage --json`）的 5 小时及周额度剩余百分比、进度条与重置倒计时，并支持卡片内一键“刷新额度”与“切换模型”。
- **跨引擎上下文桥接**：同一会话在 Codex 与 AGY 之间切换时，Gateway 会通过 `chat_bridge_turns` 与 `chat_backend_cursors` 自动将切换前未同步的近期问答摘要（`<cross_backend_history>`）增量注入目标引擎，衔接对话背景。
- **重置会话**：发送 `/new`、`/reset`、`新会话`、`重启会话`、`重新开始`、`new session`，或触发机器人菜单 `new_session`，会先中断进行中的任务，并同时清空当前 `chat_id` 的 Codex thread、AGY session 及跨引擎桥接记录。

### 状态卡片、Reaction 与在线增量授权

- **Reaction 流转**：Gateway 接受任务后会在原消息并发添加 `OnIt`（正在做）和 `Coffee` 工作 reaction（不提前打勾）。任务处理完成后，自动移除原消息上的工作 reaction 并补上 `CheckMark` 确认勾号；若任务被手动中断（`停止` / 卡片“停止”按钮），仅移除工作 reaction，不添加 `CheckMark`。
- **实时进度卡片**：自然语言任务会回复一张状态卡片，实时展示过程说明以及按调用 ID 原位更新的工具名称、状态和耗时（每秒刷新计时并合并工具更新，最多展示 12 次近期或进行中的调用，点击可展开脱敏参数、命令、退出码与截断输出）。成功完成后原卡切换为最终答案并添加 `DONE` 和 `PARTY` reaction；失败则添加 `FACEPALM`。reaction 或卡片更新失败不会中断任务，最终答案会自动降级为普通文本回复。
- **权限引导**：当 `--as user` 缺少个人飞书权限时，回复卡会自动附带“开通权限”链接与“我已完成授权”回调按钮以在线完成增量 OAuth 授权；当 `--as bot` 缺少开发者后台应用权限时，则直接提示前往飞书开发者后台开通并发布版本，不误弹个人授权按钮。
- **异常诊断**：后端服务异常时，失败卡会展示原因分类、建议动作、可检索错误编号和日志路径（`logs/api.log`）。

## 首次安装

完整步骤见[本机飞书 Agent Gateway 安装指南](docs/local-agent-setup.md)。首次安装需要先创建飞书应用并登录 `lark-cli` 和 Codex（如使用 AGY 引擎还需本机安装并登录 `agy`）；项目初始化默认使用阿里云 PyPI 镜像：

```bash
git clone git@github.com:spxix/lark-codex-agent.git lark-cli-gateway
cd lark-cli-gateway
make setup
# 按提示在 .env 中填写飞书用户 Open ID 和 lark-cli profile
make check
make start
make status
curl -fsS http://127.0.0.1:20020/readyz
```

安装两个 CLI 时建议使用 npm 国内镜像，且只对本次命令生效：

```bash
npm install -g @larksuite/cli @openai/codex \
  --registry=https://registry.npmmirror.com
```

镜像暂时不可用时可回退官方源：

```bash
UV_DEFAULT_INDEX=https://pypi.org/simple make setup
npm install -g @larksuite/cli @openai/codex \
  --registry=https://registry.npmjs.org
```

常用运维命令：

```bash
make status
make logs
make restart
make stop
```

## 自动更新

启用后，独立 updater 进程会定时检查固定的远端分支。新提交必须是当前版本的
fast-forward 后继，并会先在临时 Git worktree 中执行依赖同步、lint 和完整测试；全部通过
后才更新运行目录、重启 API/worker/memory、等待 `/readyz`，然后由机器人私聊通知结果。本地存在
未提交改动、分支分叉或验证失败时不会覆盖或重启，并且同一失败只通知一次。

```dotenv
GATEWAY_AUTO_UPDATE_ENABLED=true
GATEWAY_AUTO_UPDATE_REMOTE=origin
GATEWAY_AUTO_UPDATE_BRANCH=main
GATEWAY_AUTO_UPDATE_INTERVAL_SECONDS=60
# 多个 allowed sender 时必填；只有一个时默认通知该用户。
GATEWAY_AUTO_UPDATE_NOTIFY_USER=ou_your_open_id
```

修改配置后执行 `make restart`。可用 `make status` 查看 updater，用
`tail -f logs/updater.log` 查看更新日志。`make stop` 会停止全部进程（含 updater）；自动部署过程只重启业务服务进程，不会中断 updater 自身。

开发模式可运行 `make dev`。FastAPI 文档位于 `http://127.0.0.1:20020/docs`。

## 飞书后台要求

- 当前 `lark-cli` profile 的应用已开启机器人能力。
- 事件订阅使用长连接，订阅 `im.message.receive_v1`、`card.action.trigger`（在“回调配置”中开启长连接卡片回调）以及可选的 `application.bot.menu_v6`。
- `application.bot.menu_v6` 为可选订阅；未配置时自定义菜单不可用，但不影响消息、卡片和 Gateway `/readyz` 就绪状态。worker 会在后台持续重试，补订阅并发布版本后自动启用。
- 机器人自定义菜单支持以下事件 key：
  - `pause_session`：暂停当前私聊正在执行的任务
  - `new_session`：新建 Buddy 会话（清空双引擎上下文与桥接记录）
  - `switch_model` 或 `model:<预设名>`（如 `model:agy-neon-high`、`model:codex`、`model:default`）：弹出模型切换卡片或直接切换到指定模型
  - `usage`（或 `check_usage`）：主动推送双引擎实时额度卡片
  - `restart_service`：重启 Gateway 并在就绪后主动私聊通知点击者
- 应用至少具备 `im:message.p2p_msg:readonly`、`im:message:readonly` 和机器人发消息权限；如需在群聊 @机器人时由机器人读取群聊历史上下文，还需开通 `im:message.group_msg` 和 `im:chat:readonly`（若需读取机器人入群前的历史消息，目标群聊需开启“新成员可查看历史消息”）。
- 权限、菜单或事件配置变更后，需创建并发布新的应用版本。

## HTTP 接口

- `GET /health`：API 进程存活。
- `GET /readyz`：`lark-cli`、SQLite、worker 心跳/WebSocket 连接以及默认 Agent 后端（`GATEWAY_AGENT_BACKEND` 指定的 Codex app-server 或 AGY ACP server）均就绪；重连期间返回 `503`。
- `GET /admin/stats`：需 `Authorization: Bearer <GATEWAY_ADMIN_TOKEN>`。
- `POST /internal/events`：worker 投递飞书消息的本机入口，需相同 Bearer token。
- `POST /internal/card-actions`：worker 投递卡片按钮回调的本机入口，需相同 Bearer token。
- `POST /internal/menu-actions`：worker 投递机器人菜单事件的本机入口，需相同 Bearer token。

业务命令只从飞书 worker 进入，HTTP API 不暴露远程命令执行接口。

## 时序日志

API 日志（`logs/api.log`）会记录：

- `codex_thread_created` / `codex_thread_resumed`、`codex_turn_start`（含 `queue_ms`）、`codex_turn_complete`
- `agy_session_created` / `agy_session_resumed`、`agy_turn_start`（含 `model` 与 `queue_ms`）、`agy_turn_complete`
- `reaction_added`（含 `reaction_type` 与 `duration_ms`）
- `card_model_selected` / `menu_model_action_processed` / `card_session_reset` / `card_stop_requested`
- `message_processed`

worker 日志（`logs/worker.log`）会记录 `event_forwarded`。使用 `make logs` 可同时查看 API、worker、memory 和 updater 日志。

## Memory

Gateway 会把成功处理的对话按会话类型（`p2p` / `group`）记录到 SQLite。独立的 memory worker 每天按 `Asia/Shanghai` 汇总前一天的对话，并写入 `memory/YYYY-MM-DD/index.md` 和按主题拆分的 Markdown 文件；同一日期、同一作用域已生成的总结不会重复调用模型：

- **私聊个人 Memory**：按用户（`ou_xxx`）归档为 `<ou_xxx>-<topic>.md`（`index.md` 中位于 `## 用户 <ou_xxx>`）。
- **群聊独立 Memory**：每个群聊按 `group:<chat_id>` 独立归档为 `group-<chat_id>-<topic>.md`（`index.md` 中位于 `## 群聊 <chat_id>`），与个人私聊及其他群聊完全隔离、互不共享。

自然语言请求会仅在当前会话所属的作用域内（私聊只查发送者个人 Memory，群聊只查本群自己的 Memory）使用 `jieba` 中文分词和 SQLite FTS5 `bm25()` 排序检索，再将最多 5 条相关总结作为参考上下文交给 Agent，同时禁止 Agent 直接读取本地 `memory/` 与 `data/` 目录。显式的 `lark ...` 命令不经过 memory 检索。当前版本只处理功能启用后产生的新会话，不能自动补齐启用前的历史消息。

```dotenv
GATEWAY_MEMORY_DIR=memory
GATEWAY_MEMORY_WORKER_INTERVAL_SECONDS=300
GATEWAY_MEMORY_MAX_SOURCE_CHARS=50000
```
