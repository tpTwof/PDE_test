import re
import zipfile
from io import BytesIO

from docx import Document

from backend.document.model import DEPTS, new_document
from backend.rag.offline.splitter import split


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
    rows = split(word, name, no)
    return new_document(no, name, ver, dept, number is None), rows
