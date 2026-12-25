import sqlite3
from collections import OrderedDict
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from threading import Lock
from uuid import uuid4

import numpy as np

from backend.core.config import settings

_cache_lock = Lock()
_MAX_MATRIX_BYTES = 128 * 1024 * 1024
_MAX_VERSIONS = 256
_version_cache: OrderedDict[tuple[str, str, str, str], tuple[list[list[str]], np.ndarray]] = (
    OrderedDict()
)


def _db_path() -> Path:
    return settings.data_dir / "vectors.sqlite"


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS vector_versions (
            version_id TEXT PRIMARY KEY,
            model_name TEXT NOT NULL,
            dim INTEGER NOT NULL,
            fragment_count INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS vector_entries (
            evidence_id TEXT PRIMARY KEY,
            version_id TEXT NOT NULL,
            vector BLOB NOT NULL,
            source_eids TEXT
        )
        """
    )

    def missing(table: str, column: str) -> bool:
        return column not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}

    if missing("vector_versions", "generation") or missing("vector_entries", "source_eids"):
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if missing("vector_versions", "generation"):
                conn.execute(
                    "ALTER TABLE vector_versions ADD COLUMN generation TEXT NOT NULL DEFAULT ''"
                )
            if missing("vector_entries", "source_eids"):
                conn.execute("ALTER TABLE vector_entries ADD COLUMN source_eids TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_vector_version ON vector_entries(version_id)")
    return conn


def _normalize(vec: Sequence[float]) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm > 0:
        arr = arr / norm
    return arr


def clear_cache() -> None:
    with _cache_lock:
        _version_cache.clear()


def indexed_versions(model_name: str) -> set[str]:
    path = _db_path()
    if not path.exists():
        return set()
    with closing(_connect()) as conn, conn:
        rows = conn.execute(
            "SELECT version_id FROM vector_versions WHERE model_name = ?",
            (model_name,),
        ).fetchall()
        return {row[0] for row in rows}


def has_all_versions(version_ids: Sequence[str], model_name: str) -> bool:
    if not version_ids:
        return False
    required = set(version_ids)
    return required <= indexed_versions(model_name)


def upsert_version(
    version_id: str,
    model_name: str,
    items: Sequence[tuple[str, Sequence[float]] | tuple[str, Sequence[float], Sequence[str]]],
) -> int:
    dim = len(items[0][1]) if items else 0
    rows = []
    for item in items:
        chunk_id = item[0]
        vec = item[1]
        sources = list(item[2]) if len(item) == 3 and item[2] else [chunk_id]
        rows.append(
            (chunk_id, version_id, _normalize(vec).astype(np.float16).tobytes(), ",".join(sources))
        )
    with closing(_connect()) as conn, conn:
        conn.execute("DELETE FROM vector_entries WHERE version_id = ?", (version_id,))
        conn.executemany(
            "INSERT INTO vector_entries (evidence_id, version_id, vector, source_eids) "
            "VALUES (?, ?, ?, ?)",
            rows,
        )
        conn.execute(
            """
            INSERT INTO vector_versions (version_id, model_name, dim, fragment_count,generation)
            VALUES (?, ?, ?, ?,?)
            ON CONFLICT(version_id) DO UPDATE SET
                model_name = excluded.model_name,
                dim = excluded.dim,
                fragment_count = excluded.fragment_count, generation = excluded.generation
            """,
            (version_id, model_name, dim, len(rows), uuid4().hex),
        )
        conn.commit()
    db_key = str(_db_path().resolve())
    with _cache_lock:
        for key in list(_version_cache):
            if key[0] == db_key and key[1] == version_id:
                del _version_cache[key]
    return len(rows)


def delete_version(version_id: str) -> None:
    path = _db_path()
    if path.exists():
        with closing(_connect()) as conn, conn:
            conn.execute("DELETE FROM vector_entries WHERE version_id = ?", (version_id,))
            conn.execute("DELETE FROM vector_versions WHERE version_id = ?", (version_id,))
            conn.commit()
    db_key = str(path.resolve())
    with _cache_lock:
        for key in list(_version_cache):
            if key[0] == db_key and key[1] == version_id:
                del _version_cache[key]


def _load_version(
    conn: sqlite3.Connection, db_key: str, version_id: str, model_name: str
) -> tuple[list[list[str]], np.ndarray]:
    meta = conn.execute(
        "SELECT dim,generation FROM vector_versions WHERE version_id = ? AND model_name = ?",
        (version_id, model_name),
    ).fetchone()
    if not meta or meta[0] <= 0:
        return [], np.empty((0, 0), dtype=np.float32)
    cache_key = (db_key, version_id, model_name, meta[1])
    with _cache_lock:
        cached = _version_cache.get(cache_key)
        if cached is not None:
            _version_cache.move_to_end(cache_key)
            return cached
    dim = int(meta[0])
    rows = conn.execute(
        "SELECT evidence_id, vector, source_eids FROM vector_entries WHERE version_id = ?",
        (version_id,),
    ).fetchall()
    if not rows:
        return [], np.empty((0, dim), dtype=np.float32)
    sources_list = [r[2].split(",") if r[2] else [r[0]] for r in rows]
    mat = np.vstack([np.frombuffer(r[1], dtype=np.float16).astype(np.float32) for r in rows])
    result = (sources_list, mat)
    with _cache_lock:
        if mat.nbytes <= _MAX_MATRIX_BYTES:
            _version_cache[cache_key] = result
            _version_cache.move_to_end(cache_key)
            total = sum(v[1].nbytes for v in _version_cache.values())
            while len(_version_cache) > _MAX_VERSIONS or total > _MAX_MATRIX_BYTES:
                total -= _version_cache.popitem(last=False)[1][1].nbytes
    return result


def search(
    query_vector: Sequence[float],
    version_ids: Sequence[str],
    model_name: str,
    *,
    top_k: int = 20,
    allowed_evidence_ids: set[str] | None = None,
) -> list[tuple[str, str, float]]:
    if not version_ids or top_k <= 0 or not _db_path().exists():
        return []
    q = _normalize(query_vector)
    db_key = str(_db_path().resolve())
    best_by_eid: dict[str, tuple[str, float]] = {}
    with closing(_connect()) as conn, conn:
        conn.execute("BEGIN")
        for vid in version_ids:
            sources_list, mat = _load_version(conn, db_key, vid, model_name)
            if not sources_list or mat.shape[1] != q.shape[0]:
                continue
            sims = mat @ q
            for src_eids, score in zip(sources_list, sims.tolist(), strict=True):
                sc = float(score)
                for eid in src_eids:
                    if allowed_evidence_ids is not None and eid not in allowed_evidence_ids:
                        continue
                    prev = best_by_eid.get(eid)
                    if prev is None or sc > prev[1]:
                        best_by_eid[eid] = (vid, sc)
    scored = [(eid, vid, sc) for eid, (vid, sc) in best_by_eid.items()]
    scored.sort(key=lambda item: (-item[2], item[0]))
    return scored[:top_k]
