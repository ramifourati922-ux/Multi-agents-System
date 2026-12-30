"""Write the report in every format."""

import logging
from collections.abc import Callable, Sequence
from pathlib import Path

from agents.state import Context, State
from export.document import Document, build_document
from export.docx import to_docx
from export.markdown import to_markdown
from export.pdf import to_pdf

logger = logging.getLogger(__name__)


def export_report(state: State, ctx: Context, removed: Sequence[str] = ()) -> dict[str, str]:
    """Returns the path of each format. One failing format does not lose the others."""
    folder = Path(ctx.output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    document = build_document(state, ctx.settings, ctx.today, removed)
    files = {}

    def save_markdown(document: Document, path: Path) -> None:
        path.write_text(to_markdown(document), "utf-8")

    writers: dict[str, Callable[[Document, Path], None]] = {
        "md": save_markdown,
        "pdf": to_pdf,
        "docx": to_docx,
    }
    for kind, write in writers.items():
        path = folder / f"report.{kind}"
        try:
            write(document, path)
            files[kind] = str(path)
        except Exception as exc:
            logger.exception("%s export failed", kind)
            ctx.emit("finalize", "warning", f"{kind} export failed: {type(exc).__name__}", {})
    return files
