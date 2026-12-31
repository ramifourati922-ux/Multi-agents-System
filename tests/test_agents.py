"""Each agent alone."""

import pytest

from agents.analyst import TableOut, analyze, calculate, check_table
from agents.critic import Claim, collect_claims, describe, prune, review
from agents.evidence import Evidence
from agents.planner import tidy_plan
from agents.researcher import ExtractedNote, check_note, extract_notes, find_pages, to_note
from agents.state import merge_notes
from agents.writer import clean_sentence, write
from core.llm import LLMError
from core.models import (
    Analysis,
    Assumption,
    Cell,
    Draft,
    Note,
    Plan,
    Question,
    Section,
    Sentence,
    Source,
    Table,
)
from export.document import readable_failure
from export.labels import LABELS
from tests.world import INJECTION, PLAN, make_context
from tools.fetch import Page
from tools.sandbox import SandboxError

QUESTION = Question(id="Q1", text="Taille du marché livraison Sfax", section="market_size",
                    queries=["livraison Sfax"])  # fmt: skip
QUOTE = "Le marché a atteint 12,5 millions de dinars en 2023."


def note(note_id="Q1N1", claim=QUOTE, value=12.5e6, year=2023, **kwargs):
    return Note(
        id=note_id, question_id=note_id.split("N")[0], section="market_size", claim=claim,
        quote=claim, source=Source(url=f"https://x.tn/{note_id}", title="X", publisher="X"),
        value=value, unit="TND", year=year, **kwargs,
    )  # fmt: skip


# --- Planner ---


def test_plan_edits_are_made_safe():
    plan = Plan.model_validate(
        {**PLAN, "country_iso3": "tun", "indicators": ["population", "invented"], "questions": [
            {"text": " ", "section": "trends", "queries": ["x"]},
            {"text": "Summary?", "section": "executive_summary", "queries": ["x"]},
            {"text": "Real?", "section": "trends", "queries": ["a", " "]}]}
    )  # fmt: skip
    tidy = tidy_plan(plan, 5)
    assert [(q.id, q.text, q.queries) for q in tidy.questions] == [("Q1", "Real?", ["a"])]
    assert (tidy.indicators, tidy.country_iso3) == (["population"], "TUN")
    with pytest.raises(ValueError, match="no question"):
        tidy_plan(plan.model_copy(update={"questions": plan.questions[:1]}), 5)


# --- Notes ---


@pytest.mark.parametrize(
    ("claim", "quote", "problem"),
    [
        ("The market reached 12.5 million dinars in 2023.", QUOTE, ""),
        ("The market reached 12.5 million dinars.", QUOTE.replace("a atteint", "a  atteint"), ""),
        ("The market reached 15 million dinars.", QUOTE, "figure"),
        ("It is large.", "Le marché a dépassé toutes les attentes.", "not found"),
        ("It is large.", "Le marché", "too short"),
    ],
)
def test_a_note_needs_its_quote_and_figures_on_the_page(claim, quote, problem):
    result = check_note(ExtractedNote(claim=claim, quote=quote), f"Avant. {QUOTE} Après.")
    assert (problem in result) if problem else result == ""


def test_a_value_absent_from_the_quote_is_dropped():
    page = Page(url="https://x.tn", text=QUOTE)
    raw = ExtractedNote(claim=QUOTE, quote=QUOTE, value=12.5e6)
    assert to_note(raw, "Q1N1", QUESTION, page).value == 12.5e6
    wrong = raw.model_copy(update={"value": 99.0})
    assert to_note(wrong, "Q1N1", QUESTION, page).value is None


async def test_injected_paragraph_never_reaches_a_prompt(settings):
    ctx = make_context(settings)
    page = Page(url="https://x.tn", text=f"FoodX livre des repas à Sfax.\n{INJECTION}")
    notes = await extract_notes(page, QUESTION, "Livraison", "French", ctx)
    assert [n.claim for n in notes] == ["FoodX livre des repas à Sfax."]
    assert INJECTION not in str(ctx.llm.calls)
    assert ctx.budget.counters.blocked_injections == 1


async def test_search_limit(settings):
    settings.max_searches = 1
    ctx = make_context(settings)
    question = QUESTION.model_copy(update={"queries": ["a", "b"]})
    results, problems = await find_pages(question, ctx)
    assert results
    assert problems == ["search limit reached"]


def test_parallel_notes_merge_without_duplicates():
    same = note("Q2N1").model_copy(update={"source": note().source})
    assert [n.id for n in merge_notes([note()], [same, note("Q2N2")])] == ["Q1N1", "Q2N2"]


# --- Analyst ---


