"""Async wrapper over LiteLLM: rate limits, retries, JSON output, budget, tracing, resume cache.

Adapted from the Agentic RAG project. New here: limits in tokens per minute, a fallback between
the two models, a budget per run, and a cache that makes resuming an interrupted run free.
"""

import hashlib
import json
import logging
import os
import random
import re
from datetime import UTC, datetime
from functools import cache
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from core.budget import Budget
from core.models import Usage
from core.throttle import QuotaError, RateLimiter, parse_quota_error, pause
from settings import Settings

logger = logging.getLogger(__name__)

_langfuse: Any = None  # set by `configure_langfuse`

# Measured on a busy day: Gemma refuses up to 4 requests out of 5, mostly in under a second and at
# random. Many short retries get through; long pauses only add waiting.
MAX_ATTEMPTS = 30
FALLBACK_AFTER = 4
MAX_QUOTA_WAITS = 10

# Gemma 4 rejects the thinking budget that LiteLLM derives from `reasoning_effort`, but accepts a
# thinking level, which LiteLLM only passes through as an extra field.
NO_THINKING = {"generationConfig": {"thinkingConfig": {"thinkingLevel": "minimal"}}}

Message = dict[str, Any]
T = TypeVar("T", bound=BaseModel)


@cache
def _litellm() -> Any:
    """Imported on first use: it takes many seconds, which tests and the UI need not pay."""
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")  # no download at import
    import litellm

    litellm.suppress_debug_info = True
    litellm.drop_params = True  # ignore parameters a provider does not support
    logging.getLogger("LiteLLM").setLevel(logging.ERROR)
    return litellm


def _transient() -> tuple[type[Exception], ...]:
    lib = _litellm()
    return (
        lib.RateLimitError,
        lib.ServiceUnavailableError,
        lib.InternalServerError,
        lib.APIConnectionError,
        lib.Timeout,
    )


class LLMError(RuntimeError):
    """The provider failed, or kept returning output that does not match the schema."""


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any]


class LLMClient(Protocol):
    """What the agents depend on. Tests provide a fake."""

    async def structured(
        self, messages: list[Message], schema: type[T], *, fast: bool = False, think: bool = True
    ) -> T: ...

    async def with_tools(
        self, messages: list[Message], tools: list[dict[str, Any]]
    ) -> tuple[str, list[ToolCall]]: ...


