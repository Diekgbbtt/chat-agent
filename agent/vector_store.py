"""The seam between the ai-safety retrieval engine and the vector database: per-source ANN search.

The sqlite-vec adapter (agent.sqlite_vec_store) serves the bot; tests use the in-memory adapter.
Chunk embeddings carry no instruction prefix; question embeddings do (see agent.embedder).
"""

from dataclasses import dataclass
from math import sqrt
from operator import attrgetter
from typing import List, Protocol, Sequence, Tuple

SOURCES = ("act", "encyclical", "script")  # authority order: the AI Act first


@dataclass(frozen=True)
class Chunk:
    source: str  # one of SOURCES
    locator: str  # cite-ready: "Article 6(3)", "paragraph 178", "Ch. 12: Ethics in AI"
    text: str


@dataclass(frozen=True)
class ScoredChunk(Chunk):
    similarity: float  # cosine similarity in [0, 1]


class VectorStore(Protocol):
    def search(self, source: str, vector: Sequence[float], n: int) -> List[ScoredChunk]:
        """The n chunks of one source closest to the vector, closest first, unfiltered."""
        ...


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity in [0, 1]; an all-zero vector scores 0, never NaN."""
    dot = sum(x * y for x, y in zip(a, b))
    norm = sqrt(sum(x * x for x in a) * sum(y * y for y in b))
    return dot / norm if norm else 0.0


class InMemoryStore:
    """Test adapter: every chunk and its vector in memory, cosine computed on the fly."""

    def __init__(self, chunks: Sequence[Tuple[Chunk, Sequence[float]]]):
        self._chunks = [(chunk, list(vector)) for chunk, vector in chunks]

    def search(self, source: str, vector: Sequence[float], n: int) -> List[ScoredChunk]:
        scored = [ScoredChunk(chunk.source, chunk.locator, chunk.text, cosine(vector, held))
                  for chunk, held in self._chunks if chunk.source == source]
        return sorted(scored, key=attrgetter("similarity"), reverse=True)[:max(0, n)]
