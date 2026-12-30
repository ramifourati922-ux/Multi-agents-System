"""Researcher: searches, reads pages and keeps facts whose quote is really on the page."""

from typing import Any

from pydantic import BaseModel, Field

from agents.state import (
    LANGUAGE_NAMES,
    WORLD_BANK_ID,
    Context,
    ResearchTask,
    normalize,
)
from core.llm import LLMError
from core.models import SYNTHESIS_SECTIONS, Note, Question, SectionKey, Source
from core.numbers import find_numbers, matches, unsupported_numbers
from core.prompts import load_prompt
from tools.fetch import Page, relevant_passages
from tools.guard import strip_injections, wrap_untrusted
from tools.search import SearchResult, ToolError
from tools.sources import RANK, classify, domain

MIN_QUOTE = 15  # letters and digits; anything shorter could match by chance
MAX_QUOTE = 600
MAX_PER_SITE = 2
RESEARCH_SHARE = 0.85  # of the token and time limits; the rest is kept for the report


class ExtractedNote(BaseModel):
    claim: str
    quote: str
    metric: str | None = ""
    value: float | None = None
    unit: str | None = ""
    year: int | None = None
    geography: str | None = ""
    section: SectionKey | None = None


class ExtractedNotes(BaseModel):
    notes: list[ExtractedNote] = Field(default_factory=list)


def check_note(raw: ExtractedNote, text: str) -> str:
    """Why the note cannot be trusted, or an empty string. No LLM: the page decides."""
    quote = normalize(raw.quote)
    if len(quote) < MIN_QUOTE or len(raw.quote) > MAX_QUOTE:
        return "quote too short or too long"
    if quote not in normalize(text):
        return "quote not found on the page"
    if missing := unsupported_numbers(raw.claim, text):
        return f"figure not on the page: {', '.join(missing)}"
    return ""


def to_note(raw: ExtractedNote, note_id: str, question: Question, page: Page) -> Note:
    value = raw.value
    if value is not None and not any(matches(n, value) for n in find_numbers(raw.quote)):
        value = None  # the sentence stays usable, but not as a figure
    useful = raw.section and raw.section not in SYNTHESIS_SECTIONS
    return Note(
        id=note_id,
        question_id=question.id,
        section=raw.section if raw.section and useful else question.section,
        claim=raw.claim.strip(),
        quote=raw.quote.strip(),
        source=Source(
            url=page.url,
            title=page.title or page.url,
            publisher=page.publisher or domain(page.url),
            date=page.date,
            tier=classify(page.url),
        ),
        metric=raw.metric or "",
        value=value,
        unit=raw.unit or "",
        year=raw.year if raw.year and 1900 < raw.year < 2101 else None,
        geography=raw.geography or "",
    )


async def extract_notes(
    page: Page, question: Question, topic: str, language: str, ctx: Context, first_index: int = 1
) -> list[Note]:
    """Read one page. Injected instructions are removed first, and the rest is delimited."""
    text, removed = strip_injections(page.text)
    if removed:
        ctx.budget.counters.blocked_injections += len(removed)
        ctx.emit(
            "researcher",
            "injection",
            f"Removed {len(removed)} suspicious paragraph(s) from {domain(page.url)}",
            {"url": page.url, "removed": removed[:3]},
        )
    query = " ".join([question.text, *question.queries])
    passages = relevant_passages(text, query, ctx.settings.page_chars)
    if not passages:
        return []
    title, _ = strip_injections(page.title)
    messages = load_prompt("extract_notes").messages(
        language=language,
        topic=topic,
        question=question.text,
        title=title[:200] or "untitled",
        publisher=(page.publisher or "unknown")[:80],
        date=page.date or "unknown",
        page=wrap_untrusted(passages),
    )
    extracted = await ctx.llm.structured(messages, ExtractedNotes, fast=True, think=False)
    notes: list[Note] = []
    for raw in extracted.notes[:8]:
        if problem := check_note(raw, passages):
            ctx.budget.counters.rejected_notes += 1
            ctx.emit(
                "researcher",
                "rejected",
                f"Note rejected: {problem}",
                {"claim": raw.claim[:200], "url": page.url},
            )
            continue
        notes.append(to_note(raw, f"{question.id}N{first_index + len(notes)}", question, page))
    return notes


