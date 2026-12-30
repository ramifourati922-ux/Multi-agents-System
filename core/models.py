"""Data structures shared by the agents, the tools, the exports and the UI."""

from typing import Literal

from pydantic import BaseModel, Field

Language = Literal["fr", "en", "ar"]
Tier = Literal["official", "media", "other"]
SectionKey = Literal[
    "executive_summary",
    "context",
    "market_size",
    "segments",
    "competition",
    "pricing",
    "regulation",
    "trends",
    "opportunities_risks",
    "recommendations",
]
Verdict = Literal["supported", "partial", "unsupported", "contradicted"]

SECTION_ORDER: tuple[SectionKey, ...] = SectionKey.__args__  # type: ignore[attr-defined]
# Written last, from the other sections instead of from the notes.
SYNTHESIS_SECTIONS: tuple[SectionKey, ...] = ("recommendations", "executive_summary")


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    requests: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            cost_usd=self.cost_usd + other.cost_usd,
            requests=self.requests + other.requests,
        )


class Counters(BaseModel):
    """What a run has consumed. Every field only grows, so parallel copies merge with max()."""

    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    steps: int = 0
    searches: int = 0
    pages: int = 0
    fallbacks: int = 0
    rejected_notes: int = 0
    blocked_injections: int = 0
    elapsed_s: float = 0.0

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


# --- Plan ---


class Question(BaseModel):
    id: str = ""
    text: str
    section: SectionKey
    queries: list[str] = Field(min_length=1, max_length=3)


class Plan(BaseModel):
    title: str
    scope: str = ""
    country_iso3: str | None = None
    questions: list[Question] = Field(min_length=1)
    sections: list[SectionKey] = Field(default_factory=lambda: list(SECTION_ORDER))
    data_needed: list[str] = Field(default_factory=list)
    indicators: list[str] = Field(default_factory=list)


# --- Evidence ---


class Source(BaseModel):
    url: str
    title: str
    publisher: str = ""
    date: str | None = None
    tier: Tier = "other"


class Note(BaseModel):
    """One fact, with the exact words that support it."""

    id: str
    question_id: str
    section: SectionKey
    claim: str
    quote: str
    source: Source
    metric: str = ""
    value: float | None = None
    unit: str = ""
    year: int | None = None
    geography: str = ""


# --- Analysis ---


class Assumption(BaseModel):
    name: str
    value: float
    reason: str


class Calculation(BaseModel):
    """A derived figure. `code` ran in the sandbox on the values of `inputs`."""

    id: str
    label: str
    unit: str = ""
    code: str
    inputs: list[str]
    assumptions: list[Assumption] = Field(default_factory=list)
    value: float


class Cell(BaseModel):
    text: str
    refs: list[str] = Field(default_factory=list)


class Table(BaseModel):
    section: SectionKey
    title: str
    columns: list[str]
    rows: list[list[Cell]]


class ChartPoint(BaseModel):
    label: str
    ref: str
    value: float


class Chart(BaseModel):
    section: SectionKey
    title: str
    kind: Literal["bar", "line"] = "bar"
    unit: str = ""
    points: list[ChartPoint]
    path: str = ""


class Framework(BaseModel):
    """SWOT, PESTEL or Porter: named boxes of short, referenced statements."""

    kind: Literal["swot", "pestel", "porter"]
    boxes: dict[str, list[Cell]]


class Analysis(BaseModel):
    tables: list[Table] = Field(default_factory=list)
    calculations: list[Calculation] = Field(default_factory=list)
    charts: list[Chart] = Field(default_factory=list)
    frameworks: list[Framework] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)


# --- Draft and review ---


class Sentence(BaseModel):
    text: str
    refs: list[str] = Field(default_factory=list, description="Note or calculation IDs")
    kind: Literal["fact", "opinion"] = "fact"


class Section(BaseModel):
    key: SectionKey
    paragraphs: list[list[Sentence]]
    generated: bool = True  # False: assembled from the notes without the LLM


class Draft(BaseModel):
    sections: list[Section] = Field(default_factory=list)

    def sentences(self) -> list[tuple[SectionKey, Sentence]]:
        return [(s.key, x) for s in self.sections for p in s.paragraphs for x in p]


class Issue(BaseModel):
    section: SectionKey
    sentence: str
    verdict: Verdict
    reason: str
    fix: Literal["rewrite", "research", "analysis"] = "rewrite"
    query: str = ""


class Review(BaseModel):
    round: int
    checked: int
    issues: list[Issue] = Field(default_factory=list)
    stale: list[str] = Field(default_factory=list, description="Note IDs older than the limit")
    contradictions: list[str] = Field(default_factory=list)
    skipped: str = ""  # why the check could not be completed
