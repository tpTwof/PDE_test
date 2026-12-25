import json
import re
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5
from zipfile import ZipFile

from lxml.etree import fromstring

from backend.core.config import ROOT
from backend.core.database import database, engine, ensure_schema

from ..policy import BASES
from ..repository import import_version
from ..schema import DocumentVersion
from .parsers import DOCX, parse_document


def metadata(path: Path, kb_id: str) -> DocumentVersion:
    with ZipFile(path) as archive:
        root = fromstring(archive.read("word/document.xml"))
        cover = "".join(root.itertext())[:500]
    number = re.search(r"文件编号[：:]\s*([A-Za-z0-9-]+)", cover)[1]
    version = re.search(r"版本[：:]\s*([Vv\d.]+)", cover)[1]
    _, topic, kind = path.stem.split("_", 2)
    factory = re.search(r"（(.+?)）", kind)
    document_id = uuid5(NAMESPACE_URL, kb_id + number).hex
    return DocumentVersion(
        kb_id=kb_id,
        document_id=document_id,
        version_id=uuid5(NAMESPACE_URL, document_id + version).hex,
        document_no=number,
        version=version,
        title=topic + kind,
        topic=topic,
        kind=kind.split("（")[0],
        factory=factory[1] if factory else "未标工厂",
    )


def main() -> None:
    ensure_schema(engine)
    manifest = json.loads(Path(__file__).with_name("seed_manifest.json").read_text(encoding="utf8"))
    if set(manifest) != set(BASES):
        raise ValueError("Incomplete knowledge base manifest")
    seen = set()
    with database(write=True):
        for key, batch in manifest.items():
            name = batch["directory"]
            grants = batch["readers"]
            files = sorted(
                f
                for f in (ROOT / "比赛知识库" / name).glob("*.docx")
                if not f.name.startswith("~$")
            )
            if not grants or len(files) != len(grants):
                raise ValueError(f"{name} 文件数不符")
            count = 0
            for path in files:
                doc = metadata(path, key)
                if doc.document_no in seen or doc.document_no not in grants:
                    raise ValueError(doc.document_no)
                seen.add(doc.document_no)
                readers = grants[doc.document_no]
                with path.open("rb") as file:
                    count += import_version(
                        doc,
                        sha256(path.read_bytes()).hexdigest(),
                        readers,
                        parse_document(file, DOCX),
                    )
            print(name, len(files), count, flush=True)
        if not seen:
            raise ValueError("首批文件不完整")


if __name__ == "__main__":
    main()
