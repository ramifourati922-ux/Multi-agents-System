"""Writer: drafts sections as sentences with references, then corrects what the critic rejects."""

import asyncio
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from agents.evidence import Evidence
from agents.state import LANGUAGE_NAMES, Context, State
from core.budget import BudgetExceeded
from core.llm import LLMError
from core.models import (
    SYNTHESIS_SECTIONS,
    Analysis,
    Draft,
    Note,
    Section,
    SectionKey,
    Sentence,
)
from core.numbers import find_numbers
from core.prompts import load_prompt
from tools.sources import RANK

EVIDENCE_CHARS = 9000
SYNTHESIS_CHARS = 24_000
FIX_BATCH = 6
ENOUGH_NOTES = 6

BRIEFS: dict[SectionKey, str] = {
    "context": "The country or region, its economy and population, and why this market exists.",
    "market_size": "Size, growth and outlook of the market, with TAM, SAM and SOM if calculated.",
    "segments": "Who the customers are, what they buy, how they behave and pay.",
    "competition": "The main players, what they offer and how they differ.",
    "pricing": "Prices, fees, commissions and margins.",
    "regulation": "Laws, licences, taxes and authorities that matter.",
    "trends": "What is changing in demand, technology and supply.",
    "opportunities_risks": "Openings for a new entrant, and what could go wrong.",
    "recommendations": "Give 4 to 6 concrete recommendations, one short paragraph each.",
    "executive_summary": "Summarise the key findings in 5 to 8 sentences, the main figures first.",
}


class SectionOut(BaseModel):
    paragraphs: list[list[Sentence]] = Field(default_factory=list)


class Fix(BaseModel):
    n: int
    text: str = ""
    refs: list[str] = Field(default_factory=list)
    kind: Literal["fact", "opinion"] = "fact"


class FixesOut(BaseModel):
    fixes: list[Fix] = Field(default_factory=list)


def clean_sentence(raw: Sentence, evidence: Evidence) -> Sentence | None:
    """Drop unknown references, and do not let a figure pass as an opinion."""
    text = re.sub(r"\s*[\[(](?:(?:[QF]\d+N\d+|WBN\d+|C\d+)[,;\s]*)+[\])]", "", raw.text).strip()
    if not text:
        return None
    if text[-1].isalnum() or text[-1] in "%)":
        text += "."
    refs = evidence.known(raw.refs)
    figure = any(any(v > 10 for v, _ in n.readings) for n in find_numbers(text))
    return Sentence(text=text, refs=refs, kind="fact" if figure else raw.kind)


def clean_paragraphs(raw: list[list[Sentence]], evidence: Evidence) -> list[list[Sentence]]:
    cleaned = [[s for x in p if (s := clean_sentence(x, evidence))] for p in raw]
    return [p for p in cleaned if p]


def section_evidence(key: SectionKey, notes: list[Note], analysis: Analysis) -> str:
    """The notes of the section, then other notes as space allows, and the analyst's work."""
    evidence = Evidence(notes, analysis)
    lines = [evidence.calculation_line(c) for c in analysis.calculations]
    for table in analysis.tables:
        if table.section == key:
            rows = "\n".join(" | ".join(c.text for c in row) for row in table.rows)
            lines.append(f"Table shown beside the text, “{table.title}”:\n{rows}")
    own = [n for n in notes if n.section == key]
    others = [n for n in notes if n.section != key]
    if len(own) >= ENOUGH_NOTES:
        others = others[:0]  # otherwise every section repeats the same facts
    used = sum(map(len, lines))
    for title, group in (("For this section:", own), ("Other evidence:", others)):
        if group:
            lines.append(title)
        for note in sorted(group, key=lambda n: RANK[n.source.tier]):
            line = evidence.note_line(note)
            if used + len(line) > EVIDENCE_CHARS:
                break
            lines.append(line)
            used += len(line)
    return "\n".join(lines)


def section_from_notes(key: SectionKey, notes: list[Note]) -> Section:
    """Without the LLM: the claims themselves, each with its source."""
    chosen = sorted((n for n in notes if n.section == key), key=lambda n: RANK[n.source.tier])
    sentences = [Sentence(text=n.claim, refs=[n.id]) for n in chosen[:8]]
    return Section(key=key, paragraphs=[sentences] if sentences else [], generated=False)


def summary_from_sections(key: SectionKey, sections: list[Section]) -> Section:
    """Without the LLM: the first fact of each section. There is no way to advise without it."""
    facts = [next((s for p in x.paragraphs for s in p if s.kind == "fact"), None) for x in sections]
    found = [f for f in facts if f] if key == "executive_summary" else []
    return Section(key=key, paragraphs=[found] if found else [], generated=False)


def sections_text(sections: list[Section]) -> str:
    lines = []
    for section in sections:
        lines.append(f"## {section.key}")
        for paragraph in section.paragraphs:
            lines.append(
                " ".join(s.text + (f" [{', '.join(s.refs)}]" if s.refs else "") for s in paragraph)
            )
    return "\n".join(lines)[:SYNTHESIS_CHARS]


