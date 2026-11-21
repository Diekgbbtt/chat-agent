"""Stage 4: movie recommendations from the graph, over a multi-turn conversation.

The guard reads the recent conversation and says whether a message is a new request and what it adds
(liked, watched or disliked films, genres, people, years); a new request starts over, a follow-up adds. With liked films, the films that share their features are recommended,
rarer shared features weighing more (a costume designer counts more than "drama film"). With only
constraints, the best-rated matching films are recommended, after one clarifying question if the
request is too broad. No LLM call is made here.
"""

import csv
import math
import re
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional

from agent import nlg
from agent.lexicon import WDT, qid
from agent.query import QueryEngine

FEATURES = ["P57", "P58", "P161", "P86", "P2515", "P344", "P1040", "P272", "P136", "P495", "P179", "P921",
            "P144", "P364"]
PEOPLE = ["P161", "P57", "P58", "P86", "P2515", "P162", "P344"]
FILM = "?f wdt:P31 wd:Q11424 ."
SHOWN = 3  # recommendations per reply
FETCH = 6  # features used to collect candidates
SCORED = 12  # features used to score them
BROAD = 50  # more matching films than this, without liked films: ask a clarifying question first
YEAR = "xsd:integer(SUBSTR(STR(?d), 1, 4))"
REQUEST = re.compile(r"\b(re+c+o+m+e*n+d|suggest)", re.IGNORECASE)  # also "reccomend", "recomend"
PERIOD = re.compile(r"\d|\b(old|new|recent|classic|decade|century|modern|latest)", re.IGNORECASE)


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

    # --- conversation -------------------------------------------------------

    def reply(self, preferences: dict, session, text: str = "") -> str:
        """Recommendations for what the user wants now; the guard has read the conversation."""
        if REQUEST.search(text):  # "recommend me a comedy" always starts over, whatever the model said
            preferences = dict(preferences, new=True)
        if preferences.get("new") and text and not PERIOD.search(text):  # a period carried over from before
            preferences = dict(preferences, from_year=None, to_year=None)
        state, unknown = self._resolve(self._merge(preferences, session))
        asked = session.state.pop("rec_asked", False)  # the bot's last turn was a clarifying question
        if unknown:
            return nlg.unknown_entity(" or ".join(unknown)) + " " + self._question(state)
        if state["liked"]:
            films, reason = self._similar(state)
            if films:
                return f"You might like {nlg.join_and(films)}. Like the films you mentioned, they share {reason}."
            return "Sorry, I couldn't find a similar movie in my knowledge graph. " + self._question(state)
        if not (state["genres"] or state["people"] or state["from_year"] or state["to_year"]):
            return self._ask(state, session)
        matching = self._matching(state)
        if len(matching) > BROAD and not asked:
            return self._ask(state, session)
        best = self._best(matching)
        text = f"Here are some well-rated {self._describe(state)}: {nlg.join_and(self._names(best))}." if best else ""
        if len(best) < SHOWN and state["seen"]:  # ran out ("I already watched all of them"): more like those
            more, reason = self._similar(dict(state, liked=state["seen"], people=[]))
            more = [m for m in more if m not in self._names(best)][:SHOWN - len(best)]
            if more:
                text += (f" {'Since you have seen the others' if best else 'Since you have seen those'}, you might "
                         f"also like {nlg.join_and(more)}: like them, they share {reason}.")
        return text.strip() or "Sorry, I couldn't find a matching movie in my knowledge graph. " + self._question(state)

    @staticmethod
    def _merge(prefs: dict, session) -> dict:
        """A new request starts over; a follow-up adds to the wishes so far, a new genre or period replaces the old."""
        wishes = {} if prefs.get("new") else session.state.get("rec", {})
        merged = {key: wishes.get(key, []) + prefs.get(key, []) for key in ("liked", "watched", "disliked", "people")}
        merged["genres"] = prefs.get("genres") or wishes.get("genres", [])
        for key in ("from_year", "to_year"):
            merged[key] = prefs.get(key) if prefs.get("from_year") or prefs.get("to_year") else wishes.get(key)
        session.state["rec"] = merged
        return merged

    def _resolve(self, prefs: dict):
        """Names to Q-ids; the names that are not in the graph."""
        state = {"liked": [], "seen": [], "excluded": [], "genres": [], "people": [],
                 "from_year": prefs.get("from_year"), "to_year": prefs.get("to_year")}
        unknown = []
        for key, find in (("liked", self._film), ("genres", self._genre), ("people", self._person)):
            for name in prefs.get(key, []):
                found = find(name)
                if found:
                    state[key].append(found)
                elif key == "people" and self._film(name):  # the model sometimes files a film under people
                    state["liked"].append(self._film(name))
                else:
                    unknown.append(name)
        for key, target in (("watched", "seen"), ("disliked", "excluded")):
            for name in prefs.get(key, []):
                film = self._film(name)
                if film:
                    state[target].append(film)
        state["excluded"] += state["seen"]
        return state, unknown

    def _names(self, films) -> List[str]:
        return [self.lex.label(q) for q in films]

    def _person(self, name: str) -> Optional[str]:
        return next((q for q in self.engine.resolve(name) if self.lex.is_human(q)), None)

    def _film(self, name: str) -> Optional[str]:
        film = next((q for q in self.engine.resolve(name) if self.lex.is_film(q)), None)
        if film is None:  # "Star Wars" is the franchise; the film is "Star Wars: Episode IV – A New Hope"
            prefix = name.lower().strip() + ":"
            films = [q for label, ids in self.lex.lbl2ent.items() if label.startswith(prefix)
                     for q in ids if self.lex.is_film(q)]
            film = min(films, key=self._release, default=None)  # the first film of the series
        return film

    def _release(self, film: str) -> str:
        rows = self.kg.query(f"SELECT (MIN(STR(?d)) AS ?d) WHERE {{ wd:{film} wdt:P577 ?d }}").rows
        return rows[0][0].value if rows and rows[0][0] is not None else "9999"

    def _genre(self, name: str) -> Optional[str]:
        name = name.lower().strip().removesuffix(" movies").removesuffix(" movie")
        for label in (name + " film", name.removesuffix("s") + " film", name):
            for q in self.lex.lbl2ent.get(label, []):
                if self.kg.query(f"ASK {{ ?f wdt:P136 wd:{q} ; wdt:P31 wd:Q11424 }}"):
                    return q
        return None

    def _ask(self, state: dict, session) -> str:
        session.state["rec_asked"] = True
        return self._question(state)

    @staticmethod
    def _question(state: dict) -> str:
        if not (state["genres"] or state["people"] or state["from_year"] or state["to_year"] or state["liked"]):
            return ("What are you in the mood for? Tell me a genre, an actor or director you like, a period, "
                    "or a few movies you enjoyed.")
        if not (state["from_year"] or state["to_year"]):
            return "Do you prefer newer movies (after 2000) or older movies (before 2000)?"
        if not state["people"]:
            return "Do you have a favourite actor or director?"
        return "Is there a genre you would like?"

    # --- recommendations ----------------------------------------------------

    def _constraints(self, state: dict) -> str:
        parts = []
        if state["genres"]:
            parts.append(f"VALUES ?g {{ {' '.join('wd:' + g for g in state['genres'])} }} ?f wdt:P136 ?g .")
        if state["people"]:
            roles = "|".join("wdt:" + p for p in PEOPLE)
            parts.append(f"VALUES ?p {{ {' '.join('wd:' + p for p in state['people'])} }} ?f {roles} ?p .")
        years = [f"{YEAR} >= {int(state['from_year'])}" if state["from_year"] else "",
                 f"{YEAR} <= {int(state['to_year'])}" if state["to_year"] else ""]
        if any(years):
            parts.append(f"?f wdt:P577 ?d . FILTER({' && '.join(y for y in years if y)})")
        return " ".join(parts)

    def _matching(self, state: dict) -> List[str]:
        rows = self.kg.query(f"SELECT DISTINCT ?f WHERE {{ {FILM} {self._constraints(state)} }}",
                             max_rows=20_000).rows
        excluded = set(state["excluded"]) | set(state["liked"])
        return [q for q in (qid(r[0].value) for r in rows) if q not in excluded]

    def _best(self, films, scores: Optional[Dict[str, float]] = None) -> List[str]:
        """The top Q-ids: highest score, then best user rating."""
        scores = scores or {}
        named = [q for q in films if q in self.lex.ent2lbl]
        return sorted(named, key=lambda q: (-scores.get(q, 0), -self.rating.get(q, 0), self.lex.label(q)))[:SHOWN]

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

    def _similar(self, state: dict):
        counts = Counter(f for film in dict.fromkeys(state["liked"]) for f in self._features(film))
        seeds = len(set(state["liked"]))
        common = {f: c for f, c in counts.items() if c >= 2} if seeds >= 2 else dict(counts)
        common = common or dict(counts)
        weights = {f: self._weight(f, c) for f, c in common.items()}
        top = sorted(weights, key=weights.get, reverse=True)[:SCORED]
        holders = {f: self._films_with(f) for f in top}
        candidates = set().union(*(holders[f] for f in top[:FETCH])) if top else set()
        if self._constraints(state):
            candidates &= set(self._matching(state))
        candidates -= set(state["excluded"]) | set(state["liked"])
        scores = {c: sum(weights[f] for f in top if c in holders[f]) for c in candidates}
        best = self._best(candidates, scores)
        if not best:
            return [], ""
        reason = max(top, key=lambda f: weights[f] * sum(c in holders[f] for c in best))
        return self._names(best), self._feature_text(reason)

    def _feature_text(self, feature) -> str:
        prop, value = feature
        if prop == "decade":
            return f"the decade, the {value}s"
        return f"the {self.engine.properties[prop].label if prop in self.engine.properties else prop} " \
               f"{self.lex.label(value)}"

    def _describe(self, state: dict) -> str:
        genres = " and ".join(self.lex.label(g).removesuffix(" film") for g in state["genres"])
        text = f"{genres} movies" if genres else "movies"
        if state["people"]:
            text += " with " + " and ".join(self.lex.label(p) for p in state["people"])
        start, end = state["from_year"], state["to_year"]
        if start and end and end - start == 9 and start % 10 == 0:
            text += f" from the {start}s"
        elif start and end:
            text += f" from {start} to {end}"
        elif start:
            text += f" from {start} on"
        elif end:
            text += f" up to {end}"
        return text