def extract_json(text: str) -> str:
    """Pull the JSON object out of a reply that may be fenced or wrapped in prose."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return text
    found = text[start : end + 1]
    try:
        json.loads(found)
    except json.JSONDecodeError:
        return swap_wrong_brackets(found)
    return found


def swap_wrong_brackets(text: str) -> str:
    """Correct `}` written for `]` and the reverse, a slip Gemma repeats when asked to fix it.

    Nothing is added or removed: a reply that was cut short stays invalid.
    """
    out, expected = list(text), []
    for match in re.finditer(r'"(?:[^"\\]|\\.)*"|[\[\]{}]', text):
        token = match.group()
        if token in ("[", "{"):
            expected.append("]" if token == "[" else "}")
        elif token in ("]", "}"):
            if not expected:
                return text
            out[match.start()] = expected.pop()
    return text if expected else "".join(out)


def compact_schema(schema: type[BaseModel]) -> str:
    """The JSON schema without the titles Pydantic adds, which cost tokens and say nothing."""

    def clean(node: Any, in_properties: bool = False) -> Any:
        if isinstance(node, dict):
            return {
                k: clean(v, k in ("properties", "$defs"))
                for k, v in node.items()
                if in_properties or k != "title" or not isinstance(v, str)
            }
        return [clean(x) for x in node] if isinstance(node, list) else node

    return json.dumps(clean(schema.model_json_schema()), ensure_ascii=False, separators=(",", ":"))


def estimate_tokens(messages: list[Message]) -> int:
    """About 3 characters per token: cautious for French, close to reality for Arabic."""
    return sum(len(str(m.get("content") or "")) for m in messages) // 3 + 20


class LiteLLMClient:
    def __init__(self, settings: Settings, budget: Budget, run_id: str | None = None) -> None:
        self.settings = settings
        self.budget = budget
        self.run_id = run_id
        s = settings
        self.limiter = RateLimiter(
            s.cache_dir / "rate_limit.sqlite", s.llm_rpm, s.llm_rpd, s.llm_tpm
        )

    # --- One request ---

    def _params(self, model: str) -> dict[str, Any]:
        s = self.settings
        params: dict[str, Any] = {
            "model": model,
            "temperature": s.llm_temperature,
            "timeout": s.llm_timeout_s,
            "max_tokens": s.llm_max_output_tokens,
            "num_retries": 0,  # retried in `_call`, where every request is counted
            "max_retries": 0,
        }
        if model.startswith("gemini/") and s.gemini_api_key:
            params["api_key"] = s.gemini_api_key.get_secret_value()
        return params

    @staticmethod
    def _usage(response: Any, model: str) -> Usage:
        raw = getattr(response, "usage", None)
        prompt = getattr(raw, "prompt_tokens", 0) or 0
        completion = getattr(raw, "completion_tokens", 0) or 0
        try:
            cost = sum(
                _litellm().cost_per_token(
                    model=model, prompt_tokens=prompt, completion_tokens=completion
                )
            )
        except Exception:  # models without a price entry
            cost = 0.0
        return Usage(prompt_tokens=prompt, completion_tokens=completion, cost_usd=cost, requests=1)

    async def _call(self, model: str, messages: list[Message], **kwargs: Any) -> Any:
        """One completion within the rate limits, retried and moved to the other model if needed."""
        s = self.settings
        tokens = estimate_tokens(messages)
        if tokens > s.max_prompt_tokens * 1.3:  # estimates run high, so only stop clear mistakes
            raise LLMError(f"Prompt of about {tokens} tokens exceeds {s.max_prompt_tokens}")
        failures = attempt = quota_waits = 0
        while True:
            attempt += 1
            self.budget.check()
            ticket = await self.limiter.acquire(model, tokens)
            try:
                response = await _litellm().acompletion(
                    messages=messages, **kwargs, **self._params(model)
                )
                usage = self._usage(response, model)
                self.limiter.settle(ticket, usage.prompt_tokens or tokens)
                self.budget.add_usage(usage)
                return response, model, usage
            except _transient() as exc:
                self.budget.add_usage(Usage(requests=1))
                delay = min(1.0 + attempt, 12.0) * random.uniform(0.7, 1.3)
                if isinstance(exc, _litellm().RateLimitError):
                    quota = parse_quota_error(str(exc))
                    if quota.daily:
                        raise QuotaError(
                            f"{model}: daily limit reached ({quota.quota_id})"
                        ) from exc
                    if quota.per_minute_requests:
                        self.limiter.learn(model, quota.per_minute_requests)
                    delay = (quota.retry_after_s or delay) + 1
                    quota_waits += 1
                    if quota_waits <= MAX_QUOTA_WAITS:
                        attempt -= 1  # waiting for the next minute is not a failure
                    failures = max(failures, FALLBACK_AFTER) if quota_waits % 2 == 0 else failures
                else:
                    self.limiter.settle(ticket, 0)  # refused before reading the prompt
                    failures += 1
                    if isinstance(exc, _litellm().Timeout) and "gemma-4" in model:
                        kwargs["extra_body"] = NO_THINKING  # long reasoning is what timed out
                if attempt == MAX_ATTEMPTS:
                    raise LLMError(f"{model}: {type(exc).__name__}") from exc
                logger.info("%s: %s, retry in %.0f s", model, type(exc).__name__, delay)
                if s.model_fallback and failures >= FALLBACK_AFTER:
                    model = s.fast_model if model == s.main_model else s.main_model
                    self.budget.counters.fallbacks += 1
                    failures, delay = 0, 1.0
                    logger.info("Falling back to %s", model)
                await pause(delay)
            except Exception as exc:
                # LiteLLM reuses OpenAI's exception types, which share no public base class. The
                # message can quote the request, so only the type is kept.
                if type(exc).__module__.startswith(("litellm", "openai")):
                    raise LLMError(f"{model}: {type(exc).__name__}") from None
                raise

    # --- Resume cache: replies already paid for by this run ---

    async def _complete(
        self, messages: list[Message], model: str, **kwargs: Any
    ) -> tuple[str, list[ToolCall]]:
        key = hashlib.sha256(json.dumps([model, messages, kwargs], sort_keys=True).encode())
        path = self.settings.cache_dir / "llm" / str(self.run_id) / f"{key.hexdigest()[:32]}.json"
        if self.run_id and path.exists():
            saved = json.loads(path.read_text("utf-8"))
            return saved["text"], [ToolCall(**c) for c in saved["calls"]]
        start = datetime.now(UTC)
        response, used_model, usage = await self._call(model, messages, **kwargs)
        message = response.choices[0].message
        text = message.content or ""
        calls = []
        for call in message.tool_calls or []:
            try:
                arguments = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                arguments = {}
            calls.append(ToolCall(id=call.id, name=call.function.name, arguments=arguments))
        self._trace(used_model, messages, start, text or str(calls), usage)
        if self.run_id and (text or calls):
            path.parent.mkdir(parents=True, exist_ok=True)
            data = {"text": text, "calls": [c.model_dump() for c in calls]}
            path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        return text, calls

    def _trace(
        self, model: str, messages: list[Message], start: datetime, text: str, usage: Usage
    ) -> None:
        """Record the call in Langfuse. Tracing must never make a run fail."""
        if _langfuse is None:
            return
        try:
            if self.run_id:
                _langfuse.trace(id=self.run_id, name="market-research")
            _langfuse.generation(
                trace_id=self.run_id,
                name="llm",
                model=model,
                input=messages,
                output=text,
                start_time=start,
                end_time=datetime.now(UTC),
                usage_details={"input": usage.prompt_tokens, "output": usage.completion_tokens},
                cost_details={"total": usage.cost_usd},
            )
        except Exception:
            logger.warning("Langfuse tracing failed", exc_info=True)

    # --- Public API ---

    async def structured(
        self, messages: list[Message], schema: type[T], *, fast: bool = False, think: bool = True
    ) -> T:
        """Ask for JSON and validate it, giving the model one chance to fix invalid output.

        `think=False` skips the hidden reasoning: about four times faster, for copying and drafting
        tasks whose output is checked afterwards.
        """
        model = self.settings.fast_model if fast else self.settings.main_model
        instruction = (
            "Reply with a single JSON object and nothing else. It must match this JSON schema:\n"
            + compact_schema(schema)
        )
        convo = [*messages[:-1], {**messages[-1]}]
        convo[-1]["content"] = f"{convo[-1]['content']}\n\n{instruction}"
        error = ""
        for _ in range(2):
            options: dict[str, Any] = {"response_format": {"type": "json_object"}}
            if not think and "gemma-4" in model:
                options["extra_body"] = NO_THINKING
            text, _calls = await self._complete(convo, model, **options)
            try:
                return schema.model_validate_json(extract_json(text))
            except ValidationError as exc:
                error = "; ".join(
                    f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5]
                )
                logger.warning("Invalid %s from the model: %s", schema.__name__, error)
                convo = [
                    *convo,
                    {"role": "assistant", "content": text[:6000] or "(empty)"},
                    {"role": "user", "content": f"That was invalid: {error}\nReturn fixed JSON."},
                ]
        raise LLMError(f"No valid {schema.__name__} from the model: {error}")

    async def with_tools(
        self, messages: list[Message], tools: list[dict[str, Any]]
    ) -> tuple[str, list[ToolCall]]:
        """One turn with native tool calling, used by the single-agent baseline."""
        return await self._complete(messages, self.settings.main_model, tools=tools)


def configure_langfuse(settings: Settings) -> bool:
    """Send every LLM call to Langfuse when keys are configured."""
    global _langfuse
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return False
    from langfuse import Langfuse

    _langfuse = Langfuse(
        host=settings.langfuse_host,
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key.get_secret_value(),
    )
    return True
