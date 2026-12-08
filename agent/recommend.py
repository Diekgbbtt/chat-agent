"""Stage 4: movie recommendations as a task-oriented dialogue, without LLM calls.

Slots are read in code (agent.slots), tracked per chatroom, and a fixed policy picks the next move:
recommend from liked films (shared features, rarer ones weigh more: a costume designer counts more than
"drama film"), recommend the best-rated films that match the wishes, or ask one clarifying question.
"""

import bisect
import csv
import logging
import math
import re
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Dict, List, Optional, TYPE_CHECKING

from agent import nlg
from agent.lexicon import WDT, qid
from agent.query import QueryEngine
from agent.slots import NO, YES, SlotReader, rec_anaphora

if TYPE_CHECKING:
    from agent.core import Trace  # noqa: F401  duck-typed at runtime to avoid an import cycle

log = logging.getLogger("agent.recommend")

ANIMATED = "Q202866"  # most animated films are typed "animated film", not "film"
FILM = f"VALUES ?type {{ wd:Q11424 wd:{ANIMATED} }} ?f wdt:P31 ?type ."
FEATURES = ["P57", "P58", "P161", "P86", "P2515", "P344", "P1040", "P272", "P136", "P495", "P179", "P921",
            "P144", "P364"]
PEOPLE = ["P161", "P57", "P58", "P86", "P2515", "P162", "P344"]
MIN_GENRE_FILMS = 30
SHOWN = 3  # recommendations per reply
SHOW_ALL = 6  # a match list this short is shown whole
FETCH = 6  # features used to collect candidates
SCORED = 12  # features used to score them
BROAD = 50  # more matches than this without liked films: ask one clarifying question first
YEAR = "xsd:integer(SUBSTR(STR(?d), 1, 4))"
HARD_FROM = 3  # liked films from which their common decade and genre become filters
WEAK = ("P364", "P495")
STRONG = ["P57", "P58", "P161", "P86", "P2515", "P344", "P1040", "P272", "P179", "P144", "P921"]  # who and what  # true of so many films that they explain little: language, country
IDLE, ELICIT, PROPOSE = "idle", "elicit", "propose"  # dialogue phases: the distinction is
# reserved for follow-up policy; today only "not idle" routes follow-ups back to the reader
REASONS = {"P57": "are directed by {}", "P58": "are written by {}", "P161": "star {}", "P86": "have music by {}",
           "P2515": "have costumes by {}", "P344": "are shot by {}", "P1040": "are edited by {}",
           "P272": "are produced by {}", "P136": "are {}s", "P495": "come from {}", "P179": "belong to {}",
           "P921": "are about {}", "P144": "are based on {}", "P364": "are in {}", "decade": "are from the {}s"}
OPEN_QUESTION = ("What are you in the mood for? Tell me a genre, an actor or director you like, a period, "
                 "or a few movies you enjoyed.")
QUESTIONS = {"period": "Do you prefer newer {} (after 2000) or older ones (before 2000)?",
             "genre": "Is there a genre you would like, for example drama, comedy or horror?",
             "person": "Do you have a favourite actor or director?"}
NO_LENGTH = "I can't pick movies by length, because my knowledge graph has no running times."
SHORT_FILM = "Q24862"
MIN_COUNTRY_FILMS = 10
MIN_SUBJECT_FILMS = 5
ROLE_TEXT = {"P57": "directed by", "P161": "starring", "P58": "written by", "P86": "with music by",
             "P2515": "with costumes by", "P162": "produced by", "P344": "shot by"}


def _only(slots, pending) -> bool:
    """Whether the message's wishes answer the open question and nothing else ("from the 90s")."""
    given = {"period": bool(slots.from_year or slots.to_year), "genre": bool(slots.genres),
             "person": bool(slots.people), "liked": bool(slots.liked)}
    return pending == "any" or (pending in given and given[pending] and sum(given.values()) == 1)


