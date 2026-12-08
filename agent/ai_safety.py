"""The ai-safety RAG engine: the AI Act first, the encyclical as fallback, the course script as extra context.

The source whose closest chunk is closer to the question answers it; the AI Act wins ties, so the encyclical
answers only what the Act does not cover. Its candidates are re-ranked by vector similarity plus BM25 keyword
overlap and cut at top-K; script chunks join when the script is at least as close as the answering source.
"""

import logging
import re
from typing import List, Sequence

from rank_bm25 import BM25Okapi

from agent.vector_store import ScoredChunk, VectorStore

log = logging.getLogger("agent.ai_safety")

EMPTY_REPLY = ("No relevant information could be retrieved from the knowledge base. "
               "Please reframe the question on AI safety.")
KEYWORD_WEIGHT = 0.1  # the best BM25 match adds this much to its cosine similarity
CITATION = r"\((?:[^()]|\([^()]*\))*\)"  # "(Regulation, Article 99(3))"
SENTENCE_END = re.compile(rf"[.!?](?:\s*{CITATION})?(?=\s+[A-Z]|\s*$)|{CITATION}(?=\s+[A-Z])")
WORD = re.compile(r"[a-z0-9§]+(?:[-'][a-z0-9]+)*", re.IGNORECASE)
STOPWORDS = frozenset("""a an and are as at be by does for from has have how in is it its of on or
that the this to was what when where which who whom why will with""".split())


def tokenize(text: str) -> List[str]:
    """Content words and legal markers (numbers, §), lower case, plural -s dropped; the BM25 terms of a text."""
    words = (w.group(0).lower() for w in WORD.finditer(text))
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
            for w in words if w not in STOPWORDS]


def rerank(question: str, candidates: Sequence[ScoredChunk]) -> List[ScoredChunk]:
    """Closest first by cosine similarity plus normalised BM25 overlap with the question."""
    if not candidates:
        return []
    keywords = BM25Okapi([tokenize(c.text) for c in candidates]).get_scores(tokenize(question))
    top = max(keywords) or 1.0
    scored = sorted(zip(candidates, keywords), key=lambda p: p[0].similarity + KEYWORD_WEIGHT * p[1] / top,
                    reverse=True)
    return [chunk for chunk, _ in scored]


class AiSafetyRAG:
    """Answers one ai-safety question from the vector store; the store and embedder are injected."""

    def __init__(self, store: VectorStore, embedder, llm, settings):
        self.store, self.embedder, self.llm = store, embedder, llm
        self.top_k = settings.ai_safety_top_k
        self.candidates = settings.ai_safety_candidates
        self.floor = settings.ai_safety_floor
        self.script_cap = settings.ai_safety_script_cap

    def retrieve(self, question: str) -> List[ScoredChunk]:
        """The chunks to answer from: the answering source's top-K, then close script chunks.
        Empty when even the closest chunk is below the floor."""
        vector = self.embedder.embed(question)
        found = {source: self.store.search(source, vector, self.candidates) for source in ("act", "encyclical")}
        best = {source: chunks[0].similarity if chunks else 0.0 for source, chunks in found.items()}
        source = "act" if best["act"] >= best["encyclical"] else "encyclical"
        if best[source] < self.floor:
            return []
        script = [c for c in self.store.search("script", vector, self.script_cap) if c.similarity >= best[source]]
        return rerank(question, found[source])[:self.top_k] + script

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
            return complete(self.llm.chat([{"role": "system", "content": SYSTEM_PROMPT},
                                           {"role": "user", "content": _prompt(question, chunks)}],
                                          max_new_tokens=MAX_ANSWER_TOKENS))
        except Exception:
            log.exception("ai-safety generation failed")
            return f"{chunks[0].text} ({CITATIONS[chunks[0].source]}, {chunks[0].locator})"


CITATIONS = {"act": "Regulation", "encyclical": "Magnifica Humanitas", "script": "Course script"}
MAX_ANSWER_TOKENS = 250


def complete(reply: str) -> str:
    """The reply up to its last finished sentence, so a generation stopped at the token limit never shows
    a half word or a half citation; a reply without any finished sentence stays as it is."""
    reply = reply.strip()
    if reply[-1:] in (".", "!", "?", ")") and reply.count("(") == reply.count(")"):
        return reply
    ends = [m.end() for m in SENTENCE_END.finditer(reply)]
    return reply[:ends[-1]] if ends else reply


SYSTEM_PROMPT = """You answer one question about AI regulation, AI safety or AI ethics for a chat user, \
using only the document excerpts below. Use exactly their facts and never add facts of your own. Pick the \
excerpts that answer the question, wherever they are in the list, and ignore the others. Answer \
only what the question asks, in one or two short, natural sentences: no background, no related rules, \
no repetition. Keep the numbers, conditions and exceptions that belong to the answer. When the question \
asks for kinds, types or a list, name every item the excerpt gives. End every sentence \
with the reference of the excerpt that states its fact, exactly as given in brackets, e.g. \
(Regulation, Article 6(3)), (Magnifica Humanitas, paragraph 178) or (Course script, Ch. 12: Ethics in AI). \
Never mention excerpts, passages or documents you were given. If no excerpt answers the question, reply \
only: "I couldn't find that in the AI Act or the other documents I know." """


def _prompt(question: str, chunks: List[ScoredChunk]) -> str:
    excerpts = "\n".join(f"[{i}] ({CITATIONS[c.source]}, {c.locator}): {c.text}"
                         for i, c in enumerate(chunks, 1))
    return f"Question: {question}\n\nExcerpts:\n{excerpts}"