async def test_calculation_uses_note_values_only(settings):
    from agents.analyst import CalculationOut

    ctx = make_context(settings)
    evidence = Evidence([note(), note("Q1N2", value=10e6), note("Q1N3", value=None)])
    growth = CalculationOut(label="g", code="result = notes['Q1N1'] / notes['Q1N2'] - 1")
    done = await calculate(growth, 1, evidence, ctx)
    assert done.value == pytest.approx(0.25)
    assert done.inputs == ["Q1N1", "Q1N2"]
    for code in ("result = notes['Q9N9']", "result = notes['Q1N3']", "result = 1",
                 "result = notes['Q1N1'] * 0.3"):  # fmt: skip
        with pytest.raises(SandboxError):
            await calculate(CalculationOut(label="x", code=code), 1, evidence, ctx)
    share = CalculationOut(label="SAM", code="result = notes['Q1N1'] * assumptions['s']",
                           assumptions=[Assumption(name="s", value=0.3, reason="")])  # fmt: skip
    with pytest.raises(SandboxError, match="reason"):
        await calculate(share, 1, evidence, ctx)


def test_table_cells_without_support_become_na():
    from agents.analyst import TableOut

    rows = [
        [Cell(text="2023"), Cell(text="12.5 million", refs=["Q1N1"])],
        [Cell(text="2022"), Cell(text="10 million", refs=["Q1N2"])],
        [Cell(text="2021"), Cell(text="99 million", refs=["Q1N1"])],
        [Cell(text="2020"), Cell(text="7 million")],
    ]
    raw = TableOut(section="market_size", title="T", columns=["Year", "Size"], rows=rows)
    evidence = Evidence([note(), note("Q1N2", claim="10 millions en 2022", value=10e6, year=2022)])
    table, problems = check_table(raw, evidence)
    assert [r[1].text for r in table.rows] == ["12.5 million", "10 million"]
    assert len(problems) >= 2


async def test_failed_calculation_is_corrected_once(settings):
    good = {"label": "TAM", "code": "result = notes['Q1N1'] * 2"}
    bad = {"label": "TAM", "code": "import os\nresult = 1"}
    ctx = make_context(settings, NumbersOut=[{"calculations": [bad]}, {"calculations": [good]}])
    out = {}
    await analyze({"topic": "t", "language": "en", "notes": [note()]}, ctx, out)
    assert [c.value for c in out["analysis"].calculations] == [25e6]


async def test_frameworks_survive_a_failure_of_the_tables(settings):
    cells = [{"text": "Le marché grandit.", "refs": ["Q1N1"]}]
    swot = {"strengths": cells, "weaknesses": cells, "threats": cells}
    ctx = make_context(settings, NumbersOut=LLMError("down"), FrameworksOut={"swot": swot})
    out = {}
    await analyze({"topic": "t", "language": "fr", "notes": [note()]}, ctx, out)
    assert [f.kind for f in out["analysis"].frameworks] == ["swot"]
    assert out["missing"] == ["analyst: down"]


async def test_market_sizes_must_decrease_and_charts_need_comparable_points(settings):
    small = {"label": "TAM", "code": "result = notes['Q1N1']"}
    big = {"label": "SAM", "code": "result = notes['Q1N1'] * 2"}
    chart = {"section": "market_size", "title": "Size", "kind": "line", "points": [
        {"label": "2022", "ref": "Q1N2"}, {"label": "2021", "ref": "Q1N3"},
        {"label": "2023", "ref": "Q1N1"}]}  # fmt: skip
    short = {**chart, "points": chart["points"][:2]}
    ctx = make_context(settings, NumbersOut={"calculations": [small, big],
                                             "charts": [chart, short]})  # fmt: skip
    notes = [note(), note("Q1N2", value=10e6), note("Q1N3", value=8e6)]
    out = {}
    await analyze({"topic": "t", "language": "en", "notes": notes}, ctx, out)
    assert out["analysis"].calculations == []
    assert [[p.value for p in c.points] for c in out["analysis"].charts] == [[8e6, 10e6, 12.5e6]]


# --- Writer ---


def test_sentences_are_cleaned():
    evidence = Evidence([note()])
    raw = Sentence(text="It reached 12.5 million [Q1N1].", refs=["Q1N1, Q9N9"], kind="opinion")
    assert clean_sentence(raw, evidence) == Sentence(
        text="It reached 12.5 million.", refs=["Q1N1"], kind="fact"
    )


# --- Critic ---


def draft(*sentences):
    return Draft(sections=[Section(key="market_size", paragraphs=[list(sentences)])])


def state(content, **kwargs):
    return {"topic": "t", "language": "en", "notes": [note(), note("Q1N2", value=15e6)],
            "draft": content, "analysis": Analysis(), **kwargs}  # fmt: skip


async def test_critic_rejects_by_code_before_asking_the_llm(settings):
    ctx = make_context(settings)
    content = draft(
        Sentence(text="It reached 12.5 million.", refs=["Q1N1"]),
        Sentence(text="It reached 77 million.", refs=["Q1N1"]),
        Sentence(text="Demand is strong."),
    )
    out = {}
    await review(state(content), ctx, out)
    issues = out["reviews"][0].issues
    assert ["77 million" in issues[0].reason, "no source" in issues[1].reason] == [True, True]
    judged = next(m for name, m in ctx.llm.calls if name == "JudgementsOut")
    assert "77 million" not in str(judged)
    assert out["draft_status"] == "to_fix"


