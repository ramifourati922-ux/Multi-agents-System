"""The state shared by all agents, and what each run needs besides it."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Any, TypedDict

from core.budget import Budget
from core.llm import LLMClient
from core.models import (
    Analysis,
    Counters,
    Draft,
    Language,
    Note,
    Plan,
    Question,
    Review,
    Verdict,
)
from settings import Settings
from tools.fetch import Fetcher
from tools.rag import RagDocuments
from tools.search import Searcher
from tools.worldbank import WorldBank

LANGUAGE_NAMES: dict[Language, str] = {"fr": "French", "en": "English", "ar": "Arabic"}
WORLD_BANK_ID = "WB"


def normalize(text: str) -> str:
    """Letters and digits only: spacing, quotes and punctuation differ between copies."""
    return re.sub(r"[\W_]+", "", text.casefold())


def merge_notes(old: list[Note], new: list[Note]) -> list[Note]:
    """Parallel researchers add notes. The same quote from the same page is kept once."""
    notes = {n.id: n for n in old}
    seen = {(n.source.url, normalize(n.quote)): n.id for n in old}
    for note in new:
        key = (note.source.url, normalize(note.quote))
        if seen.get(key, note.id) == note.id:
            notes[note.id] = note
            seen[key] = note.id
    return list(notes.values())


def merge_counters(old: Counters, new: Counters) -> Counters:
    return Counters(**{k: max(getattr(old, k), getattr(new, k)) for k in Counters.model_fields})


def union(old: list[str], new: list[str]) -> list[str]:
    return list(dict.fromkeys([*old, *new]))


class State(TypedDict, total=False):
    topic: str
    language: Language
    plan: Plan
    notes: Annotated[list[Note], merge_notes]
    researched: Annotated[list[str], union]  # question IDs already handled
    followups: list[Question]  # asked by the critic
    analysis: Analysis
    analysis_stale: bool
    draft: Draft
    draft_status: str  # "fresh" (not reviewed), "to_fix" or "reviewed"
    first_draft: Draft  # before any review: the "no critic" baseline
    first_counters: Counters
    reviews: Annotated[list[Review], lambda old, new: [*old, *new]]
    verdicts: Annotated[dict[str, Verdict], lambda old, new: {**old, **new}]
    removed: list[str]  # claims still rejected at the end, taken out of the report
    counters: Annotated[Counters, merge_counters]
    missing: Annotated[list[str], union]  # what limits or failures left out
    stop_reason: str
    next: str
    files: dict[str, str]


class ResearchTask(TypedDict):
    """What the supervisor sends to one researcher."""

    question: Question
    topic: str
    language: Language
    country: str | None
    indicators: list[str]


Emit = Callable[[str, str, str, dict[str, Any]], None]  # node, kind, message, data


@dataclass
class Context:
    """Tools, limits and event sink of one run."""

    settings: Settings
    llm: LLMClient
    budget: Budget
    searcher: Searcher
    fetcher: Fetcher
    worldbank: WorldBank
    rag: RagDocuments | None = None
    emit: Emit = lambda node, kind, message, data: None
    output_dir: str = ""
    today: date = field(default_factory=date.today)
