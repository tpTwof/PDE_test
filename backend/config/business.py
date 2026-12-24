import tomllib

from .paths import ROOT

with (ROOT / "config" / "retrieval.toml").open("rb") as file:
    options = tomllib.load(file)

TOP_K = options["top_k"]
RRF_K = options["rrf_k"]
EVIDENCE_LIMIT = options["evidence_limit"]
GENERATION = options["generation"]
if not 1 <= EVIDENCE_LIMIT <= TOP_K or RRF_K < 0:
    raise ValueError("检索参数无效，请检查 config/retrieval.toml")
