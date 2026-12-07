"""The ai-safety RAG engine: cascade selection over the two authority sources, plus the script side.

The selector is a pure function so every numeric edge case tests without mocks.
The engine turns one question into the matched chunk set: keywords, embedding, cascade,
the always-on script retrieval, a BM25 re-rank, and the top-K cut.
"""

import logging
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Sequence

from rank_bm25 import BM25Okapi

from agent.vector_store import SOURCES, ScoredChunk, VectorStore

log = logging.getLogger("agent.ai_safety")

AUTHORITY_SOURCES = SOURCES[:2]  # the AI Act, then the encyclical; the script runs separately
EMPTY_REPLY = ("No relevant information could be retrieved from the knowledge base. "
               "Please reframe the question on AI safety.")
WORD = re.compile(r"[a-z0-9§]+(?:[-'][a-z0-9]+)*", re.IGNORECASE)
STOPWORDS = frozenset("""a an and are as at be by does for from has have how in is it its of on or
that the this to was what when where which who whom why will with""".split())


@dataclass(frozen=True)
class CascadeParams:
    """Defaults agreed in the Phase 1 rounds; every value is calibratable in Phase 5."""

    bar: float = 0.70  # the accepted similarity level, starts high
    step: float = 0.10  # the bar's decrease per level
    floor: float = 0.10  # the chunk gate and the hard stop
    budget: float = 1.5  # accumulated similarity target
    script_bar: float = 0.70  # the script is corollary only: very close vectors
    script_cap: int = 2


def select(candidates: Dict[str, Sequence[ScoredChunk]], params: CascadeParams) -> List[ScoredChunk]:
    """The shared-bar cascade: both authority sources at every bar level, the AI Act first.

    The budget is an accumulated similarity target, filled from the closest chunk.
    When both sources yield nothing at a bar, the bar deepens and the budget shrinks proportionally.
    The floor is the chunk gate and the hard stop; the result may be empty.
    """
    budget, bar, kept = params.budget, params.bar, []
    while True:
        for source in AUTHORITY_SOURCES:
            for chunk in sorted(candidates.get(source, ()), key=_similarity, reverse=True):
                if chunk.similarity < params.floor:
                    break  # closest first: everything after sits below the floor too
                if chunk.similarity < bar or chunk in kept:
                    continue
                if budget <= 0:
                    return kept
                kept.append(chunk)
                budget -= chunk.similarity
            if budget <= 0:
                return kept
        bar -= params.step  # both sources empty at this bar: deepen
        budget *= bar / params.bar  # weaker matches are expected, so the target shrinks
        if bar < params.floor:
            return kept


def script_chunks(candidates: Iterable[ScoredChunk], params: CascadeParams) -> List[ScoredChunk]:
    """The always-on script retrieval: a very high bar, at most `script_cap` chunks, no budget."""
    hits = sorted((c for c in candidates if c.similarity >= params.script_bar),
                  key=_similarity, reverse=True)
    return hits[:max(0, params.script_cap)]


def _similarity(chunk: ScoredChunk) -> float:
    return chunk.similarity


def tokenize(text: str) -> List[str]:
    """Content words and legal markers (numbers, §), lower case; the BM25 terms of a text."""
    return [w.group(0).lower() for w in WORD.finditer(text) if w.group(0).lower() not in STOPWORDS]


class AiSafetyRAG:
    """Answers one ai-safety question from the vector store; the store and embedder are injected."""

    def __init__(self, store: VectorStore, embedder, llm, settings):
        self.store, self.embedder, self.llm = store, embedder, llm
        self.params = CascadeParams(bar=settings.ai_safety_bar, step=settings.ai_safety_bar_step,
                                    floor=settings.ai_safety_floor, budget=settings.ai_safety_budget,
                                    script_bar=settings.ai_safety_script_bar,
                                    script_cap=settings.ai_safety_script_cap)
        self.top_k = settings.ai_safety_top_k
        self.candidates = settings.ai_safety_candidates

    def retrieve(self, question: str) -> List[ScoredChunk]:
        """The matched chunks: the cascade over the authorities, plus close script chunks,
        re-sorted with BM25 over the matched set and cut at top-K. Empty when nothing matches."""
        vector = self.embedder.embed(question)
        kept = select({source: self.store.search(source, vector, self.candidates)
                       for source in AUTHORITY_SOURCES}, self.params)
        matched = kept + script_chunks(self.store.search("script", vector, self.candidates), self.params)
        if not matched:
            return []
        scores = BM25Okapi([tokenize(chunk.text) for chunk in matched]).get_scores(tokenize(question))
        ranked = [chunk for _, chunk in sorted(zip(scores, matched), key=_score, reverse=True)]
        return ranked[:self.top_k]

    def answer(self, question: str, trace) -> str:
        """The grounded reply: generation over the matched chunks, or the fixed reframe reply.
        A failed store or a failed generation falls back to the documents, never to the LLM's own facts."""
        try:
            chunks = self.retrieve(question)
        except Exception:
            log.exception("ai-safety retrieval failed")
            return EMPTY_REPLY
        trace.add("ai_safety_chunks", [chunk.locator for chunk in chunks])
        if not chunks:
            return EMPTY_REPLY
        try:
            return self.llm.chat([{"role": "system", "content": SYSTEM_PROMPT},
                                  {"role": "user", "content": _prompt(question, chunks)}],
                                 max_new_tokens=MAX_ANSWER_TOKENS)
        except Exception:
            log.exception("ai-safety generation failed")
            return f"{chunks[0].text} ({CITATIONS[chunks[0].source]}, {chunks[0].locator})"


def _score(pair) -> float:
    return pair[0]


CITATIONS = {"act": "Regulation", "encyclical": "Magnifica Humanitas", "script": "Course script"}
MAX_ANSWER_TOKENS = 150

SYSTEM_PROMPT = """You answer one question about AI regulation, AI safety or AI ethics, using only the \
passages given below. Use exactly those facts; never add facts of your own. The AI Act passages carry \
the core answer, encyclical passages are the second authority, and course script passages are corollary \
theory that may extend the core answer. Cite every fact with the locator given in brackets, in the \
shape (Regulation, Article 6(3)), (Magnifica Humanitas, paragraph 178) or (Course script, Ch. 12: \
Ethics in AI). Answer in one or two short sentences. If the passages do not answer the question, say so."""


def _prompt(question: str, chunks: List[ScoredChunk]) -> str:
    passages = "\n".join(f"[{i}] ({CITATIONS[c.source]}, {c.locator}): {c.text}"
                         for i, c in enumerate(chunks, 1))
    return f"Question: {question}\n\nPassages:\n{passages}"
