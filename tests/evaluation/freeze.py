"""Freeze source and dependency locks only. A deployment SHA alone omits local edits."""

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ("backend", "frontend", "tests")
EXCLUDED = {"dist", "outputs", "__pycache__", "node_modules", ".pytest_cache"}
EXTENSIONS = {".py", ".ts", ".tsx", ".css", ".mjs", ".js", ".html"}
FILES = (
    "pyproject.toml",
    "uv.lock",
    ".env.example",
    "frontend/package.json",
    "frontend/package-lock.json",
    "frontend/tsconfig.json",
    "backend/knowledge_base/ingestion/seed_manifest.json",
)


def manifest(root: Path, destination: Path | None = None):
    paths = [root / f for f in FILES]
    fixture = root / "tests/evaluation/verification_synthetic.jsonl"
    if fixture.exists():
        paths.append(fixture)
    for folder in SOURCES:
        paths.extend(
            p
            for p in (root / folder).rglob("*")
            if p.suffix in EXTENSIONS
            and not EXCLUDED.intersection(p.relative_to(root).parts)
            and p.is_file()
        )
    hashes = {}
    for path in paths:
        name = path.relative_to(root).as_posix()
        if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
            raise ValueError(f"Unexpected source link: {name}")
        content = path.read_bytes()
        hashes[name] = hashlib.sha256(content).hexdigest()
        if destination:
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(content)
    return json.dumps(hashes, sort_keys=True).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("label", choices=["A", "B"])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    folder = ROOT / "data" / "p351" / args.label
    path = folder / "manifest.json"
    if args.check:
        raw = manifest(folder)
        if path.read_bytes() != raw:
            raise ValueError("Source snapshot does not match manifest")
    else:
        folder.mkdir(parents=True)
        raw = manifest(ROOT, folder)
        path.write_bytes(raw)
    print(args.label, len(json.loads(raw)), hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    main()
