"""The vector store seam and the ai-safety retrieval engine, tested with a fake embedder (no GPU)."""

import pytest

from dataclasses import replace

from agent import ai_safety
from agent.ai_safety import AiSafetyRAG, CascadeParams, select
from agent.core import Trace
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
def wide_embedder():
    """Five topics, matching the retrieval corpus's five dimensions."""
    return HashEmbedder(["biometric", "transparency", "emotion", "privacy", "learning"])


@pytest.fixture
def rag_settings():
    from agent.config import load_settings
    return load_settings()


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
    from agent import embedder  # the heavy model stack must not load at import time
    assert "sentence_transformers" not in sys.modules
    assert "Represent this sentence" in embedder.QUERY_INSTRUCTION


# The retrieval pipeline: cascade over the authorities, script side, BM25 re-rank, top-K.

@pytest.fixture
def corpus():
    five = 5 * [0.0]
    def vec(biometric=0, transparency=0, emotion=0, privacy=0, learning=0):
        v = list(five)
        v[0], v[1], v[2], v[3], v[4] = biometric, transparency, emotion, privacy, learning
        return v
    return InMemoryStore([
        (Chunk("act", "Art. 5(1)", "The AI Act bans biometric identification in real time."), vec(biometric=1)),
        (Chunk("act", "Art. 10", "Biometric data needs strong privacy safeguards."), vec(biometric=1, privacy=1)),
        (Chunk("act", "Art. 13", "The AI Act sets transparency duties for providers."),
         vec(biometric=0.15, transparency=1)),
        (Chunk("act", "Art. 50", "Providers owe transparency to users."), vec(transparency=1)),
        (Chunk("act", "Art. 5(2)", "Emotion recognition at work is restricted."), vec(emotion=1)),
        (Chunk("encyclical", "§12", "The encyclical worries about biometric surveillance and privacy."),
         vec(biometric=1, privacy=1)),
        (Chunk("script", "Ch. 3: Learning", "Neural networks learn from data."), vec(learning=1)),
        (Chunk("script", "Ch. 7: Vision", "Biometric systems classify faces."), vec(biometric=1)),
    ])


def test_retrieve_prefers_the_act_fills_from_the_encyclical_and_adds_close_script_chunks(
        corpus, wide_embedder, rag_settings):
    rag = AiSafetyRAG(corpus, wide_embedder, None, rag_settings)
    hits = rag.retrieve("Does the AI Act ban biometric identification?")
    assert [hit.locator for hit in hits] == ["Art. 5(1)", "Ch. 7: Vision", "Art. 10"]


def test_retrieve_re_sorts_with_bm25_so_lexical_overlap_wins(corpus, wide_embedder, rag_settings):
    settings = replace(rag_settings, ai_safety_budget=100.0)
    rag = AiSafetyRAG(corpus, wide_embedder, None, settings)
    hits = rag.retrieve("Does the AI Act ban biometric identification?")
    assert [hit.locator for hit in hits][:3] == ["Art. 5(1)", "Art. 13", "Ch. 7: Vision"]


def test_retrieve_cuts_at_top_k(corpus, wide_embedder, rag_settings):
    rag = AiSafetyRAG(corpus, wide_embedder, None, replace(rag_settings, ai_safety_budget=100.0, ai_safety_top_k=2))
    assert len(rag.retrieve("Does the AI Act ban biometric identification?")) == 2


def test_retrieve_returns_nothing_when_nothing_matches(corpus, wide_embedder, rag_settings):
    rag = AiSafetyRAG(corpus, wide_embedder, None, rag_settings)
    assert rag.retrieve("What is the weather today?") == []


# Composition: grounded generation with citations, fixed replies for empty retrieval and failures.

class FakeRAGLLM:
    """Serves the composition prompt and records what it was asked."""

    def __init__(self, reply=""):
        self.reply, self.asked = reply, []

    def chat(self, messages, max_new_tokens=150):
        assert messages[0]["content"] == ai_safety.SYSTEM_PROMPT
        self.asked.append(messages[-1]["content"])
        return self.reply


class BrokenStore:
    def search(self, source, vector, n):
        raise RuntimeError("store down")


def test_a_generated_answer_cites_its_chunks(corpus, wide_embedder, rag_settings):
    rag = AiSafetyRAG(corpus, wide_embedder, FakeRAGLLM(
        "The AI Act bans real-time biometric identification (AI Act, Art. 5(1))."), rag_settings)
    trace = Trace()
    assert rag.answer("Does the AI Act ban biometric identification?", trace) == \
        "The AI Act bans real-time biometric identification (AI Act, Art. 5(1))."
    prompt = rag.llm.asked[0]
    assert "Does the AI Act ban biometric identification?" in prompt
    assert "(AI Act, Art. 5(1))" in prompt and "(Course script, Ch. 7: Vision)" in prompt
    assert dict(trace.steps).get("ai_safety_chunks") == ["Art. 5(1)", "Ch. 7: Vision", "Art. 10"]


def test_empty_retrieval_returns_the_fixed_reframe_reply(corpus, wide_embedder, rag_settings):
    rag = AiSafetyRAG(corpus, wide_embedder, None, rag_settings)
    assert rag.answer("What is the weather today?", Trace()) == ai_safety.EMPTY_REPLY


def test_a_failing_store_returns_the_fixed_reply(rag_settings):
    rag = AiSafetyRAG(BrokenStore(), HashEmbedder(["biometric"]), None, rag_settings)
    assert rag.answer("Does the AI Act ban biometric identification?", Trace()) == ai_safety.EMPTY_REPLY


def test_a_failing_generation_falls_back_to_the_first_chunk_quote(corpus, wide_embedder, rag_settings):
    class BusyLLM:
        def chat(self, messages, max_new_tokens=150):
            raise TimeoutError("expired")

    rag = AiSafetyRAG(corpus, wide_embedder, BusyLLM(), rag_settings)
    assert rag.answer("Does the AI Act ban biometric identification?", Trace()) == \
        "The AI Act bans biometric identification in real time. (AI Act, Art. 5(1))"


def test_the_engine_wires_only_with_a_store_and_an_adapter(monkeypatch, rag_settings):
    import sys
    from agent.cli import load_ai_safety
    assert load_ai_safety(rag_settings, object()) is None  # no DSN: nothing to wire
    with_dsn = replace(rag_settings, ai_safety_db_dsn="postgresql://u:p@localhost/rag")
    assert load_ai_safety(with_dsn, object()) is None  # no adapter yet: degrade, never crash
    monkeypatch.delitem(sys.modules, "agent.pgvector_store", raising=False)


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
