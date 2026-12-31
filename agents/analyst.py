"""Analyst: tables, calculations, charts and frameworks. Every figure comes from a note."""

import asyncio
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from agents.charts import draw
from agents.evidence import Evidence
from agents.state import LANGUAGE_NAMES, Context, State
from core.llm import LLMError
from core.models import (
    Analysis,
    Assumption,
    Calculation,
    Cell,
    Chart,
    ChartPoint,
    Framework,
    Note,
    SectionKey,
    Table,
)
from core.numbers import unsupported_numbers
from core.prompts import load_prompt
from tools.sandbox import SandboxError, run_python
from tools.sources import RANK

NOTES_CHARS = 24_000  # about 8,000 tokens


class TableOut(BaseModel):
    section: SectionKey
    title: str
    columns: list[str] = Field(min_length=2, max_length=6)
    rows: list[list[Cell]] = Field(max_length=12)

    @field_validator("rows", mode="before")
    @classmethod
    def unwrap_rows(cls, rows: Any) -> Any:
        """Gemma sometimes writes {"cells": [...]} for a row. Asking again would cost a minute."""
        if not isinstance(rows, list):
            return rows
        return [r["cells"] if isinstance(r, dict) and "cells" in r else r for r in rows]


class CalculationOut(BaseModel):
    label: str
    unit: str = ""
    code: str
    assumptions: list[Assumption] = Field(default_factory=list)


class PointOut(BaseModel):
    label: str
    ref: str


class ChartOut(BaseModel):
    section: SectionKey
    title: str
    kind: Literal["bar", "line"] = "bar"
    points: list[PointOut] = Field(max_length=12)


class NumbersOut(BaseModel):
    tables: list[TableOut] = Field(default_factory=list)
    calculations: list[CalculationOut] = Field(default_factory=list)
    charts: list[ChartOut] = Field(default_factory=list)


class Swot(BaseModel):
    strengths: list[Cell] = Field(default_factory=list)
    weaknesses: list[Cell] = Field(default_factory=list)
    opportunities: list[Cell] = Field(default_factory=list)
    threats: list[Cell] = Field(default_factory=list)


class Pestel(BaseModel):
    political: list[Cell] = Field(default_factory=list)
    economic: list[Cell] = Field(default_factory=list)
    social: list[Cell] = Field(default_factory=list)
    technological: list[Cell] = Field(default_factory=list)
    environmental: list[Cell] = Field(default_factory=list)
    legal: list[Cell] = Field(default_factory=list)


class Porter(BaseModel):
    rivalry: list[Cell] = Field(default_factory=list)
    new_entrants: list[Cell] = Field(default_factory=list)
    substitutes: list[Cell] = Field(default_factory=list)
    buyers: list[Cell] = Field(default_factory=list)
    suppliers: list[Cell] = Field(default_factory=list)


class FrameworksOut(BaseModel):
    swot: Swot = Field(default_factory=Swot)
    pestel: Pestel = Field(default_factory=Pestel)
    porter: Porter = Field(default_factory=Porter)


def notes_text(notes: list[Note], limit: int = NOTES_CHARS) -> str:
    """Compact lines, best sources and figures first, cut at a size that fits the quota."""
    ranked = sorted(notes, key=lambda n: (RANK[n.source.tier], n.value is None))
    lines, used = [], 0
    for note in ranked:
        line = Evidence.note_line(note)
        if used + len(line) > limit:
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


def check_table(raw: TableOut, evidence: Evidence) -> tuple[Table | None, list[str]]:
    """Replace every cell that its notes do not support with n/a."""
    problems, rows = [], []
    for raw_row in raw.rows:
        cells = [Cell(text=c.text.strip(), refs=evidence.known(c.refs)) for c in raw_row]
        cells = (cells + [Cell(text="n/a")] * len(raw.columns))[: len(raw.columns)]
        row_refs = [r for c in cells for r in c.refs]
        for i, cell in enumerate(cells):
            if cell.text.lower() in ("", "n/a", "-"):
                cells[i] = Cell(text="n/a")
                continue
            refs = cell.refs or (row_refs if i == 0 else [])  # the first cell names the row
            missing = unsupported_numbers(cell.text, evidence.text(refs), evidence.values(refs))
            if missing or (i > 0 and not refs):
                problems.append(f"Table “{raw.title}”: “{cell.text[:60]}” is not in its notes")
                cells[i] = Cell(text="n/a")
        if any(c.text != "n/a" for c in cells[1:]):
            rows.append(cells)
    if len(rows) < 2:
        return None, problems
    return Table(section=raw.section, title=raw.title, columns=raw.columns, rows=rows), problems


