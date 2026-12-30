"""Markdown export, with anchors for the citations."""

import re
from pathlib import Path

from export.document import Document, Heading, ImageBlock, Paragraph, Run, SourceBlock, TableBlock


def escape(text: str) -> str:
    """Text from the web must not become markup, links or images."""
    text = re.sub(r"([\\`*_\[\]<>#|~$])", r"\\\1", text)
    return re.sub(r"\s*\n\s*", " ", text)


def safe_url(url: str) -> str:
    """Only web links are clickable."""
    if not re.match(r"https?://", url):
        return ""
    return re.sub(r"[\s<>()\"']", lambda m: f"%{ord(m.group()):02X}", url)


def render_runs(runs: list[Run]) -> str:
    out = []
    for run in runs:
        if run.cite is not None:
            out.append(f"[\\[{run.cite}\\]](#src-{run.cite})")
        else:
            out.append(f"**{escape(run.text).strip()}** " if run.bold else escape(run.text))
    return "".join(out)


def to_markdown(document: Document, image_prefix: str = "") -> str:
    lines = [f"# {escape(document.title)}", ""]
    for block in document.blocks:
        if isinstance(block, Heading):
            lines += [f"{'#' * block.level} {escape(block.text)}", ""]
        elif isinstance(block, Paragraph):
            text = render_runs(block.runs)
            lines += {"normal": [text, ""], "note": [f"*{text}*", ""], "bullet": [f"- {text}", ""]}[
                block.style
            ]
        elif isinstance(block, TableBlock):
            lines += [f"**{escape(block.title)}**", ""]
            lines.append("| " + " | ".join(escape(c) for c in block.columns) + " |")
            lines.append("|" + " --- |" * len(block.columns))
            lines += ["| " + " | ".join(render_runs(c) for c in row) + " |" for row in block.rows]
            lines.append("")
        elif isinstance(block, ImageBlock):
            cites = render_runs([Run(cite=n) for n in block.cites])
            name = image_prefix + Path(block.path).name
            lines += [
                f"![{escape(block.title)}]({name})",
                "",
                f"*{escape(block.title)}* {cites}",
                "",
            ]
        elif isinstance(block, SourceBlock):
            s, url = block.source, safe_url(block.source.url)
            title = f"[{escape(s.title)}]({url})" if url else escape(s.title)
            about = ", ".join(escape(x) for x in (s.publisher, s.date or "") if x)
            lines += [f'<a id="src-{block.number}"></a>{block.number}. {title}. {about}', ""]
            lines += [f"    > {escape(q)}\n" for q in block.quotes[:4]]
    return "\n".join(lines).strip() + "\n"
