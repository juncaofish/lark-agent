# 本机飞书 Agent Gateway 安装指南

本指南适用于 Linux 和 macOS。完成后，你可以在飞书私聊应用机器人，或在群聊中 @机器人，让本机 Codex 通过 `lark-cli` 处理飞书任务。

安装过程只需要准备两个最终配置值：

- 飞书用户 Open ID，例如 `ou_xxx`
- `lark-cli` profile 名称

`make setup` 会创建 `.env` 并自动生成内部管理 Token。

> 每个人都应使用自己的飞书应用、profile 和 Codex 登录态。不要复制他人的 `.env`、App Secret、Token、`data/gateway.db` 或 `~/.codex`。

## 1. 安装工具

需要以下工具：

- Git
- Node.js 16 或更高版本，以及 npm
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- OpenSSL
- 可用的飞书开发者账号
- 可使用 Codex 的 OpenAI 账号或 API Key

安装两个 CLI。国内网络优先使用 npm 镜像，`--registry` 只影响本次命令，不修改 npm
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
2. 事件订阅选择“使用长连接接收事件”。
3. 已订阅 `im.message.receive_v1`，并在“事件与回调 → 回调配置”中启用卡片回调，
   以接收 `card.action.trigger`。
4. 应用已开通读取私聊消息、下载消息资源（`im:message:readonly`）和机器人发送消息所需权限。
5. 日历、任务、云文档等业务权限按实际需求开通。
6. 创建并发布应用版本，使配置和权限生效。

Gateway 只监听 `127.0.0.1`，事件通过长连接接收，不需要公网回调地址。

## 3. 登录飞书用户身份

Gateway 默认以 user 身份访问当前用户的日历、任务和云空间。使用刚才选定的同一个 profile 登录：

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

如果不想一次授权所有业务域，可以缩小 `--domain`；后续遇到 `missing_scopes` 时再增量授权：

```bash
lark-cli auth login --profile "$LARK_GATEWAY_PROFILE" --scope "<missing_scope>"
```

## 4. 登录 Codex

交互式登录：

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

- `make status` 显示 API 和 worker 均为 `running`。
- `/readyz` 返回 `"status":"ready"`。
- `lark_cli`、`database`、`worker`、`codex_app_server` 均为 `true`。

然后在飞书中验证：

1. 私聊机器人发送 `lark status`。
2. 发送 `lark whoami`，确认身份和 profile 正确。
3. 发送一个只读请求，例如“帮我看看今天有哪些会议”。
4. 群聊测试前先把机器人加入群，然后 @机器人发送请求。

## 7. 日常命令

```bash
make status   # 查看进程状态
make logs     # 跟踪 API 和 worker 日志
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

修改 `.env`、飞书 profile 或 Codex 登录态后，运行 `make restart`。完成或中断卡片上的“开始新会话”按钮可清除当前飞书会话对应的 Codex thread，不影响其他会话；文字“新会话”仍作为兜底入口。

Gateway 还会启动 memory worker。它按上海时区每天汇总前一天的新会话，生成
`memory/YYYY-MM-DD/index.md` 和按 topic 拆分的 Markdown 文件。如需调整目录、轮询间隔或
单日输入上限，可在 `.env` 中设置：

```dotenv
GATEWAY_MEMORY_DIR=memory
GATEWAY_MEMORY_WORKER_INTERVAL_SECONDS=300
GATEWAY_MEMORY_MAX_SOURCE_CHARS=50000
```

旧版本的单文件 memory 会在数据库初始化时迁移为 `daily` topic；该 MVP 只记录启用后产生的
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

```bash
command -v codex
codex login status
codex app-server --help
tail -n 100 logs/api.log
```

确认 Codex 已登录，并且 `.env` 中的 `GATEWAY_CODEX_MODEL` 对当前账号可用。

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

检查错误中的 `missing_scopes`。bot 缺权限时，在开发者后台开通应用权限并发布新版本；user 缺权限时还需执行：

```bash
lark-cli auth login --profile "$LARK_GATEWAY_PROFILE" --scope "<missing_scope>"
```

### 端口被占用

同时修改 `.env` 中的两个端口：

```dotenv
GATEWAY_PORT=20021
GATEWAY_INTERNAL_EVENTS_URL=http://127.0.0.1:20021/internal/events
GATEWAY_INTERNAL_CARD_ACTIONS_URL=http://127.0.0.1:20021/internal/card-actions
GATEWAY_INTERNAL_MENU_ACTIONS_URL=http://127.0.0.1:20021/internal/menu-actions
```

然后运行 `make restart`，并用新端口访问 `/readyz`。

### 代理导致连接失败

启动脚本默认设置 `LARK_CLI_NO_PROXY=1`，避免飞书事件连接继承本机 HTTP/SOCKS
代理。`git fetch` 和 Codex 等通用联网操作仍继承代理。确实需要飞书也走代理时，
在启动服务前显式设置：

```bash
export LARK_CLI_NO_PROXY=0
make restart
```

自动更新的 `uv sync` 默认直连依赖镜像，不影响 `git fetch` 使用代理。依赖镜像也必须
通过代理访问时，在 `.env` 中设置 `GATEWAY_DEPENDENCY_USE_PROXY=true`。

## 9. 安全边界

- Gateway 只监听 `127.0.0.1`，不要直接暴露到公网。
- 只把可信用户加入 `GATEWAY_ALLOWED_SENDERS`。
- 不要提交或传播 `.env`、App Secret、Token 和 API Key。
- 不要扩大 `GATEWAY_ALLOWED_DOMAINS`，除非业务确实需要。
- 不要删除或弱化 `agent/AGENTS.md` 中的命令限制。
- 怀疑凭据泄露时，立即轮换相关密钥并重新登录。