async def calculate(
    raw: CalculationOut, number: int, evidence: Evidence, ctx: Context
) -> Calculation:
    """Run the code on note values. Raises SandboxError."""
    used = list(dict.fromkeys(re.findall(r"notes\[\s*['\"](\w+)['\"]\s*\]", raw.code)))
    values = {}
    for ref in used:
        value = evidence.value(ref) if ref in evidence.notes else None
        if value is None:
            raise SandboxError(f"Note {ref} does not exist or has no value")
        values[ref] = value
    if not values:
        raise SandboxError("The calculation uses no note")
    if any(not a.reason.strip() for a in raw.assumptions):
        raise SandboxError("Every assumption needs a reason")
    variables = {"notes": values, "assumptions": {a.name: a.value for a in raw.assumptions}}
    outcome = await asyncio.to_thread(
        run_python,
        raw.code,
        variables,
        timeout_s=ctx.settings.sandbox_timeout_s,
        memory_mb=ctx.settings.sandbox_memory_mb,
    )
    if isinstance(outcome.result, bool) or not isinstance(outcome.result, int | float):
        raise SandboxError("`result` must be one number")
    return Calculation(
        id=f"C{number}",
        label=raw.label,
        unit=raw.unit,
        code=raw.code,
        inputs=used,
        assumptions=[a for a in raw.assumptions if a.name in raw.code],
        value=float(outcome.result),
    )


def check_market_sizes(calculations: list[Calculation]) -> list[str]:
    """TAM contains SAM, which contains SOM. If not, none of the three is kept."""
    sizes = {c.label.upper(): c for c in calculations if c.label.upper() in ("TAM", "SAM", "SOM")}
    values = [sizes[k].value for k in ("TAM", "SAM", "SOM") if k in sizes]
    if values == sorted(values, reverse=True):
        return []
    for calculation in sizes.values():
        calculations.remove(calculation)
    return ["TAM, SAM and SOM were removed: they were not in decreasing order"]


def check_chart(raw: ChartOut, evidence: Evidence, path: Path) -> Chart | None:
    """Values come from the notes, never from the model. Mixed units cannot share an axis."""
    points, units = [], set()
    for point in raw.points:
        for ref in evidence.known([point.ref])[:1]:
            value = evidence.value(ref)
            if value is not None:
                points.append(ChartPoint(label=point.label, ref=ref, value=value))
                item = evidence.notes.get(ref) or evidence.calculations[ref]
                units.add(item.unit.strip().lower())
    if len(points) < 3 or len(units) != 1 or len({p.label for p in points}) < len(points):
        return None
    if raw.kind == "line":
        points.sort(key=lambda p: p.label)
    first = evidence.notes.get(points[0].ref) or evidence.calculations[points[0].ref]
    chart = Chart(
        section=raw.section, title=raw.title, kind=raw.kind, unit=first.unit, points=points
    )
    draw(chart, path)
    return chart.model_copy(update={"path": str(path)})


def check_frameworks(raw: FrameworksOut, evidence: Evidence) -> list[Framework]:
    kept = []
    for kind, minimum in (("swot", 3), ("pestel", 3), ("porter", 3)):
        boxes = {}
        for name, cells in getattr(raw, kind):
            valid = []
            for cell in cells[:3]:
                refs = evidence.known(cell.refs)
                wrong = unsupported_numbers(cell.text, evidence.text(refs), evidence.values(refs))
                if refs and cell.text.strip() and not wrong:
                    valid.append(Cell(text=cell.text.strip(), refs=refs))
            boxes[name] = valid
        # A framework with most boxes empty would only look like an analysis.
        if sum(bool(b) for b in boxes.values()) >= minimum:
            kept.append(Framework(kind=kind, boxes=boxes))  # type: ignore[arg-type]
    return kept


