"""Copy a stopped installation into an unused data directory, preserving the source."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


def migrate(source: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    names = ["business.sqlite", "context.sqlite"]
    if (source / "accounts.txt").exists():
        names.append("accounts.txt")
    if any((target / name).exists() for name in [*names, "accounts.txt"]):
        raise FileExistsError("目标已有数据，停止迁移")
    with TemporaryDirectory(dir=target) as folder:
        staging = Path(folder)
        for name in names:
            if name == "accounts.txt":
                (staging / name).write_bytes((source / name).read_bytes())
                continue
            uri = (source / name).resolve().as_uri() + "?mode=ro"
            with (
                closing(sqlite3.connect(uri, uri=True)) as src,
                closing(sqlite3.connect(staging / name)) as dest,
            ):
                src.backup(dest)
                if dest.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise ValueError(f"{name} 未通过完整性检查")
        for name in names:
            (staging / name).rename(target / name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    migrate(args.source, args.target)
