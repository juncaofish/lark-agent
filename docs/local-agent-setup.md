# 本机飞书 Agent Gateway 搭建指南

本文用于帮助团队成员在自己的电脑上搭建一套独立的飞书 Agent Gateway。完成后，可以在飞书私聊机器人，或在群聊中 @机器人，让 Codex 通过 `lark-cli` 查询和操作日历、任务、文档等飞书资源。

> 每个人都应使用自己的飞书应用、`lark-cli` profile 和 Codex 登录态。不要复制他人的 `.env`、App Secret、Token、`data/gateway.db` 或 `~/.codex`。

## 1. 工作原理

```text
飞书消息 -> lark-cli 长连接 worker -> 本机 FastAPI
         -> 精确命令：直接调用 lark-cli
         -> 自然语言：Codex app-server -> lark-cli
         -> 回复原飞书消息
```

Gateway 只监听 `127.0.0.1`，不需要公网回调地址。每个飞书会话会映射到一个持久化 Codex thread，记录保存在本机 SQLite 中。

## 2. 前置条件

当前启动脚本面向 Linux/macOS，要求：

- Node.js 16 或更高版本，以及 npm
- Python 3.11 或更高版本
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- 可用的飞书开发者账号
- 可使用 Codex 的 OpenAI 账号或 API Key

安装并检查 CLI：

```bash
npm install -g @larksuite/cli @openai/codex
lark-cli --version
codex --version
uv --version
```

