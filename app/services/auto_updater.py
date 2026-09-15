import asyncio
import json
import logging
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import httpx

from app.config import Settings
from app.services.command_runner import CommandRunner
from app.services.feishu_client import FeishuClient

logger = logging.getLogger(__name__)
PROXY_ENV_VARS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)


@dataclass(frozen=True)
class ProcessResult:
    exit_code: int
    stdout: str
    stderr: str


class UpdateError(RuntimeError):
    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage


class AutoUpdater:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.project_dir = Path(__file__).resolve().parents[2]
        self.target_ref = f"{settings.auto_update_remote}/{settings.auto_update_branch}"
        runner = CommandRunner(timeout_seconds=120, max_concurrent=1, profile=settings.lark_profile)
        self.feishu = FeishuClient(runner)
        self.notify_user = settings.get_auto_update_notify_user()
        self._last_failure = ""

    async def run_forever(self) -> None:
        self._initialize_state()
        logger.info(
            "auto updater started target=%s interval_seconds=%s",
            self.target_ref,
            self.settings.auto_update_interval_seconds,
        )
        while True:
            try:
                if await self.check_once():
                    logger.info("reloading auto updater after successful deployment")
                    os.execv(sys.executable, [sys.executable, "-m", "app.updater_main"])
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("auto update check failed unexpectedly")
            await asyncio.sleep(self.settings.auto_update_interval_seconds)

    async def check_once(self) -> bool:
        current = await self._git_output("rev-parse", "HEAD", stage="inspect")
        try:
            await self._run_checked(
                "git",
                "fetch",
                "--quiet",
                self.settings.auto_update_remote,
                stage="fetch",
            )
            target = await self._git_output("rev-parse", self.target_ref, stage="inspect")
            state = self._read_state()
            last_success = state.get("last_success", current)
            if target == current and last_success == current:
                await self._notify_pending_success(state, current)
                self._last_failure = ""
                return False
            dirty = await self._git_output("status", "--porcelain", stage="inspect")
            if dirty:
                raise UpdateError("workspace", "运行目录存在未提交修改，已停止自动更新")
            ancestor = await self._run(
                "git", "merge-base", "--is-ancestor", current, target
            )
            if ancestor.exit_code != 0:
                local_ahead = await self._run(
                    "git", "merge-base", "--is-ancestor", target, current
                )
                if local_ahead.exit_code == 0:
                    logger.info("local revision is ahead of %s; waiting", self.target_ref)
                    return False
                raise UpdateError("fast-forward", "远端分支无法 fast-forward，已拒绝更新")
            await self._validate_target(target)
            await self._apply_and_restart(target)
        except UpdateError as exc:
            await self._notify_failure(current, locals().get("target", "unknown"), exc)
            return False

        state = {"last_success": target, "previous": last_success}
        self._write_state(state)
        self._last_failure = ""
        await self._notify_pending_success(state, target)
        logger.info("auto update completed old=%s new=%s", last_success, target)
        return True

    async def _notify_pending_success(self, state: dict[str, str], current: str) -> None:
        if state.get("last_notified") == current or not state.get("previous"):
            return
        try:
            await self.feishu.send_text_to_user(
                self.notify_user,
                "Gateway 自动更新完成\n"
                f"{state['previous'][:7]} -> {current[:7]}\n"
                "状态：ready",
                f"auto-update:{current}",
            )
        except Exception:
            logger.exception("failed to send auto update success notification")
            return
        state["last_notified"] = current
        self._write_state(state)

    async def _validate_target(self, target: str) -> None:
        with tempfile.TemporaryDirectory(prefix="lark-gateway-update-") as temp_dir:
            worktree = Path(temp_dir) / "checkout"
            await self._run_checked(
                "git", "worktree", "add", "--detach", str(worktree), target, stage="checkout"
            )
            try:
                await self._run_checked(
                    "uv",
                    "sync",
                    "--locked",
                    "--all-groups",
                    cwd=worktree,
                    stage="dependencies",
                    timeout=900,
                )
                await self._run_checked(
                    "uv",
                    "run",
                    "--no-sync",
                    "ruff",
                    "check",
                    ".",
                    cwd=worktree,
                    stage="lint",
                    timeout=300,
                )
                await self._run_checked(
                    "uv",
                    "run",
                    "--no-sync",
                    "pytest",
                    "-q",
                    cwd=worktree,
                    stage="tests",
                    timeout=900,
                )
            finally:
                await self._run("git", "worktree", "remove", "--force", str(worktree))

    async def _apply_and_restart(self, target: str) -> None:
        await self._run_checked("git", "merge", "--ff-only", target, stage="apply")
        await self._run_checked(
            "uv", "sync", "--locked", "--all-groups", stage="dependencies", timeout=900
        )
        await self._run_checked(
            "./scripts/restart-services.sh", stage="restart", timeout=30
        )
        try:
            async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
                for _ in range(90):
                    try:
                        response = await client.get(
                            f"http://127.0.0.1:{self.settings.port}/readyz"
                        )
                        if response.status_code == 200:
                            return
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(1)
        except Exception as exc:
            raise UpdateError("readiness", str(exc)) from exc
        raise UpdateError("readiness", "Gateway 在 90 秒内未恢复就绪")

    async def _notify_failure(self, current: str, target: str, error: UpdateError) -> None:
        failure_key = f"{target}:{error.stage}:{error}"
        logger.error(
            "auto update failed current=%s target=%s stage=%s error=%s",
            current,
            target,
            error.stage,
            error,
        )
        if failure_key == self._last_failure:
            return
        try:
            await self.feishu.send_text_to_user(
                self.notify_user,
                "Gateway 自动更新失败\n"
                f"当前：{current[:7]}\n"
                f"目标：{target[:7]}\n"
                f"阶段：{error.stage}\n"
                f"原因：{error}",
                f"auto-update-failed:{failure_key}",
            )
        except Exception:
            logger.exception("failed to send auto update failure notification")
            return
        self._last_failure = failure_key

    async def _git_output(self, *args: str, stage: str) -> str:
        result = await self._run_checked("git", *args, stage=stage)
        return result.stdout.strip()

    async def _run_checked(
        self,
        *command: str,
        cwd: Path | None = None,
        stage: str,
        timeout: int = 120,
    ) -> ProcessResult:
        result = await self._run(*command, cwd=cwd, timeout=timeout)
        if result.exit_code != 0:
            message = self._error_detail(result)
            raise UpdateError(stage, message)
        return result

    async def _run(
        self, *command: str, cwd: Path | None = None, timeout: int = 120
    ) -> ProcessResult:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=cwd or self.project_dir,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self._subprocess_env(command[0]),
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except TimeoutError as exc:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                process.kill()
                await process.wait()
            raise UpdateError("timeout", f"{' '.join(command[:2])} timed out") from exc
        return ProcessResult(
            process.returncode or 0,
            stdout.decode(errors="replace"),
            stderr.decode(errors="replace"),
        )

    def _subprocess_env(self, command: str) -> dict[str, str]:
        env = os.environ.copy()
        if command == "uv" and not self.settings.dependency_use_proxy:
            for name in PROXY_ENV_VARS:
                env.pop(name, None)
        return env

    @staticmethod
    def _error_detail(result: ProcessResult) -> str:
        lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
        if not lines:
            return f"command exited {result.exit_code}"
        return "\n".join(lines[-8:])[-1000:]

    def _initialize_state(self) -> None:
        if self.settings.auto_update_state_file.exists():
            return
        import subprocess

        current = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.project_dir,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        self._write_state({"last_success": current})

    def _read_state(self) -> dict[str, str]:
        try:
            payload = json.loads(self.settings.auto_update_state_file.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _write_state(self, payload: dict[str, str]) -> None:
        path = self.settings.auto_update_state_file
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload) + "\n")
        temporary.replace(path)
