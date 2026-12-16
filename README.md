# Lark CLI Gateway

本机 FastAPI + 飞书长连接 Gateway。它使用 `lark-cli event consume` 接收消息，经 FastAPI 投递给常驻 Codex app-server，由 Codex 调用本机已登录的 `lark-cli`，最后由机器人回复原消息。

```text
飞书消息 -> event worker -> FastAPI -> chat_id -> SQLite thread_id
         -> Codex app-server -> turn/start -> Codex -> lark-cli -> 飞书回复
```

## 使用方式

私聊机器人时可以直接发送自然语言；群聊中需要 @机器人。`lark` 前缀可选，并继续兼容：

```text
lark whoami
lark calendar +agenda
lark task +get-my-tasks
lark status
lark 帮我看看今天有哪些会议
lark 创建一个明天下午三点的项目同步会
帮我看看今天有哪些会议
```

只有 `GATEWAY_ALLOWED_SENDERS` 中的用户会被处理。命令不经过 shell；`auth`、`config`、`event`、`profile`、`update`、raw `api` 等管理入口被禁用。

高风险命令首次调用不会执行。CLI 返回确认门禁后，Gateway 会生成一次性 token：

```text
lark confirm <token>
```

token 仅限发起人使用，默认 10 分钟过期。

无法识别为精确 CLI 域的请求会交给 Codex。私聊可直接发送文件、图片或图文消息。Gateway 保留图文的标题、正文和图片顺序，将图片交给模型，并让 Agent 用本地工具读取文件。单独发文件时默认概括内容，具体格式支持取决于本机可用的解析工具。机器人需有读取消息资源的权限。每条消息使用独立临时目录，本轮结束后删除附件，后续需要重新读取原件时请重新上传。当前配置使用 `gpt-5.6-sol`、`low` 推理和 `danger-full-access` sandbox，并显式启用网络访问与实时 Web 搜索。Codex 可执行通用 shell/文件任务，并通过 `lark-cli` 完成飞书操作。精确 CLI 指令继续走快速路径，不消耗模型调用。

每个飞书 `chat_id` 对应一个持久化 Codex thread。映射保存在 SQLite 的 `codex_sessions` 表中；API 重启后通过 `thread/resume` 恢复，后续消息通过 `turn/start` 继续同一上下文。发送 `新会话` 可解除当前 chat 的映射，下一条自然语言消息会创建新 thread。

Gateway 接受任务后会立即添加 `CheckMark`，并发添加 `OnIt`（正在做）和 `Coffee` reaction。自然语言任务会再回复一张临时状态卡片，展示 Codex 的过程说明，以及按调用 ID 原位更新的工具名称、状态和耗时。点击工具条目可展开脱敏参数、具体命令、工作目录、退出码和完成后的输出；支持命令、MCP/动态工具、网页搜索与文件修改。长内容会截断，卡片最多展示 12 次近期或进行中的调用，并按大小限制裁剪，省略数量会明确提示。计时每秒刷新，工具变化最多每秒合并更新一次。成功完成后同一张卡片会显示最终答案，执行记录默认折叠保留，并添加 `DONE` 和 `PARTY` reaction，执行失败则添加 `FACEPALM`，不触发普通文本的“消息已编辑”提示，也不在聊天中遗留额外过程消息。最终回复完成后自动移除原消息上的工作 reaction，保留 `CheckMark`。reaction 或状态更新失败不会中断任务，最终答案会降级为普通回复。

Codex 服务异常时，失败卡会展示原因分类、建议动作、可检索错误编号和本机日志路径。完整异常记录在 `logs/api.log`，可用 `rg <错误编号> logs/api.log` 定位。

## 首次安装

