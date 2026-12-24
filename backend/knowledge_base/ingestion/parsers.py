import re
from collections.abc import Iterable
from typing import BinaryIO

from docx import Document
from docx.text.paragraph import Paragraph

from ..schema import DocumentFragment, EvidenceLocation

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def parse_document(file: BinaryIO, media_type: str) -> Iterable[DocumentFragment]:
    if media_type != DOCX:
        raise ValueError("仅支持 DOCX")
    chapter = None
    table_no = paragraph = 0
    for block in Document(file).iter_inner_content():
        if isinstance(block, Paragraph):
            paragraph += 1
            text = block.text.strip()
            if block.style.name.startswith("Heading"):
                if match := re.match(r"第\s*(\d+)\s*章", text):
                    chapter = f"第 {match[1]} 章"
                elif text.startswith("附录"):
                    chapter = text.split()[0]
            if text and chapter:
                yield DocumentFragment(
                    location=EvidenceLocation(
                        label=f"{chapter}第 {paragraph} 段", chapter=chapter, paragraph=paragraph
                    ),
                    original=text,
                )
        else:
            table_no += 1
            rows = iter(block.rows)
            header = [c.text.strip() for c in next(rows).cells]
            for i, row in enumerate(rows, 1):
                original = "\n".join(
                    f"{key}：{cell.text.strip()}"
                    for key, cell in zip(header, row.cells, strict=True)
                )
                location = EvidenceLocation(
                    label=f"{chapter or ''}表 {table_no} 第 {i} 条",
                    chapter=chapter,
                    table_no=table_no,
                    row_no=i,
                )
                yield DocumentFragment(location=location, original=original)
