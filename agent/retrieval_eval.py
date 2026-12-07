"""Retrieval evaluation for the ai-safety RAG: python -m agent.retrieval_eval [files...] [-v]

Each line of evals/ai_safety_retrieval.jsonl is
    {"id": ..., "query": ..., "judged": {"act:Art. 5(1)": 3, "encyclical:§12": 2, ...}}
with grades 0-3: 0 irrelevant, 1 tangential, 2 supportive, 3 directly answers.
A judgment key is the chunk's `source:locator`.

The metric is NDCG@K with exponential gain (2^rel - 1) and a log2 discount, the ideal DCG over all
judged chunks, truncated at K. scikit-learn's ndcg_score cannot express this (its ideal DCG is aligned
to the scored list, so never-retrieved relevant chunks would leak into the achieved score), so the
formula is computed here and tested against worked examples.

The report holds NDCG per query and per source, latency percentiles against the reply timeout, and the
relative standard deviation across repeated runs; the gate is 5 percent.
"""

import argparse
import json
import math
import statistics
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Sequence, Tuple

from agent.config import PROJECT_ROOT, load_settings

VARIANCE_GATE = 0.05  # relative standard deviation both metrics must stay under
JUDGMENT_KEY = ":"  # "source:locator"


def ndcg_at_k(judged: Dict[str, int], retrieved: Sequence[Tuple[str, float]], k: int) -> float:
    """NDCG@K over the judged chunk grades; retrieved chunks without a judgment count as grade 0."""
    gains = [2 ** judged.get(key, 0) - 1 for key, _ in retrieved[:k]]
    dcg = sum(gain / math.log2(rank + 2) for rank, gain in enumerate(gains))
    ideal = sorted((2 ** grade - 1 for grade in judged.values()), reverse=True)[:k]
    idcg = sum(gain / math.log2(rank + 2) for rank, gain in enumerate(ideal))
    return dcg / idcg if idcg else 0.0


def per_source(judged: Dict[str, int], retrieved: Sequence[Tuple[str, float]], k: int) -> Dict[str, float]:
    """NDCG@K restricted to one source at a time: the judged and retrieved chunks of that source only."""
    names = sorted({key.split(JUDGMENT_KEY, 1)[0] for key in judged} |
                   {key.split(JUDGMENT_KEY, 1)[0] for key, _ in retrieved})
    scores = {}
    for source in names:
        source_judged = {key: grade for key, grade in judged.items() if key.split(JUDGMENT_KEY, 1)[0] == source}
        source_retrieved = [(key, sim) for key, sim in retrieved if key.split(JUDGMENT_KEY, 1)[0] == source]
        scores[source] = ndcg_at_k(source_judged, source_retrieved, k)
    return scores


def run(cases: List[dict], retrieve: Callable[[str], Sequence[Tuple[str, float]]],
        k: int, runs: int = 3) -> dict:
    """Repeats every case `runs` times; reports NDCG per query and per source, latency, and variance."""
    queries, per_case_retrieved, latencies = {}, {}, []
    run_means = [[] for _ in range(max(1, runs))]
    for case in cases:
        judged = case.get("judged") or {}
        scores, case_latencies, case_retrieved = [], [], None
        for index in range(runs):
            start = time.perf_counter()
            retrieved = retrieve(case["query"])
            case_latencies.append(time.perf_counter() - start)
            case_retrieved = [(key, sim) for key, sim in retrieved]
            scores.append(ndcg_at_k(judged, case_retrieved, k))
            run_means[index].append(scores[-1])
        latencies += case_latencies
        per_case_retrieved[case["id"]] = case_retrieved
        queries[case["id"]] = {"ndcg": statistics.mean(scores), "runs": scores, "latency_s": case_latencies}
    source_names = sorted({key.split(JUDGMENT_KEY, 1)[0] for case in cases for key in case.get("judged") or {}} |
                          {key.split(JUDGMENT_KEY, 1)[0]
                           for retrieved in per_case_retrieved.values() for key, _ in retrieved})
    sources = {}
    for source in source_names:
        scores = [per_source(case.get("judged") or {}, per_case_retrieved[case["id"]], k).get(source, 0.0)
                  for case in cases]
        sources[source] = statistics.mean(scores)
    mean_ndcg = statistics.mean(q["ndcg"] for q in queries.values()) if queries else 0.0
    run_aggregates = [statistics.mean(index_scores) for index_scores in run_means if index_scores]
    return {
        "k": k, "runs": runs, "queries": queries, "sources": sources,
        "mean_ndcg": mean_ndcg,
        "ndcg_rsd": _rsd(run_aggregates),
        "latency_p50": _percentile(latencies, 0.50), "latency_p95": _percentile(latencies, 0.95),
        "latency_max": max(latencies, default=0.0), "latency_rsd": _rsd(latencies),
    }


