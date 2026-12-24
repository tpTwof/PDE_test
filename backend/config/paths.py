import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env", override=False, encoding="utf-8-sig")
DATA = Path(os.getenv("KB_DATA", ROOT / "data"))
CHROMA = Path(os.getenv("CHROMA_PATH", DATA / "chroma"))


def knowledge_dir(department, label):
    path = ROOT / "knowledge" / department
    return path if path.is_dir() else ROOT / "比赛知识库" / label


def database_dir(data):
    # Keep existing installations and explicit KB_DATA overrides in place.
    if "KB_DATA" in os.environ or any(
        (data / name).is_file()
        for name in ("accounts.sqlite", "hr.sqlite", "finance.sqlite")
    ):
        return data
    return data / "database"
