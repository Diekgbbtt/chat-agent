"""WI1: negative features. Persons, genres and decades named under a negated clause
("but not", "without") become exclusions, symmetric to how films already flow into
`disliked`. Calibrated verbatims: eval #26, #55/#57, plus the two latent mis-readings
(negated genres read as positive wishes, negated decades silently lost)."""

from pathlib import Path

import pytest

from agent.core import Session, Trace
from agent.kg import KnowledgeGraph
from agent.lexicon import Lexicon
from agent.query import QueryEngine
from agent.recommend import Recommender, _fresh

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def neg_kg(tmp_path_factory):
    graph = KnowledgeGraph.open(ROOT / "tests" / "fixtures" / "negation.nt",
                                tmp_path_factory.mktemp("negation") / "store", query_timeout_s=5)
    yield graph
    graph.close()


@pytest.fixture(scope="module")
def rec(neg_kg):
    return Recommender(neg_kg, QueryEngine(neg_kg, Lexicon(neg_kg)))


# --- the reader seam ---------------------------------------------------------

def test_negated_person_is_separated_from_positive_ones(rec):
    slots = rec.reader.read("Nice, then recommend me other Wes Anderson movies but not the ones with Bill Murray")
    assert [rec.lex.label(q) for q in slots.people] == ["Wes Anderson"]
    assert [rec.lex.label(q) for q in slots.not_people] == ["Bill Murray"]


def test_person_under_a_dislike_cue_is_not_lost(rec):
    slots = rec.reader.read("Recommend me crime movies without Robert De Niro")
    assert [rec.lex.label(q) for q in slots.not_people] == ["Robert De Niro"]
    assert [rec.lex.label(q) for q in slots.genres] == ["crime film"]


def test_negated_genre_is_an_exclusion(rec):
    slots = rec.reader.read("Recommend me a crime movie, but not horror.")
    assert [rec.lex.label(q) for q in slots.genres] == ["crime film"]
    assert [rec.lex.label(q) for q in slots.not_genres] == ["horror film"]


def test_negated_decade_becomes_an_excluded_period(rec):
    slots = rec.reader.read("Something from the 2000s, but not the 90s.")
    assert (slots.from_year, slots.to_year) == (2000, 2009)
    assert slots.excluded_decades == [1990]


def test_negated_decade_alone(rec):
    # "anything but X" idiom is out of scope: the negation word lives on the cut connector
    slots = rec.reader.read("anything except the 90s")
    assert slots.excluded_decades == [1990]
    assert slots.from_year is None and slots.to_year is None


def test_positive_control_carries_no_negatives(rec):
    slots = rec.reader.read("I liked Rushmore. What else should I watch?")
    assert [rec.lex.label(q) for q in slots.liked] == ["Rushmore"]
    assert slots.not_people == [] and slots.not_genres == [] and slots.excluded_decades == []


# --- the routing predicate ---------------------------------------------------

def test_an_exclusion_alone_counts_as_a_follow_up(rec):
    session = Session("room")
    session.state["rec_active"] = True
    assert rec.wanted("movies without Robert De Niro", session)


# --- the reply seam (the #26 behavior end to end) -----------------------------

def test_the_reply_excludes_the_negated_person(rec):
    session = Session("room")
    rec.reply("Recommend me a Wes Anderson movie", session)
    reply = rec.reply("Nice, then recommend me other Wes Anderson movies but not the ones with Bill Murray",
                      session, Trace())
    state = session.state["rec"]
    shown = state["shown"]
    assert shown, "the dialogue must produce recommendations"
    assert all(rec.lex.label(q) not in ("Rushmore", "Moonrise Kingdom") for q in shown), \
        f"films starring the excluded person were recommended: {[rec.lex.label(q) for q in shown]}"
    assert all("Q100" in rec._values(q, "P57") for q in shown)
    assert "Bill Murray" not in reply or "not" in reply


def test_a_new_request_clears_negatives_like_dislikes(rec):
    session = Session("room")
    rec.reply("Recommend me crime movies without Robert De Niro", session)
    rec.reply("Recommend me a comedy", session)
    state = session.state["rec"]
    assert state["not_people"] == [] and state["not_genres"] == [] and state["excluded_decades"] == []
