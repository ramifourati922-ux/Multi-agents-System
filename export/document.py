"""The report as a list of blocks. Every export format draws the same blocks."""

from collections.abc import Sequence
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from agents.evidence import Evidence, format_value
from agents.state import State
from core.models import SECTION_ORDER, Analysis, Language, Source
from core.prompts import prompt_versions
from export.labels import LABELS
from settings import Settings


class Run(BaseModel):
    """A piece of text, or a citation when `cite` is set."""

    text: str = ""
    cite: int | None = None
    bold: bool = False


class Heading(BaseModel):
    text: str
    level: int = 2


class Paragraph(BaseModel):
    runs: list[Run]
    style: Literal["normal", "note", "bullet"] = "normal"


class TableBlock(BaseModel):
    title: str
    columns: list[str]
    rows: list[list[list[Run]]]


class ImageBlock(BaseModel):
    path: str
    title: str
    cites: list[int]


class SourceBlock(BaseModel):
    number: int
    source: Source
    quotes: list[str]


Block = Heading | Paragraph | TableBlock | ImageBlock | SourceBlock


class Document(BaseModel):
    title: str
    language: Language
    blocks: list[Block] = Field(default_factory=list)


class Citations:
    """Numbers sources in order of appearance."""

    def __init__(self, evidence: Evidence) -> None:
        self.evidence = evidence
        self.numbers: dict[str, int] = {}
        self.sources: list[tuple[Source, list[str]]] = []

    def cite(self, refs: Sequence[str]) -> list[int]:
        found = []
        for note in self.evidence.root_notes(refs):
            url = note.source.url
            if url not in self.numbers:
                self.numbers[url] = len(self.numbers) + 1
                self.sources.append((note.source, []))
            number = self.numbers[url]
            quotes = self.sources[number - 1][1]
            if note.quote not in quotes:
                quotes.append(note.quote)
            found.append(number)
        return sorted(set(found))

    def runs(self, text: str, refs: Sequence[str]) -> list[Run]:
        numbers = self.cite(refs)
        return [Run(text=text + " " if numbers else text), *(Run(cite=n) for n in numbers)]


def build_document(
    state: State, settings: Settings, today: date, removed: Sequence[str] = ()
) -> Document:
    language = state["language"]
    label = LABELS[language]
    analysis = state.get("analysis") or Analysis()
    evidence = Evidence(state.get("notes", []), analysis)
    citations = Citations(evidence)
    plan = state["plan"]
    document = Document(title=plan.title, language=language)
    add = document.blocks.append
    note = label["generated"].format(date=today.isoformat())
    add(Paragraph(runs=[Run(text=note)], style="note"))

    for section in state["draft"].sections:
        add(Heading(text=label[section.key]))
        if not section.generated and section.paragraphs:
            add(Paragraph(runs=[Run(text=label["from_notes"])], style="note"))
        for paragraph in section.paragraphs:
            runs: list[Run] = []
            for sentence in paragraph:
                if runs:
                    runs.append(Run(text=" "))
                runs += citations.runs(sentence.text, sentence.refs)
            add(Paragraph(runs=runs))
        tables = [t for t in analysis.tables if t.section == section.key]
        charts = [c for c in analysis.charts if c.section == section.key and c.path]
        for table in tables:
            rows = [[citations.runs(c.text, c.refs) for c in row] for row in table.rows]
            add(TableBlock(title=table.title, columns=table.columns, rows=rows))
        for chart in charts:
            cites = citations.cite([p.ref for p in chart.points])
            add(ImageBlock(path=chart.path, title=chart.title, cites=cites))
        frameworks = analysis.frameworks if section.key == "opportunities_risks" else []
        for framework in frameworks:
            add(Heading(text=label[framework.kind], level=3))
            for box, cells in framework.boxes.items():
                for cell in cells:
                    head = Run(text=f"{label[box]}: ", bold=True)
                    runs = [head, *citations.runs(cell.text, cell.refs)]
                    add(Paragraph(runs=runs, style="bullet"))
        if not (section.paragraphs or tables or charts or frameworks):
            add(Paragraph(runs=[Run(text=label["no_data"])], style="note"))

    _methodology(document, state, settings, citations, removed)
    add(Heading(text=label["sources"]))
    for number, (source, quotes) in enumerate(citations.sources, 1):
        add(SourceBlock(number=number, source=source, quotes=quotes))
    return document


