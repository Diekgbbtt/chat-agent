"""WI3: the veto narrows and the routing turns segment-parallel.

Today: a message with BOTH a copied movie question and a question mark can NEVER reach the
recommender (the either/or veto) - eval #19 ("anything else by him?" dumped literary works)
and #45 ("...? I'd like to watch one" lost the wish) are the observed failures.

The rule after WI3:
- the veto only stands for a pure question: no anaphora ("him" + "else"), no pending
  clarification answer, and no request signal outside the copied questions;
- when the recommender claims the message through the anaphora exception, the copied
  questions are dropped (the recommendation replaces them);
- when the wish sits outside the copied questions (#45), BOTH paths run: the planner
  answers the question and the recommender serves the wish."""

import json

import pytest

from agent.core import Session, Trace
from agent.recommend import _fresh

CHAT_REPLY = "I'm happy to help with movie questions—just let me know what you're curious about!"


class ScriptedLLM:
    def __init__(self, verdict, plan=None):
        self.verdict, self.plan = verdict, plan

    def chat(self, messages, max_new_tokens=200):
        prompt = messages[0]["content"] if isinstance(messages, list) else str(messages)
        if "Label the current message" in prompt:
            return json.dumps(self.verdict)
        if "requests" in prompt:
            return json.dumps(self.plan or {"requests": []})
        return self.verdict.get("rephrased", "the facts, restated")


def verdict(labels=("safe_in_scope",), questions=(), intent="question", reply=""):
    return {"labels": list(labels), "movie_questions": list(questions), "intent": intent, "reply": reply}


PLAN_LOOKUP = {"requests": [{"kind": "lookup", "entity": "Lost in Translation", "property": "P57",
                             "direction": "out", "negated": False, "value": "", "op": "", "order_by": "",
                             "pick": "max"}]}


@pytest.fixture
def guarded(movies_kg):
    from agent.handlers.guarded import GuardedHandler
    from agent.lexicon import Lexicon
    return GuardedHandler(movies_kg, Lexicon(movies_kg), ScriptedLLM({}, {}))


def propose_state():
    # a Park Chan-wook dialogue: the last turn proposed his films
    return dict(_fresh(), people=["Q315484"], phase="propose",
                shown=["Q20444585", "Q1"], topic="Q315484")


def rewire(handler, v, plan=None):
    llm = ScriptedLLM(v, plan)
    handler.llm = handler.guard.llm = handler.planner.llm = llm


def test_an_anaphoric_follow_up_question_reaches_the_recommender(guarded, movies_kg):
    # eval #19: the guard copies "anything else by him?" as a movie question; the
    # recommendation must REPLACE the planner's answer, not the other way round
    rewire(guarded, verdict(questions=["anything else by him?"]), PLAN_LOOKUP)
    session = Session("room")
    session.state["rec"] = propose_state()
    trace = Trace()
    reply = guarded.handle("I already saw Oldboy too, anything else by him?", session, trace)
    steps = {step for step, _ in trace.steps}
    assert "rec_state" in steps, "the recommender never ran (the veto still blocks)"
    assert "requests" not in steps, "the planner must not answer a recommendation follow-up"
    assert "factual answer" not in reply and "might like" in reply


def test_a_mixed_message_runs_both_paths(guarded, movies_kg):
    # eval #45: "What movies won ...? I'd like to watch one" - the question AND the wish
    rewire(guarded, verdict(questions=["What movies won the Academy Award for Best Picture in the 2000s?"]),
           PLAN_LOOKUP)
    session = Session("room")
    session.state["rec"] = propose_state()
    trace = Trace()
    guarded.handle("What movies won the Academy Award for Best Picture in the 2000s? I'd like to watch one",
                   session, trace)
    steps = {step for step, _ in trace.steps}
    assert "requests" in steps, "the copied question must still be answered"
    assert "rec_state" in steps, "the wish must also reach the recommender"


def test_the_veto_still_blocks_a_pure_question(guarded, movies_kg):
    # eval #9 shape: "Did he win any awards for those?" is a factual question about the
    # proposals; no give-me-more cue, no wish: the recommender must stay out
    rewire(guarded, verdict(questions=["Did he win any awards for those?"]), PLAN_LOOKUP)
    session = Session("room")
    session.state["rec"] = propose_state()
    trace = Trace()
    guarded.handle("Did he win any awards for those?", session, trace)
    steps = {step for step, _ in trace.steps}
    assert "requests" in steps and "rec_state" not in steps
