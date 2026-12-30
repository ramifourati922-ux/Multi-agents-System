import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from core.budget import Budget, BudgetExceeded
from core.llm import LiteLLMClient, LLMError, _litellm, compact_schema, extract_json
from core.models import Counters, Plan, Usage
from core.prompts import PROMPT_DIR, load_prompt
from core.throttle import QuotaError, RateLimiter, in_parallel, pause, with_deadline

litellm = _litellm()
pytestmark = pytest.mark.xdist_group("litellm")  # a slow import: once is enough


class Answer(BaseModel):
    value: int


def reply(text, prompt=10):
    message = SimpleNamespace(content=text, tool_calls=None)
    usage = SimpleNamespace(prompt_tokens=prompt, completion_tokens=5)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


def error(kind, text="x"):
    return kind(message=text, llm_provider="gemini", model="m")


@pytest.fixture
def provider(monkeypatch):
    """Scripted provider replies; no real waiting."""
    script, models, sent = [], [], []

    async def completion(**kwargs):
        models.append(kwargs["model"])
        sent.append(kwargs)
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def no_pause(seconds):
        return None

    monkeypatch.setattr(litellm, "acompletion", completion)
    monkeypatch.setattr("core.llm.pause", no_pause)
    return SimpleNamespace(script=script, models=models, sent=sent)


MESSAGES = [{"role": "user", "content": "q"}]


async def test_invalid_json_is_repaired_once(settings, provider):
    provider.script += [reply("no json"), reply('```json\n{"value": 3}\n```')]
    budget = Budget(settings)
    client = LiteLLMClient(settings, budget)
    assert (await client.structured(MESSAGES, Answer)).value == 3
    assert budget.counters.requests == 2
    provider.script += [reply("no"), reply("no")]
    with pytest.raises(LLMError):
        await client.structured(MESSAGES, Answer)


async def test_overloaded_model_falls_back_to_the_other(settings, provider):
    provider.script += [error(litellm.ServiceUnavailableError)] * 4 + [reply('{"value": 1}')]
    budget = Budget(settings)
    await LiteLLMClient(settings, budget).structured(MESSAGES, Answer)
    assert provider.models == [settings.main_model] * 4 + [settings.fast_model]
    assert (budget.counters.fallbacks, budget.counters.requests) == (1, 5)


async def test_thinking_can_be_skipped(settings, provider):
    provider.script += [reply('{"value": 1}')] * 2
    client = LiteLLMClient(settings, Budget(settings))
    await client.structured(MESSAGES, Answer, think=False)
    await client.structured(MESSAGES, Answer)
    level = provider.sent[0]["extra_body"]["generationConfig"]["thinkingConfig"]
    assert level == {"thinkingLevel": "minimal"}
    assert "extra_body" not in provider.sent[1]
    assert "reasoning_effort" not in provider.sent[0]


async def test_minute_quota_waits_are_not_failures(settings, provider):
    settings.model_fallback = False
    text = '{"quotaId": "InputTokensPerModelPerMinute"} "retryDelay": "30s"'
    provider.script += [error(litellm.RateLimitError, text)] * 9
    provider.script += [error(litellm.ServiceUnavailableError)] * 15 + [reply('{"value": 1}')]
    client = LiteLLMClient(settings, Budget(settings))
    assert (await client.structured(MESSAGES, Answer)).value == 1


async def test_reasoning_is_dropped_after_a_timeout(settings, provider):
    provider.script += [error(litellm.Timeout), reply('{"value": 1}')]
    await LiteLLMClient(settings, Budget(settings)).structured(MESSAGES, Answer)
    assert "extra_body" not in provider.sent[0]
    assert "extra_body" in provider.sent[1]


async def test_daily_quota_stops_at_once(settings, provider):
    text = '{"quotaId": "GenerateRequestsPerDayPerProject", "quotaValue": "14400"}'
    provider.script += [error(litellm.RateLimitError, text)]
    with pytest.raises(QuotaError):
        await LiteLLMClient(settings, Budget(settings)).structured(MESSAGES, Answer)


