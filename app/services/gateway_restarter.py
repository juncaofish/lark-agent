import asyncio
from pathlib import Path


class GatewayRestarter:
    def __init__(self, profile: str = ""):
        self.profile = profile
        self.script = Path(__file__).resolve().parents[2] / "scripts/restart-and-notify.sh"

    async def restart(self, user_id: str, event_id: str) -> None:
        await asyncio.create_subprocess_exec(
            str(self.script),
            user_id,
            event_id,
            self.profile,
            cwd=self.script.parent.parent,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
