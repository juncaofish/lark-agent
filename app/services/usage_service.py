import asyncio
import json
import logging
import shutil
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

CodexRateLimitReader = Callable[[], Awaitable[dict[str, object]]]


@dataclass(frozen=True)
class QuotaBucket:
    label: str
    window: str
    remaining_percent: float
    used_percent: float
    reset_at: datetime | None = None
    note: str = ""


@dataclass(frozen=True)
class QuotaGroup:
    name: str
    description: str = ""
    buckets: tuple[QuotaBucket, ...] = ()


@dataclass(frozen=True)
class BackendUsageSnapshot:
    backend: str
    title: str
    available: bool
    plan: str = ""
    groups: tuple[QuotaGroup, ...] = ()
    error: str = ""


@dataclass(frozen=True)
class UsageReport:
    fetched_at: datetime
    scope: str = "all"
    codex: BackendUsageSnapshot | None = None
    agy: BackendUsageSnapshot | None = None


def normalize_usage_scope(raw_query: str) -> tuple[str, str]:
    cleaned = raw_query.strip().lower()
    if not cleaned or cleaned in {"all", "全部"}:
        return "all", ""
    if cleaned in {"codex", "openai"}:
        return "codex", ""
    if cleaned in {"agy", "antigravity", "gemini", "claude"}:
        return "agy", ""
    return (
        "all",
        f"未识别的额度范围 `{raw_query.strip()}`，已展示全部引擎额度（可选：`codex` / `agy`）。",
    )


class UsageService:
    def __init__(
        self,
        agy_bin: str = "agy",
        codex_reader: CodexRateLimitReader | None = None,
        timeout_seconds: float = 12.0,
    ):
        self.agy_bin = agy_bin
        self.codex_reader = codex_reader
        self.timeout_seconds = timeout_seconds

    async def fetch(self, scope: str = "all") -> UsageReport:
        now = datetime.now(UTC)
        want_codex = scope in {"all", "codex"}
        want_agy = scope in {"all", "agy"}
        tasks: dict[str, asyncio.Task[BackendUsageSnapshot]] = {}
        if want_codex:
            tasks["codex"] = asyncio.create_task(self._fetch_codex())
        if want_agy:
            tasks["agy"] = asyncio.create_task(self._fetch_agy())
        if tasks:
            await asyncio.gather(*tasks.values())
        return UsageReport(
            fetched_at=now,
            scope=scope,
            codex=tasks["codex"].result() if "codex" in tasks else None,
            agy=tasks["agy"].result() if "agy" in tasks else None,
        )

    async def _fetch_codex(self) -> BackendUsageSnapshot:
        if self.codex_reader is None:
            return BackendUsageSnapshot(
                backend="codex",
                title="Codex",
                available=False,
                error="当前未启用 Codex 额度读取接口。",
            )
        try:
            payload = await asyncio.wait_for(
                self.codex_reader(), timeout=self.timeout_seconds
            )
        except TimeoutError:
            return BackendUsageSnapshot(
                backend="codex",
                title="Codex",
                available=False,
                error="查询 Codex 额度超时。",
            )
        except FileNotFoundError:
            return BackendUsageSnapshot(
                backend="codex",
                title="Codex",
                available=False,
                error="本机未安装 `codex` CLI。",
            )
        except Exception as exc:
            logger.warning("codex_usage_fetch_failed", exc_info=True)
            return BackendUsageSnapshot(
                backend="codex",
                title="Codex",
                available=False,
                error=_summarize_error(
                    str(exc), "无法读取 Codex 账户配额，请确认本机已登录 Codex。"
                ),
            )
        return parse_codex_rate_limits(payload)

    async def _fetch_agy(self) -> BackendUsageSnapshot:
        resolved_bin = shutil.which(self.agy_bin)
        if not resolved_bin and self.agy_bin == "agy":
            candidate = Path.home() / ".local" / "bin" / "agy"
            if candidate.is_file():
                resolved_bin = str(candidate)
        executable = resolved_bin or self.agy_bin
        try:
            process = await asyncio.create_subprocess_exec(
                executable,
                "usage",
                "--json",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return BackendUsageSnapshot(
                backend="agy",
                title="AGY",
                available=False,
                error=f"本机未找到 `{self.agy_bin}` CLI。",
            )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(), timeout=self.timeout_seconds
            )
        except TimeoutError:
            process.kill()
            with suppress(Exception):
                await process.wait()
            return BackendUsageSnapshot(
                backend="agy",
                title="AGY",
                available=False,
                error="查询 AGY 额度超时。",
            )
        stdout = stdout_bytes.decode(errors="replace").strip()
        stderr = stderr_bytes.decode(errors="replace").strip()
        if process.returncode != 0 and not stdout:
            return BackendUsageSnapshot(
                backend="agy",
                title="AGY",
                available=False,
                error=_summarize_error(
                    stderr, "无法读取 AGY 额度，请确认本机已执行 `agy login`。"
                ),
            )
        return parse_agy_usage_json(stdout, stderr)


