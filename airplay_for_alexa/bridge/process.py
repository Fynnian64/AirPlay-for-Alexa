"""Hält einen Kindprozess am Leben."""

import asyncio
import logging
import os
import time
from collections.abc import Callable

log = logging.getLogger(__name__)


class Supervised:
    def __init__(
        self,
        name: str,
        *command: str,
        env: dict[str, str] | None = None,
        on_exit: Callable[[], None] | None = None,
    ) -> None:
        self.name = name
        self.command = command
        self.env = {**os.environ, **(env or {})}
        self.on_exit = on_exit
        self.started_at = 0.0
        self._process: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=self.name)

    async def _run(self) -> None:
        delay = 1
        while True:
            self.started_at = time.monotonic()
            try:
                self._process = await asyncio.create_subprocess_exec(*self.command, env=self.env)
                code = await self._process.wait()
            except OSError as err:
                code = err
            if self.on_exit:
                self.on_exit()
            # Wer länger durchgehalten hat, bekommt wieder einen schnellen Neustart.
            delay = 1 if time.monotonic() - self.started_at > 60 else min(delay * 2, 30)
            log.warning("%s beendet (%s), Neustart in %ss", self.name, code, delay)
            await asyncio.sleep(delay)

    def restart(self) -> None:
        """Beendet den Prozess; die Schleife startet ihn neu."""
        if self._process and self._process.returncode is None:
            self._process.terminate()

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        process = self._process
        if process and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                process.kill()
                await process.wait()
