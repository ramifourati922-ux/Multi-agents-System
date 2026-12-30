"""Runs studies in a background thread, so refreshing the page does not stop them."""

import asyncio
import threading
from collections.abc import Coroutine
from concurrent.futures import Future
from typing import Any

from agents.runner import Runner
from agents.state import State
from core.models import Language, Plan
from settings import Settings


class Worker:
    def __init__(self, settings: Settings) -> None:
        self.runner = Runner(settings)
        self.active: dict[str, Future[Any]] = {}
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def _launch(self, run_id: str, work: Coroutine[Any, Any, Any]) -> None:
        if self.busy(run_id):
            work.close()  # a double click
            return
        self.active[run_id] = asyncio.run_coroutine_threadsafe(work, self.loop)

    def busy(self, run_id: str) -> bool:
        future = self.active.get(run_id)
        return future is not None and not future.done()

    def start(self, topic: str, language: Language) -> str:
        run = self.runner.create(topic, language)
        self.resume(run.id)
        return run.id

    def resume(self, run_id: str) -> None:
        self._launch(run_id, self.runner.resume(run_id))

    def approve(self, run_id: str, plan: Plan) -> None:
        self._launch(run_id, self.runner.approve(run_id, plan))

    def stop(self, run_id: str) -> None:
        if future := self.active.get(run_id):
            future.cancel()

    def state(self, run_id: str) -> State:
        return asyncio.run_coroutine_threadsafe(self.runner.state(run_id), self.loop).result(30)
