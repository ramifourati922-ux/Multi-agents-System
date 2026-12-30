"""Start, pause and resume runs. Used by the UI, the command line and the evaluation."""

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from agents.graph import CHECKPOINT_TYPES, build_graph
from agents.state import Context, State
from core.budget import Budget
from core.llm import LiteLLMClient, configure_langfuse
from core.models import Counters, Language, Plan
from core.store import Run, RunStore
from core.throttle import QuotaError
from settings import Settings
from tools.fetch import Fetcher
from tools.rag import RagDocuments
from tools.search import Searcher
from tools.worldbank import WorldBank

logger = logging.getLogger(__name__)

ContextFactory = Callable[[Settings, Run, Budget], Context]


def default_context(settings: Settings, run: Run, budget: Budget) -> Context:
    return Context(
        settings=settings,
        llm=LiteLLMClient(settings, budget, run.id),
        budget=budget,
        searcher=Searcher(settings),
        fetcher=Fetcher(settings),
        worldbank=WorldBank(settings),
        rag=RagDocuments(settings) if settings.rag_api_url else None,
    )


class Runner:
    def __init__(self, settings: Settings, make_context: ContextFactory = default_context) -> None:
        self.settings = settings
        self.make_context = make_context
        self.store = RunStore(settings.data_dir / "runs.sqlite")
        self.checkpoints = settings.data_dir / "checkpoints.sqlite"
        configure_langfuse(settings)

    def output_dir(self, run_id: str) -> Path:
        return self.settings.data_dir / "reports" / run_id

    def _saver(self) -> Any:
        return AsyncSqliteSaver.from_conn_string(str(self.checkpoints))

    async def state(self, run_id: str) -> State:
        """The last saved state of a run."""
        async with self._saver() as saver:
            saver.serde = JsonPlusSerializer(allowed_msgpack_modules=CHECKPOINT_TYPES)
            saved = await saver.aget_tuple({"configurable": {"thread_id": run_id}})
        return saved.checkpoint["channel_values"] if saved else {}

    async def start(self, topic: str, language: Language) -> Run:
        """Plan the study, then stop for the approval."""
        return await self.resume(self.create(topic, language).id)

    def create(self, topic: str, language: Language) -> Run:
        """Register a study without starting it, so that the UI can show it at once."""
        return self.store.create(topic.strip()[:300], language)

    async def approve(self, run_id: str, plan: Plan) -> Run:
        return await self._advance(self._get(run_id), Command(resume=plan.model_dump()))

    async def resume(self, run_id: str) -> Run:
        """Continue a run stopped by a crash, a restart or the daily quota."""
        return await self._advance(self._get(run_id), None)

    def _get(self, run_id: str) -> Run:
        run = self.store.get(run_id)
        if run is None:
            raise KeyError(run_id)
        return run

    async def _advance(self, run: Run, given: Any) -> Run:
        saved = await self.state(run.id)
        if given is None and not saved:
            given = {"topic": run.topic, "language": run.language}  # it stopped while planning
        budget = Budget(self.settings, saved.get("counters") or Counters())
        ctx = self.make_context(self.settings, run, budget)
        ctx.output_dir = str(self.output_dir(run.id))
        events = ctx.emit

        def emit(node: str, kind: str, message: str, data: dict[str, Any]) -> None:
            events(node, kind, message, data)
            self.store.add_event(run.id, node, kind, message, data)

        ctx.emit = emit
        self.store.update(run.id, "running" if saved.get("plan") else "planning")
        config = {
            "configurable": {"thread_id": run.id},
            "max_concurrency": self.settings.research_concurrency,
            "recursion_limit": 100,
        }
        try:
            async with self._saver() as saver:
                saver.serde = JsonPlusSerializer(allowed_msgpack_modules=CHECKPOINT_TYPES)
                result = await build_graph(ctx, saver).ainvoke(given, config)
            status, message = "done", ""
            if "__interrupt__" in result:
                status = "awaiting_approval"
        except asyncio.CancelledError:
            status, message = "paused", "Stopped by the user"
        except QuotaError as exc:
            status, message = "paused", str(exc)
        except Exception as exc:
            logger.exception("Run %s failed", run.id)
            status, message = "failed", f"{type(exc).__name__}: {exc}"[:300]
        if message:
            emit("supervisor", status, message, {})
        self.store.update(run.id, status, budget.snapshot(), message)  # type: ignore[arg-type]
        return self._get(run.id)