def _methodology(
    document: Document,
    state: State,
    settings: Settings,
    citations: Citations,
    removed: Sequence[str],
) -> None:
    """Written by code from the counters, so it cannot embellish what was done."""
    label = LABELS[state["language"]]
    counters, reviews = state["counters"], state.get("reviews", [])
    analysis = state.get("analysis") or Analysis()

    def paragraph(text: str) -> None:
        document.blocks.append(Paragraph(runs=[Run(text=text)]))

    def bullets(title: str, items: Sequence[str]) -> None:
        if items:
            document.blocks.append(Heading(text=title, level=3))
            for item in items:
                document.blocks.append(Paragraph(runs=[Run(text=item)], style="bullet"))

    document.blocks.append(Heading(text=label["methodology"]))
    paragraph(
        label["method"].format(
            searches=counters.searches,
            pages=counters.pages,
            notes=len(state.get("notes", [])),
            rejected=counters.rejected_notes,
        )
    )
    paragraph(
        label["check"].format(
            checked=sum(r.checked for r in reviews), rounds=len(reviews), removed=len(removed)
        )
    )
    if skipped := next((r.skipped for r in reviews if r.skipped), ""):
        paragraph(label["check_skipped"].format(reason=skipped))
    tiers = [s.tier for s, _ in citations.sources]
    paragraph(label["tiers"].format(**{t: tiers.count(t) for t in ("official", "media", "other")}))
    if stale := (reviews[-1].stale if reviews else []):
        paragraph(label["stale"].format(count=len(stale), years=settings.stale_after_years))
    if counters.blocked_injections:
        paragraph(label["injections"].format(count=counters.blocked_injections))
    if state.get("stop_reason"):
        paragraph(label["stopped"].format(reason=state["stop_reason"]))
    models = f"{settings.main_model}, {settings.fast_model}"
    prompts = ", ".join(f"{k} v{v}" for k, v in prompt_versions().items())
    document.blocks.append(Paragraph(runs=[Run(text=f"{models}. {prompts}.")], style="note"))
    if analysis.calculations:
        document.blocks.append(Heading(text=label["calculations"], level=3))
        for c in analysis.calculations:
            assumed = "".join(
                f"; {label['assumption']}: {a.name} = {a.value:g} ({a.reason})"
                for a in c.assumptions
            )
            text = f"{c.label} = {format_value(c.value)} {c.unit}{assumed}"
            document.blocks.append(Paragraph(runs=citations.runs(text, [c.id]), style="bullet"))
    missing = [readable_failure(m, label) for m in state.get("missing", [])]
    bullets(label["missing"], list(dict.fromkeys(missing)))
    bullets(label["contradictions"], [_readable(c, state) for r in reviews
                                      for c in r.contradictions])  # fmt: skip


def readable_failure(item: str, label: dict[str, str]) -> str:
    """Readers get plain words. The technical reason stays in the events of the run."""
    name = item.partition(": ")[0]
    if name in SECTION_ORDER:
        return label["not_written"].format(section=label[name])
    return label.get(f"failed_{name}", item)


def _readable(contradiction: str, state: State) -> str:
    """Replace internal IDs by the names of the publishers."""
    notes = {n.id: n.source.publisher or n.source.title for n in state.get("notes", [])}
    ids, _, reason = contradiction.partition(": ")
    names = " / ".join(notes.get(i, i) for i in ids.split(" / "))
    for note_id, name in sorted(notes.items(), key=lambda x: -len(x[0])):
        reason = reason.replace(note_id, name)
    return f"{names}: {reason}"
