# 本机飞书 Agent Gateway 安装指南

本指南适用于 Linux 和 macOS。完成后，你可以在飞书私聊应用机器人，或在群聊中 @机器人，让本机 Agent（支持 Codex 与 AGY 双引擎切换）通过 `lark-cli` 处理飞书与本地任务。

安装过程只需要准备两个最终配置值：

- 飞书用户 Open ID，例如 `ou_xxx`
- `lark-cli` profile 名称

`make setup` 会创建 `.env` 并自动生成内部管理 Token。

> 每个人都应使用自己的飞书应用、profile 和模型工具登录态。不要复制他人的 `.env`、App Secret、Token、`data/gateway.db` 或 `~/.codex`。

## 1. 安装工具

需要以下工具：

- Git
- Node.js 16 或更高版本，以及 npm
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- OpenSSL
- 可用的飞书开发者账号
- 可使用 Codex 的 OpenAI 账号或 API Key（可选：如需使用 AGY 引擎切换 Gemini / Claude 模型，可额外安装并登录 `agy` CLI）

安装两个必需 CLI。国内网络优先使用 npm 镜像，`--registry` 只影响本次命令，不修改 npm
全局配置：

```bash
npm install -g @larksuite/cli @openai/codex \
  --registry=https://registry.npmmirror.com
```

镜像不可用时切回官方源：

```bash
npm install -g @larksuite/cli @openai/codex \
  --registry=https://registry.npmjs.org
```

确认命令可用：

```bash
node --version
uv --version
lark-cli --version
codex --version
openssl version
```

## 2. 创建飞书应用和 profile

运行：

```bash
lark-cli config init --new
```

根据输出打开配置链接，完成应用创建。然后查看 profile：

```bash
lark-cli profile list
```

记下供 Gateway 使用的 profile 名称，并在当前终端设置一个临时变量。将示例值替换为真实 profile：

```bash
export LARK_GATEWAY_PROFILE=your_profile
```

在飞书开发者后台确认：

1. 应用已开启“机器人”能力。
2. 事件订阅选择“使用长连接接收事件”，并订阅 `im.message.receive_v1`。
3. 在“事件与回调 → 回调配置”中选择长连接方式启用卡片回调，以接收 `card.action.trigger`（如需机器人底部/悬浮菜单功能，可按需配置自定义菜单事件 `pause_session`、`new_session`、`switch_model` / `model:<key>`、`restart_service` 并订阅 `application.bot.menu_v6`）。
4. 应用已开通读取私聊消息（`im:message.p2p_msg:readonly`）、读取消息与下载消息资源（`im:message:readonly`）以及机器人发送消息所需权限；若需在群聊 @机器人时由机器人按需拉取当前群聊历史上下文，还需开通 `im:message.group_msg` 与 `im:chat:readonly`（读取入群前历史需目标群开启“新成员可查看历史消息”）。
5. 日历、任务、云文档等业务权限按实际需求开通。
6. 创建并发布应用版本，使配置和权限生效。

Gateway 只监听 `127.0.0.1`，事件通过长连接接收，不需要公网回调地址。

## 3. 登录飞书用户身份

Gateway 默认以 `user` 身份访问当前用户的日历、任务和云空间。使用刚才选定的同一个 profile 登录：

```bash
lark-cli auth login \
  --profile "$LARK_GATEWAY_PROFILE" \
  --domain approval,base,calendar,contact,docs,drive,im,mail,minutes,okr,sheets,task,vc,wiki
```

浏览器授权完成后检查状态：

```bash
lark-cli auth status --profile "$LARK_GATEWAY_PROFILE" --json --verify
lark-cli whoami --profile "$LARK_GATEWAY_PROFILE"
lark-cli doctor --profile "$LARK_GATEWAY_PROFILE"
```

记下输出中的用户 `openId`。这是稍后填写的 `GATEWAY_ALLOWED_SENDERS`，不要使用 bot 的 Open ID。

如果不想一次授权所有业务域，可以缩小 `--domain`；后续遇到个人权限缺失（`missing_scopes`）时，既可以直接点击飞书回复卡上的“开通权限”与“我已完成授权”按钮在线补授权，也可以在本机执行：

```bash
lark-cli auth login --profile "$LARK_GATEWAY_PROFILE" --scope "<missing_scope>"
```

## 4. 登录 Codex（及可选的 AGY）

交互式登录 Codex：

```bash
codex login
codex login status
```

也可以从标准输入提供 API Key，避免密钥出现在 shell 历史或进程参数中：

```bash
printenv OPENAI_API_KEY | codex login --with-api-key
codex login status
```

不要把 API Key 写入项目 `.env`。

