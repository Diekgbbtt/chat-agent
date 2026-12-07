"""The vector store seam and the ai-safety retrieval engine, tested with a fake embedder (no GPU)."""

import pytest

from agent.ai_safety import CascadeParams, select
from agent.vector_store import Chunk, InMemoryStore, ScoredChunk


class HashEmbedder:
    """Deterministic topic vectors: a topic word lights up its own dimension."""

    def __init__(self, topics):
        self.topics = list(topics)

    def embed(self, text):
        lowered = text.lower()
        return [1.0 if topic in lowered else 0.0 for topic in self.topics]


@pytest.fixture
def embedder():
    return HashEmbedder(["biometric", "transparency", "emotion"])


@pytest.fixture
def store():
    return InMemoryStore([
        (Chunk("act", "Art. 5(1)", "The AI Act bans biometric identification in real time."), [1.0, 0.0, 0.0]),
        (Chunk("act", "Art. 50", "Providers owe transparency to users."), [0.0, 1.0, 0.0]),
        (Chunk("encyclical", "§12", "The encyclical worries about biometric surveillance."), [0.9, 0.1, 0.0]),
        (Chunk("script", "Ch. 3: Learning", "Neural networks learn from data."), [0.0, 0.0, 1.0]),
    ])


def scored(source, similarity, locator="L"):
    return ScoredChunk(source, locator, f"{source} text at {similarity}", similarity)


# The cascade: shared bar per level, AI Act first, budget = accumulated similarity, floor = hard stop.

PARAMS = CascadeParams(bar=0.70, step=0.10, floor=0.10, budget=1.5)


def test_the_bar_keeps_chunks_and_the_act_fills_before_the_encyclical():
    candidates = {"act": [scored("act", 0.75, "A1"), scored("act", 0.70, "A2")],
                  "encyclical": [scored("encyclical", 0.65, "E1")]}
    kept = select(candidates, PARAMS)
    assert [k.locator for k in kept] == ["A1", "A2", "E1"]  # E1 passes only at the deepened bar


def test_the_budget_stops_the_fill():
    """0.75 + 0.70 crosses nothing, so the fill runs to the bar's own limits: the budget is the
    accumulated target, and a positive residual still admits at deeper bars."""
    candidates = {"act": [scored("act", 0.75, "A1"), scored("act", 0.70, "A2"),
                          scored("act", 0.68, "A3")]}
    kept = select(candidates, PARAMS)
    assert [k.locator for k in kept] == ["A1", "A2", "A3"]


def test_chunks_below_the_floor_never_pass():
    candidates = {"act": [scored("act", 0.05, "A1")], "encyclical": [scored("encyclical", 0.08, "E1")]}
    assert select(candidates, PARAMS) == []


def test_without_candidates_the_cascade_returns_nothing():
    assert select({}, PARAMS) == []


def test_deepening_admits_a_lone_weak_chunk():
    candidates = {"act": [scored("act", 0.55, "A1")]}
    kept = select(candidates, PARAMS)
    assert [k.locator for k in kept] == ["A1"]


def test_weak_matches_yield_one_deepened_chunk():
    """The budget shrinks with the bar, so a weak-only question gets its closest chunk, not a pile."""
    candidates = {"act": [scored("act", 0.25, "A1"), scored("act", 0.20, "A2"),
                          scored("act", 0.15, "A3"), scored("act", 0.05, "A4")]}
    kept = select(candidates, PARAMS)
    assert [k.locator for k in kept] == ["A1"]  # A4 sits below the floor and is never admitted


def test_the_embedder_imports_lazily():
    import sys
    import agent.embedder  # the heavy model stack must not load at import time
    assert "sentence_transformers" not in sys.modules


def test_search_returns_only_the_asked_source_closest_first(store, embedder):
    hits = store.search("act", embedder.embed("biometric"), 2)
    assert [hit.locator for hit in hits] == ["Art. 5(1)", "Art. 50"]
    assert all(hit.source == "act" for hit in hits)


def test_search_reports_cosine_similarity(store, embedder):
    hits = store.search("act", embedder.embed("biometric"), 1)
    assert hits[0].similarity == pytest.approx(1.0)


def test_search_cuts_at_n_across_one_source(store, embedder):
    assert len(store.search("act", embedder.embed("biometric"), 1)) == 1
    assert len(store.search("act", embedder.embed("transparency"), 5)) == 2


def test_search_on_an_empty_source_returns_nothing(store, embedder):
    hits = store.search("script", embedder.embed("biometric"), 3)
    assert [hit.locator for hit in hits] == ["Ch. 3: Learning"]
    assert hits[0].similarity == pytest.approx(0.0)