def parse_codex_rate_limits(payload: dict[str, object]) -> BackendUsageSnapshot:
    ordinary_allowed = payload.get("ordinaryUsageAllowed")
    by_id = payload.get("rateLimitsByLimitId")
    entries: list[tuple[str, dict[str, object]]] = []
    if isinstance(by_id, dict) and by_id:
        if isinstance(by_id.get("codex"), dict):
            entries.append(("codex", by_id["codex"]))  # type: ignore[arg-type]
        for key, val in by_id.items():
            if key != "codex" and isinstance(val, dict):
                entries.append((str(key), val))
    else:
        single = payload.get("rateLimits")
        if isinstance(single, dict):
            entries.append((str(single.get("limitId") or "codex"), single))

    if not entries:
        return BackendUsageSnapshot(
            backend="codex",
            title="Codex",
            available=False,
            error="Codex 未返回可用的配额窗口信息。",
        )

    plan_label = ""
    groups: list[QuotaGroup] = []
    for limit_id, entry in entries:
        raw_plan = str(entry.get("planType") or "").strip()
        if raw_plan and not plan_label:
            plan_label = raw_plan.upper() if len(raw_plan) <= 3 else raw_plan.capitalize()
        buckets: list[QuotaBucket] = []
        for slot in ("primary", "secondary"):
            bucket_obj = entry.get(slot)
            if isinstance(bucket_obj, dict):
                parsed_bucket = _parse_codex_bucket(bucket_obj)
                if parsed_bucket is not None:
                    buckets.append(parsed_bucket)
        notes: list[str] = []
        if ordinary_allowed is False:
            notes.append("当前常规调用已受限")
        if entry.get("spendControlReached") is True:
            notes.append("已达到支出上限")
        credits = entry.get("credits")
        if isinstance(credits, dict):
            if credits.get("unlimited") is True:
                notes.append("Credits 无限制")
            elif credits.get("hasCredits") is True and credits.get("balance") not in (
                None,
                "",
                "0",
                0,
            ):
                notes.append(f"Credits 余额：{credits['balance']}")
        raw_name = (
            entry.get("limitName")
            or entry.get("normalModelSlug")
            or ("Codex 通用配额" if limit_id == "codex" else limit_id)
        )
        groups.append(
            QuotaGroup(
                name=str(raw_name),
                description=" · ".join(notes),
                buckets=tuple(buckets),
            )
        )

    return BackendUsageSnapshot(
        backend="codex",
        title="Codex",
        available=True,
        plan=plan_label,
        groups=tuple(groups),
    )


def _parse_codex_bucket(bucket: dict[str, object]) -> QuotaBucket | None:
    raw_used = bucket.get("usedPercent")
    if not isinstance(raw_used, (int, float)):
        return None
    used = min(100.0, max(0.0, float(raw_used)))
    remaining = round(max(0.0, 100.0 - used), 1)
    used = round(used, 1)

    mins = bucket.get("windowDurationMins")
    if mins == 300:
        label, window = "5 小时额度", "5h"
    elif mins == 10080:
        label, window = "周额度", "weekly"
    elif mins == 1440:
        label, window = "日额度", "24h"
    elif isinstance(mins, int) and mins > 0:
        if mins % 60 == 0:
            label, window = f"{mins // 60} 小时额度", f"{mins // 60}h"
        else:
            label, window = f"{mins} 分钟额度", f"{mins}m"
    else:
        label, window = "配额窗口", "window"

    reset_at: datetime | None = None
    raw_reset = bucket.get("resetsAt")
    if isinstance(raw_reset, (int, float)) and raw_reset > 0:
        with suppress(OverflowError, OSError, ValueError):
            reset_at = datetime.fromtimestamp(float(raw_reset), tz=UTC)

    return QuotaBucket(
        label=label,
        window=window,
        remaining_percent=remaining,
        used_percent=used,
        reset_at=reset_at,
    )


