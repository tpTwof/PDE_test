import re
import zipfile
from io import BytesIO

from docx import Document
from docx.table import Table

from backend.domain.documents import DEPTS, new_document


def parse(raw, dept, number=None, version=None, factory=False):
    with zipfile.ZipFile(BytesIO(raw)) as z:
        if sum(i.file_size for i in z.infolist()) > 60000000:
            raise ValueError()
    word = Document(BytesIO(raw))
    cover = "\n".join(p.text.strip() for p in word.paragraphs[:30])
    no = re.search(r"文件编号[：:]\s*([\w-]+)", cover)[1]
    ver = re.search(r"版本[：:]\s*([\w.-]+)", cover)[1]
    title = re.search(re.escape(DEPTS[dept]) + r"「([^」]+)」([^\n]+)", cover)
    name = "".join(title.groups()).strip()
    if factory and "两江" not in name:
        name += "（两江工厂）"
    if (number is not None and (no, ver) != (number, version)) or not no.startswith(
        "RLZY-" if dept == "hr" else "CWB-"
    ):
        raise ValueError()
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
    d = new_document(no, name, ver, dept, number is None)
    return d, [
        {
            "chapter": c,
            "location": l,
            "original": t,
            "search": f"{name} {no} {c} {l} {t}",
        }
        for c, l, t in rows
    ]
