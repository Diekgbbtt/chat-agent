"""The recommender's observability: a Trace renders the whole state machine, and the
policy decisions land in the DEBUG log."""

import logging

import pytest

from agent.core import Session, Trace
from agent.lexicon import Lexicon
from agent.query import QueryEngine
from agent.recommend import Recommender


@pytest.fixture
def recommender(movies_kg):
    return Recommender(movies_kg, QueryEngine(movies_kg, Lexicon(movies_kg)))


def test_the_trace_renders_slots_state_policy_and_candidates(movies_kg, recommender):
    trace = Trace()
    recommender.reply("Recommend me a movie with Sofia Coppola", Session("room"), trace)
    steps = {step: detail for step, detail in trace.steps}
    assert steps["slots"]["people"] and steps["slots"]["request"]
    assert "people" in steps["rec_state"]
    assert "_best" in steps["policy"] or "_ask" in steps["policy"]
    assert steps["candidates"], "the candidates view with names and ratings must be in the trace"


def test_the_policy_branch_is_logged(movies_kg, recommender, caplog):
    with caplog.at_level(logging.DEBUG, logger="agent.recommend"):
        recommender.reply("Recommend me a movie with Sofia Coppola", Session("room"))
    assert any("policy:" in r.message for r in caplog.records)
    assert any("policy branch" in r.message for r in caplog.records)


def test_the_slot_reader_output_is_logged(movies_kg, recommender, caplog):
    with caplog.at_level(logging.DEBUG, logger="agent.slots"):
        recommender.reply("Recommend me a movie with Sofia Coppola", Session("room"))
    assert any(r.name == "agent.slots" and "people" in r.message and "request" in r.message
               for r in caplog.records)


def test_similar_logs_weights_and_scores(movies_kg, recommender, caplog):
    session = Session("room")
    with caplog.at_level(logging.DEBUG, logger="agent.recommend"):
        recommender.reply("I loved Lost in Translation and Marie Antoinette. What else should I watch?",
                          session)
    assert any("top weights" in r.message for r in caplog.records)
    assert any("candidate(s)" in r.message for r in caplog.records)
