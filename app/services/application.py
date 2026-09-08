import asyncio
import json
import logging

from app.config import Settings
from app.database import Repository
from app.models import CommandResult, MessageEvent
from app.services.codex_agent import CodexAgent
from app.services.command_policy import PolicyError, parse_input, validate_argv
from app.services.command_runner import CommandRunner
from app.services.feishu_client import FeishuClient

logger = logging.getLogger(__name__)

HELP_TEXT = """可用格式：
lark <domain> <command> [flags]
lark status
lark confirm <token>
lark 新会话

示例：
lark whoami
lark calendar +agenda
lark task +get-my-tasks
lark 帮我看看今天有哪些日程

认证、配置、event、raw api 和直接 --yes 已禁用。高风险操作会返回确认 token。"""


class GatewayService:
    def __init__(
        self,
        settings: Settings,
        repository: Repository,
        runner: CommandRunner,
        feishu: FeishuClient,
        codex: CodexAgent,
    ):
        self.settings = settings
        self.repository = repository
        self.runner = runner
        self.feishu = feishu
        self.codex = codex

    async def handle_message(self, event: MessageEvent) -> None:
        if event.sender_type != "user" or event.message_type != "text":
            return
        if event.sender_id not in self.settings.allowed_senders:
            logger.warning("ignored unauthorized sender=%s", event.sender_id)
            return
        try:
            parsed = parse_input(
                event.content,
                self.settings.command_prefix,
                self.settings.allowed_domains,
                event.mentions,
                require_prefix=self._requires_prefix(event),
            )
        except PolicyError as exc:
            if self.repository.claim_message(event.message_id, event.sender_id):
                await self.feishu.reply_text(event.message_id, f"请求被拒绝：{exc}")
            return
        if parsed is None or not self.repository.claim_message(event.message_id, event.sender_id):
            return
        reaction_id = await self._add_working_reaction(event.message_id)
        try:
            if parsed.kind == "help":
                await self.feishu.reply_text(event.message_id, HELP_TEXT)
                return
            if parsed.kind == "status":
                stats = await asyncio.to_thread(self.repository.stats)
                await self.feishu.reply_text(
                    event.message_id,
                    "Gateway 正常\n"
                    f"已处理消息：{stats['processed_messages']}\n"
                    f"已执行命令：{stats['executions']}",
                )
                return
            if parsed.kind == "confirm":
                argv = await asyncio.to_thread(
                    self.repository.consume_approval, parsed.approval_token, event.sender_id
                )
                if argv is None:
                    await self.feishu.reply_text(
                        event.message_id, "确认 token 无效、已过期或已使用。"
                    )
                    return
                await self._execute_and_reply(event, (*argv, "--yes"), allow_approval=False)
                return
            if parsed.kind == "reset":
                reset = await self.codex.reset(event.chat_id)
                message = "已创建新的会话上下文。" if reset else "当前会话还没有 Codex 上下文。"
                await self.feishu.reply_text(event.message_id, message)
                return
            if parsed.kind == "agent":
                await self._run_agent_and_reply(event, parsed.query)
                return
            await self._execute_and_reply(event, parsed.argv, allow_approval=True)
        finally:
            if reaction_id and self.settings.remove_working_reaction_on_finish:
                await self._remove_working_reaction(event.message_id, reaction_id)

    def _requires_prefix(self, event: MessageEvent) -> bool:
        if event.chat_type == "p2p" and self.settings.prefix_optional_in_p2p:
            return False
        return not (
            event.chat_type == "group"
            and event.mentions
            and self.settings.prefix_optional_after_group_mention
        )

    async def _add_working_reaction(self, message_id: str) -> str | None:
        started = asyncio.get_running_loop().time()
        try:
            reaction_id = await self.feishu.add_reaction(message_id, self.settings.working_reaction)
            logger.info(
                "working_reaction_added message_id=%s duration_ms=%s",
                message_id,
                round((asyncio.get_running_loop().time() - started) * 1000),
            )
            return reaction_id
        except Exception:
            logger.exception("failed to add working reaction message_id=%s", message_id)
            return None

    async def _remove_working_reaction(self, message_id: str, reaction_id: str) -> None:
        try:
            await self.feishu.remove_reaction(message_id, reaction_id)
        except Exception:
            logger.exception("failed to remove working reaction message_id=%s", message_id)

    async def _run_agent_and_reply(self, event: MessageEvent, query: str) -> None:
        result = await self.codex.run(event.chat_id, query)
        await asyncio.to_thread(
            self.repository.record_execution,
            event.message_id,
            event.sender_id,
            ("codex", query),
            result.exit_code,
            result.duration_ms,
        )
        if result.status == "confirmation_required":
            try:
                validate_argv(result.confirmation_argv, self.settings.allowed_domains)
            except PolicyError:
                logger.exception("Codex returned an unsafe confirmation argv")
                await self.feishu.reply_text(
                    event.message_id, "Codex 返回了不安全的确认请求，已拒绝。"
                )
                return
            token = await asyncio.to_thread(
                self.repository.create_approval,
                event.sender_id,
                event.message_id,
                result.confirmation_argv,
                result.message,
                self.settings.approval_ttl_seconds,
            )
            await self.feishu.reply_text(
                event.message_id,
                f"{result.message}\n尚未执行。\n"
                f"确认：lark confirm {token}\n"
                f"有效期：{self.settings.approval_ttl_seconds // 60} 分钟",
            )
            return
        await self.feishu.reply_text(event.message_id, self._truncate(result.message))

    async def _execute_and_reply(
        self, event: MessageEvent, argv: tuple[str, ...], allow_approval: bool
    ) -> None:
        result = await self.runner.run(self._with_identity(argv))
        await asyncio.to_thread(
            self.repository.record_execution,
            event.message_id,
            event.sender_id,
            result.argv,
            result.exit_code,
            result.duration_ms,
        )
        confirmation = _confirmation_error(result)
        if allow_approval and confirmation:
            token = await asyncio.to_thread(
                self.repository.create_approval,
                event.sender_id,
                event.message_id,
                argv,
                confirmation.get("action", "unknown action"),
                self.settings.approval_ttl_seconds,
            )
            await self.feishu.reply_text(
                event.message_id,
                "这是高风险操作，尚未执行。\n"
                f"动作：{confirmation.get('action', 'unknown')}\n"
                f"确认：lark confirm {token}\n"
                f"有效期：{self.settings.approval_ttl_seconds // 60} 分钟",
            )
            return
        await self.feishu.reply_text(event.message_id, self._format_result(result))

    def _with_identity(self, argv: tuple[str, ...]) -> tuple[str, ...]:
        if "--as" in argv or argv[0] in {"schema", "whoami"}:
            return argv
        return (*argv, "--as", self.settings.lark_identity)

    def _format_result(self, result: CommandResult) -> str:
        if result.timed_out:
            text = f"命令超时（{self.settings.command_timeout_seconds}s）"
        elif result.exit_code == 0:
            text = result.stdout or "命令执行成功（无输出）"
        else:
            text = _cli_error(result) or f"命令失败，退出码 {result.exit_code}"
        suffix = f"\n\n耗时：{result.duration_ms}ms"
        available = self.settings.max_reply_chars - len(suffix)
        if len(text) > available:
            text = text[: max(0, available - 16)] + "\n...[输出已截断]"
        return text + suffix

    def _truncate(self, text: str) -> str:
        if len(text) <= self.settings.max_reply_chars:
            return text
        return text[: self.settings.max_reply_chars - 16] + "\n...[输出已截断]"


def _confirmation_error(result: CommandResult) -> dict[str, object] | None:
    if result.exit_code != 10:
        return None
    payload = _parse_json(result.stderr)
    error = payload.get("error", {}) if payload else {}
    if error.get("type") == "confirmation" and error.get("subtype") == "confirmation_required":
        return error
    return None


def _cli_error(result: CommandResult) -> str:
    payload = _parse_json(result.stderr)
    error = payload.get("error", {}) if payload else {}
    if error:
        parts = [str(error.get(key)) for key in ("message", "hint") if error.get(key)]
        return "\n".join(dict.fromkeys(parts))
    return result.stderr[-2000:]


def _parse_json(raw: str) -> dict[str, object]:
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}
