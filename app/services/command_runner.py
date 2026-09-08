import asyncio
import os
import time
from collections.abc import Sequence

from app.models import CommandResult


class CommandRunner:
    def __init__(self, timeout_seconds: int, max_concurrent: int, profile: str = ""):
        self.timeout_seconds = timeout_seconds
        self.profile = profile
        self._semaphore = asyncio.Semaphore(max_concurrent)

    async def run(self, argv: Sequence[str]) -> CommandResult:
        command = ["lark-cli", *argv]
        if self.profile:
            command.extend(["--profile", self.profile])
        env = os.environ.copy()
        env["LARKSUITE_CLI_NO_UPDATE_NOTIFIER"] = "1"
        env["LARKSUITE_CLI_NO_SKILLS_NOTIFIER"] = "1"
        started = time.monotonic()
        async with self._semaphore:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            timed_out = False
            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(), timeout=self.timeout_seconds
                )
            except TimeoutError:
                timed_out = True
                process.terminate()
                try:
                    stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=5)
                except TimeoutError:
                    process.kill()
                    stdout, stderr = await process.communicate()
        duration_ms = round((time.monotonic() - started) * 1000)
        return CommandResult(
            argv=tuple(argv),
            exit_code=124 if timed_out else (process.returncode or 0),
            stdout=stdout.decode(errors="replace").strip(),
            stderr=stderr.decode(errors="replace").strip(),
            duration_ms=duration_ms,
            timed_out=timed_out,
        )