async def test_resumed_run_does_not_pay_twice(settings, provider):
    provider.script += [reply('{"value": 1}')]
    for _ in range(2):
        budget = Budget(settings)
        client = LiteLLMClient(settings, budget, run_id="r1")
        assert (await client.structured(MESSAGES, Answer)).value == 1
    assert budget.counters.requests == 0
    provider.script += [reply('{"value": 2}')]
    other = LiteLLMClient(settings, budget, run_id="r2")
    assert (await other.structured(MESSAGES, Answer)).value == 2


async def test_token_budget_blocks_the_next_call(settings, provider):
    settings.token_budget = 100
    provider.script += [reply('{"value": 1}', prompt=200)]
    client = LiteLLMClient(settings, Budget(settings))
    await client.structured(MESSAGES, Answer)
    with pytest.raises(BudgetExceeded, match="token budget"):
        await client.structured(MESSAGES, Answer)


async def test_oversized_prompt_is_refused(settings, provider):
    with pytest.raises(LLMError, match="exceeds"):
        await LiteLLMClient(settings, Budget(settings)).structured(
            [{"role": "user", "content": "x" * 60_000}], Answer
        )


def test_budget_resumes_from_counters(settings):
    budget = Budget(settings, Counters(elapsed_s=100, searches=settings.max_searches))
    assert budget.snapshot().elapsed_s >= 100
    assert not budget.take_search()
    budget.add_usage(Usage(prompt_tokens=int(settings.token_budget * 0.7)))
    assert budget.reached(0.6)
    assert not budget.reached()


def test_tokens_per_minute(tmp_path):
    limiter = RateLimiter(tmp_path / "r.sqlite", tokens_per_minute=1000)
    delay, ticket = limiter.reserve("m", 900)
    assert delay == 0
    assert 55 < limiter.reserve("m", 200)[0] <= 61
    assert limiter.reserve("other", 200)[0] == 0
    limiter.settle(ticket, 300)
    assert limiter.reserve("m", 200)[0] == 0


def test_requests_per_minute(tmp_path):
    limiter = RateLimiter(tmp_path / "r.sqlite", per_minute=2)
    assert [limiter.reserve("m")[0] > 0 for _ in range(3)] == [False, False, True]


async def test_deadline_ignores_quota_waits():
    async def waits_for_quota():
        await pause(0.4)
        return "done"

    assert await with_deadline(waits_for_quota(), 0.2) == "done"
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        await with_deadline(asyncio.sleep(5), 0.1)
    assert time.monotonic() - start < 2


async def test_parallel_jobs_are_limited_and_finish_despite_an_error():
    running, peak, done = 0, 0, []

    async def job(i):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        if i == 1:
            raise ValueError("bad job")
        done.append(i)
        return i

    assert await in_parallel((job(i) for i in (5, 6, 7)), 2) == [5, 6, 7]
    assert peak == 2
    done.clear()
    with pytest.raises(ValueError, match="bad job"):
        await in_parallel((job(i) for i in range(4)), 2)
    assert done == [0, 2, 3]


def test_schema_keeps_a_field_named_title():
    schema = json.loads(compact_schema(Plan))
    assert "title" in schema["properties"]
    assert "title" not in schema["properties"]["scope"]


@pytest.mark.parametrize("name", [p.stem for p in PROMPT_DIR.glob("*.md")])
def test_prompt_files_are_valid(name):
    prompt = load_prompt(name)
    assert prompt.version
    assert prompt.system


def test_a_wrong_closing_bracket_is_corrected():
    text = '```json\n{"rows": [[{"t": "a } \\" ]"}}, [{"t": "b"}]], "n": 1}\n```'
    assert json.loads(extract_json(text)) == {"rows": [[{"t": 'a } " ]'}], [{"t": "b"}]], "n": 1}


@pytest.mark.parametrize("text", ['{"rows": [{"t": 1}', '{"a": 1}}', '{"a" 1}'])
def test_other_broken_json_stays_invalid(text):
    with pytest.raises(json.JSONDecodeError):
        json.loads(extract_json(text))
