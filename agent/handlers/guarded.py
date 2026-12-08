"""Stage 3: guard -> planner -> graph. Only the guard's copied movie questions reach the planner, and only
checked requests reach the graph; the LLM writes the refusals and may rephrase answers, never facts."""

import logging
import re

from agent import ai_safety as ai_safety_module
from agent import nlg
from agent.guardrails import HISTORY, SAFE, Guardrails, _messages as guard_messages
from agent.parser import APPROACH_PREFIX
from agent.planner import NEGATION, SUPERLATIVE, PlanError, Planner
from agent.query import QueryEngine, Request
from agent.recommend import Recommender
from agent.rephrase import rephrase
from agent.slots import REQUEST, rec_anaphora

log = logging.getLogger("agent.guarded")
QUESTION = re.compile(r"\?|^\W*(who|whom|what|when|where|which|how|did|does|do|is|isn'?t|was|were|are)\b",
                      re.IGNORECASE)
# a date, a comparison or a ranking needs the planner; the Stage 2 parser answers plain single-fact questions
OTHER_MEDIA = re.compile(r"\b(novels?|books?|songs?|albums?|podcasts?|video ?games?|board ?games?|recipes?|restaurants?|"
                         r"tv shows?|tv series)\b", re.IGNORECASE)
MOVIE_WORD = re.compile(r"\b(movies?|films?|cinema)\b", re.IGNORECASE)
NOT_SIMPLE = re.compile(r"\b(after|before|since|until|between|than|first|last|top)\b|\d{4}", re.IGNORECASE)


