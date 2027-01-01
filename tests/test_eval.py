"""The evaluation, offline."""

import csv
import json

import pytest

from core.llm import ToolCall
from core.models import SECTION_ORDER, Counters, Draft, Section, Sentence
from eval import manual, run
from eval.metrics import Claim, Topic, claim_text, passages, score_draft, window
from eval.report import START, STOP, metric_rows, update_readme, write_report
from eval.run import Evaluation, load_topics
from eval.single_agent import SingleAgent, shorten
from tests.world import FakeLLM, make_context

TOPIC = Topic(id="t", topic="Livraison Sfax", language="fr",
              sections=["market_size", "pricing"], facts=["a", "b"])  # fmt: skip


def verdicts(*values):
    return {"items": [{"n": i, "verdict": v} for i, v in enumerate(values, 1)]}


JUDGE = {
    "Verdicts": verdicts("supported", "partial", "unsupported", "supported"),
    "Factual": {"items": [{"n": 1, "factual": True}, {"n": 2, "factual": False}]},
    "Found": {"items": [{"n": 1, "found": True}]},
}


def test_topics_are_complete():
    topics = load_topics()
    assert len(topics) == 10
    assert len({t.id for t in topics}) == 10
    assert {t.language for t in topics} == {"fr", "en"}
    assert all(len(t.facts) >= 4 and set(t.sections) <= set(SECTION_ORDER) for t in topics)


async def test_scores(settings):
    cited = [Sentence(text=f"c{i}", refs=["Q1N1"]) for i in range(4)]
    others = [Sentence(text="uncited fact"), Sentence(text="advice", kind="opinion")]
    draft = Draft(sections=[Section(key="market_size", paragraphs=[[*cited, *others]])])
    claims = [Claim(text=s.text, evidence="e", urls=["u"]) for s in cited]
    score = await score_draft(TOPIC, draft, claims, make_context(settings, **JUDGE).llm)
    assert score.precision == 0.5
    assert score.coverage == 0.8
    assert score.hallucinations == 2  # one unsupported and one without a citation
    assert (score.section_coverage, score.fact_coverage) == (0.5, 0.5)


def test_window_shows_the_quote_in_context():
    page = "a" * 2000 + "The quote." + "b" * 2000
    assert len(window(page, "The quote.")) == 1410
    assert window("other page", "The quote.") == "The quote."
    assert "before" in window("before: The\n  quote. after", "The quote.")  # text of a PDF


def test_the_judge_sees_a_short_page_whole_and_every_quote_of_a_long_one():
    page = "First call: 6 TND." + "." * 2000 + "Second call: 4 TND."
    assert passages(page, ["First call"], 7000) == page
    text = passages(page + "x" * 9000, ["First call", "Second call"], 3000)
    assert "6 TND" in text and "4 TND" in text and len(text) < 3100
    assert passages("", ["A quote"], 7000) == "A quote"


def test_advice_is_presented_as_advice_to_the_judge():
    assert claim_text(Sentence(text="a")) == "a"
    assert "advice" in claim_text(Sentence(text="a", kind="opinion"))


async def test_single_agent_uses_the_same_tools(settings):
    ctx = make_context(settings)
    url = "https://www.ins.tn/livraison"
    turns = [
        [ToolCall(id="1", name="search_web", arguments={"query": "livraison"})],
        [ToolCall(id="2", name="read_page",
                  arguments={"url": url, "question": "marché livraison"})],
        [ToolCall(id="3", name="delete_files", arguments={}),
         ToolCall(id="4", name="run_python", arguments={"code": "import os"})],
        [],
    ]  # fmt: skip

    async def with_tools(messages, tools):
        seen.append(messages)
        return "", turns.pop(0)

    seen = []
    ctx.llm.with_tools = with_tools
    fact = {"text": "12,5 millions", "refs": ["P1", "P9"]}
    ctx.llm.replies["ReportOut"] = {"sections": [{"key": "market_size", "paragraphs": [[fact]]}]}
    result = await SingleAgent(ctx).run("t", "fr")
    assert result.draft.sentences()[0][1].refs == ["P1"]
    assert "12,5 millions" in result.pages["P1"]["text"]
    replies = [m["content"] for m in seen[-1] if m["role"] == "tool"]
    assert "unknown tool" in replies[2]
    assert "not allowed" in replies[3]
    assert json.loads(seen[-1][2]["tool_calls"][0]["function"]["arguments"]) == {
        "query": "livraison"
    }


