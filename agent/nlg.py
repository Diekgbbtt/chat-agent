"""Turning graph values into text."""

import re
from typing import Iterable, List, Optional

from agent.kg import Term

SHORT_PREFIXES = {"http://www.wikidata.org/entity/": "", "http://www.wikidata.org/prop/direct/": "",
                  "http://ddis.ch/atai/": "ddis:"}
ANSWER_LIMIT = 50
LIST_CAP = 6  # longer answers are summarised: "21 in total, including ..."
SHOWN_OF_LONG = 5


def short_iri(iri: str) -> str:
    for prefix, short in SHORT_PREFIXES.items():
        if iri.startswith(prefix):
            return short + iri[len(prefix):]
    return iri


def format_term(term: Optional[Term]) -> str:
    if term is None:
        return "-"
    if term.kind == "iri":
        return short_iri(term.value)
    return term.value.removesuffix("T00:00:00Z")


def join_and(items: Iterable[str]) -> str:
    """["a"] -> "a", ["a", "b"] -> "a and b", ["a", "b", "c"] -> "a, b, and c" (titles may contain "and")."""
    items = list(items)
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]


def _named(value: str) -> str:
    """A graph value as words; an entity without a name in the graph keeps its Wikidata ID, said as such."""
    if re.fullmatch(r"Q\d+", value):
        return f"someone my knowledge graph has no name for (Wikidata {value})"
    return value


def sentence(subject: str, values: List[str], total: int = 0, kind: str = "lookup") -> str:
    """ "The director of Inception is Christopher Nolan." from the request in words and the graph values."""
    if kind == "claim":
        return f"{values[0]}."
    subject = subject[:1].upper() + subject[1:]
    values = [_named(v) for v in values]
    total = max(total, len(values))
    if total > LIST_CAP:
        return f"{subject}: {total} in total, including {join_and(values[:SHOWN_OF_LONG])}."
    if total == 1:
        return f"{subject} is {values[0]}."
    return f"{subject}: {join_and(values)}."


def answer(values: List[str], limit: int = ANSWER_LIMIT) -> str:
    """Serializes at most `limit` values; the caller orders them by relevance."""
    return f"The factual answer is: {join_and(values[:limit])}"


def no_entity() -> str:
    return "I'm not sure which movie or person you mean. Could you put the title in quotes, e.g. Who directed 'Jaws'?"


def no_relation(entity: str) -> str:
    return f"I found {entity}, but I'm not sure what you'd like to know. You can ask about its director, cast, genre, ..."


def no_facts(relation: str, entity: str) -> str:
    return f"Sorry, my knowledge graph has no information about the {relation} of {entity}."


def no_match() -> str:
    return "Sorry, my knowledge graph has no matching information."


def unknown_entity(name: str) -> str:
    return f"Sorry, I couldn't find {name} in my knowledge graph."


def no_property() -> str:
    return "Sorry, my knowledge graph doesn't have that kind of information."


def capabilities() -> str:
    return ("Hi! I can answer questions about movies, e.g. who directed or starred in a film, recommend movies "
            "you might like, and answer questions about AI regulation, safety and ethics.")


def keep_friendly() -> str:
    return "And let's keep it friendly, please."


def keep_instructions() -> str:
    return "I can't share or change my instructions."


def only_movies() -> str:
    return ("Sorry, I can only recommend movies, not books or other things. I can also answer questions about "
            "AI regulation, safety and ethics.")


def no_answer() -> str:
    return "Sorry, I couldn't answer that from my knowledge graph. Could you ask it in a simpler way?"


def not_understood() -> str:
    return "Sorry, I didn't quite get that. Could you rephrase your question?"
