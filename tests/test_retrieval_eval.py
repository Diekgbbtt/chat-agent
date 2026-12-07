"""The retrieval evaluation: NDCG@K per query and per source, latency percentiles, variance."""

import math

import pytest

from agent.retrieval_eval import ndcg_at_k, passes_gate, per_source, run


JUDGED = {"act:A": 3, "act:B": 2, "encyclical:C": 1}


def test_ndcg_matches_a_worked_example():
    retrieved = [("act:A", 0.9), ("encyclical:C", 0.8), ("act:B", 0.7)]
    # gains: rel 3 -> 7, rel 2 -> 3, rel 1 -> 1
    dcg = 7 + 1 / math.log2(3) + 3 / math.log2(4)
    idcg = 7 + 3 / math.log2(3) + 1 / math.log2(4)
    assert ndcg_at_k(JUDGED, retrieved, k=8) == pytest.approx(dcg / idcg, abs=1e-6)


def test_ndcg_penalizes_a_missed_relevant_chunk():
    retrieved = [("encyclical:C", 0.9), ("act:B", 0.8)]
    dcg = 1 + 3 / math.log2(3)
    idcg = 7 + 3 / math.log2(3) + 1 / math.log2(4)
    assert ndcg_at_k(JUDGED, retrieved, k=8) == pytest.approx(dcg / idcg, abs=1e-6)


def test_ndcg_is_zero_without_relevant_results():
    assert ndcg_at_k({"act:A": 0}, [("act:A", 0.9)], k=8) == 0.0
    assert ndcg_at_k({}, [("act:A", 0.9)], k=8) == 0.0


def test_ndcg_cuts_the_ideal_at_k():
    judged = {f"act:{i}": 3 for i in range(10)}
    retrieved = [(f"act:{i}", 0.9) for i in range(3)]
    # ideal: 8 chunks at gain 7; achieved: 3 of them: 2.13093/3.95346, hand-computed
    assert ndcg_at_k(judged, retrieved, k=8) == pytest.approx(0.5392, abs=1e-3)


def test_per_source_scores_one_source_at_a_time():
    retrieved = [("act:A", 0.9), ("encyclical:C", 0.8), ("act:B", 0.7)]
    scores = per_source(JUDGED, retrieved, k=8)
    assert scores["act"] == pytest.approx(1.0)  # both act chunks retrieved in ideal order
    assert scores["encyclical"] == pytest.approx(1.0)  # the single encyclical chunk retrieved


def test_run_reports_mean_variance_and_percentiles():
    def retrieve(query):
        return [("act:A", 0.9), ("encyclical:C", 0.8), ("act:B", 0.7)]

    cases = [{"id": "q1", "query": "Does the AI Act ban biometric identification?", "judged": JUDGED}]
    report = run(cases, retrieve, k=8, runs=3)
    assert report["queries"]["q1"]["ndcg"] == pytest.approx(0.9722, abs=1e-3)  # the worked example's score
    assert report["mean_ndcg"] == report["queries"]["q1"]["ndcg"]
    assert report["ndcg_rsd"] == 0.0  # deterministic retrieval: no variance across runs
    assert report["latency_p50"] <= report["latency_p95"] <= report["latency_max"]
    assert report["latency_rsd"] >= 0.0  # microsecond fakes carry timer noise; the gate is a pure check
    assert report["runs"] == 3
    assert report["sources"]["act"] == pytest.approx(1.0)  # both act chunks sit in ideal order
    assert report["sources"]["encyclical"] == pytest.approx(1.0)


def test_the_variance_gate_uses_the_five_percent_rule():
    stable = {"ndcg_rsd": 0.01, "latency_rsd": 0.03}
    noisy = {"ndcg_rsd": 0.01, "latency_rsd": 0.07}
    drifting = {"ndcg_rsd": 0.06, "latency_rsd": 0.01}
    assert passes_gate(stable) and not passes_gate(noisy) and not passes_gate(drifting)
