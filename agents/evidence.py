"""Look up notes and calculations by ID, as text for prompts and as numbers for checks."""

from collections.abc import Iterable

from core.models import Analysis, Calculation, Note


def format_value(value: float) -> str:
    if value == int(value) and abs(value) < 1e15:
        return f"{int(value)}"
    return f"{value:.4g}" if abs(value) < 1000 else f"{value:.0f}"


class Evidence:
    def __init__(self, notes: list[Note], analysis: Analysis | None = None) -> None:
        self.notes = {n.id: n for n in notes}
        self.calculations = {c.id: c for c in (analysis.calculations if analysis else [])}

    def __contains__(self, ref: str) -> bool:
        return ref in self.notes or ref in self.calculations

    def known(self, refs: Iterable[str]) -> list[str]:
        """Existing IDs only. Models sometimes write 'Q1N2, Q1N3' or '[Q1N2]' as one ID."""
        parts = [p.strip(" []()") for r in refs for p in r.replace(";", ",").split(",")]
        return list(dict.fromkeys(p for p in parts if p in self))

    def value(self, ref: str) -> float | None:
        if ref in self.notes:
            return self.notes[ref].value
        return self.calculations[ref].value if ref in self.calculations else None

    def root_notes(self, refs: Iterable[str]) -> list[Note]:
        """The notes behind some refs, following calculations to their inputs."""
        ids: list[str] = []
        for ref in refs:
            ids += self.calculations[ref].inputs if ref in self.calculations else [ref]
        return [self.notes[i] for i in dict.fromkeys(ids) if i in self.notes]

    # --- For prompts ---

    @staticmethod
    def note_line(note: Note) -> str:
        """One compact line, for lists."""
        figure = f" [{format_value(note.value)} {note.unit}]" if note.value is not None else ""
        about = ", ".join(str(x) for x in (note.metric, note.geography, note.year) if x)
        source = f"{note.source.publisher or 'unknown'}, {note.source.tier}"
        return f"{note.id}: {note.claim}{figure} ({about}; source: {source})"

    @staticmethod
    def calculation_line(c: Calculation) -> str:
        assumed = "; ".join(f"{a.name} = {a.value:g} ({a.reason})" for a in c.assumptions)
        return (
            f"{c.id}: calculated: {c.label} = {format_value(c.value)} {c.unit}, "
            f"from {', '.join(c.inputs)}" + (f". Assumptions: {assumed}" if assumed else "")
        )

    def detail(self, ref: str) -> str:
        """Everything a fact-checker needs about one reference."""
        if ref in self.notes:
            n = self.notes[ref]
            published = f", published {n.source.date}" if n.source.date else ""
            return (
                f'{ref}: {n.claim}\n   Quote: "{n.quote}"\n'
                f"   Source: {n.source.publisher or n.source.title}{published}"
            )
        calculation = self.calculations[ref]
        inputs = "\n".join(f"   - {self.note_line(n)}" for n in self.root_notes([ref]))
        return f"{self.calculation_line(calculation)}\n{inputs}"

    # --- For the check of figures ---

    def text(self, refs: Iterable[str]) -> str:
        parts = []
        for ref in refs:
            if ref in self.notes:
                n = self.notes[ref]
                parts.append(
                    f"{n.claim} | {n.quote} | {n.metric} | {n.unit} | {n.year or ''} | "
                    f"{n.source.title} | {n.source.publisher} | {n.source.date or ''}"
                )
            elif ref in self.calculations:
                c = self.calculations[ref]
                parts.append(f"{c.label} {c.unit} " + " ".join(a.reason for a in c.assumptions))
                parts.append(self.text(n.id for n in self.root_notes([ref])))
        return "\n".join(parts)

    def values(self, refs: Iterable[str]) -> list[float]:
        found = []
        for ref in refs:
            if (value := self.value(ref)) is not None:
                found.append(value)
            if ref in self.calculations:
                found += [a.value for a in self.calculations[ref].assumptions]
                found += [n.value for n in self.root_notes([ref]) if n.value is not None]
        return found