完整步骤见[本机飞书 Agent Gateway 安装指南](docs/local-agent-setup.md)。首次安装需要先创建飞书应用并登录 `lark-cli` 和 Codex；项目初始化默认使用阿里云 PyPI 镜像：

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
make logs
make restart
make stop
```

## 自动更新

启用后，独立 updater 进程会定时检查固定的远端分支。新提交必须是当前版本的
fast-forward 后继，并会先在临时 Git worktree 中执行依赖同步、lint 和完整测试；全部通过
后才更新运行目录、重启 API/worker、等待 `/readyz`，然后由机器人私聊通知结果。本地存在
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
`tail -f logs/updater.log` 查看更新日志。`make stop` 会停止 updater；自动部署过程只重启
API 和 worker，不会中断 updater 自身。

开发模式可运行 `make dev`。FastAPI 文档位于 `http://127.0.0.1:20020/docs`。

## 飞书后台要求

- 当前 `lark-cli` profile 的应用已开启机器人能力。
- 事件订阅使用长连接，同时订阅 `im.message.receive_v1` 和
  `card.action.trigger`、`application.bot.menu_v6`。施工卡片上的“停止”按钮会中断对应的 Codex turn。
- `application.bot.menu_v6` 是可选订阅；未配置时菜单功能不可用，但不影响消息、卡片和
  Gateway 就绪状态。worker 会持续重试，后台补订阅后自动启用。
- 机器人菜单的 `pause_session`、`new_session`、`restart_service` 分别暂停当前任务、
  新建 Buddy 会话和重启 Gateway；重启就绪后机器人会主动通知点击者。
- 发送 `新会话`、`重启会话` 或 `重新开始` 会先中断当前 turn，再清空该聊天绑定的
  Codex thread；无需删除飞书聊天记录。
- 完成或中断后的卡片提供“开始新会话”按钮，确认后原地清空上下文并显示新会话已就绪。
- 发送 `停止`、`取消` 或 `stop` 可直接中断当前任务，作为卡片按钮的兜底入口。
- 应用至少具备 `im:message.p2p_msg:readonly`、`im:message:readonly` 和机器人发消息权限。
- 权限或事件配置变更后，发布新的应用版本。

## HTTP 接口

- `GET /health`：API 进程存活。
- `GET /readyz`：CLI、SQLite、worker 和 Codex app-server 就绪；worker 只有在飞书
  WebSocket 已连接时才会就绪，重连期间返回 503。
- `GET /admin/stats`：需 `Authorization: Bearer <GATEWAY_ADMIN_TOKEN>`。
- `POST /internal/events`：worker 使用的本机事件入口，需相同 Bearer token。
- `POST /internal/menu-actions`：worker 使用的菜单事件入口，需相同 Bearer token。

业务命令只从飞书 worker 进入，HTTP API 不暴露远程命令执行接口。

## 时序日志

API 日志会记录：

- `codex_thread_created` / `codex_thread_resumed`
- `codex_turn_start`，包含排队耗时 `queue_ms`
- `codex_turn_complete`，包含 thread、turn、状态和耗时
- `working_reaction_added`
- `message_processed`

worker 日志会记录 `event_forwarded`。使用 `make logs` 可同时查看 API、worker 和 memory worker 日志。

## Memory

Gateway 会把成功处理的新会话记录到 SQLite。独立的 memory worker 每天按
`Asia/Shanghai` 汇总前一天的对话，并写入 `memory/YYYY-MM-DD/index.md` 和多个 topic 文件；
同一日期已经生成的总结不会重复调用模型。

自然语言请求会先按发送者对已生成的 memory 使用 `jieba` 中文分词和 SQLite FTS5
`bm25()` 排序检索，再将最多 5 条相关总结作为参考上下文交给 Codex。显式的 `lark ...`
命令不经过 memory 检索。当前版本只处理
功能启用后产生的新会话，不能自动补齐启用前的历史消息。

```dotenv
GATEWAY_MEMORY_DIR=memory
GATEWAY_MEMORY_WORKER_INTERVAL_SECONDS=300
GATEWAY_MEMORY_MAX_SOURCE_CHARS=50000
```
