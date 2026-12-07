"""The vector store seam and the ai-safety retrieval engine, tested with a fake embedder (no GPU)."""

import pytest

from agent.vector_store import Chunk, InMemoryStore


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