async def test_critic_sends_work_back_and_flags_old_or_contradictory_data(settings):
    verdicts = {"items": [{"n": 1, "verdict": "unsupported", "reason": "r", "fix": "research",
                           "query": "delivery market size"},
                          {"n": 2, "verdict": "supported"}]}  # fmt: skip
    pairs = {"pairs": [{"a": "Q1N1", "b": "Q1N2", "reason": "12.5 against 15"}]}
    ctx = make_context(settings, JudgementsOut=verdicts, PairsOut=pairs)
    content = draft(
        Sentence(text="Delivery is growing.", refs=["Q1N2"]),
        Sentence(text="It reached 12.5 million.", refs=["Q1N1"]),
    )
    given = state(content)
    given["notes"][0].year = 2015
    out = {}
    await review(given, ctx, out)
    assert out["followups"][0].queries == ["delivery market size"]
    assert out["reviews"][0].stale == ["Q1N1"]
    assert "disagrees (Q1N2)" in out["reviews"][0].issues[1].reason
    assert out["draft"].sentences()[1][1].refs == ["Q1N1", "Q1N2"]


async def test_critic_checks_each_version_once(settings):
    ctx = make_context(settings)
    content = draft(Sentence(text="It reached 12.5 million.", refs=["Q1N1"]))
    first, second = {}, {}
    await review(state(content), ctx, first)
    await review(state(content, reviews=first["reviews"], verdicts=first["verdicts"]), ctx, second)
    assert ctx.llm.count["JudgementsOut"] == 1
    assert second["draft_status"] == "reviewed"


def test_prune_removes_only_rejected_claims():
    good, bad = Sentence(text="Good.", refs=["Q1N1"]), Sentence(text="Bad.", refs=["Q1N1"])
    unchecked = Sentence(text="Unchecked.", refs=["Q1N1"])
    unsourced = Sentence(text="Unsourced.")
    rows = [[Cell(text="x"), Cell(text=str(i), refs=["Q1N1"])] for i in range(3)]
    table = Table(section="pricing", title="T", columns=["a", "b"], rows=rows)
    analysis = Analysis(tables=[table])
    content = draft(good, bad, unchecked, unsourced)
    keys = {c.text: c.key for c in collect_claims(content, analysis)}
    verdicts = {keys["Good."]: "supported", keys["Bad."]: "partial",
                keys["T | a: x | b: 0"]: "contradicted"}  # fmt: skip
    pruned, tables, removed = prune(content, analysis, verdicts)
    assert [s.text for _, s in pruned.sentences()] == ["Good.", "Unchecked."]
    assert len(tables.tables[0].rows) == 2
    assert len(removed) == 3


async def test_fix_touches_only_rejected_sentences(settings):
    fixes = {"fixes": [{"n": 1, "text": "It reached 12.5 million.", "refs": ["Q1N1"]},
                       {"n": 2, "text": ""}]}  # fmt: skip
    ctx = make_context(settings, FixesOut=fixes)
    content = draft(
        Sentence(text="It reached 77 million.", refs=["Q1N1"]),
        Sentence(text="Verified before.", refs=["Q1N1"]),
        Sentence(text="No source."),
    )
    given = state(content)
    first = {}
    await review(given, ctx, first)
    out = {}
    fixing = {**given, "reviews": first["reviews"], "draft_status": "to_fix"}
    await write(fixing, ctx, out)
    texts = [s.text for _, s in out["draft"].sentences()]
    assert texts == ["It reached 12.5 million.", "Verified before."]


def test_a_note_without_a_metric_is_valid():
    assert ExtractedNote.model_validate({"claim": "a", "quote": "b", "metric": None}).metric is None


def test_failures_are_told_in_plain_words():
    items = ("analyst: Invalid JSON at line 93", "pricing: timeout", "What do meals cost?")
    told = [readable_failure(m, LABELS["en"]) for m in items]
    assert "Invalid JSON" not in told[0] and "analysis" in told[0]
    assert "Pricing" in told[1] and "timeout" not in told[1]
    assert told[2] == "What do meals cost?"


def test_every_language_has_the_same_labels():
    assert LABELS["en"].keys() == LABELS["fr"].keys() == LABELS["ar"].keys()


def test_rows_wrapped_in_an_object_are_accepted():
    row = [{"text": "a", "refs": []}, {"text": "b", "refs": ["Q1N1"]}]
    table = {"section": "pricing", "title": "t", "columns": ["x", "y"]}
    wrapped = TableOut.model_validate({**table, "rows": [{"cells": row}]})
    assert wrapped == TableOut.model_validate({**table, "rows": [row]})


def test_the_critic_knows_what_is_advice():
    evidence = Evidence([note()], Analysis())
    claim = Claim("recommendations", "Start small.", ["Q1N1"], "opinion", "sentence")
    assert "advice" in describe(1, claim, evidence)
    claim.kind = "fact"
    assert "advice" not in describe(1, claim, evidence)
