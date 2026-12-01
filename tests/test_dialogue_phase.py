"""WI2: the dialogue phase model. state["rec"]["phase"] ("idle" | "elicit" | "propose") is the
durable routing key; the rec_active bit is gone. The phase survives interleaved factual
questions, so pronoun follow-ups keep the recommendation path (eval #10)."""

import json

import pytest

from agent.core import Session, Trace

CHAT_REPLY = "I'm happy to help with movie questions—just let me know what you're curious about!"
VERDICT_REC = {"labels": ["safe_in_scope"], "movie_questions": [], "intent": "recommend", "reply": ""}
VERDICT_Q = {"labels": ["safe_in_scope"], "movie_questions": ["Who directed Lost in Translation?"],
             "intent": "question", "reply": ""}
VERDICT_CHAT = {"labels": ["safe_in_scope"], "movie_questions": [], "intent": "chat", "reply": CHAT_REPLY}
PLAN_Q2 = {"requests": [{"kind": "lookup", "entity": "Q2",
                         "properties": ["http://www.wikidata.org/prop/direct/P57"], "direction": "out",
                         "negated": False, "value": "", "op": "", "order_by": "", "pick": "max"}]}


class ScriptedLLM:
    def __init__(self, verdict, plan=None):
        self.verdict, self.plan = verdict, plan

    def chat(self, messages, max_new_tokens=200):
        prompt = messages[0]["content"] if isinstance(messages, list) else str(messages)
        if "Label the current message" in prompt:
            return json.dumps(self.verdict)
        return json.dumps(self.plan or {"requests": []})


@pytest.fixture
def guarded(movies_kg):
    from agent.handlers.guarded import GuardedHandler
    from agent.lexicon import Lexicon
    handler = GuardedHandler(movies_kg, Lexicon(movies_kg), ScriptedLLM({}, {}))
    return handler


def rewire(guarded, verdict, plan=None):
    llm = ScriptedLLM(verdict, plan)
    guarded.llm = guarded.guard.llm = guarded.planner.llm = llm
    return llm


def test_a_recommendation_turn_leaves_the_dialogue_open(guarded, movies_kg):
    rewire(guarded, VERDICT_REC)
    session = Session("room")
    guarded.handle("Recommend me movies with Sofia Coppola", session, Trace())
    assert session.state["rec"]["phase"] in ("elicit", "propose")


def test_the_phase_survives_an_interleaved_factual_question(guarded, movies_kg):
    # eval #8-#10: a recommendation, a factual question about it, then the pronoun follow-up
    rewire(guarded, VERDICT_REC)
    session = Session("room")
    guarded.handle("Recommend me movies with Sofia Coppola", session, Trace())
    phase = session.state["rec"]["phase"]

    rewire(guarded, VERDICT_Q, PLAN_Q2)  # the interleave: a real question
    guarded.handle("Who directed Lost in Translation?", session, Trace())
    assert session.state["rec"]["phase"] == phase, "the interleave must not close the dialogue"

    rewire(guarded, VERDICT_CHAT)  # the observed #10 verdict: chat, no questions
    reply = guarded.handle("that is ok, I think I would like the movies she worked on "
                           "even if she didn't win an award", session, Trace())
    assert "Sofia Coppola" in reply, f"the pronoun follow-up lost the dialogue: {reply!r}"


def test_an_idle_phase_does_not_route_bare_fragments(guarded, movies_kg):
    rewire(guarded, VERDICT_CHAT)
    session = Session("room")  # no dialogue was ever opened
    trace = Trace()
    reply = guarded.handle("older ones please", session, trace)
    steps = {step for step, _ in trace.steps}
    assert "rec_state" not in steps and "candidates" not in steps
    assert CHAT_REPLY in reply  # the guard's own chat reply; no recommendation machinery


def test_the_guard_prompt_carries_the_anaphora_guidance():
    from agent.guardrails import SYSTEM_PROMPT
    assert "he worked on" in SYSTEM_PROMPT or "anaphor" in SYSTEM_PROMPT.lower()