def passes_gate(report: dict) -> bool:
    """The quality gate: NDCG and latency variance both stay under 5 percent."""
    return report["ndcg_rsd"] < VARIANCE_GATE and report["latency_rsd"] < VARIANCE_GATE


def _rsd(values: Sequence[float]) -> float:
    """Relative standard deviation; 0 when fewer than two values or an all-equal set."""
    if len(values) < 2 or not any(values):
        return 0.0
    mean = statistics.mean(values)
    return statistics.stdev(values) / mean if mean else 0.0


def _percentile(sorted_values: Sequence[float], share: float) -> float:
    if not sorted_values:
        return 0.0
    values = sorted(sorted_values)
    index = min(len(values) - 1, math.ceil(share * len(values)) - 1)
    return values[max(0, index)]


def build_retrieve(settings=None) -> Callable[[str], Sequence[Tuple[str, float]]]:
    """The retrieval-only engine; needs the store file written by agent.build_rag."""
    settings = settings or load_settings()
    if not Path(settings.ai_safety_store_path).is_file():
        raise SystemExit("Build the store first (python -m agent.build_rag) to run the retrieval evaluation.")
    from agent.ai_safety import AiSafetyRAG
    from agent.embedder import BgeEmbedder
    from agent.sqlite_vec_store import SqliteVecStore
    rag = AiSafetyRAG(SqliteVecStore(settings.ai_safety_store_path),
                      BgeEmbedder(settings.ai_safety_embed_model, settings.ai_safety_embed_revision),
                      None, settings)
    return rag.retrieve


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    files = [Path(f) for f in args.files] or sorted((PROJECT_ROOT / "evals").glob("ai_safety_retrieval*.jsonl"))
    cases = [json.loads(line) for f in files for line in Path(f).read_text(encoding="utf-8").splitlines()
             if line.strip()]
    if not cases:
        print("No evaluation cases found. Fill evals/ai_safety_retrieval.jsonl first.")
        return 1

    settings = load_settings()
    retrieve = build_retrieve(settings)
    report = run(cases, retrieve, k=settings.ai_safety_top_k)
    print(f"NDCG@{report['k']} mean {report['mean_ndcg']:.3f}, "
          f"per source: {', '.join(f'{s} {v:.3f}' for s, v in report['sources'].items())}")
    for query_id, q in report["queries"].items():
        detail = f" NDCG@{report['k']} {q['ndcg']:.3f} latency {[round(l, 2) for l in q['latency_s']]}"
        print(f"{'PASS' if q['ndcg'] > 0 else 'WEAK'} {query_id}:{detail}" if args.verbose else
              f"{query_id}: NDCG {q['ndcg']:.3f}")
    print(f"Latency s: p50 {report['latency_p50']:.2f}, p95 {report['latency_p95']:.2f}, "
          f"max {report['latency_max']:.2f}")
    stable = passes_gate(report)
    print(f"Variance gate ({VARIANCE_GATE:.0%}): NDCG rsd {report['ndcg_rsd']:.1%}, "
          f"latency rsd {report['latency_rsd']:.1%} -> {'PASS' if stable else 'FAIL'}")
    return 0 if stable else 1


if __name__ == "__main__":
    sys.exit(main())