def _fresh() -> dict:
    return {"liked": [], "seen": [], "disliked": [], "genres": [], "people": [], "from_year": None,
            "to_year": None, "asked": False, "pending": None, "shown": [], "topic": None, "declined": None,
            "not_people": [], "not_genres": [], "excluded_decades": [], "phase": IDLE, "suggested": [],
            "countries": [], "subjects": [], "roles": {}, "topic_role": None, "short": False, "last_film": None}


class Recommender:
    def __init__(self, kg, engine: QueryEngine, ratings_path: Optional[Path] = None):
        self.kg = kg
        self.engine = engine
        self.lex = engine.lex
        self.rating = {}  # Q-id -> average user rating
        if ratings_path and Path(ratings_path).exists():
            with open(ratings_path, encoding="utf-8") as f:
                self.rating = {qid(row["item_id"]): float(row["rating"]) for row in csv.DictReader(f)}
        self.films = int(kg.query(f"SELECT (COUNT(DISTINCT ?f) AS ?n) WHERE {{ {FILM} }}").rows[0][0].value)
        self._df = {}
        genres, least = {}, min(MIN_GENRE_FILMS, max(1, self.films // 400))  # also for the small test graph
        rows = kg.query(f"SELECT ?g (COUNT(DISTINCT ?f) AS ?n) WHERE {{ ?f wdt:P136 ?g }} GROUP BY ?g "
                        f"HAVING (COUNT(DISTINCT ?f) >= {least})", max_rows=10_000).rows
        for genre, _count in sorted(rows, key=lambda r: int(r[1].value)):  # same name: the bigger genre wins
            q = qid(genre.value)
            if q in self.lex.ent2lbl:
                genres[self.lex.label(q).lower().removesuffix(" film")] = q
        genres["animated"] = ANIMATED
        countries = {}
        rows = kg.query(f"SELECT ?c (COUNT(DISTINCT ?f) AS ?n) WHERE {{ ?f wdt:P495 ?c }} GROUP BY ?c "
                        f"HAVING (COUNT(DISTINCT ?f) >= {min(MIN_COUNTRY_FILMS, least)})", max_rows=10_000).rows
        for country, _count in sorted(rows, key=lambda r: int(r[1].value)):
            q = qid(country.value)
            if q in self.lex.ent2lbl:
                countries[self.lex.label(q).lower()] = q
        subjects = {}
        rows = kg.query(f"SELECT ?s (COUNT(DISTINCT ?f) AS ?n) WHERE {{ {FILM} ?f wdt:P921 ?s }} GROUP BY ?s "
                        f"HAVING (COUNT(DISTINCT ?f) >= {min(MIN_SUBJECT_FILMS, least)})", max_rows=20_000).rows
        for subject, _count in sorted(rows, key=lambda r: int(r[1].value)):
            q = qid(subject.value)
            if q in self.lex.ent2lbl:
                subjects[self.lex.label(q).lower()] = q
        self.reader = SlotReader(self.lex, engine.parser.fuzzy_labels, genres,
                                 lambda films: min(films, key=self._release), engine.parser._rank, countries,
                                 subjects)
        self._ratings = sorted(self.rating.values())

    def wanted(self, text: str, session) -> bool:
        """Whether a message belongs to a recommendation dialogue, whatever the guard called it: it asks for
        one in words, or it says something about the wishes while the dialogue is open (the phase is not idle)."""
        slots = self.reader.read(text)
        follow_up = (slots.has_wish() or slots.seen or slots.disliked or slots.seen_shown or slots.disliked_shown
                     or slots.person_pronoun or slots.yes or slots.no or slots.any or slots.length
                     or slots.not_people or slots.not_genres or slots.excluded_decades or slots.opinion)
        active = (session.state.get("rec") or {}).get("phase", IDLE) != IDLE
        return slots.request or slots.opinion or bool(active and follow_up)

    def rec_anaphora(self, text: str) -> bool:
        return rec_anaphora(text)

    def answers_confirm(self, state: dict, text: str) -> bool:
        """Whether the message answers the bot's open confirm question ("Do you like X?" ->
        "yes, but who directed Y?" answers AND asks; both paths must run)."""
        pending = state.get("pending")
        return isinstance(pending, tuple) and bool(YES.search(text) or NO.search(text))

    def has_names(self, text: str) -> bool:
        """Whether the text names a film or person the graph knows (used to tell a real
        movie question from a bare clarification answer)."""
        return bool(self.reader._names(text))

    # --- dialogue state tracking ----------------------------------------------

    def reply(self, text: str, session, trace: "Optional[Trace]" = None) -> str:
        slots = self.reader.read(text)
        if trace is not None:
            trace.add("slots", {k: v for k, v in asdict(slots).items() if v})
        state = self._update(session.state.get("rec") or _fresh(), slots)
        session.state["rec"] = state
        opinion = self._opinion(state["liked"][0]) + " " if slots.opinion and state["liked"] else ""
        if trace is not None:
            trace.add("rec_state", {k: v for k, v in state.items() if v})
        reply = self._policy(state, slots, trace)
        state["phase"] = ELICIT if state["pending"] else PROPOSE  # one place owns the invariant
        return (f"{NO_LENGTH} " if slots.length else "") + opinion + reply

    @staticmethod
    def _update(state: dict, slots) -> dict:
        """A new request starts over; an answer fills the slot asked for; anything else refines."""
        state = dict(_fresh(), **state)  # states from before an update keep working
        pending = state["pending"]
        state["pending"] = None
        film = slots.last_film or state["last_film"]
        if slots.opinion and film:  # "do you recommend it?": that film, and films like it
            state = _fresh()
            state["liked"], state["last_film"] = [film], film
            return state
        state["last_film"] = film
        if isinstance(pending, tuple):  # "Many of them star X. Do you like X?"
            if slots.yes and not slots.no:
                state["people"], state["genres"], state["roles"] = [pending[1]], [], {pending[1]: ["P161"]}
                return state
            if slots.no:
                state["declined"] = pending[1]
                return state
        if slots.request and slots.has_wish() and not _only(slots, pending):
            state = _fresh()  # a new request, even while the bot's question is open
        state["liked"] += [f for f in slots.liked if f not in state["liked"]]
        state["seen"] += slots.seen + (state["shown"] if slots.seen_shown else [])
        state["disliked"] += slots.disliked + (state["shown"] if slots.disliked_shown else [])
        state["not_people"] += [p for p in slots.not_people if p not in state["not_people"]]
        state["not_genres"] += [g for g in slots.not_genres if g not in state["not_genres"]]
        state["excluded_decades"] += [d for d in slots.excluded_decades if d not in state["excluded_decades"]]
        if slots.people:
            state["people"], state["roles"] = slots.people, {p: r for p, r in slots.roles.items() if p in slots.people}
        elif slots.person_pronoun and state["topic"] and not slots.has_wish():
            # "the movies he worked on": that person's films in the role that linked them; the films the user
            # liked are known, the bot's own suggestions are only suggested (not seen)
            state["people"] = [state["topic"]]
            state["roles"] = {state["topic"]: [state["topic_role"]]} if state["topic_role"] else {}
            state["seen"] = list(dict.fromkeys(state["seen"] + state["liked"]))
            state["suggested"] = list(dict.fromkeys(state["suggested"] + state["shown"]))
            state["liked"] = []
        if slots.countries:
            state["countries"] = slots.countries
        if slots.subjects:
            state["subjects"] = slots.subjects
        if slots.short:
            state["short"] = True
        if slots.genres:
            state["genres"] = slots.genres
        if slots.from_year or slots.to_year:
            state["from_year"], state["to_year"] = slots.from_year, slots.to_year
        return state

    # --- dialogue policy ------------------------------------------------------

    def _policy(self, state: dict, slots, trace: "Optional[Trace]" = None) -> str:
        excluded = set(state["seen"]) | set(state["disliked"]) | self._excluded_films(state, trace)
        log.debug("policy: liked=%d constraints=%s seen=%d asked=%s pending=%s",
                  len(state["liked"]), self._has_constraints(state), len(state["seen"]), state["asked"],
                  state["pending"])
        if state["liked"]:
            log.debug("policy branch: %d liked film(s) -> _similar", len(state["liked"]))
            if trace is not None:
                trace.add("policy", f"liked={len(state['liked'])} -> _similar")
            similar = self._like_one if len(state["liked"]) == 1 else self._similar
            films, reasons = similar(state["liked"], state, excluded, trace)
            if not films and self._has_constraints(state):  # older wishes that this film doesn't fit: drop them
                for key in ("genres", "people", "countries", "subjects"):
                    state[key] = []
                state["from_year"] = state["to_year"] = None
                films, reasons = similar(state["liked"], state, excluded, trace)
            if films and len(state["liked"]) == 1:
                title = self.lex.label(state["liked"][0])
                return self._show(state, films, f"If you like {title}, you might also like {{}}: {reasons}.")
            if films:
                return self._show(state, films, f"You might like {{}}. Like the movies you mentioned, {reasons}.")
            return "Sorry, I couldn't find a similar movie in my knowledge graph. " + self._ask(state)
        if not self._has_constraints(state):
            branch = "_after_seen" if state["seen"] else "_ask"
            log.debug("policy branch: no constraints, seen=%d -> %s", len(state["seen"]), branch)
            if trace is not None:
                trace.add("policy", f"no constraints, seen={len(state['seen'])} -> {branch}")
            return self._ask(state) if not state["seen"] else self._after_seen(state, excluded, trace)
        matching = [q for q in self._matching(state) if q not in excluded]
        if state["short"]:  # no running times: short films are the best guess for "something short"
            shorts = self._films_with(("P31", SHORT_FILM)) | self._films_with(("P136", SHORT_FILM))
            matching = [q for q in matching if q in shorts] or matching
        log.debug("policy: %d film(s) match the constraints", len(matching))
        if len(matching) > BROAD and not state["asked"]:
            log.debug("policy branch: %d matches > BROAD=%d and not asked yet -> _ask", len(matching), BROAD)
            if trace is not None:
                trace.add("policy", f"{len(matching)} matches > {BROAD} -> _ask")
            return self._ask(state)
        new = [q for q in matching if q not in state["suggested"]]  # suggested before: only if nothing else
        best = self._best(new, limit=SHOW_ALL if len(new) <= SHOW_ALL else SHOWN)
        log.debug("policy branch: %d matches -> _best by rating", len(matching))
        if trace is not None:
            trace.add("policy", f"{len(matching)} matches -> _best")
            trace.add("candidates", self._views(best))
        if best:
            return self._show(state, best, f"Here are some well-rated {self._describe(state)}: {{}}.")
        if matching:  # every match was suggested already, but the user never said they saw them
            besides = " besides the ones you mentioned" if state["seen"] else ""
            return self._show(state, self._best(matching, limit=SHOW_ALL),
                              f"Those are all the {self._describe(state)} in my knowledge graph{besides}: {{}}.")
        if state["seen"]:
            log.debug("policy branch: no best left, seen=%d -> _after_seen", len(state["seen"]))
            return self._after_seen(state, excluded, trace)
        return f"Sorry, I couldn't find any {self._describe(state)} in my knowledge graph. " + self._ask(state)

    def _show(self, state: dict, films: List[str], template: str) -> str:
        state["shown"] = films
        state["suggested"] = list(dict.fromkeys(state["suggested"] + films))
        if state["people"]:  # the proposal's subject is the pronoun anchor for follow-ups
            state["topic"] = state["people"][0]
            state["topic_role"] = (state["roles"].get(state["topic"]) or [None])[0]
        return template.format(nlg.join_and(self._names(films)))

    def _ask(self, state: dict) -> str:
        """One clarifying question per request, about the first open slot."""
        state["asked"] = True
        if not self._has_constraints(state) and not state["liked"]:
            state["pending"] = "any"
            return OPEN_QUESTION
        for slot, filled in (("period", state["from_year"] or state["to_year"]), ("genre", state["genres"]),
                             ("person", state["people"])):
            if not filled:
                state["pending"] = slot
                return QUESTIONS[slot].format(self._describe(state))
        return "Could you tell me a bit more about what you would like?"

    def _after_seen(self, state: dict, excluded: set, trace: "Optional[Trace]" = None) -> str:
        """The user has seen every match: suggest someone who is in most of them, or more like them."""
        seen = [f for f in state["seen"] if f not in state["disliked"]]
        log.debug("after_seen: %d seen film(s) (not disliked)", len(seen))
        cast = Counter(p for film in seen for p in self._values(film, "P161")
                       if p not in state["people"] and p in self.lex.ent2lbl)
        if cast and cast.most_common(1)[0][1] >= 2 and not state["declined"]:
            person = cast.most_common(1)[0][0]
            log.debug("after_seen: most common cast member: %s (in %d)", self.lex.label(person),
                      cast.most_common(1)[0][1])
            state["pending"], state["topic"] = ("confirm", person), person
            return (f"Then you know them all! Many of those movies star {self.lex.label(person)}. "
                    f"Do you like {self.lex.label(person)}?")
        scratch = dict(state, people=[])  # _similar writes the topic on the scratch copy
        films, reasons = self._similar(seen, scratch, excluded, trace) if seen else ([], "")
        state["topic"], state["topic_role"] = scratch["topic"], scratch["topic_role"]
        if films:
            return self._show(state, films, f"Since you have seen those, you might like {{}}: {reasons}.")
        return "Sorry, I have no other movie for that in my knowledge graph. " + self._ask(state)

    def _views(self, films: List[str], scores: Optional[Dict[str, float]] = None) -> list:
        """(name, score, rating) rows for logs and traces; without scores, rating only."""
        if scores is None:
            return [(self.lex.label(q), round(self.rating.get(q, 0.0), 2)) for q in films]
        return [(self.lex.label(q), round(scores.get(q, 0.0), 2), round(self.rating.get(q, 0.0), 2))
                for q in films]

    def _feature_label(self, feature) -> str:
        prop, value = feature
        return "decade " + value if prop == "decade" else self.lex.label(value)

    # --- the graph --------------------------------------------------------------

    @staticmethod
    def _has_constraints(state: dict) -> bool:
        return bool(state["genres"] or state["people"] or state["countries"] or state["subjects"]
                    or state["from_year"] or state["to_year"])

    def _excluded_films(self, state: dict, trace: "Optional[Trace]" = None) -> set:
        """Films holding ANY excluded feature ("without Robert De Niro", "but not horror",
        "but not the 90s"): one alternation over the negative terms, so the families subtract
        in union, subtracted like seen and disliked."""
        parts = []
        if state["not_people"]:
            roles = "|".join("wdt:" + p for p in PEOPLE)
            values = " ".join("wd:" + p for p in state["not_people"])
            parts.append(f"{{ VALUES ?np {{ {values} }} ?nf {roles} ?np . }}")
        for g in state["not_genres"]:
            parts.append(f"{{ {{ ?nf wdt:P136 wd:{g} }} UNION {{ ?nf wdt:P31 wd:{g} }} }}")
        for d in state["excluded_decades"]:
            parts.append(f"{{ ?nf wdt:P577 ?d . FILTER({YEAR} >= {d} && {YEAR} <= {d + 9}) }}")
        if not parts:
            return set()
        types = f"VALUES ?type {{ wd:Q11424 wd:{ANIMATED} }} ?nf wdt:P31 ?type ."
        rows = self.kg.query(f"SELECT DISTINCT ?nf WHERE {{ {types} {{ {' UNION '.join(parts)} }} }}",
                             max_rows=20_000).rows
        films = {qid(r[0].value) for r in rows}
        log.debug("excluded films: %d from %d negative term(s)", len(films), len(parts))
        if trace is not None:
            trace.add("excluded_films", sorted(self.lex.label(q) for q in films))
        return films

    def _constraints(self, state: dict) -> str:
        parts = [f"{{ ?f wdt:P136 wd:{g} }} UNION {{ ?f wdt:P31 wd:{g} }}" for g in state["genres"]]
        for person in state["people"]:  # in the role the user named ("directed by"), else in any role
            roles = "|".join("wdt:" + p for p in state["roles"].get(person) or PEOPLE)
            parts.append(f"?f {roles} wd:{person} .")
        if state["countries"]:
            parts.append(f"VALUES ?c {{ {' '.join('wd:' + c for c in state['countries'])} }} ?f wdt:P495 ?c .")
        parts += [f"?f wdt:P921 wd:{s} ." for s in state["subjects"]]
        years = [f"{YEAR} >= {int(state['from_year'])}" if state["from_year"] else "",
                 f"{YEAR} <= {int(state['to_year'])}" if state["to_year"] else ""]
        if any(years):
            parts.append(f"?f wdt:P577 ?d . FILTER({' && '.join(y for y in years if y)})")
        return " ".join(parts)

    def _matching(self, state: dict) -> List[str]:
        rows = self.kg.query(f"SELECT DISTINCT ?f WHERE {{ {FILM} {self._constraints(state)} }}",
                             max_rows=20_000).rows
        return [qid(r[0].value) for r in rows]

    def _best(self, films, scores: Optional[Dict[str, float]] = None, limit: int = SHOWN) -> List[str]:
        """The top Q-ids: highest score, then best user rating."""
        scores = scores or {}
        named = [q for q in films if q in self.lex.ent2lbl]
        return sorted(named, key=lambda q: (-scores.get(q, 0), -self.rating.get(q, 0), self.lex.label(q)))[:limit]

    def _release(self, film: str) -> str:
        rows = self.kg.query(f"SELECT (MIN(STR(?d)) AS ?d) WHERE {{ wd:{film} wdt:P577 ?d }}").rows
        return rows[0][0].value if rows and rows[0][0] is not None else "9999"

    def _values(self, film: str, prop: str) -> List[str]:
        rows = self.kg.query(f"SELECT ?o WHERE {{ wd:{film} wdt:{prop} ?o }}").rows
        return [qid(r[0].value) for r in rows if r[0].kind == "iri"]

    def _features(self, film: str) -> set:
        values = " ".join("wdt:" + p for p in FEATURES)
        rows = self.kg.query(f"SELECT ?p ?o WHERE {{ VALUES ?p {{ {values} }} wd:{film} ?p ?o }}").rows
        features = {(r[0].value[len(WDT):], qid(r[1].value)) for r in rows if r[1].kind == "iri"}
        date = self.kg.query(f"SELECT ?d WHERE {{ wd:{film} wdt:P577 ?d }} LIMIT 1").rows
        if date:
            features.add(("decade", date[0][0].value[:3] + "0"))
        return features

    def _where(self, feature) -> str:
        prop, value = feature
        if prop == "decade":
            return f"?f wdt:P577 ?d . FILTER({YEAR} >= {value} && {YEAR} <= {int(value) + 9})"
        return f"?f wdt:{prop} wd:{value} ."

    def _films_with(self, feature) -> set:
        rows = self.kg.query(f"SELECT DISTINCT ?f WHERE {{ {FILM} {self._where(feature)} }}", max_rows=20_000).rows
        return {qid(r[0].value) for r in rows}

    def _weight(self, feature, shared: int) -> float:
        if feature not in self._df:
            self._df[feature] = len(self._films_with(feature)) or 1
        return shared * math.log(self.films / self._df[feature])

    def _similar(self, liked: List[str], state: dict, excluded: set, trace: "Optional[Trace]" = None):
        """Films sharing the liked films' common features, and the reason in words."""
        liked = list(dict.fromkeys(liked))
        counts = Counter(f for film in liked for f in self._features(film))
        common = {f: c for f, c in counts.items() if c >= 2} if len(liked) >= 2 else dict(counts)
        common = common or dict(counts)
        weights = {f: self._weight(f, c) for f, c in common.items()}
        top = sorted(weights, key=weights.get, reverse=True)[:SCORED]
        log.debug("similar: top weights: %s", [(self._feature_label(f), round(weights[f], 2)) for f in top[:8]])
        hard = self._hard(liked, counts)  # what all of them are: "2010s horror films"
        if hard:
            log.debug("similar: hard filters: %s", [self._feature_label(f) for f in hard])
        holders = {f: self._films_with(f) for f in top + hard}
        candidates = set().union(*(holders[f] for f in top[:FETCH])) if top else set()
        for feature in hard:
            candidates = (candidates | holders[feature]) if feature == hard[0] else candidates
            candidates &= holders[feature]
        if self._has_constraints(state):
            candidates &= set(self._matching(state))
        candidates -= excluded | set(liked)
        primary = None
        if len(liked) >= 2 and not hard:  # the strongest link of the liked films: every recommendation has it
            primary = next((f for f in top if f[0] not in WEAK and f[0] not in ("P136", "decade")), None)
            if primary and candidates & holders[primary]:
                candidates &= holders[primary]
        scores = {c: sum(weights[f] for f in top if c in holders[f]) for c in candidates}
        best = self._best(candidates, scores)
        ranked = self._best(candidates, scores, limit=8)
        log.debug("similar: %d candidate(s); top (name, score, rating): %s", len(candidates),
                  self._views(ranked, scores))
        if trace is not None:
            trace.add("candidates", self._views(ranked))
        if not best:
            return [], ""
        shared = [f for f in top if f not in hard and f[0] not in WEAK
                  and sum(c in holders[f] for c in best) >= max(2, len(best) - 1)]
        shared = sorted(shared, key=lambda f: weights[f] * sum(c in holders[f] for c in best), reverse=True)
        if primary in shared:
            shared.remove(primary)
            shared.insert(0, primary)
        reasons = (hard[::-1] + shared)[:2] or [max(top, key=lambda f: sum(c in holders[f] for c in best))]
        person = next(((p, v) for p, v in reasons if p in PEOPLE), None)
        if person:  # "the movies he worked on" refers to this person, in this role
            state["topic_role"], state["topic"] = person
        every = [all(c in holders[f] for c in best) for f in reasons]
        texts = [("" if k and every[k] == every[k - 1] else "they " if every[k] else "most of them ") + self._reason(f)
                 for k, f in enumerate(reasons)]
        return best, " and ".join(texts)

    def _like_one(self, liked: List[str], state: dict, excluded: set, trace=None):
        """Films like one film: those sharing the most of its people, series and subjects, rarer ones weighing
        more, so The Godfather Part II (Coppola, Puzo, Pacino, Rota, ...) beats a film sharing one bit actor."""
        film = liked[0]
        features = [f for f in self._features(film) if f[0] in STRONG]
        if not features:
            return self._similar(liked, state, excluded, trace)
        pairs = " ".join(f"(wdt:{p} wd:{o})" for p, o in features)
        rows = self.kg.query(f"SELECT ?f ?p ?o WHERE {{ VALUES (?p ?o) {{ {pairs} }} {FILM} ?f ?p ?o }}",
                             max_rows=50_000).rows
        holders = {}
        for f, p, o in rows:
            holders.setdefault((p.value[len(WDT):], qid(o.value)), set()).add(qid(f.value))
        weights = {f: math.log(self.films / len(h)) for f, h in holders.items()}
        shared = Counter()
        scores = Counter()
        for feature, films in holders.items():
            for c in films:
                shared[c] += 1
                scores[c] += weights[feature]
        candidates = set(scores) - excluded - {film}
        if self._has_constraints(state):
            candidates &= set(self._matching(state))
        candidates = {c for c in candidates if shared[c] >= 2} or candidates  # more than one bit actor in common
        best = self._best(candidates, dict(scores))
        if trace is not None:
            trace.add("candidates", self._views(best, dict(scores)))
        if not best:
            return [], ""
        cover = {f: sum(c in holders[f] for c in best) for f in holders}
        reasons = sorted((f for f in holders if cover[f] >= max(2, len(best) - 1) or len(best) == 1),
                         key=lambda f: (cover[f], f[0] in ("P57", "P179", "P58"), weights[f]), reverse=True)[:2]
        if not reasons:
            return best, "they share people with it"
        person = next(((p, v) for p, v in reasons if p in PEOPLE), None)
        if person:
            state["topic_role"], state["topic"] = person
        every = [cover[f] == len(best) for f in reasons]
        texts = [("" if k and every[k] == every[k - 1] else "they " if every[k] else "most of them ") + self._reason(f)
                 for k, f in enumerate(reasons)]
        return best, " and ".join(texts)

    def _hard(self, liked: List[str], counts: Counter) -> list:
        """The decade and the broadest genre that all liked films have, when there are several of them."""
        if len(liked) < HARD_FROM:
            return []
        common = [f for f, c in counts.items() if c == len(liked)]
        decades = [f for f in common if f[0] == "decade"]
        genres = [f for f in common if f[0] == "P136" and f[1] in self.reader.genres.values()]
        return decades[:1] + sorted(genres, key=lambda f: -len(self._films_with(f)))[:1]

    def _reason(self, feature) -> str:
        prop, value = feature
        name = value if prop == "decade" else self.lex.label(value)
        return f"are {name[:-1]}ies" if prop == "P136" and name.endswith("y") else REASONS[prop].format(name)

    def _names(self, films) -> List[str]:
        return [self.lex.label(q) for q in films]

    def _opinion(self, film: str) -> str:
        """What the user ratings say about one film, relative to all rated films."""
        title, rating = self.lex.label(film), self.rating.get(film)
        if rating is None:
            return f"I have no user ratings for {title}."
        share = bisect.bisect_left(self._ratings, rating) / len(self._ratings)
        if share >= 0.9:
            return f"Yes! Users rate {title} higher than {int(share * 100)}% of the movies I know ({rating:.1f}/5)."
        if share >= 0.6:
            return f"Yes, users rate {title} better than most movies I know ({rating:.1f}/5)."
        return f"Users give {title} mixed ratings ({rating:.1f}/5), so it depends on your taste."

    def _describe(self, state: dict) -> str:
        genres = " and ".join(self.lex.label(g).removesuffix(" film") for g in state["genres"])
        text = f"{genres} movies" if genres else "movies"
        for person in state["people"]:
            role = (state["roles"].get(person) or [None])[0]
            text += f" {ROLE_TEXT.get(role, 'with')} {self.lex.label(person)}"
        if state["countries"]:
            text += " made in " + " or ".join(self.lex.label(c) for c in state["countries"])
        if state["subjects"]:
            text += " about " + " and ".join(self.lex.label(s) for s in state["subjects"])
        start, end = state["from_year"], state["to_year"]
        if start and end and end - start == 9 and start % 10 == 0:
            text += f" from the {start}s"
        elif start and end:
            text += f" from {start} to {end}" if start != end else f" from {start}"
        elif start:
            text += f" from {start} on"
        elif end:
            text += f" up to {end}"
        return text
