import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.getenv("KB_DATA", ROOT / "data"))
BASE = "/api/v1"
secure = os.getenv("KB_HTTPS") == "1"
accounts = {
    "employee": ("employee", []),
    "hr": ("hr", ["trace"]),
    "finance": ("finance", ["trace"]),
    "admin": ("employee", ["trace", "maintain"]),
    "test": ("employee", ["trace"]),
}
