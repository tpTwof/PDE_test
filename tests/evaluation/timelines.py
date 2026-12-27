"""Aggregate safe turn_timing, tcp_timing and browser_timing JSON lines by clock."""

import argparse
import json
from collections import Counter, defaultdict
from math import ceil
from pathlib import Path
from statistics import median


def distribution(values):
    data = sorted(v for v in values if v is not None)
    if not data:
        return {"n": 0, "p50": None, "p95": None}
    return {
        "n": len(data),
        "p50": round(median(data), 2),
        "p95": round(data[ceil(len(data) * 0.95) - 1], 2),
    }


def union(spans):
    end = total = 0
    for s in sorted(spans, key=lambda s: s["start_ms"]):
        total += max(0, s["end_ms"] - max(end, s["start_ms"]))
        end = max(end, s["end_ms"])
    return total


def server_sample(record):
    spans = record["spans"]
    groups = defaultdict(list)
    for s in spans:
        groups[s["name"]].append(s)
    elapsed = record["elapsed_ms"]
    waits = union(s for s in spans if s["name"].endswith("_wait"))
    data = {
        "elapsed": elapsed,
        "unattributed": max(0, elapsed - union(spans)),
        "wait_pct": 100 * waits / elapsed if elapsed else None,
    }
    for name in ("l1_model", "l2_model", "retrieval", "generate", "verify", "commit"):
        if name in groups:
            data[name] = union(groups[name])
    if groups["delta_write"]:
        d = min(groups["delta_write"], key=lambda s: s["end_ms"])
        data["first_write"] = d["end_ms"]
        for s in groups["generate_request"]:
            if (s.get("part_no"), s.get("attempt")) == (d.get("part_no"), d.get("attempt")):
                data["request_to_delta"] = d["end_ms"] - s["start_ms"]
    return data


def aggregate(lines):
    groups = defaultdict(list)
    counts = Counter()
    for line in lines:
        kind, _, payload = line.partition(" ")
        if kind not in {"tcp_timing", "turn_timing", "browser_timing"}:
            if kind == "failed":
                counts["probe_failed"] += 1
            continue
        row = json.loads(payload)
        if kind == "turn_timing":
            counts[row["status"]] += 1
            counts["replays"] += int(row["replay"])
            counts["fallback"] += int(any(s["name"] == "planning_fallback" for s in row["spans"]))
            counts["rerank_degraded"] += int(
                any(
                    s.get("rerank_status") in {"unavailable", "timeout", "failed", "busy"}
                    for s in row["spans"]
                )
            )
            kind += "_replay" if row["replay"] else "_cold" if row["cold"] else "_warm"
            row = server_sample(row)
        else:
            counts[kind + "_replaced"] += int(row.get("replaced", False))
            counts[kind + "_failed"] += int(
                row.get("ok") is False or row.get("outcome") in {"failed", "cancelled"}
            )
            counts[kind + "_no_delta"] += int("delta" not in row.get("frames", row))
        groups[kind].append({k: v for k, v in row.items() if type(v) in (float, int)})
    return {
        "counts": dict(counts),
        "groups": {
            k: {
                "total": len(rows),
                **{
                    field: distribution([r.get(field) for r in rows])
                    for field in sorted(set().union(*rows))
                },
            }
            for k, rows in groups.items()
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args()
    print(
        json.dumps(
            aggregate(line for f in args.files for line in f.read_text("utf8").splitlines()),
            indent=2,
        )
    )
