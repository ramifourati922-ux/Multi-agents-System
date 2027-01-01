"""CLI: python -m eval.run [--limit 1] [--topics ID ...] [--variants full no_critic single]

Every finished step is on disk. A run stopped by the daily quota, an error or Ctrl+C continues
where it left off when the same command is run again.
"""

import argparse
import asyncio
import ctypes
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from agents.cli import printing_context
from agents.evidence import Evidence
from agents.runner import Runner
from agents.state import State
from core.budget import Budget, BudgetExceeded
from core.llm import LiteLLMClient, LLMError
from core.models import Analysis, Counters, Draft
from core.prompts import prompt_versions
from core.store import Run
from core.throttle import QuotaError
from eval.metrics import EVIDENCE_CHARS, Claim, Topic, claim_text, passages, score_draft
from eval.report import write_report
from eval.single_agent import SingleAgent, SingleAgentResult
from settings import ROOT, Settings, get_settings
from tools.cache import DiskCache

VARIANTS = ("full", "no_critic", "single")
OPTIONAL = ("crewai",)  # needs the separate environment of crew/
TOPICS = ROOT / "eval" / "topics.yaml"
RESULTS = ROOT / "eval" / "results"


class StoppedError(RuntimeError):
    """The run cannot go on now. Progress is saved."""


def load_topics(path: Path = TOPICS) -> list[Topic]:
    return [Topic(**t) for t in yaml.safe_load(path.read_text("utf-8"))]


def run_config(settings: Settings) -> dict[str, Any]:
    """Everything that changes the results. Its hash separates incompatible partial runs."""
    names = (
        "main_model fast_model llm_temperature max_questions pages_per_question page_chars "
        "search_results max_critic_rounds max_searches token_budget total_timeout_s "
        "stale_after_years"
    ).split()
    values = {n: getattr(settings, n) for n in names}
    return {**values, "tavily": bool(settings.tavily_api_key), "prompts": prompt_versions()}


