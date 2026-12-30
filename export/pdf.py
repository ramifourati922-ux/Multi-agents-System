"""PDF export with PyMuPDF: no browser or GTK needed, and Arabic is shaped correctly."""

import html
from pathlib import Path
from typing import Any

from export.document import Document, Heading, ImageBlock, Paragraph, Run, SourceBlock, TableBlock
from export.markdown import safe_url

CSS = """
body { font-family: sans-serif; font-size: 10pt; line-height: 1.45; color: #191919; }
h1 { font-size: 20pt; margin-bottom: 4pt; }
h2 { font-size: 14pt; color: #1b4f8f; margin-top: 16pt; }
h3 { font-size: 11pt; margin-top: 10pt; }
a { color: #1b63b5; text-decoration: none; }
.note { color: #666666; font-size: 9pt; }
.caption { font-size: 9pt; font-weight: bold; margin-top: 8pt; }
.quote { color: #555555; font-size: 8.5pt; margin-left: 16pt; }
.source { font-size: 9pt; margin-bottom: 1pt; }
table { border-collapse: collapse; width: 100%; font-size: 8.5pt; }
td, th { border: 1px solid #c8c8c8; padding: 3pt; }
th { background-color: #eef3f9; text-align: left; }
"""


def render_runs(runs: list[Run]) -> str:
    out = []
    for run in runs:
        if run.cite is not None:
            out.append(f'<a href="#src{run.cite}">[{run.cite}]</a>')
        else:
            text = html.escape(run.text)
            out.append(f"<b>{text}</b>" if run.bold else text)
    return "".join(out)


def to_html(document: Document) -> str:
    rtl = document.language == "ar"
    side = ' dir="rtl"' if rtl else ""
    parts = [f"<h1{side}>{html.escape(document.title)}</h1>"]
    for block in document.blocks:
        if isinstance(block, Heading):
            parts.append(f"<h{block.level}{side}>{html.escape(block.text)}</h{block.level}>")
        elif isinstance(block, Paragraph):
            mark = "• " if block.style == "bullet" else ""
            parts.append(f'<p class="{block.style}"{side}>{mark}{render_runs(block.runs)}</p>')
        elif isinstance(block, TableBlock):
            parts.append(f'<p class="caption"{side}>{html.escape(block.title)}</p>')
            # Table layout ignores the direction, so Arabic columns are reversed here.
            step = -1 if rtl else 1
            head = "".join(f"<th{side}>{html.escape(c)}</th>" for c in block.columns[::step])
            rows = "".join(
                "<tr>" + "".join(f"<td{side}>{render_runs(c)}</td>" for c in row[::step]) + "</tr>"
                for row in block.rows
            )
            parts.append(f"<table><tr>{head}</tr>{rows}</table>")
        elif isinstance(block, ImageBlock):
            cites = render_runs([Run(cite=n) for n in block.cites])
            parts.append(f'<p><img src="{html.escape(Path(block.path).name)}" width="440"></p>')
            parts.append(f'<p class="note"{side}>{html.escape(block.title)} {cites}</p>')
        elif isinstance(block, SourceBlock):
            s, url = block.source, safe_url(block.source.url)
            title = html.escape(s.title)
            title = f'<a href="{html.escape(url)}">{title}</a>' if url else title
            about = html.escape(", ".join(x for x in (s.publisher, s.date or "") if x))
            parts.append(f'<p class="source" id="src{block.number}">{block.number}. {title}. '
                         f"{about}</p>")  # fmt: skip
            parts += [f'<p class="quote">“{html.escape(q)}”</p>' for q in block.quotes[:4]]
    return "\n".join(parts)


def to_pdf(document: Document, path: Path) -> None:
    import pymupdf

    folder = str(path.parent)
    story = pymupdf.Story(to_html(document), user_css=CSS, archive=pymupdf.Archive(folder))
    page = pymupdf.paper_rect("a4")

    def rectangle(number: int, filled: Any) -> tuple[Any, Any, None]:
        return page, page + (50, 50, -50, -56), None  # noqa: RUF005

    pdf = story.write_with_links(rectangle)
    total = len(pdf)
    for number, sheet in enumerate(pdf, 1):
        sheet.insert_text(
            (page.width / 2 - 14, page.height - 28), f"{number} / {total}", fontsize=8,
            color=(0.45, 0.45, 0.45),
        )  # fmt: skip
    pdf.set_metadata({"title": document.title, "creator": "market-research-agents"})
    pdf.subset_fonts()
    pdf.save(path, garbage=4, deflate=True)
    pdf.close()