async def find_pages(question: Question, ctx: Context) -> tuple[list[SearchResult], list[str]]:
    """Run the queries. Returns the results, most trustworthy first, and what went wrong."""
    found: dict[str, SearchResult] = {}
    problems = []
    for query in question.queries:
        if not ctx.searcher.cached(query) and not ctx.budget.take_search():
            problems.append("search limit reached")
            break
        try:
            results = await ctx.searcher.search(query)
        except ToolError as exc:
            problems.append(str(exc))
            continue
        ctx.emit(
            "researcher",
            "search",
            f"{question.id}: “{query}”, {len(results)} results",
            {"query": query, "urls": [r.url for r in results]},
        )
        for result in results:
            found.setdefault(result.url, result)
    # A stable sort: inside a tier, the order of the search engine is kept.
    return sorted(found.values(), key=lambda r: RANK[r.tier]), problems


async def research(task: ResearchTask, ctx: Context, out: dict[str, Any]) -> str:
    question = task["question"]
    out["researched"] = [question.id]
    notes: list[Note] = []
    out["notes"] = notes  # filled as pages are read, so a timeout keeps what was found
    if question.id == WORLD_BANK_ID:
        return await world_bank_notes(task, ctx, notes)

    language = LANGUAGE_NAMES[task["language"]]
    read = 0
    if ctx.rag:
        try:
            for page in (await ctx.rag.search(question.text))[:3]:
                notes += await extract_notes(
                    page, question, task["topic"], language, ctx, len(notes) + 1
                )
        except ToolError as exc:
            ctx.emit("researcher", "warning", str(exc), {})
    results, problems = await find_pages(question, ctx)
    per_site: dict[str, int] = {}
    for result in results:
        site = domain(result.url)
        if read >= ctx.settings.pages_per_question:
            break
        if reason := ctx.budget.reached(RESEARCH_SHARE):
            problems.append(reason)
            break
        if per_site.get(site, 0) >= MAX_PER_SITE:
            continue
        try:
            page = await ctx.fetcher.fetch(result.url)
        except ToolError as exc:
            ctx.emit("researcher", "skipped", f"{site}: {exc}", {"url": result.url})
            continue
        per_site[site] = per_site.get(site, 0) + 1
        ctx.budget.counters.pages += 1
        page.title = page.title or result.title
        try:
            new = await extract_notes(page, question, task["topic"], language, ctx, len(notes) + 1)
        except LLMError as exc:
            ctx.emit("researcher", "warning", f"{site}: {exc}", {"url": result.url})
            continue
        read += bool(new)  # a page without any useful fact does not count
        notes += new
        ctx.emit(
            "researcher",
            "source",
            f"{question.id}: {len(new)} notes from {page.publisher or site}",
            {"url": page.url, "title": page.title, "tier": result.tier, "notes": len(new)},
        )
    if not notes:
        reason = f" ({'; '.join(problems)})" if problems else ""
        out["missing"] = [f"{question.text}{reason}"]
    return f"{question.id}: {len(notes)} notes from {read} pages"


async def world_bank_notes(task: ResearchTask, ctx: Context, notes: list[Note]) -> str:
    """Official series become notes directly. The latest year, and five years before it."""
    for name in task["indicators"]:
        try:
            points = await ctx.worldbank.series(task["country"] or "", name)
        except ToolError as exc:
            ctx.emit("researcher", "warning", str(exc), {})
            continue
        if not points:
            continue
        latest = points[0]
        for point in [latest, *[p for p in points if p.year == latest.year - 5]]:
            notes.append(
                Note(
                    id=f"{WORLD_BANK_ID}N{len(notes) + 1}",
                    question_id=WORLD_BANK_ID,
                    section="context",
                    claim=point.quote,
                    quote=point.quote,
                    source=Source(
                        url=point.url,
                        title=f"{point.label} - {point.country}",
                        publisher="World Bank",
                        date=str(point.year),
                        tier="official",
                    ),
                    metric=point.label,
                    value=float(point.rounded),
                    unit=point.unit,
                    year=point.year,
                    geography=point.country,
                )
            )
    return f"World Bank: {len(notes)} official figures"