async def add_numbers(
    state: State, ctx: Context, analysis: Analysis, base: dict[str, str], feedback: str
) -> None:
    """Calculations first, because tables and charts may use their results."""
    notes = state.get("notes", [])
    evidence = Evidence(notes, analysis)
    prompt = load_prompt("analyst_numbers")
    raw = await ctx.llm.structured(prompt.messages(**base, feedback=feedback), NumbersOut)
    errors: list[str] = []
    for attempt in range(2):
        for calculation in raw.calculations[:5]:
            number = len(analysis.calculations) + 1
            try:
                done = await calculate(calculation, number, evidence, ctx)
            except SandboxError as exc:
                errors.append(f"- {calculation.label}: {exc}\n  {calculation.code}")
                continue
            analysis.calculations.append(done)
            ctx.emit("analyst", "calculation", f"{done.label}: {done.value:g} {done.unit}", {
                "code": done.code, "inputs": done.inputs})  # fmt: skip
        if not errors or attempt:
            break
        ctx.emit("analyst", "retry", f"{len(errors)} calculations to fix", {"errors": errors})
        fix = (
            "\nThese calculations failed. Return only them in `calculations`, corrected, and leave "
            "out the ones that cannot be computed. Return empty tables and charts.\n"
            + "\n".join(errors)
        )
        errors = []
        first = raw
        raw = await ctx.llm.structured(prompt.messages(**base, feedback=fix), NumbersOut)
        raw.tables, raw.charts = first.tables, first.charts
    analysis.problems += [f"Calculation failed: {e.splitlines()[0][2:]}" for e in errors]
    analysis.problems += check_market_sizes(analysis.calculations)
    evidence = Evidence(notes, analysis)

    for table_out in raw.tables[:4]:
        table, problems = check_table(table_out, evidence)
        analysis.problems += problems
        if table:
            analysis.tables.append(table)
    version = len(state.get("reviews", []))
    for i, chart_out in enumerate(raw.charts[:2], 1):
        path = Path(ctx.output_dir) / f"chart_{version}_{i}.png"
        chart = await asyncio.to_thread(check_chart, chart_out, evidence, path)
        if chart:
            analysis.charts.append(chart)
        else:
            analysis.problems.append(f"Chart “{chart_out.title}” had no 3 comparable values")


async def analyze(state: State, ctx: Context, out: dict[str, Any]) -> str:
    notes = state.get("notes", [])
    analysis = Analysis()
    out["analysis"] = analysis  # filled step by step, so that a limit keeps what is done
    out["analysis_stale"] = False
    language = LANGUAGE_NAMES[state["language"]]
    base = {"topic": state["topic"], "notes": notes_text(notes), "language": language}
    asked = [
        f"- {i.reason}: {i.sentence}"
        for review in state.get("reviews", [])[-1:]
        for i in review.issues
        if i.fix == "analysis"
    ]
    feedback = "\nThe fact-checker asked to redo:\n" + "\n".join(asked) if asked else ""

    try:
        await add_numbers(state, ctx, analysis, base, feedback)
    except LLMError as exc:  # the frameworks do not depend on it
        analysis.problems.append(f"No tables or calculations: {exc}")
        out["missing"] = [f"analyst: {exc}"]
    frameworks = await ctx.llm.structured(
        load_prompt("analyst_frameworks").messages(**base), FrameworksOut
    )
    analysis.frameworks = check_frameworks(frameworks, Evidence(notes, analysis))
    for problem in analysis.problems:
        ctx.emit("analyst", "rejected", problem, {})
    return (
        f"{len(analysis.tables)} tables, {len(analysis.calculations)} calculations, "
        f"{len(analysis.charts)} charts, {len(analysis.frameworks)} frameworks"
    )
