"""The ai-safety RAG engine: cascade selection over the two authority sources, plus the script side.

The selector is a pure function so every numeric edge case tests without mocks.
"""

from dataclasses import dataclass
from typing import Dict, Iterable, List, Sequence

from agent.vector_store import SOURCES, ScoredChunk

AUTHORITY_SOURCES = SOURCES[:2]  # the AI Act, then the encyclical; the script runs separately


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