async def write(state: State, ctx: Context, out: dict[str, Any]) -> str:
    if state.get("draft_status") == "to_fix":
        return await fix(state, ctx, out)
    notes, analysis = state.get("notes", []), state.get("analysis") or Analysis()
    evidence = Evidence(notes, analysis)
    language = LANGUAGE_NAMES[state["language"]]
    keys = state["plan"].sections
    done: dict[SectionKey, Section] = {}
    draft = Draft()
    out |= {"draft": draft, "draft_status": "fresh", "first_draft": draft}
    slots = asyncio.Semaphore(ctx.settings.research_concurrency)

    def publish() -> None:
        """Keep the draft complete at any time: a limit can stop the writer between sections."""
        body = [done.get(k) or section_from_notes(k, notes) for k in keys
                if k not in SYNTHESIS_SECTIONS]  # fmt: skip
        extra = [done.get(k) or summary_from_sections(k, body) for k in keys
                 if k in SYNTHESIS_SECTIONS]  # fmt: skip
        order = {k: i for i, k in enumerate(keys)}
        draft.sections = sorted([*body, *extra], key=lambda s: order[s.key])
        out["first_counters"] = ctx.budget.snapshot()

    async def one(key: SectionKey) -> None:
        async with slots:
            messages = load_prompt("writer_section").messages(
                language=language,
                topic=state["topic"],
                section=key.replace("_", " "),
                brief=BRIEFS[key],
                evidence=section_evidence(key, notes, analysis),
            )
            try:
                raw = await ctx.llm.structured(messages, SectionOut, think=False)
            except (LLMError, BudgetExceeded) as exc:
                ctx.emit("writer", "warning", f"{key}: written from the notes ({exc})", {})
                out.setdefault("missing", []).append(f"{key}: {exc}")
                return
        done[key] = Section(key=key, paragraphs=clean_paragraphs(raw.paragraphs, evidence))
        publish()
        ctx.emit("writer", "section", f"Section written: {key.replace('_', ' ')}", {"key": key})

    publish()
    if not notes:
        return "no evidence to write from"
    await asyncio.gather(*(one(k) for k in keys if k not in SYNTHESIS_SECTIONS))
    body = [s for s in draft.sections if s.key not in SYNTHESIS_SECTIONS]
    for key in (k for k in SYNTHESIS_SECTIONS if k in keys):
        messages = load_prompt("writer_synthesis").messages(
            section=key.replace("_", " "),
            language=language,
            brief=BRIEFS[key],
            topic=state["topic"],
            sections=sections_text(body),
        )
        raw = await ctx.llm.structured(messages, SectionOut, think=False)
        done[key] = Section(key=key, paragraphs=clean_paragraphs(raw.paragraphs, evidence))
        publish()
        ctx.emit("writer", "section", f"Section written: {key.replace('_', ' ')}", {"key": key})
    return f"{len(done)} of {len(keys)} sections, {len(draft.sentences())} sentences"


async def fix(state: State, ctx: Context, out: dict[str, Any]) -> str:
    """Correct only the rejected sentences. Verified ones are never touched again."""
    notes, analysis = state["notes"], state.get("analysis") or Analysis()
    evidence = Evidence(notes, analysis)
    issues = state["reviews"][-1].issues
    replacements: dict[str, Sentence | None] = {}
    draft = state["draft"].model_copy(deep=True)
    out |= {"draft": draft, "draft_status": "fresh"}
    refs_of = {s.text: s.refs for _, s in draft.sentences()}
    new_notes = [n for n in notes if n.question_id.startswith("F")]

    for start in range(0, len(issues), FIX_BATCH):
        batch = issues[start : start + FIX_BATCH]
        parts = []
        for n, issue in enumerate(batch, 1):
            refs = refs_of.get(issue.sentence, [])
            related = [x.id for x in new_notes if x.section == issue.section][-6:]
            if not refs and not related:
                related = [x.id for x in notes if x.section == issue.section][:6]
            details = "\n".join(evidence.detail(r) for r in evidence.known([*refs, *related]))
            parts.append(
                f"Item {n}\nSentence: {issue.sentence}\nProblem: {issue.verdict}: {issue.reason}\n"
                f"Evidence:\n{details or '(none)'}"
            )
        messages = load_prompt("writer_fix").messages(
            language=LANGUAGE_NAMES[state["language"]], items="\n\n".join(parts)
        )
        reply = await ctx.llm.structured(messages, FixesOut, think=False)
        for item in reply.fixes:
            if 1 <= item.n <= len(batch):
                sentence = Sentence(text=item.text, refs=item.refs, kind=item.kind)
                replacements[batch[item.n - 1].sentence] = clean_sentence(sentence, evidence)
        apply_fixes(draft, replacements)
    deleted = sum(v is None for v in replacements.values())
    return f"{len(replacements) - deleted} sentences corrected, {deleted} deleted"


def apply_fixes(draft: Draft, replacements: dict[str, Sentence | None]) -> None:
    for section in draft.sections:
        section.paragraphs = [
            kept
            for p in section.paragraphs
            if (kept := [s for x in p if (s := replacements.get(x.text, x)) is not None])
        ]