def claims_from_state(state: State, draft: Draft, pages: DiskCache) -> list[Claim]:
    """The judge reads the cited pages, not the notes of the agents."""
    evidence = Evidence(state.get("notes", []), state.get("analysis") or Analysis())
    claims = []
    for _, sentence in draft.sentences():
        if not sentence.refs:
            continue
        parts: list[str] = []
        quotes: dict[str, list[str]] = {}  # by page
        sources = {}
        for ref in sentence.refs:
            if ref in evidence.calculations:
                parts.append(evidence.calculation_line(evidence.calculations[ref]))
        for note in evidence.root_notes(sentence.refs):
            quotes.setdefault(note.source.url, []).append(note.quote)
            sources[note.source.url] = note.source
        room = EVIDENCE_CHARS - sum(map(len, parts))
        for url, found in quotes.items():
            s = sources[url]
            about = f"[{s.publisher}, {s.title}, {s.date or ''}]"
            page = (pages.get(url) or {}).get("text", "")
            limit = max(0, room // len(quotes) - len(about) - 10)
            parts.append(f"{about}\n{passages(page, found, limit)}")
        text = "\n---\n".join(parts)
        claims.append(Claim(text=claim_text(sentence), evidence=text, urls=list(quotes)))
    return claims


def claims_from_pages(result: SingleAgentResult) -> list[Claim]:
    claims = []
    for _, sentence in result.draft.sentences():
        pages = [result.pages[r] for r in sentence.refs if r in result.pages]
        if pages:
            share = EVIDENCE_CHARS // len(pages)
            text = "\n---\n".join(p["text"][:share] for p in pages)
            urls = [p["url"] for p in pages]
            claims.append(Claim(text=claim_text(sentence), evidence=text, urls=urls))
    return claims


class Evaluation:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.config = run_config(settings)
        digest = hashlib.sha256(json.dumps(self.config, sort_keys=True).encode()).hexdigest()[:10]
        self.digest = digest
        self.folder = settings.data_dir / "eval" / digest
        self.folder.mkdir(parents=True, exist_ok=True)
        self.runner = Runner(settings, printing_context)
        self.pages = DiskCache(settings.cache_dir / "pages")

    def _load(self, name: str) -> Any:
        path = self.folder / f"{name}.json"
        return json.loads(path.read_text("utf-8")) if path.exists() else None

    def _save(self, name: str, value: Any) -> None:
        path = self.folder / f"{name}.json"
        path.write_text(json.dumps(value, ensure_ascii=False, indent=1), "utf-8")

    async def team(self, topic: Topic) -> State:
        """Run the team, or continue the run already started for this topic."""
        saved = self._load(f"{topic.id}.run")
        run: Run | None = self.runner.store.get(saved["id"]) if saved else None
        if run is None:
            run = self.runner.create(topic.topic, topic.language)  # type: ignore[arg-type]
            self._save(f"{topic.id}.run", {"id": run.id})
        if run.status != "done":
            if run.status != "awaiting_approval":
                run = await self.runner.resume(run.id)
            if run.status == "awaiting_approval":
                plan = (await self.runner.state(run.id))["plan"]
                run = await self.runner.approve(run.id, plan)
            if run.status != "done":
                raise StoppedError(f"{topic.id}: {run.status}: {run.message}")
        return await self.runner.state(run.id)

    async def single(self, topic: Topic) -> tuple[SingleAgentResult, Counters]:
        saved = self._load(f"{topic.id}.single")
        if saved:
            return SingleAgentResult(**saved["result"]), Counters(**saved["counters"])
        run = Run(id=f"single-{self.digest}-{topic.id}", topic=topic.topic,
                  language=topic.language, status="running", created=0, updated=0)  # type: ignore[arg-type]  # fmt: skip
        budget = Budget(self.settings)
        agent = SingleAgent(printing_context(self.settings, run, budget))
        result = await agent.run(topic.topic, topic.language)  # type: ignore[arg-type]
        counters = budget.snapshot()
        self._save(f"{topic.id}.single",
                   {"result": result.model_dump(), "counters": counters.model_dump()})  # fmt: skip
        return result, counters

    async def crew(self, topic: Topic) -> tuple[SingleAgentResult, Counters]:
        """Run the CrewAI version in its own environment, whose dependencies are separate."""
        name = f"{topic.id}.crewai"
        if not (self.folder / f"{name}.json").exists():
            folder = ROOT / "crew" / ".venv"
            python = next((p for p in (folder / "Scripts/python.exe", folder / "bin/python")
                           if p.exists()), None)  # fmt: skip
            if python is None:
                raise StoppedError("Install the CrewAI version first: uv sync --project crew")
            process = await asyncio.create_subprocess_exec(
                str(python), "-u", "-m", "crew.main", topic.topic, "--lang", topic.language,
                "--id", f"crewai-{self.digest}-{topic.id}",
                "--out", str(self.folder / f"{name}.json"), cwd=ROOT,
            )  # fmt: skip
            if await process.wait():
                raise StoppedError(f"{topic.id}: the CrewAI run failed")
        saved = self._load(name)
        return SingleAgentResult(**saved["result"]), Counters(**saved["counters"])

    async def record(self, topic: Topic, variant: str) -> dict[str, Any]:
        """Answer and score one topic with one variant."""
        name = f"{topic.id}.{variant}.score"
        if saved := self._load(name):
            return dict(saved)
        if variant in ("single", "crewai"):
            result, counters = await (self.crew if variant == "crewai" else self.single)(topic)
            draft, claims = result.draft, claims_from_pages(result)
        else:
            state = await self.team(topic)
            full = variant == "full"
            draft = state["draft"] if full else state["first_draft"]
            counters = state["counters"] if full else state["first_counters"]
            claims = claims_from_state(state, draft, self.pages)
        # The judge has its own budget: it is not part of the cost of a report.
        roomy = self.settings.model_copy(update={"token_budget": 10**9, "total_timeout_s": 10**9})
        budget = Budget(roomy)
        judge = LiteLLMClient(roomy, budget, f"judge-{self.digest}-{topic.id}-{variant}")
        score = await score_draft(topic, draft, claims, judge)
        record = {
            "topic": topic.id, "language": topic.language, "variant": variant,
            "score": score.model_dump(), "counters": counters.model_dump(),
            "judge": budget.snapshot().model_dump(),
        }  # fmt: skip
        self._save(name, record)
        return record


def keep_awake() -> None:
    """Ask Windows not to sleep while this process runs. No setting changes, and it ends with it."""
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x1)  # continuous | system


async def main_async(args: argparse.Namespace) -> int:
    settings = get_settings()
    topics = [t for t in load_topics() if not args.topics or t.id in args.topics][: args.limit]
    evaluation = Evaluation(settings)
    code = 0
    for topic in topics:
        for variant in args.variants:
            try:
                record = await evaluation.record(topic, variant)
            except (StoppedError, QuotaError, LLMError, BudgetExceeded) as exc:
                print(f"{exc}\nProgress is saved. Run the same command again to continue.")
                code = 2
                break
            c = Counters(**record["counters"])
            s = record["score"]
            print(
                f"== {topic.id} {variant}: precision {s['precision']}, coverage {s['coverage']}, "
                f"hallucinations {s['hallucinations']:.1f}, {c.requests} requests, {c.tokens} "
                f"tokens, {c.elapsed_s:.0f} s; judge {record['judge']['requests']} requests, "
                f"{record['judge']['prompt_tokens'] + record['judge']['completion_tokens']} tokens",
                flush=True,
            )
        if code:
            break
    paths = sorted(evaluation.folder.glob("*.score.json"))
    records = [json.loads(p.read_text("utf-8")) for p in paths]
    if records:
        print(f"Report: {write_report(records, evaluation.config, RESULTS)}")
    return code


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser(description="Evaluate the agents")
    parser.add_argument("--limit", type=int, help="Only the first topics")
    parser.add_argument("--topics", nargs="*", default=[])
    parser.add_argument(
        "--variants", nargs="+", choices=VARIANTS + OPTIONAL, default=list(VARIANTS)
    )
    args = parser.parse_args()
    keep_awake()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