如果本机同时安装了 `agy` CLI 并已完成登录，Gateway 默认使用 AGY ACP 引擎与 `gemini-4-neon-medium` 模型；可在飞书会话中发送 `/model`（或 `模型`、`model codex`、`model neon-high` 等）按会话切换引擎与模型，也可在 `.env` 中通过 `GATEWAY_AGENT_BACKEND=agy`、`GATEWAY_AGY_BIN=agy`、`GATEWAY_AGY_MODEL=gemini-4-neon-medium` 修改全局默认引擎与模型。

## 5. 初始化 Gateway

克隆仓库并运行自动初始化。`make setup` 在没有设置 `UV_DEFAULT_INDEX` 时默认使用阿里云
PyPI 镜像：

```bash
git clone git@github.com:spxix/lark-codex-agent.git lark-cli-gateway
cd lark-cli-gateway
make setup
```

需要切换到官方 PyPI 或其他兼容镜像时，可仅为本次命令覆盖：

```bash
UV_DEFAULT_INDEX=https://pypi.org/simple make setup
```

`make setup` 会：

- 检查必需命令是否存在
- 安装 Python 项目依赖
- 默认从 `https://mirrors.aliyun.com/pypi/simple` 下载 Python 依赖
- 从 `.env.example` 创建 `.env`
- 自动生成随机 `GATEWAY_ADMIN_TOKEN`
- 保留已经存在的 `.env`，不会覆盖现有配置

编辑 `.env`，只需先填写这两项：

```dotenv
GATEWAY_ALLOWED_SENDERS=ou_your_open_id
GATEWAY_LARK_PROFILE=your_profile
```

它们必须分别与第 3 步取得的用户 Open ID，以及 `LARK_GATEWAY_PROFILE` 的值一致。其他配置可先保持默认。

## 6. 启动和验收

运行检查并启动：

```bash
make check
make start
make status
curl -fsS http://127.0.0.1:20020/readyz
```

安装成功时：

- `make status` 显示 `api`、`worker`、`memory` 均为 `running`。
- `/readyz` 返回 `"status":"ready"`。
- `lark_cli`、`database`、`worker`、`codex_app_server`（对应当前默认 `agent_backend` 的就绪状态）均为 `true`。

然后在飞书中验证：

1. 私聊机器人发送 `lark status`（或 `status`），确认网关状态与当前模型。
2. 发送 `lark whoami`，确认身份和 profile 正确。
3. 发送一个只读请求，例如“帮我看看今天有哪些会议”；处理期间原消息会显示 `OnIt` / `Coffee` reaction，完成后自动替换为 `CheckMark` 确认勾号。
4. 发送 `模型` 查看或切换当前会话使用的模型。
5. 群聊测试前先把机器人加入群，然后 @机器人发送请求。

## 7. 日常命令

```bash
make status   # 查看进程状态
make logs     # 跟踪 API、worker、memory 和 updater 日志
make restart  # 重启服务
make stop     # 停止服务
make dev      # 前台开发模式，代码变更后自动重载
```

需要随 `origin/main` 的新提交自动更新时，在 `.env` 中启用：

```dotenv
GATEWAY_AUTO_UPDATE_ENABLED=true
GATEWAY_AUTO_UPDATE_REMOTE=origin
GATEWAY_AUTO_UPDATE_BRANCH=main
GATEWAY_AUTO_UPDATE_INTERVAL_SECONDS=60
GATEWAY_AUTO_UPDATE_NOTIFY_USER=ou_your_open_id
```

如果 `GATEWAY_ALLOWED_SENDERS` 只有一个用户，通知用户可留空。更新器只接受 fast-forward，
并在临时 worktree 通过依赖同步、lint 和测试后才部署。运行日志位于
`logs/updater.log`。

修改 `.env`、飞书 profile 或 Codex/AGY 登录态后，运行 `make restart`。发送 `/new`（或 `/reset`、`新会话`、`重启会话`、`重新开始`，以及机器人菜单 `new_session`）可清除当前飞书会话对应的双引擎会话与跨引擎桥接上下文，不影响其他会话。

Gateway 还会启动 memory worker。它按上海时区每天汇总前一天的新会话，生成
`memory/YYYY-MM-DD/index.md` 和按 topic 拆分的 Markdown 文件。私聊按用户（`ou_xxx`）维护个人 Memory，每个群聊按 `group:<chat_id>` 独立归档与检索本群自己的 Memory，互不共享。如需调整目录、轮询间隔或单日输入上限，可在 `.env` 中设置：

```dotenv
GATEWAY_MEMORY_DIR=memory
GATEWAY_MEMORY_WORKER_INTERVAL_SECONDS=300
GATEWAY_MEMORY_MAX_SOURCE_CHARS=50000
```

旧版本的单文件 memory 会在数据库初始化时迁移为 `daily` topic；该功能只记录启用后产生的
新会话，不能自动补齐启用前的历史消息。memory 检索使用
`jieba` 中文分词和 SQLite FTS5 BM25 排序，不需要额外的向量数据库。