async def test_single_agent_is_reminded_to_read_before_it_concludes(settings):
    ctx, seen = make_context(settings), []

    async def with_tools(messages, tools):
        seen.append(messages)
        return "A report from memory", []

    ctx.llm.with_tools = with_tools
    result = await SingleAgent(ctx).run("t", "fr")
    assert len(seen) == 3  # two reminders, then the agent is taken at its word
    assert "read_page" in seen[-1][-1]["content"]
    assert result.draft.sections == []


def test_an_empty_report_has_no_hallucination_score():
    score = {"precision": None, "coverage": None, "hallucinations": 0.0, "cited": 0,
             "sentences": 0, "section_coverage": 0.0, "fact_coverage": 0.0}  # fmt: skip
    record = {"variant": "single", "score": score, "counters": Counters().model_dump()}
    assert dict(metric_rows({"single": [record]}))["Hallucinated claims per report"] == ["n/a"]


def test_old_tool_results_are_shortened_first():
    messages = [{"role": "user", "content": "q"}] + [
        {"role": "tool", "content": "x" * 20_000} for _ in range(2)
    ]
    short = shorten(messages)
    assert [len(m["content"]) < 1000 for m in short] == [True, True, False]
    assert len(messages[1]["content"]) == 20_000


async def test_evaluation_resumes_and_reports(settings, monkeypatch, tmp_path):
    monkeypatch.setattr(run, "printing_context", lambda s, r, budget: make_context(s, budget))
    judges = []

    def judge(settings, budget, run_id):
        judges.append(run_id)
        return FakeLLM(budget, **JUDGE)

    monkeypatch.setattr(run, "LiteLLMClient", judge)
    first = await Evaluation(settings).record(TOPIC, "full")
    draft = await Evaluation(settings).record(TOPIC, "no_critic")
    assert first["score"]["cited"] > 0
    assert draft["counters"]["requests"] < first["counters"]["requests"]
    evaluation = Evaluation(settings)
    assert await evaluation.record(TOPIC, "full") == first
    assert len(judges) == 2
    assert len(evaluation.runner.store.all()) == 1  # both variants share one run
    monkeypatch.setattr("eval.report.ROOT", tmp_path)
    text = write_report([first, draft], evaluation.config, tmp_path).read_text("utf-8")
    assert "| Team with critic | Team, no critic |" in text


async def test_crewai_result_is_scored_like_the_baseline(settings, monkeypatch):
    monkeypatch.setattr(run, "LiteLLMClient", lambda s, budget, run_id: FakeLLM(budget, **JUDGE))
    evaluation = Evaluation(settings)
    draft = Draft(sections=[Section(key="pricing", paragraphs=[[Sentence(text="a", refs=["P1"])]])])
    result = {"draft": draft.model_dump(), "pages": {"P1": {"url": "u", "text": "a"}}, "turns": 1}
    evaluation._save("t.crewai", {"result": result, "counters": Counters().model_dump()})
    record = await evaluation.record(TOPIC, "crewai")
    assert record["variant"] == "crewai"
    assert record["score"]["cited"] == 1


def test_readme_table_is_replaced(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text(f"a\n{START}\nold\n{STOP}\nb", "utf-8")
    assert update_readme(readme, "new")
    text = readme.read_text("utf-8")
    assert "new" in text
    assert "old" not in text
    assert text.endswith("b")


def test_manual_check(tmp_path):
    rows = [{"claim": f"c{i}", "verdict": "supported" if i % 4 else "partial", "evidence": "e",
             "url": "u"} for i in range(40)]  # fmt: skip
    records = [{"topic": "t", "variant": "full", "score": {"verdicts": rows}}]
    assert manual.write_sample(records, tmp_path) == 0
    assert manual.write_sample(records, tmp_path) == 1  # never overwrites a filled sheet
    assert manual.score(tmp_path, tmp_path) == 1
    path = tmp_path / "sample.csv"
    lines = list(csv.reader(path.open(encoding="utf-8-sig", newline="")))
    assert "verdict" not in lines[0]
    judge = json.loads((tmp_path / "judge.json").read_text())
    assert list(judge.values()).count("partial") == 10
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        csv.writer(file).writerows([lines[0], *([*r[:4], judge[r[0]]] for r in lines[1:])])
    assert manual.score(tmp_path, tmp_path) == 0
    assert json.loads((tmp_path / "manual.json").read_text())["kappa"] == pytest.approx(1)
