"""Stage 3: guard -> planner -> graph. Only the guard's copied movie questions reach the planner, and only
checked requests reach the graph; the LLM writes the refusals and may rephrase answers, never facts."""

import logging
import re

from agent import nlg
from agent.guardrails import HISTORY, SAFE, Guardrails, _messages as guard_messages
from agent.planner import PlanError, Planner
from agent.query import QueryEngine
from agent.recommend import Recommender
from agent.rephrase import rephrase
from agent.slots import REQUEST, rec_anaphora

log = logging.getLogger("agent.guarded")
QUESTION = re.compile(r"\?|^\W*(who|whom|what|when|where|which|how|did|does|do|is|isn'?t|was|were|are)\b",
                      re.IGNORECASE)


class GuardedHandler:
    name = "guarded"

    def __init__(self, kg, lexicon, llm, rephrase_answers: bool = True, ratings_path=None):
        self.llm = llm
        self.guard = Guardrails(llm)
        self.engine = QueryEngine(kg, lexicon)
        self.planner = Planner(llm, self.engine)
        self.recommender = Recommender(kg, self.engine, ratings_path)
        self.rephrase_answers = rephrase_answers
        if hasattr(llm, "warm_up"):
            llm.warm_up(guard_messages("Hello!"))  # the first generation is slow: not on a user's time

    def can_handle(self, text: str, session) -> bool:
        return True

    def handle(self, text: str, session, trace) -> str:
        """Each room keeps its last exchanges, so the guard reads every message in its conversation."""
        history = session.state.setdefault("history", [])
        reply = self._reply(text, history, session, trace)
        history.append((text, re.sub(r"^\[[^\]]*\] ", "", reply)))  # the guard needs no labels
        del history[:-HISTORY]
        return reply

    def _reply(self, text: str, history, session, trace) -> str:
        verdict = self.guard.check(text, history)
        if verdict is None:
            trace.add("labels", [])
            return nlg.not_understood()
        trace.add("labels", verdict.labels)
        trace.add("movie_questions", verdict.movie_questions)
        # a pending clarification answers the bot; the exception only holds while the copied
        # questions name nothing ("from the 80s?" is an answer, "Who directed X?" is a question)
        rec_state = session.state.get("rec") or {}
        pending = rec_state.get("pending")
        answers_pending = pending is not None and not any(self.recommender.has_names(q)
                                                          for q in verdict.movie_questions)
        anaphora = rec_anaphora(text)
        confirm_answer = self.recommender.answers_confirm(rec_state, text)
        # str.replace is safe because the guard's _parse re-maps every copied question to a
        # byte-substring of this message (guardrails._source)
        remaining = text
        for question in verdict.movie_questions:
            remaining = remaining.replace(question, " ")
        wish_outside = bool(REQUEST.search(remaining))
        # a mixed message (question + wish) runs both paths; a pure question stays factual
        veto = bool(verdict.movie_questions) and bool(QUESTION.search(text)) \
            and not (answers_pending or anaphora or wish_outside or confirm_answer)
        recommend = SAFE in verdict.labels and (verdict.intent == "recommend" or (
            self.recommender.wanted(text, session) and not veto))
        # the copied questions survive when they are real questions (they name something the
        # graph knows) or when the wish sits outside them; otherwise the recommender's answer
        # replaces them
        genuine_question = any(self.recommender.has_names(question) for question in verdict.movie_questions)
        if recommend and (not QUESTION.search(text) or (not genuine_question and not wish_outside)):
            verdict.movie_questions = []  # a recommend turn ("older ones", "anything else by him?") is no question
        log.info("Room [%s] labels=%s intent=%s questions=%s", session.id, verdict.labels, verdict.intent,
                 verdict.movie_questions)

        parts = [self._answer(question, session, trace) for question in verdict.movie_questions]
        if recommend:
            parts.append(self.recommender.reply(text, session, trace))
            log.info("Room [%s] recommendation state=%s", session.id,
                     {k: v for k, v in session.state["rec"].items() if v})
        if verdict.reply and (verdict.labels != [SAFE] or not parts):
            parts.append(verdict.reply)
        elif not parts:
            parts.append(nlg.capabilities())  # small talk the guard left without a reply
        reply = " ".join(part for part in parts if part) or nlg.not_understood()
        return f"[{', '.join(verdict.labels)}] {reply}"  # the labels are part of every guarded reply

    def _answer(self, question: str, session, trace) -> str:
        """Plan, run, and plan once more with feedback if the plan was invalid or found nothing."""
        feedback, answers, error = "", [], None
        for _ in range(2):
            try:
                requests = self.planner.plan(question, feedback)
            except PlanError as e:
                error = e
                log.info("Room [%s] invalid plan for %r: %s", session.id, question, e)
                feedback = f"Your last answer was not valid: {e}. Answer with the JSON format only."
                continue
            trace.add("requests", requests)
            log.info("Room [%s] requests=%s", session.id, requests)
            answers = [self.engine.run(request, trace) for request in requests]
            if any(answer.found for answer in answers):
                break
            feedback = ("Those requests found nothing in the graph. Try other properties, the other direction, "
                        f"or a different kind. Last requests: {requests}")
        if not answers:
            # the planner only reached for properties the graph doesn't have ("date of birth")
            return nlg.no_property() if "unknown property" in str(error) else nlg.not_understood()
        texts = []
        for request, answer in zip(requests, answers):
            trace.add("answer", answer.values)
            if answer.found and self.rephrase_answers:
                # with several requests, each sentence may only use its own part of the question:
                # "Who directed Inception and Jaws?" must not become "Nolan directed Inception and Jaws"
                part = question if len(answers) == 1 else self.engine.describe(request)
                texts.append(rephrase(self.llm, part, answer.values, answer.text))
            else:
                texts.append(answer.text)
        return " ".join(texts)
