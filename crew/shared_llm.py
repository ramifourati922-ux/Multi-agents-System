"""CrewAI talks to the models through the same client as the LangGraph version.

Rate limits, retries, the fallback between models, the budget and the resume cache are then
identical, and a difference in the results comes from the framework.
"""

import asyncio
import json
from typing import Any

from crewai import BaseLLM
from pydantic import BaseModel, PrivateAttr

from core.llm import LiteLLMClient
from eval.single_agent import shorten

FIELDS = ("role", "content", "tool_calls", "tool_call_id", "name")


class SharedLLM(BaseLLM):
    """CrewAI calls it from worker threads; the requests run in the main event loop."""

    think: bool = True
    fast: bool = False
    _client: Any = PrivateAttr()
    _loop: Any = PrivateAttr()

    @classmethod
    def create(
        cls,
        client: LiteLLMClient,
        loop: asyncio.AbstractEventLoop,
        *,
        fast: bool = False,
        think: bool = True,
    ) -> "SharedLLM":
        settings = client.settings
        name = settings.fast_model if fast else settings.main_model
        llm = cls(model=name, fast=fast, think=think)
        llm._client, llm._loop = client, loop
        return llm

    def supports_function_calling(self) -> bool:
        return True

    def supports_stop_words(self) -> bool:
        return False

    def call(
        self,
        messages: Any,
        tools: list[dict[str, Any]] | None = None,
        callbacks: Any = None,
        available_functions: Any = None,
        from_task: Any = None,
        from_agent: Any = None,
        response_model: type[BaseModel] | None = None,
    ) -> Any:
        work = self._ask(messages, tools, response_model)
        return asyncio.run_coroutine_threadsafe(work, self._loop).result()

    async def acall(self, messages: Any, tools: Any = None, *args: Any, **kwargs: Any) -> Any:
        return await self._ask(messages, tools, kwargs.get("response_model"))

    async def _ask(
        self, messages: Any, tools: list[dict[str, Any]] | None, schema: type[BaseModel] | None
    ) -> Any:
        if isinstance(messages, str):
            messages = [{"role": "user", "content": messages}]
        clean = shorten([{k: m[k] for k in FIELDS if m.get(k) is not None} for m in messages])
        if schema and not tools:
            return await self._client.structured(clean, schema, fast=self.fast, think=self.think)
        text, calls = await self._client.with_tools(clean, tools or None)
        if not calls:
            return text
        return [
            {"id": c.id, "type": "function",
             "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
            for c in calls
        ]  # fmt: skip
