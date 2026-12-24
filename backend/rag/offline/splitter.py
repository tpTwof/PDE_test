import re

from docx.table import Table

from backend.rag.model import Chunk


def split(word, name, no) -> list[Chunk]:
    chapter = ""
    rows = []
    table = para = 0
    for block in word.iter_inner_content():
        if isinstance(block, Table):
            if not chapter:
                continue
            table += 1
            header = ""
            for i, r in enumerate(block.rows):
                line = " | ".join(c.text.strip() for c in r.cells)
                if i == 0:
                    header = line
                else:
                    rows.append(
                        (chapter, f"表{table}第{i}条数据", header + "\n" + line)
                    )
        else:
            t = block.text.strip()
            if re.match(r"^第\d+章", t) and block.style.name.startswith("Heading"):
                chapter = t
            elif chapter and t and not re.match(r"^图\s*\d", t):
                para += 1
                rows.append((chapter, f"段落{para}", t))
    if not rows:
        raise ValueError()
    return [
        {
            "chapter": c,
            "location": l,
            "original": t,
            "search": f"{name} {no} {c} {l} {t}",
        }
        for c, l, t in rows
    ]
