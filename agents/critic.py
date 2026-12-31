"""Critic: checks each claim against its cited evidence. Figures by code, meaning by the LLM."""

import hashlib
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from agents.evidence import Evidence
from agents.state import LANGUAGE_NAMES, Context, State
from core.budget import BudgetExceeded
from core.llm import LLMError
from core.models import (
    Analysis,
    Draft,
    Issue,
    Note,
    Question,
    Review,
    SectionKey,
    Sentence,
    Verdict,
)
from core.numbers import unsupported_numbers
from core.prompts import load_prompt
from core.throttle import in_parallel

BATCH = 8
MAX_FOLLOWUPS = 3
REFS_SHOWN = 6
KEEP: tuple[Verdict, ...] = ("supported",)


class Judgement(BaseModel):
    n: int
    verdict: Verdict
    reason: str = ""
    fix: str = "rewrite"
    query: str = ""


class JudgementsOut(BaseModel):
    items: list[Judgement] = Field(default_factory=list)


class Pair(BaseModel):
    a: str
    b: str
    reason: str


class PairsOut(BaseModel):
    pairs: list[Pair] = Field(default_factory=list)


@dataclass
class Claim:
    """Anything in the report that can be wrong: a sentence, a table row, a framework cell."""

    section: SectionKey
    text: str
    refs: list[str]
    kind: str
    origin: str  # "sentence", "row" or "cell"

    @property
    def key(self) -> str:
        """Changes when the text or the references change, so each version is checked once."""
        return claim_key(self.text, self.refs)


def claim_key(text: str, refs: list[str]) -> str:
    return hashlib.sha256(f"{text}|{','.join(refs)}".encode()).hexdigest()[:16]


def row_claim(section: SectionKey, title: str, columns: list[str], row: list[Any]) -> Claim:
    cells = [f"{c}: {x.text}" for c, x in zip(columns, row, strict=False) if x.text != "n/a"]
    refs = list(dict.fromkeys(r for x in row for r in x.refs))
    return Claim(section, f"{title} | {' | '.join(cells)}", refs, "fact", "row")


def collect_claims(draft: Draft, analysis: Analysis) -> list[Claim]:
    claims = [Claim(key, s.text, s.refs, s.kind, "sentence") for key, s in draft.sentences()]
    for table in analysis.tables:
        claims += [row_claim(table.section, table.title, table.columns, r) for r in table.rows]
    for framework in analysis.frameworks:
        for box, cells in framework.boxes.items():
            claims += [
                Claim("opportunities_risks", f"{box}: {c.text}", c.refs, "fact", "cell")
                for c in cells
            ]
    return claims


def check_by_code(claim: Claim, evidence: Evidence) -> str:
    if claim.kind == "fact" and not claim.refs:
        return "This fact has no source"
    missing = unsupported_numbers(
        claim.text, evidence.text(claim.refs), evidence.values(claim.refs)
    )
    if missing and claim.origin == "sentence":
        return f"Not in the cited evidence: {', '.join(missing)}"
    return ""


def describe(n: int, claim: Claim, evidence: Evidence) -> str:
    if not claim.refs:
        return (
            f"{n}. {claim.text}\nEvidence: none, it is presented as the author's judgement. "
            "Answer supported if it states no checkable fact, otherwise unsupported."
        )
    details = "\n".join(evidence.detail(r) for r in claim.refs[:REFS_SHOWN])
    advice = "\nThis is the author's advice." if claim.kind == "opinion" else ""
    return f"{n}. {claim.text}{advice}\nEvidence:\n{details}"


async def judge(claims: list[Claim], evidence: Evidence, ctx: Context) -> dict[str, Judgement]:
    """Verdicts by claim key. A claim that the model skips gets no verdict."""
    messages = load_prompt("critic").messages(
        items="\n\n".join(describe(i, c, evidence) for i, c in enumerate(claims, 1))
    )
    reply = await ctx.llm.structured(messages, JudgementsOut, fast=True)
    return {claims[j.n - 1].key: j for j in reply.items if 1 <= j.n <= len(claims)}


async def find_contradictions(notes: list[Note], language: str, ctx: Context) -> list[Pair]:
    figures = [n for n in notes if n.value is not None and n.question_id != "WB"]
    if len(figures) < 2:
        return []
    listing = "\n".join(Evidence.note_line(n) for n in figures)[:20_000]
    messages = load_prompt("contradictions").messages(notes=listing, language=language)
    reply = await ctx.llm.structured(messages, PairsOut, fast=True)
    ids = {n.id for n in figures}
    return [p for p in reply.pairs if p.a in ids and p.b in ids and p.a != p.b][:6]


