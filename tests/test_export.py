import pymupdf
import pytest

from core.models import Source
from export.document import Document, Heading, Paragraph, Run, SourceBlock, TableBlock
from export.pdf import to_pdf


@pytest.mark.parametrize("lines", range(24, 32))
def test_titles_are_not_left_alone_at_the_bottom_of_a_page(tmp_path, lines):
    """Whatever the length of the text before them."""
    filler = [Paragraph(runs=[Run(text=f"Line {n}")], style="note") for n in range(lines)]
    rows = [[[Run(text=f"Shop {n}")], [Run(text="5 TND")]] for n in range(3)]
    table = TableBlock(title="Prices", columns=["Name", "Price"], rows=rows)
    blocks = [*filler, Heading(text="Competition"), Paragraph(runs=[Run(text="Two shops.")]), table]
    to_pdf(Document(title="Study", language="en", blocks=blocks), tmp_path / "r.pdf")
    with pymupdf.open(tmp_path / "r.pdf") as pdf:
        text = [
            [" ".join(b[4].split()) for b in page.get_text("blocks", sort=True)] for page in pdf
        ]
    for page in text:
        content = page[:-1]  # the last block is the page number
        assert content[-1] not in ("Competition", "Prices", "Name Price", "Price")


@pytest.mark.parametrize("lines", range(26, 32))
def test_a_moved_source_takes_its_heading_along(tmp_path, lines):
    filler = [Paragraph(runs=[Run(text=f"Line {n}")], style="note") for n in range(lines)]
    source = Source(url="https://a.tn", title="First figures", publisher="A")
    blocks = [*filler, Heading(text="First five sources"),
              SourceBlock(number=1, source=source, quotes=["A quote"])]  # fmt: skip
    to_pdf(Document(title="Study", language="en", blocks=blocks), tmp_path / "r.pdf")
    with pymupdf.open(tmp_path / "r.pdf") as pdf:
        pages = [page.get_text() for page in pdf]
    page = next(p for p in pages if "sources" in p)
    assert "A quote" in page
