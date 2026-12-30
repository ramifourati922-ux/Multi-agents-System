"""Word export, with bookmarks for the citations and right-to-left Arabic."""

from pathlib import Path
from typing import Any

from docx import Document as new_document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from export.document import Document, Heading, ImageBlock, Paragraph, Run, SourceBlock, TableBlock
from export.markdown import safe_url

BLUE = RGBColor(0x1B, 0x63, 0xB5)
GREY = RGBColor(0x66, 0x66, 0x66)


def _element(tag: str, **attributes: str) -> Any:
    element = OxmlElement(tag)
    for key, value in attributes.items():
        element.set(qn(f"w:{key}"), value)
    return element


def _link(paragraph: Any, text: str, anchor: str = "", url: str = "") -> None:
    link = OxmlElement("w:hyperlink")
    if anchor:
        link.set(qn("w:anchor"), anchor)
    else:
        link.set(qn("r:id"), paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, True))
    run = paragraph.add_run(text)
    run.font.color.rgb = BLUE
    link.append(run._r)
    paragraph._p.append(link)


def _bookmark(paragraph: Any, name: str, number: int) -> None:
    paragraph._p.append(_element("w:bookmarkStart", id=str(number), name=name))
    paragraph._p.append(_element("w:bookmarkEnd", id=str(number)))


def to_docx(document: Document, path: Path) -> None:
    rtl = document.language == "ar"
    file = new_document()
    file.core_properties.title = document.title
    file.styles["Normal"].font.name = "Calibri"
    file.styles["Normal"].font.size = Pt(10.5)

    def finish(paragraph: Any) -> Any:
        if rtl:
            paragraph._p.get_or_add_pPr().append(_element("w:bidi"))
            for run in paragraph.runs:
                run._r.get_or_add_rPr().append(_element("w:rtl"))
        return paragraph

    def fill(paragraph: Any, runs: list[Run], note: bool = False) -> Any:
        for run in runs:
            if run.cite is not None:
                _link(paragraph, f"[{run.cite}]", anchor=f"src{run.cite}")
            else:
                piece = paragraph.add_run(run.text)
                piece.bold = run.bold
                if note:
                    piece.italic = True
                    piece.font.color.rgb = GREY
        return finish(paragraph)

    finish(file.add_heading(document.title, 0))
    for block in document.blocks:
        if isinstance(block, Heading):
            finish(file.add_heading(block.text, block.level - 1))
        elif isinstance(block, Paragraph):
            style = "List Bullet" if block.style == "bullet" else None
            fill(file.add_paragraph(style=style), block.runs, block.style == "note")
        elif isinstance(block, TableBlock):
            fill(file.add_paragraph(), [Run(text=block.title, bold=True)])
            table = file.add_table(rows=1, cols=len(block.columns), style="Light Grid Accent 1")
            if rtl:
                table._tbl.tblPr.append(_element("w:bidiVisual"))
            for cell, name in zip(table.rows[0].cells, block.columns, strict=True):
                fill(cell.paragraphs[0], [Run(text=name, bold=True)])
            for row in block.rows:
                for cell, runs in zip(table.add_row().cells, row, strict=True):
                    fill(cell.paragraphs[0], runs)
            file.add_paragraph()
        elif isinstance(block, ImageBlock):
            file.add_picture(block.path, width=Cm(15))
            caption = file.add_paragraph()
            fill(caption, [Run(text=block.title + " "), *(Run(cite=n) for n in block.cites)])
            caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif isinstance(block, SourceBlock):
            s, url = block.source, safe_url(block.source.url)
            paragraph = file.add_paragraph(f"{block.number}. ")
            _bookmark(paragraph, f"src{block.number}", block.number)
            if url:
                _link(paragraph, s.title, url=url)
            else:
                paragraph.add_run(s.title)
            paragraph.add_run(". " + ", ".join(x for x in (s.publisher, s.date or "") if x))
            for quote in block.quotes[:4]:
                piece = file.add_paragraph().add_run(f"“{quote}”")
                piece.italic = True
                piece.font.size = Pt(9)
                piece.font.color.rgb = GREY
    file.save(str(path))