async def review(state: State, ctx: Context, out: dict[str, Any]) -> str:
    analysis = state.get("analysis") or Analysis()
    evidence = Evidence(state.get("notes", []), analysis)
    round_number = len(state.get("reviews", [])) + 1
    last_round = round_number > ctx.settings.max_critic_rounds
    result = Review(round=round_number, checked=0)
    verdicts: dict[str, Verdict] = {}
    known = state.get("verdicts", {})
    followups: list[Question] = []
    out |= {"reviews": [result], "verdicts": verdicts, "draft_status": "reviewed"}

    # A rejected sentence that the writer left as it was is still a problem.
    before = {i.sentence: i for i in state["reviews"][-1].issues} if round_number > 1 else {}
    todo: list[Claim] = []
    for claim in collect_claims(state["draft"], analysis):
        if claim.key in known or claim.key in verdicts:
            if known.get(claim.key, "supported") not in KEEP and claim.text in before:
                result.issues.append(before[claim.text])
            continue
        if problem := check_by_code(claim, evidence):
            verdicts[claim.key] = "unsupported"
            result.checked += 1
            _add_issue(result, claim, "unsupported", problem, "rewrite", "")
        else:
            todo.append(claim)

    cutoff = ctx.today.year - ctx.settings.stale_after_years
    cited = {n.id: n for c in collect_claims(state["draft"], analysis)
             for n in evidence.root_notes(c.refs)}  # fmt: skip
    result.stale = [i for i, n in cited.items() if n.year and n.year < cutoff]

    try:
        finished = 0

        async def check(batch: list[Claim]) -> None:
            nonlocal finished
            replies = await judge(batch, evidence, ctx)
            for claim in batch:
                reply = replies.get(claim.key)
                if reply is None:
                    continue
                verdicts[claim.key] = reply.verdict
                result.checked += 1
                if reply.verdict not in KEEP:
                    _add_issue(result, claim, reply.verdict, reply.reason, reply.fix, reply.query)
            finished += len(batch)
            ctx.emit(
                "critic",
                "verdicts",
                f"Checked {finished} of {len(todo)} claims, "
                f"{len(result.issues)} problems so far",
                {"verdicts": [{"claim": c.text, "verdict": verdicts.get(c.key, "unchecked")}
                              for c in batch]},
            )  # fmt: skip

        batches = [todo[i : i + BATCH] for i in range(0, len(todo), BATCH)]
        await in_parallel(map(check, batches), ctx.settings.research_concurrency)
        if round_number == 1:
            out["draft"] = await _contradictions(state, ctx, result)
    except (LLMError, BudgetExceeded, TimeoutError) as exc:
        result.skipped = str(exc) or type(exc).__name__

    if last_round or not result.issues:
        return f"{result.checked} claims checked, {len(result.issues)} rejected"

    # Send work back.
    numbered = [i for i in result.issues if i.fix == "research" and i.query][:MAX_FOLLOWUPS]
    asked = [(i.section, i.sentence, i.query) for i in numbered]
    for note_id in result.stale:
        note = cited[note_id]
        if len(asked) < MAX_FOLLOWUPS and note.section in ("market_size", "pricing"):
            query = f"{note.metric} {note.geography} {ctx.today.year}".strip()
            asked.append((note.section, f"More recent figure for: {note.claim}", query))
    for n, (section, text, query) in enumerate(asked, 1):
        followups.append(
            Question(id=f"F{round_number}{n}", text=text, section=section, queries=[query])
        )
    out["followups"] = followups
    out["analysis_stale"] = any(i.fix == "analysis" for i in result.issues)
    out["draft_status"] = "to_fix"
    return (
        f"{result.checked} claims checked, {len(result.issues)} to correct, "
        f"{len(followups)} new searches"
    )


def _add_issue(
    result: Review, claim: Claim, verdict: Verdict, reason: str, fix: str, query: str
) -> None:
    """Rows and framework cells are not rewritten: the final step removes the bad ones."""
    if claim.origin == "sentence":
        allowed = fix if fix in ("rewrite", "research", "analysis") else "rewrite"
        result.issues.append(
            Issue(
                section=claim.section,
                sentence=claim.text,
                verdict=verdict,
                reason=reason or verdict,
                fix=allowed,  # type: ignore[arg-type]
                query=query.strip(),
            )
        )


async def _contradictions(state: State, ctx: Context, result: Review) -> Draft:
    """A sentence that cites one side of a disagreement must mention the other."""
    language = LANGUAGE_NAMES[state["language"]]
    draft = state["draft"].model_copy(deep=True)
    flagged = {i.sentence for i in result.issues}
    for pair in await find_contradictions(state.get("notes", []), language, ctx):
        result.contradictions.append(f"{pair.a} / {pair.b}: {pair.reason}")
        for key, sentence in draft.sentences():
            sides = {pair.a, pair.b} & set(sentence.refs)
            if len(sides) == 1 and sentence.text not in flagged:
                other = ({pair.a, pair.b} - sides).pop()
                sentence.refs.append(other)
                flagged.add(sentence.text)
                result.issues.append(
                    Issue(
                        section=key,
                        sentence=sentence.text,
                        verdict="partial",
                        reason=f"Another source disagrees ({other}): {pair.reason}",
                    )
                )
    return draft


def prune(
    draft: Draft, analysis: Analysis, verdicts: dict[str, Verdict]
) -> tuple[Draft, Analysis, list[str]]:
    """Remove whatever was rejected and never corrected. Returns what was removed."""
    draft, analysis = draft.model_copy(deep=True), analysis.model_copy(deep=True)
    removed: list[str] = []

    def good(text: str, refs: list[str], kind: str = "fact") -> bool:
        verdict = verdicts.get(claim_key(text, refs))
        if (verdict is None and (refs or kind == "opinion")) or verdict in KEEP:
            return True
        removed.append(text)
        return False

    def good_sentence(s: Sentence) -> bool:
        return good(s.text, s.refs, s.kind)

    for section in draft.sections:
        kept = [[s for s in p if good_sentence(s)] for p in section.paragraphs]
        section.paragraphs = [p for p in kept if p]
    for table in analysis.tables:
        table.rows = [
            r
            for r in table.rows
            if (c := row_claim(table.section, table.title, table.columns, r))
            and good(c.text, c.refs)
        ]
    analysis.tables = [t for t in analysis.tables if len(t.rows) >= 2]
    for framework in analysis.frameworks:
        framework.boxes = {
            box: [c for c in cells if good(f"{box}: {c.text}", c.refs)]
            for box, cells in framework.boxes.items()
        }
    analysis.frameworks = [
        f for f in analysis.frameworks if sum(bool(b) for b in f.boxes.values()) >= 2
    ]
    return draft, analysis, removed