## 8. 常见问题

### `make setup` 报缺少命令

根据报错安装缺失工具。`lark-cli` 和 `codex` 可通过以下命令安装：

```bash
npm install -g @larksuite/cli @openai/codex \
  --registry=https://registry.npmmirror.com
```

如果 npm 已安装但找不到 CLI，确认 npm 全局 bin 目录位于 `PATH` 中。

依赖下载超时或镜像同步滞后时，切换 Python 包源后重试：

```bash
UV_DEFAULT_INDEX=https://pypi.org/simple make setup
```

### `/readyz` 中 `codex_app_server` 为 `false`

当 `GATEWAY_AGENT_BACKEND=agy`（默认）时，检查 `agy` 可执行文件路径（`GATEWAY_AGY_BIN`）及 `agy login` 登录状态；当 `GATEWAY_AGENT_BACKEND=codex` 时：

```bash
command -v codex
codex login status
codex app-server --help
tail -n 100 logs/api.log
```

确认 Codex 已登录，并且 `.env` 中的 `GATEWAY_CODEX_MODEL` 对当前账号可用。若将 `GATEWAY_AGENT_BACKEND` 设为了 `agy`，则检查 `agy` 可执行文件路径（`GATEWAY_AGY_BIN`）及 `agy login` 登录状态。

### worker 未就绪或收不到消息

```bash
lark-cli doctor --profile "$LARK_GATEWAY_PROFILE"
lark-cli whoami --profile "$LARK_GATEWAY_PROFILE"
tail -n 100 logs/worker.log
```

检查 profile、机器人能力、`im.message.receive_v1` 和 `application.bot.menu_v6` 订阅、卡片回调配置、已发布的应用版本，以及发送者 Open ID 是否在 `GATEWAY_ALLOWED_SENDERS` 中。

`application.bot.menu_v6` 仅用于自定义菜单，属于可选订阅。未订阅时 Gateway 仍会正常
启动并处理消息和卡片；菜单消费者会在后台重试，订阅并发布版本后自动恢复。

### 飞书接口提示权限不足

区分当前操作使用的身份：

- **应用机器人（`--as bot`）缺权限**（如群聊历史读取缺少 `im:message.group_msg` 或 `im:chat:readonly`）：需前往飞书开发者后台开通对应应用权限，并创建发布新版本（无需执行 `auth login`）。若报错 `230050`，说明该群关闭了“新成员可查看历史消息”，需群主/管理员在群设置中开启后机器人才能读取入群前的历史消息。
- **个人用户（`--as user`）缺权限**：确保后台已开通对应用户权限后，可直接点击飞书回复卡上的“开通权限”和“我已完成授权”按钮，或在本机执行：

```bash
lark-cli auth login --profile "$LARK_GATEWAY_PROFILE" --scope "<missing_scope>"
```

### 端口被占用

同时修改 `.env` 中的监听端口与三个内部事件回调地址：

```dotenv
GATEWAY_PORT=20021
GATEWAY_INTERNAL_EVENTS_URL=http://127.0.0.1:20021/internal/events
GATEWAY_INTERNAL_CARD_ACTIONS_URL=http://127.0.0.1:20021/internal/card-actions
GATEWAY_INTERNAL_MENU_ACTIONS_URL=http://127.0.0.1:20021/internal/menu-actions
```

然后运行 `make restart`，并用新端口访问 `/readyz`。

### 代理导致连接失败

启动脚本默认设置 `LARK_CLI_NO_PROXY=1`，避免飞书事件连接继承本机 HTTP/SOCKS
代理。`git fetch` 和 Codex/AGY 等通用联网操作仍继承代理。确实需要飞书也走代理时，
在启动服务前显式设置：

```bash
export LARK_CLI_NO_PROXY=0
make restart
```

自动更新的 `uv sync` 默认直连依赖镜像，不影响 `git fetch` 使用代理。依赖镜像也必须
通过代理访问时，在 `.env` 中设置 `GATEWAY_DEPENDENCY_USE_PROXY=true`。

## 9. 安全边界

- Gateway 只监听 `127.0.0.1`，不要直接暴露到公网。
- 只把可信用户加入 `GATEWAY_ALLOWED_SENDERS`（白名单用户共享本机 `lark-cli` 的默认用户身份与本地执行环境）。
- 不要提交或传播 `.env`、App Secret、Token 和 API Key。
- 不要扩大 `GATEWAY_ALLOWED_DOMAINS`，除非业务确实需要。
- 不要删除或弱化 `agent/AGENTS.md` 中的命令限制、群聊不可信数据隔离与本地 `memory/`、`data/` 目录读取限制。
- 怀疑凭据泄露时，立即轮换相关密钥并重新登录。
