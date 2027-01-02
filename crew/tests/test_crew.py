"""The CrewAI version, offline: the same recorded web and scripted LLM as the main tests."""

import json
import os
import re

os.environ["OTEL_SDK_DISABLED"] = "true"
os.environ["CREWAI_TRACING_ENABLED"] = "false"

import pytest

from agents.charts import draw
from core.llm import LLMError, ToolCall
from core.models import Chart, ChartPoint
from crew.pipeline import run
from settings import Settings
from tests.world import INJECTION, PAGES, make_context

URL = next(iter(PAGES))
QUOTE = PAGES[URL][0]


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None, gemini_api_key=None, tavily_api_key=None, rag_api_url="",
        cache_dir=tmp_path / "cache", data_dir=tmp_path / "data", domain_delay_s=0,
    )  # fmt: skip


def scripted(settings, **replies):
    """A researcher that searches, reads one page, then reports one good and one invented fact."""

    def findings(messages):
        text = json.dumps(messages, ensure_ascii=False)
        page = re.search(r"Page (P\w+):", text)[1]
        good = {"page": page, "claim": QUOTE, "quote": QUOTE, "section": "market_size"}
        return {"findings": [good, {**good, "quote": "This sentence is not on the page at all."}]}

    ctx = make_context(settings, **{"Findings": findings, **replies})
    ctx.llm.settings = settings
    ctx.llm.tool_messages = []

    async def with_tools(messages, tools):
        ctx.llm.tool_messages.append(messages)
        done = sum(m["role"] == "tool" for m in messages)
        steps = [
            ToolCall(id="1", name="search_web", arguments={"query": "livraison Sfax"}),
            ToolCall(id="2", name="read_page", arguments={"url": URL, "question": "marché Sfax"}),
        ]
        return ("", [steps[done]]) if done < len(steps) else ("I have the facts.", [])

    ctx.llm.with_tools = with_tools
    return ctx


async def test_the_crew_writes_a_sourced_report(settings):
    ctx = scripted(settings)
    result = await run(ctx, "La livraison de repas à Sfax", "fr")
    cited = [s for _, s in result.draft.sentences() if s.refs]
    assert cited
    assert all(r in result.pages for s in cited for r in s.refs)
    assert result.pages[cited[0].refs[0]]["url"] == URL
    assert ctx.budget.counters.rejected_notes == 2  # the invented quote, once per question
    assert ctx.llm.count["JudgementsOut"] >= 1
    assert INJECTION not in json.dumps(ctx.llm.tool_messages, ensure_ascii=False)


async def test_a_rejected_sentence_is_corrected_then_checked_again(settings):
    rounds = []

    def judge(messages):
        rounds.append(1)
        numbers = re.findall(r"^(\d+)\. ", messages[-1]["content"], re.MULTILINE)
        verdict = "unsupported" if len(rounds) == 1 else "supported"
        return {"items": [{"n": int(n), "verdict": verdict} for n in numbers]}

    fixed = {"fixes": [{"n": n, "text": "Le marché progresse.", "refs": ["Q1N1"], "kind": "fact"}
                       for n in range(1, 7)]}  # fmt: skip
    ctx = scripted(settings, JudgementsOut=judge, FixesOut=fixed)
    result = await run(ctx, "La livraison de repas à Sfax", "fr")
    assert result.turns == 2
    assert "Le marché progresse." in [s.text for _, s in result.draft.sentences()]


async def test_quotes_from_unread_pages_are_sent_back_once(settings):
    asked = []

    def findings(messages):
        asked.append(json.dumps(messages, ensure_ascii=False))
        good = {"page": URL, "claim": QUOTE, "quote": QUOTE, "section": "market_size"}
        retry = "None of these quotes" in asked[-1]
        return {"findings": [good if retry else {**good, "page": "https://unread.example"}]}

    ctx = scripted(settings, Findings=findings)
    result = await run(ctx, "La livraison de repas à Sfax", "fr")
    assert len(asked) == 4  # two questions, each sent back once
    assert any(s.refs for _, s in result.draft.sentences())


async def test_a_failed_research_does_not_stop_the_crew(settings):
    ctx = scripted(settings, Findings=LLMError("down"))
    result = await run(ctx, "La livraison de repas à Sfax", "fr")
    assert result.draft.sections


async def test_the_token_limit_stops_the_crew(settings):
    settings.token_budget = 500
    ctx = scripted(settings)
    result = await run(ctx, "La livraison de repas à Sfax", "fr")
    assert "token budget" in result.stopped
    assert ctx.budget.counters.tokens <= 700


def test_charts_can_be_drawn_in_this_environment(tmp_path):
    """The analyst is shared: this environment needs its libraries too."""
    points = [ChartPoint(label=str(y), ref="N1", value=v) for y, v in ((2024, 1), (2025, 2))]
    draw(Chart(section="market_size", title="Sales", points=points), tmp_path / "chart.png")
    assert (tmp_path / "chart.png").stat().st_size > 0
