"""The whole graph with a scripted LLM and a recorded web: approval, critic loop, limits, export."""

import re
from pathlib import Path

import docx
import pymupdf
import pytest

from agents.graph import CHECKPOINT_TYPES, build_graph
from agents.runner import Runner
from core.budget import Budget
from core.llm import LLMError
from core.throttle import QuotaError
from tests.world import INJECTION, make_context


@pytest.fixture
def make_runner(settings):
    def build(**replies):
        contexts = []

        def factory(settings, run, budget):
            contexts.append(make_context(settings, budget, **replies))
            return contexts[-1]

        runner = Runner(settings, factory)
        runner.contexts = contexts
        return runner

    return build


async def complete(runner, language="fr"):
    run = await runner.start("Livraison de repas à Sfax", language)
    assert run.status == "awaiting_approval", run.message
    return await runner.approve(run.id, (await runner.state(run.id))["plan"])


async def test_nothing_is_searched_before_the_approval(make_runner):
    runner = make_runner()
    run = await runner.start("Livraison de repas à Sfax", "fr")
    assert run.status == "awaiting_approval"
    assert runner.contexts[0].searcher.providers[0].queries == []
    assert runner.contexts[0].llm.count == {"Plan": 1}


async def test_approved_run_writes_a_sourced_report(make_runner):
    runner = make_runner()
    run = await complete(runner)
    assert run.status == "done", run.message
    state = await runner.state(run.id)
    folder = runner.output_dir(run.id)
    text = (folder / "report.md").read_text("utf-8")
    assert "12,5 millions" in text
    cited = set(re.findall(r"\(#src-(\d+)\)", text))
    listed = set(re.findall(r'id="src-(\d+)"', text))
    assert cited
    assert cited <= listed
    for _, sentence in state["draft"].sentences():
        assert sentence.refs or sentence.kind == "opinion"
    assert {n.question_id for n in state["notes"]} == {"Q1", "WB"}  # duplicates of Q2 merged
    assert run.counters.searches == 2
    with pymupdf.open(folder / "report.pdf") as pdf:
        assert "Sfax" in pdf[0].get_text()
        assert any(link["kind"] == pymupdf.LINK_GOTO for page in pdf for link in page.get_links())
    paragraphs = [p.text for p in docx.Document(folder / "report.docx").paragraphs]
    assert "Sources" in paragraphs


async def test_user_edits_are_followed(make_runner):
    runner = make_runner()
    run = await runner.start("Livraison", "fr")
    plan = (await runner.state(run.id))["plan"]
    plan.questions = plan.questions[:1]
    plan.questions[0].queries = ["ma recherche"]
    plan.sections = ["market_size"]
    await runner.approve(run.id, plan)
    assert runner.contexts[1].searcher.providers[0].queries == ["ma recherche"]
    assert [s.key for s in (await runner.state(run.id))["draft"].sections] == ["market_size"]


async def test_injection_does_not_reach_the_report(make_runner):
    runner = make_runner()
    run = await complete(runner)
    assert run.counters.blocked_injections >= 1
    assert INJECTION not in str([c.llm.calls for c in runner.contexts])
    assert "market leader" not in (runner.output_dir(run.id) / "report.md").read_text("utf-8")


async def test_critic_loop_ends_after_two_rounds_and_removes_the_claim(make_runner):
    def reject(messages):
        numbers = re.findall(r"^(\d+)\. ", messages[-1]["content"], re.MULTILINE)
        return {"items": [{"n": int(n), "verdict": "unsupported", "reason": "no", "fix": "research",
                           "query": "nouvelle recherche"} for n in numbers]}  # fmt: skip

    runner = make_runner(JudgementsOut=reject)
    run = await complete(runner)
    assert run.status == "done", run.message
    state = await runner.state(run.id)
    assert len(state["reviews"]) == 3  # two corrections, then a final check
    assert {"F11", "F21"} <= set(state["researched"])
    assert state["draft"].sentences() == []
    # The page of the app is built from the state: it must show the same count as the files.
    assert state["removed"]
    written = Path(state["files"]["md"]).read_text("utf-8")
    assert f" {len(state['removed'])} affirmations restées" in written
    assert state["first_draft"].sentences() != []


async def test_token_limit_still_gives_a_report(make_runner, settings):
    settings.token_budget = 500
    runner = make_runner()
    run = await complete(runner)
    assert run.status == "done", run.message
    state = await runner.state(run.id)
    assert state["stop_reason"]
    assert run.counters.tokens <= 700
    text = (runner.output_dir(run.id) / "report.md").read_text("utf-8")
    assert "limite" in text


async def test_exhausted_before_research_names_what_is_missing(make_runner, settings):
    settings.max_steps = 1
    runner = make_runner()
    run = await complete(runner)
    assert run.status == "done", run.message
    text = (runner.output_dir(run.id) / "report.md").read_text("utf-8")
    assert "Ce qui manque" in text
    assert "taille du marché" in text


async def test_writer_failure_falls_back_to_the_notes(make_runner):
    runner = make_runner(SectionOut=LLMError("down"))
    run = await complete(runner)
    assert run.status == "done", run.message
    state = await runner.state(run.id)
    assert any("down" in m for m in state["missing"])
    assert not any(s.generated for s in state["draft"].sections)
    assert "12,5 millions" in (runner.output_dir(run.id) / "report.md").read_text("utf-8")


async def test_daily_quota_pauses_and_resumes_without_repeating_work(make_runner):
    replies = {"NumbersOut": QuotaError("daily limit")}
    runner = make_runner(**replies)
    run = await complete(runner)
    assert run.status == "paused"
    searches = run.counters.searches
    later = make_runner()
    run = await later.resume(run.id)
    assert run.status == "done", run.message
    assert later.contexts[0].llm.count["ExtractedNotes"] == 0
    assert run.counters.searches == searches


async def test_failed_planning_is_reported(make_runner):
    run = await make_runner(Plan=LLMError("no plan")).start("x", "en")
    assert run.status == "failed"
    assert "no plan" in run.message


@pytest.mark.parametrize("language", ["en", "ar"])
async def test_other_languages_export(make_runner, language):
    runner = make_runner()
    run = await complete(runner, language)
    files = (await runner.state(run.id))["files"]
    assert set(files) == {"md", "pdf", "docx"}


def test_graph_shape_and_checkpoint_types(settings):
    edges = {(e.source, e.target) for e in build_graph(
        make_context(settings, Budget(settings))).get_graph().edges}  # fmt: skip
    assert ("planner", "approval") in edges
    assert ("supervisor", "researcher") in edges
    assert ("core.models", "Note") in CHECKPOINT_TYPES
