"""The vector store seam and the ai-safety retrieval engine, tested with a fake embedder (no GPU)."""

import pytest

from dataclasses import replace

from agent import ai_safety
from agent.ai_safety import AiSafetyRAG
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


# The source choice: the AI Act answers unless the encyclical is closer; nothing below the floor.

def test_the_encyclical_answers_only_when_it_is_closer(rag_settings):
    store = InMemoryStore([
        (Chunk("act", "Art. 50", "Providers owe transparency to users."), [0.0, 1.0]),
        (Chunk("encyclical", "§178", "Data has become the new rare earth."), [1.0, 0.0]),
    ])
    rag = AiSafetyRAG(store, HashEmbedder(["rare earth", "transparency"]), None, rag_settings)
    assert [c.locator for c in rag.retrieve("What is compared to rare earths?")] == ["§178"]
    assert [c.locator for c in rag.retrieve("Who owes transparency?")] == ["Art. 50"]


def test_rerank_lets_keyword_overlap_break_near_ties():
    close = ScoredChunk("act", "A", "Rules on biometric identification.", 0.80)
    fines = ScoredChunk("act", "B", "Administrative fines of up to EUR 35 000 000.", 0.79)
    other = ScoredChunk("act", "C", "Providers keep technical documentation.", 0.70)
    assert [c.locator for c in ai_safety.rerank("What are the fines?", [close, fines, other])] == ["B", "A", "C"]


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


def test_retrieve_takes_the_act_re_ranked_and_adds_close_script_chunks(corpus, wide_embedder, rag_settings):
    rag = AiSafetyRAG(corpus, wide_embedder, None, rag_settings)
    hits = [hit.locator for hit in rag.retrieve("Does the AI Act ban biometric identification?")]
    assert hits[:2] == ["Art. 5(1)", "Art. 10"]
    assert hits[-1] == "Ch. 7: Vision" and "§12" not in hits and "Ch. 3: Learning" not in hits


def test_retrieve_cuts_the_answering_source_at_top_k(corpus, wide_embedder, rag_settings):
    rag = AiSafetyRAG(corpus, wide_embedder, None, replace(rag_settings, ai_safety_top_k=2))
    assert [hit.source for hit in rag.retrieve("Does the AI Act ban biometric identification?")] == \
        ["act", "act", "script"]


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
    assert "(Regulation, Art. 5(1))" in prompt and "(Course script, Ch. 7: Vision)" in prompt
    chunks = dict(trace.steps).get("ai_safety_chunks")
    assert chunks[0] == "Art. 5(1)" and chunks[-1] == "Ch. 7: Vision"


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
        "The AI Act bans biometric identification in real time. (Regulation, Art. 5(1))"


def test_the_engine_wires_only_with_a_store_file(rag_settings, tmp_path):
    from agent.cli import load_ai_safety
    missing = replace(rag_settings, ai_safety_store_path=str(tmp_path / "missing.sqlite"))
    assert load_ai_safety(missing, object()) is None  # no store file: degrade, never crash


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


def test_a_reply_cut_at_the_token_limit_ends_at_its_last_finished_sentence():
    assert ai_safety.complete("It is banned (Regulation, Article 5(1)). Schools are cov") == \
        "It is banned (Regulation, Article 5(1))."
    assert ai_safety.complete("Up to EUR 35 000 000. (Regulation, Article 99(3)) And then som") == \
        "Up to EUR 35 000 000. (Regulation, Article 99(3))"
    assert ai_safety.complete("No (Magnifica Humanitas, paragraph 198). See (Regulation, Article 5(1)") == \
        "No (Magnifica Humanitas, paragraph 198)."
    assert ai_safety.complete("A finished answer (Regulation, Article 4).") == \
        "A finished answer (Regulation, Article 4)."


def test_a_store_built_with_another_model_keeps_ai_safety_answers_off(rag_settings, tmp_path):
    import sqlite3
    from agent.cli import load_ai_safety
    path = tmp_path / "rag.sqlite"
    db = sqlite3.connect(path)
    db.executescript("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);"
                     "INSERT INTO meta VALUES ('model', 'BAAI/bge-small-en-v1.5');")
    db.close()
    assert load_ai_safety(replace(rag_settings, ai_safety_store_path=str(path)), object()) is None
