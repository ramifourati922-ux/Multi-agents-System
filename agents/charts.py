"""Static charts: one series, one hue, direct labels, light grid."""

import re
from pathlib import Path

from agents.evidence import format_value
from core.models import Chart

BLUE, INK, MUTED, GRID = "#257de0", "#191919", "#666666", "#e7e7e7"


def display(text: str) -> str:
    """Matplotlib draws letters one by one, left to right: Arabic must be shaped before."""
    if not re.search(r"[\u0600-\u06ff]", text):
        return text
    import arabic_reshaper
    from bidi.algorithm import get_display

    return str(get_display(arabic_reshaper.reshape(text)))


def short_value(value: float) -> str:
    for scale, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if abs(value) >= scale * 10 or (scale > 1e3 and abs(value) >= scale):
            return f"{value / scale:.3g}{suffix}"
    return format_value(value)


def draw(chart: Chart, path: Path) -> None:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure  # no pyplot: it is not safe in threads

    labels = [display(p.label if len(p.label) <= 34 else p.label[:33] + "…") for p in chart.points]
    values = [p.value for p in chart.points]
    line = chart.kind == "line"
    figure = Figure(figsize=(7, 3.4 if line else 0.42 * len(labels) + 1.1), facecolor="white")
    FigureCanvasAgg(figure)
    ax = figure.subplots()
    low, high = min(0.0, *values), max(0.0, *values)
    room = (high - low or 1.0) * 0.15
    if line:
        ax.plot(labels, values, color=BLUE, linewidth=2, marker="o", markersize=7, zorder=3)
        for i, value in enumerate(values):
            ax.annotate(
                short_value(value), (i, value), textcoords="offset points", xytext=(0, 9),
                ha="center", fontsize=9, color=INK,
            )  # fmt: skip
        ax.set_ylim(low - (room if low < 0 else 0), high + room)
        ax.grid(axis="y", color=GRID, linewidth=0.8, zorder=0)
        ax.set_yticks([])
    else:
        ax.barh(range(len(labels)), values, color=BLUE, height=0.55, zorder=3)
        ax.set_yticks(range(len(labels)), labels)
        ax.invert_yaxis()
        for i, value in enumerate(values):
            ax.annotate(
                short_value(value), (value, i), textcoords="offset points",
                xytext=(5 if value >= 0 else -5, 0), ha="left" if value >= 0 else "right",
                va="center", fontsize=9, color=INK,
            )  # fmt: skip
        ax.set_xlim(low - (room if low < 0 else 0), high + room)
        ax.set_xticks([])
        ax.axvline(0, color=MUTED, linewidth=0.8, zorder=4)
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0, labelsize=9, colors=INK)
    unit = f" ({chart.unit})" if chart.unit else ""
    ax.set_title(display(chart.title + unit), fontsize=11, color=INK, loc="left", pad=12)
    figure.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path, dpi=170)