def parse_agy_usage_json(stdout: str, stderr: str = "") -> BackendUsageSnapshot:
    json_text = stdout
    brace_index = stdout.find("{")
    if brace_index > 0:
        json_text = stdout[brace_index:]
    try:
        payload = json.loads(json_text)
    except json.JSONDecodeError:
        return BackendUsageSnapshot(
            backend="agy",
            title="AGY",
            available=False,
            error=_summarize_error(
                stderr or stdout, "AGY 返回了无法解析的额度数据。"
            ),
        )
    if not isinstance(payload, dict):
        return BackendUsageSnapshot(
            backend="agy",
            title="AGY",
            available=False,
            error="AGY 返回了无效的额度格式。",
        )
    command_obj = payload.get("command")
    data_obj = command_obj.get("data") if isinstance(command_obj, dict) else None
    raw_groups = data_obj.get("groups") if isinstance(data_obj, dict) else None

    groups: list[QuotaGroup] = []
    if isinstance(raw_groups, list) and raw_groups:
        for group_entry in raw_groups:
            if not isinstance(group_entry, dict):
                continue
            group_name = str(group_entry.get("name") or "AGY Models")
            raw_desc = str(group_entry.get("description") or "").strip()
            clean_desc = raw_desc.removeprefix("Models within this group:").strip()
            raw_buckets = group_entry.get("buckets")
            parsed_buckets: list[QuotaBucket] = []
            if isinstance(raw_buckets, list):
                for b_entry in raw_buckets:
                    if not isinstance(b_entry, dict):
                        continue
                    parsed = _parse_agy_bucket(b_entry)
                    if parsed is not None:
                        parsed_buckets.append(parsed)
            # Keep 5h window first and weekly window second to align with Codex display
            parsed_buckets.sort(
                key=lambda b: 0 if b.window == "5h" else (1 if b.window == "weekly" else 2)
            )
            if parsed_buckets:
                groups.append(
                    QuotaGroup(
                        name=group_name,
                        description=clean_desc,
                        buckets=tuple(parsed_buckets),
                    )
                )

    if not groups:
        response_tsv = payload.get("response")
        if isinstance(response_tsv, str) and response_tsv.strip():
            groups = _parse_agy_tsv_fallback(response_tsv)

    if not groups:
        err_msg = str(payload.get("error") or stderr or "AGY 未返回配额分组数据。")
        return BackendUsageSnapshot(
            backend="agy",
            title="AGY",
            available=False,
            error=_summarize_error(err_msg, "AGY 未返回可用的配额数据。"),
        )

    return BackendUsageSnapshot(
        backend="agy",
        title="AGY",
        available=True,
        groups=tuple(groups),
    )


def _parse_agy_bucket(bucket: dict[str, object]) -> QuotaBucket | None:
    raw_fraction = bucket.get("remaining_fraction")
    if not isinstance(raw_fraction, (int, float)):
        return None
    fraction = min(1.0, max(0.0, float(raw_fraction)))
    remaining = round(fraction * 100.0, 1)
    used = round(max(0.0, 100.0 - remaining), 1)
    window = str(bucket.get("window") or "").strip().lower()
    raw_name = str(bucket.get("name") or "").strip()
    if window == "5h" or "five hour" in raw_name.lower() or "5-hour" in raw_name.lower():
        label = "5 小时额度"
        window = "5h"
    elif window == "weekly" or "weekly" in raw_name.lower():
        label = "周额度"
        window = "weekly"
    else:
        label = raw_name or "配额窗口"

    reset_at = _parse_iso_datetime(bucket.get("reset_time"))
    return QuotaBucket(
        label=label,
        window=window,
        remaining_percent=remaining,
        used_percent=used,
        reset_at=reset_at,
    )


def _parse_agy_tsv_fallback(response_tsv: str) -> list[QuotaGroup]:
    grouped: dict[str, list[QuotaBucket]] = {}
    for line in response_tsv.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        group_name = parts[0].strip()
        bucket_name = parts[1].strip()
        pct_raw = parts[2].strip().rstrip("%")
        reset_raw = parts[3].strip() if len(parts) > 3 else ""
        try:
            remaining = min(100.0, max(0.0, float(pct_raw)))
        except ValueError:
            continue
        if "five hour" in bucket_name.lower():
            label, window = "5 小时额度", "5h"
        elif "weekly" in bucket_name.lower():
            label, window = "周额度", "weekly"
        else:
            label, window = bucket_name, "window"
        grouped.setdefault(group_name, []).append(
            QuotaBucket(
                label=label,
                window=window,
                remaining_percent=round(remaining, 1),
                used_percent=round(max(0.0, 100.0 - remaining), 1),
                reset_at=_parse_iso_datetime(reset_raw),
            )
        )
    result: list[QuotaGroup] = []
    for name, buckets in grouped.items():
        buckets.sort(key=lambda b: 0 if b.window == "5h" else 1)
        result.append(QuotaGroup(name=name, buckets=tuple(buckets)))
    return result


def _parse_iso_datetime(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    with suppress(ValueError):
        dt = datetime.fromisoformat(cleaned)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return None


def _summarize_error(raw: str, fallback: str) -> str:
    compact = " ".join(raw.split())
    if not compact:
        return fallback
    lowered = compact.lower()
    if any(k in lowered for k in ("login", "unauthorized", "unauthenticated", "not logged in")):
        return f"{fallback}（登录状态无效或未登录）"
    return compact[:160] + ("…" if len(compact) > 160 else "")
