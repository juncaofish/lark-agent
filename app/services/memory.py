import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.config import Settings
from app.database import Repository
from app.services.codex_agent import CodexAgent

logger = logging.getLogger(__name__)
LOCAL_ZONE = ZoneInfo("Asia/Shanghai")
SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
GROUP_SCOPE_PREFIX = "group:"


def memory_scope(sender_id: str, *, chat_id: str = "", chat_type: str = "p2p") -> str:
    if chat_type == "group" and chat_id:
        return f"{GROUP_SCOPE_PREFIX}{chat_id}"
    return sender_id


@dataclass(frozen=True)
class TopicMemory:
    slug: str
    title: str
    summary: str


class MemoryService:
    def __init__(self, settings: Settings, repository: Repository, codex: CodexAgent):
        self.settings = settings
        self.repository = repository
        self.codex = codex

    async def generate_for_date(self, memory_date: date) -> int:
        start_local = datetime.combine(memory_date, time.min, LOCAL_ZONE)
        end_local = start_local + timedelta(days=1)
        start_utc = start_local.astimezone(UTC)
        end_utc = end_local.astimezone(UTC)
        count = 0
        for sender_id in sorted(self.settings.allowed_senders):
            messages = await asyncio.to_thread(
                self.repository.get_conversation_messages,
                sender_id,
                start_utc,
                end_utc,
                chat_type="p2p",
            )
            count += await self._generate_for_scope(memory_date, sender_id, messages)
        group_chats = await asyncio.to_thread(
            self.repository.list_active_group_chats,
            self.settings.allowed_senders,
            start_utc,
            end_utc,
        )
        for group_chat_id in group_chats:
            scope_id = memory_scope("", chat_id=group_chat_id, chat_type="group")
            messages = await asyncio.to_thread(
                self.repository.get_group_conversation_messages,
                group_chat_id,
                start_utc,
                end_utc,
            )
            count += await self._generate_for_scope(memory_date, scope_id, messages)
        return count

    async def _generate_for_scope(
        self,
        memory_date: date,
        scope_id: str,
        messages: list[dict[str, str]],
    ) -> int:
        if not messages:
            return 0
        already_generated = await asyncio.to_thread(
            self.repository.has_memory_documents, memory_date.isoformat(), scope_id
        )
        if already_generated:
            return 0
        source = "\n".join(
            f"{item['role']}: {item['content']}" for item in messages
        )[: self.settings.memory_max_source_chars]
        prompt = (
            f"请把以下 {memory_date.isoformat()} 的对话按主题整理成中文 memory。\n"
            "最终响应必须遵循系统要求的外层 JSON schema：status 必须是 completed，"
            "confirmation_argv 必须是空数组。message 字段的值必须是序列化后的 JSON 数组，"
            "不要在 message 中使用 Markdown 代码围栏。数组每项必须包含："
            "topic_slug（稳定、简短、仅使用小写英文数字和连字符）、title（中文主题名）、"
            "summary（Markdown 格式的主题总结，包含关键结论、已完成事项、"
            "待办事项和可复用背景）。"
            "同一主题只输出一项，不要编造信息。\n\n"
            f"<conversation>\n{source}\n</conversation>"
        )
        chat_id = f"__memory__:{scope_id}:{memory_date.isoformat()}"
        try:
            result = await self.codex.run(chat_id, prompt)
            if result.status != "completed" or not result.message.strip():
                logger.warning(
                    "memory_generation_failed scope_id=%s date=%s",
                    scope_id,
                    memory_date,
                )
                return 0
            topics = _parse_topics(result.message)
            if not topics:
                logger.warning(
                    "memory_generation_invalid_topics scope_id=%s date=%s",
                    scope_id,
                    memory_date,
                )
                return 0
            await asyncio.to_thread(
                self._save_topics, memory_date.isoformat(), scope_id, topics
            )
            await self.codex.reset(chat_id)
            return len(topics)
        except Exception:
            logger.exception(
                "memory_generation_error scope_id=%s date=%s",
                scope_id,
                memory_date,
            )
            return 0

    async def generate_previous_day(self) -> int:
        return await self.generate_for_date(
            datetime.now(LOCAL_ZONE).date() - timedelta(days=1)
        )

    def search_context(
        self,
        sender_id: str,
        query: str,
        *,
        chat_id: str = "",
        chat_type: str = "p2p",
    ) -> str:
        scope_id = memory_scope(sender_id, chat_id=chat_id, chat_type=chat_type)
        matches = self.repository.search_memory_documents(scope_id, query)
        return "\n\n".join(
            f"[历史记忆 {memory_date} / {title}]\n{content}"
            for memory_date, _, title, _, content in matches
        )

    def _save_topics(
        self, memory_date: str, scope_id: str, topics: list[TopicMemory]
    ) -> None:
        directory = self.settings.memory_dir / memory_date
        directory.mkdir(parents=True, exist_ok=True)
        if scope_id.startswith(GROUP_SCOPE_PREFIX):
            raw_chat_id = scope_id.removeprefix(GROUP_SCOPE_PREFIX)
            file_prefix = f"group-{raw_chat_id}"
            section_heading = f"群聊 {raw_chat_id}"
        else:
            file_prefix = scope_id
            section_heading = f"用户 {scope_id}"
        index_sections: list[str] = []
        for topic in topics:
            filename = f"{file_prefix}-{topic.slug}.md"
            topic_content = f"# {topic.title}\n\n{topic.summary.strip()}\n"
            (directory / filename).write_text(topic_content, encoding="utf-8")
            self.repository.save_memory_document(
                memory_date,
                scope_id,
                topic.slug,
                topic.title,
                f"{memory_date}/{filename}",
                topic_content,
            )
            excerpt = topic.summary.splitlines()[0]
            index_sections.extend([f"- [{topic.title}]({filename})", f"  - {excerpt}", ""])
        index_path = directory / "index.md"
        existing = (
            index_path.read_text(encoding="utf-8")
            if index_path.exists()
            else f"# {memory_date}\n"
        )
        marker = f"\n\n## {section_heading}\n\n"
        section = "\n".join(index_sections) + "\n"
        if marker in existing:
            before, remainder = existing.split(marker, 1)
            next_section = remainder.find("\n\n## ")
            existing = before + marker + section + (
                remainder[next_section:] if next_section >= 0 else ""
            )
        else:
            existing = existing.rstrip() + marker + section
        index_path.write_text(existing.rstrip() + "\n", encoding="utf-8")


def _parse_topics(raw: str) -> list[TopicMemory]:
    raw = raw.strip()
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        start, end = raw.find("["), raw.rfind("]")
        if start < 0 or end <= start:
            return [TopicMemory("daily", "每日总结", raw)] if raw else []
        try:
            payload = json.loads(raw[start : end + 1])
        except json.JSONDecodeError:
            return [TopicMemory("daily", "每日总结", raw)] if raw else []
    if not isinstance(payload, list):
        return []
    topics = []
    seen: set[str] = set()
    for item in payload:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("topic_slug", "")).strip().lower()
        title = str(item.get("title", "")).strip()
        summary = str(item.get("summary", "")).strip()
        if SLUG_PATTERN.fullmatch(slug) and title and summary and slug not in seen:
            topics.append(TopicMemory(slug, title, summary))
            seen.add(slug)
    return topics