Codex CLI 的安装和登录方式以 [OpenAI 官方文档](https://developers.openai.com/codex/) 为准。

## 3. 创建并配置飞书应用

首次使用时运行：

```bash
lark-cli config init --new
```

根据命令输出打开配置链接，完成应用创建或配置。随后在飞书开发者后台确认：

1. 应用已开启“机器人”能力。
2. 事件订阅选择“使用长连接接收事件”。
3. 已订阅 `im.message.receive_v1`。
4. 应用至少有读取私聊消息和机器人发送消息所需权限。
5. 日历、任务、云文档等业务权限按实际需求开通，遵循最小权限原则。
6. 配置或权限变化后，创建并发布新的应用版本。

查看生成的 profile：

```bash
lark-cli profile list
lark-cli whoami
```

记下要供 Gateway 使用的 profile 名称，后面填入 `GATEWAY_LARK_PROFILE`。

## 4. 登录飞书用户身份

Gateway 默认使用 user 身份，才能访问登录用户自己的日历、任务、云空间等资源。按 Gateway 当前开放的业务域授权：

```bash
lark-cli auth login \
  --domain approval,base,calendar,contact,docs,drive,im,mail,minutes,okr,sheets,task,vc,wiki
```

浏览器授权完成后检查登录态：

```bash
lark-cli auth status --json --verify
lark-cli whoami
lark-cli doctor
```

`auth status` 输出中的用户 `openId` 是允许访问 Gateway 的发送者 ID。不要把 bot 的 Open ID 填入发送者白名单。

如果不希望一次申请全部业务域，可先只授权需要的域，后续遇到 `missing_scopes` 时再增量授权：

```bash
lark-cli auth login --scope "<missing_scope>"
```

## 5. 登录 Codex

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

不要把 API Key 写入本项目的 `.env`，也不要把 `~/.codex` 分享给其他人。

## 6. 初始化项目

```bash
git clone <repository-url> lark-cli-gateway
cd lark-cli-gateway
uv sync --all-groups
cp .env.example .env
```

生成 Gateway 内部管理 Token：

```bash
openssl rand -hex 32
```

编辑 `.env`，至少替换以下三项：

```dotenv
GATEWAY_ALLOWED_SENDERS=ou_your_open_id
GATEWAY_ADMIN_TOKEN=replace-with-the-generated-random-token
GATEWAY_LARK_PROFILE=your_lark_cli_profile
```

配置说明：

| 配置 | 用途 |
| --- | --- |
| `GATEWAY_ALLOWED_SENDERS` | 允许使用机器人的用户 Open ID，多个值用逗号分隔 |
| `GATEWAY_ADMIN_TOKEN` | 保护本机内部事件与管理接口的随机 Token |
| `GATEWAY_LARK_PROFILE` | 第 3 步创建或选择的 `lark-cli` profile |
| `GATEWAY_LARK_IDENTITY` | 默认 `user`，代表已登录用户访问个人资源 |
| `GATEWAY_ALLOWED_DOMAINS` | 精确 CLI 命令允许使用的业务域 |
| `GATEWAY_CODEX_MODEL` | Codex 使用的模型；账号必须有权访问该模型 |
| `GATEWAY_PORT` | 本机监听端口，默认 `20020` |

`.env` 已被 `.gitignore` 排除，仍应避免通过聊天、邮件或截图传播其内容。

## 7. 启动与验收

先运行代码检查，再启动服务：

```bash
make check
make start
make status
curl -fsS http://127.0.0.1:20020/health
curl -fsS http://127.0.0.1:20020/readyz
```

预期结果：

- `make status` 显示 API 和 worker 都在运行。
- `/health` 返回 `{"status":"ok"}`。
- `/readyz` 返回 `"status":"ready"`，且 `lark_cli`、`database`、`worker`、`codex_app_server` 均为 `true`。
- `logs/worker.log` 出现 `event consumer ready`。

当前 `scripts/start.sh` 默认导出 `LARK_CLI_NO_PROXY=1`，避免 `lark-cli` 继承本机 HTTP/SOCKS 代理。如果确实需要让 `lark-cli` 使用代理，应先删除启动脚本中的这行默认导出，再重启服务。

## 8. 飞书端验证

1. 在飞书中找到该应用机器人并发起私聊。
2. 发送 `lark status`，确认 Gateway 能回复。
3. 发送 `lark whoami`，确认实际身份和 profile 正确。
4. 发送一个只读请求，例如“帮我看看今天有哪些会议”。
5. 在群聊中测试时，需要先把机器人加入群，再 @机器人发送请求。

Gateway 收到任务后会添加 `OnIt` reaction，完成回复后自动移除。高风险操作不会直接执行，而是返回一次性确认 Token；只有原发送者执行 `lark confirm <token>` 后才会继续。

## 9. 日常运维

```bash
make status       # 查看进程状态
make logs         # 跟踪 API 和 worker 日志
make stop         # 停止服务
make start        # 启动服务
make stop && make start  # 重启服务
```

修改 `.env`、飞书 profile 或 Codex 登录态后，应重启 Gateway。发送“新会话”可清除当前飞书会话对应的 Codex thread，不会删除其他会话。

## 10. 常见问题

### `/readyz` 中 `lark_cli` 为 `false`

`lark-cli` 不在启动 Gateway 的 `PATH` 中。运行 `command -v lark-cli`，确认全局 npm bin 目录已加入 `PATH`，然后重启。

### `/readyz` 中 `codex_app_server` 为 `false`

依次运行：

```bash
command -v codex
codex login status
codex app-server --help
```

确认 Codex 已安装、已登录，并且 `.env` 中配置的模型对当前账号可用。

### worker 未就绪或收不到消息

```bash
lark-cli doctor
lark-cli whoami
tail -n 100 logs/worker.log
```

重点检查 profile 是否正确、机器人能力是否开启、`im.message.receive_v1` 是否订阅、应用版本是否发布，以及消息发送者 Open ID 是否在 `GATEWAY_ALLOWED_SENDERS` 中。

### 飞书接口提示权限不足

先看错误中的 `missing_scopes`。bot 身份缺权限时，在开发者后台开通应用权限并发布新版本；user 身份还需要再次执行 `lark-cli auth login --scope "<missing_scope>"` 完成用户授权。

### 端口已占用

修改 `.env` 中的 `GATEWAY_PORT`，并同步修改 `GATEWAY_INTERNAL_EVENTS_URL` 的端口，然后重启。

### 代理导致连接失败

确认运行中 API 和 worker 的环境包含 `LARK_CLI_NO_PROXY=1`：

```bash
for pid_file in run/api.pid run/worker.pid; do
  pid=$(<"$pid_file")
  tr '\0' '\n' < "/proc/$pid/environ" | grep '^LARK_CLI_NO_PROXY='
done
```

该检查使用 Linux `/proc`；macOS 上只需确认使用当前版本的 `scripts/start.sh` 启动即可。

## 11. 安全边界

- Gateway 仅监听 `127.0.0.1`，不要直接改为公网监听。
- 只把可信用户加入 `GATEWAY_ALLOWED_SENDERS`。
- 不要扩大 `GATEWAY_ALLOWED_DOMAINS`，除非业务确实需要。
- 不要删除或弱化 `agent/AGENTS.md` 中的命令限制。
- 不要让 Agent 执行 `auth`、`config`、`profile`、`event`、raw `api` 或自动附加 `--yes`。
- 怀疑凭据泄露时，立即轮换 `GATEWAY_ADMIN_TOKEN`、飞书 App Secret 和 OpenAI API Key，并重新登录。