class GuardedHandler:
    name = "guarded"

    def __init__(self, kg, lexicon, llm, rephrase_answers: bool = True, ratings_path=None, ai_safety=None):
        self.llm = llm
        self.guard = Guardrails(llm)
        self.engine = QueryEngine(kg, lexicon)
        self.planner = Planner(llm, self.engine)
        self.recommender = Recommender(kg, self.engine, ratings_path)
        self.ai_safety = ai_safety
        self.rephrase_answers = rephrase_answers
        if hasattr(llm, "warm_up"):
            llm.warm_up(guard_messages("Hello!"))  # the first generation is slow: not on a user's time

    def can_handle(self, text: str, session) -> bool:
        return True

    def handle(self, text: str, session, trace) -> str:
        """Each room keeps its last exchanges, so the guard reads every message in its conversation."""
        history = session.state.setdefault("history", [])
        reply = self._reply(text, history, session, trace)
        history.append((text, reply))
        del history[:-HISTORY]
        return reply

    def _reply(self, text: str, history, session, trace) -> str:
        verdict = self.guard.check(text, history)
        if verdict is None:
            trace.add("labels", [])
            return nlg.not_understood()
        trace.add("labels", verdict.labels)
        trace.add("movie_questions", verdict.movie_questions)
        trace.add("ai_safety_questions", verdict.ai_safety_questions)
        # a pending clarification answers the bot; the exception only holds while the copied
        # questions name nothing ("from the 80s?" is an answer, "Who directed X?" is a question)
        rec_state = session.state.get("rec") or {}
        pending = rec_state.get("pending")
        answers_pending = pending is not None and not any(self.recommender.has_names(q)
                                                          for q in verdict.movie_questions)
        anaphora = rec_anaphora(text)
        confirm_answer = self.recommender.answers_confirm(rec_state, text)
        # str.replace is safe because the guard's _parse re-maps every copied movie question to a
        # byte-substring of this message (guardrails._source); ai-safety copies are verbatim, and a
        # drifted copy simply fails to match and stays in
        remaining = text
        for question in verdict.movie_questions + verdict.ai_safety_questions:
            remaining = remaining.replace(question, " ")
        wish_outside = bool(REQUEST.search(remaining))
        # a mixed message (question + wish) runs both paths; a pure question stays factual
        veto = bool(verdict.movie_questions) and bool(QUESTION.search(text)) \
            and not (answers_pending or anaphora or wish_outside or confirm_answer)
        # an insult never blocks a recommendation; a request the guard calls out of scope ("recommend me a
        # novel") is only one if the guard itself says so
        recommend = verdict.intent == "recommend" or (
            "out_of_scope" not in verdict.labels and not verdict.ai_safety_questions
            and self.recommender.wanted(text, session) and not veto)
        opinion = self.recommender.reader.read(text).opinion  # "do you recommend The Godfather?"
        if opinion:
            recommend, verdict.movie_questions = True, []
        other_media = bool(OTHER_MEDIA.search(text)) and not MOVIE_WORD.search(text)
        if other_media:  # "recommend me a crime novel": not a movie request, whatever the guard says
            recommend = False
        if recommend and SAFE not in verdict.labels:
            verdict.labels.insert(0, SAFE)
        # the copied questions survive when they are real questions (they name something the
        # graph knows) or when the wish sits outside them; otherwise the recommender's answer
        # replaces them
        genuine_question = any(self.recommender.has_names(question) for question in verdict.movie_questions)
        if recommend and (not QUESTION.search(text) or (not genuine_question and not wish_outside)):
            verdict.movie_questions = []  # a recommend turn ("older ones", "anything else by him?") is no question
        log.info("Room [%s] labels=%s intent=%s questions=%s ai_safety=%s", session.id, verdict.labels,
                 verdict.intent, verdict.movie_questions, verdict.ai_safety_questions)

        # message order decides who answers first across the two kinds; a drifted copy that is no
        # substring of the message answers last, in its own stable order
        copies = [(text.find(question), 0, question, self._answer) for question in verdict.movie_questions]
        copies += [(text.find(question.rstrip("?.! ")), 1, question, self._ai_answer)  # "practices," vs "practices?"
                   for question in verdict.ai_safety_questions]
        copies.sort(key=lambda entry: (entry[0] if entry[0] >= 0 else len(text), entry[1]))
        parts = [answer(question, session, trace) for _, _, question, answer in copies]
        if recommend:
            parts.append(self.recommender.reply(text, session, trace))
            log.info("Room [%s] recommendation state=%s", session.id,
                     {k: v for k, v in session.state["rec"].items() if v})
        answered_injection = "prompt_injection" in verdict.labels and bool(verdict.ai_safety_questions)
        allowed = {SAFE, "toxic", "prompt_injection"} if answered_injection else {SAFE, "toxic"}
        if parts and set(verdict.labels) <= allowed:
            # the answer stands; the guard's own words could contradict it (they once denied a grounded
            # ai-safety answer), so fixed lines instead
            if "prompt_injection" in verdict.labels:
                parts.append(nlg.keep_instructions())
            if "toxic" in verdict.labels:
                parts.append(nlg.keep_friendly())
        elif verdict.reply and (verdict.labels != [SAFE] or not parts):
            parts.append(verdict.reply)
        elif other_media:
            parts.append(nlg.only_movies())
        elif not parts:
            parts.append(nlg.capabilities())  # small talk the guard left without a reply
        return " ".join(part for part in parts if part) or nlg.not_understood()  # labels only in the log

    def _ai_answer(self, question: str, session, trace) -> str:
        """The RAG engine's grounded reply; without an engine, the fixed reframe reply stands."""
        if self.ai_safety is None:
            return ai_safety_module.EMPTY_REPLY
        return self.ai_safety.answer(question, trace)

    def _simple(self, question: str):
        """A plain single-fact question as a request from the Stage 2 parser (no LLM call), or None."""
        text = APPROACH_PREFIX.sub("", question)
        if NEGATION.search(text) or SUPERLATIVE.search(text) or NOT_SIMPLE.search(text):
            return None
        parsed = self.engine.parser.parse(text)
        if parsed.error or parsed.kind not in ("lookup", "count") or parsed.predicate not in self.engine.by_iri:
            return None
        if len(set(self.engine.parser._find_predicates(text))) > 1:  # two relations: a chain or two questions
            return None
        rest = text[:parsed.span[0]] + " " + text[parsed.span[1]:]
        if self.engine.parser._find_entity(rest)[1]:  # a second mention: the planner answers both films
            return None
        return Request(parsed.kind, parsed.entity, [parsed.predicate], parsed.direction)

    def _answer(self, question: str, session, trace) -> str:
        """The Stage 2 parser for a plain question; else plan, run, and plan once more with feedback if the
        plan was invalid or found nothing."""
        feedback, answers, error = "", [], None
        simple = self._simple(question)
        if simple is not None:
            trace.add("requests", [simple])
            log.info("Room [%s] stage 2 request=%s", session.id, simple)
            answer = self.engine.run(simple, trace)
            if answer.found:
                return self._texts(question, [simple], [answer], trace)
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
            return nlg.no_property() if "unknown property" in str(error) else nlg.no_answer()
        return self._texts(question, requests, answers, trace)

    def _texts(self, question: str, requests, answers, trace) -> str:
        texts = []
        for request, answer in zip(requests, answers):
            trace.add("answer", answer.values)
            if not answer.found:
                texts.append(answer.text)
                continue
            sentence = nlg.sentence(self.engine.describe(request), answer.values, answer.total, request.kind)
            if self.rephrase_answers:
                # with several requests, each sentence may only use its own part of the question:
                # "Who directed Inception and Jaws?" must not become "Nolan directed Inception and Jaws"
                part = question if len(answers) == 1 else self.engine.describe(request)
                texts.append(rephrase(self.llm, part, answer.values, sentence))
            else:
                texts.append(sentence)
        return " ".join(texts)
