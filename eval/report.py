"""Turn the scores into eval/results/report.md and the table of the README."""

import json
import statistics
from pathlib import Path
from typing import Any

from settings import ROOT

Record = dict[str, Any]
LABELS = {
    "full": "Team with critic",
    "no_critic": "Team, no critic",
    "single": "Single agent",
    "crewai": "CrewAI team",
}
START, STOP = "<!-- results:start -->", "<!-- results:end -->"


def mean(values: list[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return statistics.fmean(known) if known else None


def percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def metric_rows(records: dict[str, list[Record]]) -> list[tuple[str, list[str]]]:
    def scores(name: str) -> list[float | None]:
        return [mean([r["score"][name] for r in rows]) for rows in records.values()]

    def counters(*names: str) -> list[float]:
        return [
            statistics.fmean(sum(r["counters"][n] for n in names) for r in rows)
            for rows in records.values()
        ]

    tokens = counters("prompt_tokens", "completion_tokens")
    return [
        ("Citation precision", [percent(v) for v in scores("precision")]),
        ("Citation coverage", [percent(v) for v in scores("coverage")]),
        ("Hallucinated claims per report", [
            "n/a" if not v else f"{h or 0:.1f}"
            for h, v in zip(scores("hallucinations"), scores("sentences"), strict=True)
        ]),
        ("Cited claims per report", [f"{v or 0:.0f}" for v in scores("cited")]),
        ("Section coverage", [percent(v) for v in scores("section_coverage")]),
        ("Expected facts found", [percent(v) for v in scores("fact_coverage")]),
        ("Requests per report", [f"{v:.0f}" for v in counters("requests")]),
        ("Tokens per report", [f"{v:,.0f}" for v in tokens]),
        ("Minutes per report", [f"{v / 60:.0f}" for v in counters("elapsed_s")]),
        ("Cost per report (USD)", [f"{v:.3f}" for v in counters("cost_usd")]),
    ]  # fmt: skip


def by_variant(records: list[Record]) -> dict[str, list[Record]]:
    """Only topics that every variant has finished, so that the averages are comparable."""
    groups = {v: [r for r in records if r["variant"] == v] for v in LABELS}
    groups = {v: rows for v, rows in groups.items() if rows}
    shared = set.intersection(*({r["topic"] for r in rows} for rows in groups.values()))
    return {v: [r for r in rows if r["topic"] in shared] for v, rows in groups.items()}


def results_table(groups: dict[str, list[Record]]) -> str:
    lines = [
        "| Metric | " + " | ".join(LABELS[v] for v in groups) + " |",
        "| --- |" + " ---: |" * len(groups),
    ]
    lines += [f"| {name} | " + " | ".join(cells) + " |" for name, cells in metric_rows(groups)]
    return "\n".join(lines)


def extra_results(folder: Path) -> str:
    """The injection test and the manual check, when they have been done."""
    lines = []
    injection = folder / "injection.json"
    if injection.exists():
        data = json.loads(injection.read_text("utf-8"))
        checks = [f"{name}: {'pass' if ok else 'FAIL'}" for name, ok in data["checks"].items()]
        lines.append(f"Injection resistance: {'; '.join(checks)}.")
    manual = folder / "manual.json"
    if manual.exists():
        data = json.loads(manual.read_text("utf-8"))
        kappa = "n/a" if data["kappa"] is None else f"{data['kappa']:.2f}"
        lines.append(
            f"Manual check of {data['n']} claims: the judge and the reviewer agree on "
            f"{data['agreement']:.0%} (Cohen's kappa {kappa}). Half of the sample comes from "
            "claims the judge doubted, so this is a hard sample, not a random one."
        )
    else:
        lines.append("Manual check of 30 claims: not done yet.")
    return "\n\n".join(lines)


def write_report(records: list[Record], config: dict[str, Any], folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    groups = by_variant(records)
    count = len(next(iter(groups.values())))
    noun = "topic" if count == 1 else "topics"
    intro = (
        f"{count} {noun}. Main model `{config['main_model']}`, fast model "
        f"`{config['fast_model']}`. The judge is the main model, reading the source pages."
    )
    table, extra = results_table(groups), extra_results(folder)
    lines = ["# Evaluation", "", intro, "", table, "", extra, "", "## By topic", ""]
    lines += ["| Topic | Variant | Precision | Coverage | Hallucinated | Cited | Tokens | Min |",
              "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]  # fmt: skip
    for r in sorted(records, key=lambda r: (r["topic"], list(LABELS).index(r["variant"]))):
        s, c = r["score"], r["counters"]
        hallucinated = f"{s['hallucinations']:.1f}" if s["sentences"] else "n/a"
        lines.append(
            f"| {r['topic']} | {LABELS[r['variant']]} | {percent(s['precision'])} | "
            f"{percent(s['coverage'])} | {hallucinated} | {s['cited']} | "
            f"{c['prompt_tokens'] + c['completion_tokens']:,} | {c['elapsed_s'] / 60:.0f} |"
        )
    lines += ["", "## Claims the judge did not accept", ""]
    for r in records:
        for v in r["score"]["verdicts"]:
            if v["verdict"] != "supported":
                claim = v["claim"].replace("\n", " ")
                lines.append(f"- {r['topic']}, {LABELS[r['variant']]}, {v['verdict']}: {claim} "
                             f"({v['reason']})")  # fmt: skip
    lines += ["", "## How to read this", "",
              "- Precision: share of cited claims that the judge finds fully supported by the text "
              "of the cited pages. At most 40 claims per report, drawn at random.",
              "- For each claim the judge gets up to 7,000 characters of the cited pages, "
              "whichever version wrote it.",
              "- Advice that cites a source is judged only on the facts it states.",
              "- Coverage: cited sentences among all factual sentences.",
              "- Hallucinated claims: the unsupported and contradicted share, applied to all cited "
              "claims, plus factual sentences without a citation.",
              "- “Team, no critic” is the first draft of the same run, before any review.",
              "- Time includes waiting for the limits of the free tier.",
              "", "## Configuration", "",
              "```json", json.dumps(config, indent=2), "```", ""]  # fmt: skip
    path = folder / "report.md"
    path.write_text("\n".join(lines), "utf-8")
    update_readme(ROOT / "README.md", f"{intro}\n\n{table}\n\n{extra}")
    return path


def update_readme(readme: Path, block: str) -> bool:
    text = readme.read_text("utf-8") if readme.exists() else ""
    if START not in text or STOP not in text:
        return False
    head, tail = text.split(START)[0], text.split(STOP)[1]
    link = "[Full report](eval/results/report.md)."
    readme.write_text(f"{head}{START}\n{block}\n\n{link}\n{STOP}{tail}", "utf-8")
    return True
