"""Stage 4 NLU: the slots of a recommendation message, read in code from the graph's own names.

Films and people are the longest capitalised runs of words that are graph labels (several per message,
"The Witch, The Babadook, and Get Out"), else a close label for typos ("Ghandi"). Genres, periods and cues
("already watched", "didn't like", "them", "she") come from word patterns.
"""

import logging
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import List, Optional

from rapidfuzz import process
from rapidfuzz.distance import Indel

from agent.parser import STOPWORDS

log = logging.getLogger("agent.slots")

TOKEN = re.compile(r"[\w'’&:.!?-]+")
MAX_WORDS = 10
FUZZY_CUTOFF = 0.8
REQUEST = re.compile(r"\b(re+c+o+m+e*n+d\w*|suggest\w*|what (else|other)|similar|(should|could|can) i watch|"
                     r"to watch|any (ideas|tips))\b", re.IGNORECASE)
SEEN = re.compile(r"\b(already|have|'ve|has)\s+(\w+\s+)?(watched|seen|saw)\b|"
                  r"\b(seen|watched|saw)\s+(them|it|those|these|all|both|that)\b", re.IGNORECASE)
DISLIKE = re.compile(r"\b(didn'?t|did not|don'?t|do not|never|not)\s+(really\s+)?(like|enjoy|love|want)\b|"
                     r"\b(hated?|disliked?|boring|without|except|not a fan)\b", re.IGNORECASE)
BACK = re.compile(r"\b(them|it|those|these|both|that one)\b", re.IGNORECASE)  # the films just mentioned
PERSON_PRONOUN = re.compile(r"\b(he|she|him|his|her|they)\b", re.IGNORECASE)
YES = re.compile(r"^\W*(yes|yeah|yep|sure|ok|okay|i do(?! not)|sounds good|definitely|of course|absolutely)\b",
                 re.IGNORECASE)
NO = re.compile(r"^\W*(no|nope|nah|not really)\b", re.IGNORECASE)
ANY = re.compile(r"\b(don'?t mind|do not mind|doesn'?t matter|does not matter|whatever|either|no preference|"
                 r"don'?t care|anything)\b", re.IGNORECASE)
LENGTH = re.compile(r"\b\d+\s*(min|mins|minutes|h|hours?)\b|\b(short|length|runtime|duration|long)\b",
                    re.IGNORECASE)
CLAUSE = re.compile(r"[.;!?]+(\s|$)|\bbut\b|\bhowever\b", re.IGNORECASE)
NEGATION_CUE = re.compile(r"\b(?:not|no|never|without|except|nothing|neither)\b|\b\w+n't\b", re.IGNORECASE)
SEGMENT = re.compile(r"[,;]|\band\b|\bor\b", re.IGNORECASE)
NEG_CUE = re.compile(r"(?:%s)|(?:%s)" % (DISLIKE.pattern, NEGATION_CUE.pattern), re.IGNORECASE)
PERSON_BEFORE = re.compile(r"\b(by|with|starring|featuring|actor|actress|director)\W*$", re.IGNORECASE)
PERSON_AFTER = re.compile(r"^\W*(movies|films)\b", re.IGNORECASE)
GENRE_SYNONYMS = {"cartoon": "animated", "animation": "animated", "anime": "animated", "scary": "horror",
                  "sci-fi": "science fiction", "scifi": "science fiction", "romcom": "romantic comedy",
                  "rom-com": "romantic comedy", "funny": "comedy", "kids": "children's", "romantic": "romance",
                  "biopic": "biographical", "documentaries": "documentary", "mafia": "gangster", "mob": "gangster"}
NOT_GENRES = {"art", "epic", "trial", "short", "independent", "flashback", "silent", "speculative fiction"}

DECADE = re.compile(r"\b'?(\d{2}|\d{4})'?s\b")
AFTER = re.compile(r"\b(after|since|from|newer than|later than|post)\s+(\d{4})(?!s)\b", re.IGNORECASE)
BEFORE = re.compile(r"\b(before|until|till|up to|older than|earlier than|pre)\s+(\d{4})(?!s)\b", re.IGNORECASE)
BETWEEN = re.compile(r"\b(?:between|from)\s+(\d{4})\s*(?:and|to|-)\s*(\d{4})\b", re.IGNORECASE)
IN_YEAR = re.compile(r"\bin\s+(\d{4})(?!s)\b", re.IGNORECASE)
NEWER = re.compile(r"^\W*(after|newer|new|recent)\W*$|\b(newer|recent|modern|latest)\b", re.IGNORECASE)
OLDER = re.compile(r"^\W*(before|older|old)\W*$|\b(older|old|classic|classics)\b", re.IGNORECASE)
SPLIT_YEAR = 2000  # "newer movies (after 2000) or older movies (before 2000)?"
SHORT = re.compile(r"\b(short|max(imum)?|under|less than|at most|no longer than)\b", re.IGNORECASE)
OPINION = re.compile(r"\b(do|would|should|can|could) you (recommend|suggest)\b(?!\s+(me|us|a|an|some|something|"
                     r"anything|any|movies?|films?|more|other|others)\b)|\bis (it|this|that|\w+) (any )?(good|worth|great)\b|"
                     r"\bworth (watching|it|a watch|seeing)\b|\bshould i (watch|see) (it|this|that)\b", re.IGNORECASE)
MORE = re.compile(r"\b(else|other|others|similar|more|like (it|this|that|them))\b", re.IGNORECASE)
CHAT_WORDS = {"hello", "hi", "hey", "thanks", "thank you", "yes", "no", "ok", "okay", "sure", "great", "cool", "nice",
              "bye", "why", "what", "help", "test", "after", "before", "older", "newer"}
ROLES = [(re.compile(r"\b(directed|director|directors|filmmaker)(\s+by)?\W*$", re.IGNORECASE), ["P57"]),
         (re.compile(r"\b(starring|stars|starred|actor|actress|featuring)(\s+by)?\W*$", re.IGNORECASE), ["P161"]),
         (re.compile(r"\b(written|writer|screenwriter|screenplay)(\s+by)?\W*$", re.IGNORECASE), ["P58"]),
         (re.compile(r"\b(music|composed|composer|score)(\s+by)?\W*$", re.IGNORECASE), ["P86"]),
         (re.compile(r"\b(costumes?|costume designer)(\s+by)?\W*$", re.IGNORECASE), ["P2515"]),
         (re.compile(r"\b(produced|producer)(\s+by)?\W*$", re.IGNORECASE), ["P162"]),
         (re.compile(r"\b(shot|cinematographer|photographed)(\s+by)?\W*$", re.IGNORECASE), ["P344"])]
DEMONYMS = {"american": "united states of america", "usa": "united states of america", "us": "united states of america",
            "british": "united kingdom", "uk": "united kingdom", "english": "united kingdom", "italian": "italy",
            "french": "france", "german": "germany", "spanish": "spain", "japanese": "japan",
            "korean": "south korea", "chinese": "people's republic of china", "china": "people's republic of china",
            "indian": "india", "mexican": "mexico", "swedish": "sweden", "danish": "denmark", "russian": "russia",
            "canadian": "canada", "australian": "australia", "irish": "ireland", "brazilian": "brazil",
            "iranian": "iran", "polish": "poland", "norwegian": "norway", "finnish": "finland", "greek": "greece",
            "turkish": "turkey", "argentinian": "argentina", "dutch": "kingdom of the netherlands",
            "belgian": "belgium", "hong kong": "hong kong", "taiwanese": "taiwan", "soviet": "soviet union"}
SUBJECT_ALIASES = {"ai": "artificial intelligence", "a.i.": "artificial intelligence", "robots": "robot"}
NOT_COUNTRIES = {"georgia", "jordan", "chad", "us"}  # also names and words; "US" only in upper case


@dataclass
class Slots:
    request: bool = False
    liked: List[str] = field(default_factory=list)  # film Q-ids
    seen: List[str] = field(default_factory=list)
    disliked: List[str] = field(default_factory=list)
    people: List[str] = field(default_factory=list)
    genres: List[str] = field(default_factory=list)
    not_people: List[str] = field(default_factory=list)  # "without X": films featuring X are excluded
    not_genres: List[str] = field(default_factory=list)
    excluded_decades: List[int] = field(default_factory=list)  # "but not the 90s"
    from_year: Optional[int] = None
    to_year: Optional[int] = None
    seen_shown: bool = False  # "I already watched all of them"
    disliked_shown: bool = False
    person_pronoun: bool = False  # "the movies he worked on"
    yes: bool = False
    no: bool = False
    any: bool = False  # "I don't mind"
    length: bool = False  # a runtime wish: the graph has no runtimes
    short: bool = False  # "something short": short films are preferred
    countries: List[str] = field(default_factory=list)  # country of origin
    subjects: List[str] = field(default_factory=list)  # main subject: "movies about artificial intelligence"
    roles: dict = field(default_factory=dict)  # person -> the properties of their role ("directed by" -> P57)
    opinion: bool = False  # "do you recommend it?": a question about one film
    last_film: Optional[str] = None  # the last film named, for "it"

    def has_wish(self) -> bool:
        return bool(self.liked or self.people or self.genres or self.countries or self.subjects or self.from_year
                    or self.to_year)


class SlotReader:
    def __init__(self, lexicon, fuzzy_labels, genres: dict, first_film, rank=None, countries: Optional[dict] = None,
                 subjects: Optional[dict] = None):
        """`genres`/`countries`/`subjects`: name ("horror", "italy", "robot") -> Q-id; `first_film`: the first film of a series;
        `rank`: same-named entities, best known first."""
        self.lex = lexicon
        self.fuzzy_labels = fuzzy_labels
        self.first_film = first_film
        self.rank = rank or (lambda ids: ids)
        countries = {name: q for name, q in (countries or {}).items() if name not in NOT_COUNTRIES}
        countries.update({word: countries[name] for word, name in DEMONYMS.items() if name in countries})
        self.countries = countries
        self.country_pattern = re.compile(r"\b(" + "|".join(map(re.escape, sorted(countries, key=len, reverse=True)))
                                          + r")\b", re.IGNORECASE) if countries else None
        subjects = dict(subjects or {})
        subjects.update({word: subjects[name] for word, name in SUBJECT_ALIASES.items() if name in subjects})
        self.subjects = subjects
        self.subject_pattern = re.compile(r"\babout (?:the |a |an )?(" + "|".join(
            map(re.escape, sorted(subjects, key=len, reverse=True))) + r")s?\b", re.IGNORECASE) if subjects else None
        self.series = defaultdict(list)  # "star wars" -> the films titled "Star Wars: ..."
        for label, ids in lexicon.lbl2ent.items():
            if ":" in label:
                self.series[label.split(":")[0].strip()] += [q for q in ids if lexicon.is_film(q)]
        names = {name: q for name, q in genres.items() if name not in NOT_GENRES}
        names.update({word: genres[name] for word, name in GENRE_SYNONYMS.items() if name in genres})
        self.genres = names
        alternatives = sorted(names, key=len, reverse=True)
        self.genre_pattern = re.compile(r"\b(" + "|".join(map(re.escape, alternatives)) + r")(s|es)?\b",
                                        re.IGNORECASE)

    def read(self, text: str) -> Slots:
        text = text.replace("’", "'").strip()
        slots = Slots(request=bool(REQUEST.search(text)))
        names = self._names(text)
        clauses = self._clauses(text, names)
        taken = [(start, end) for start, end, *_ in names]
        for i, ((start, end, film, person), cue) in enumerate(zip(names, clauses["cues"])):
            if person:
                role = next((props for pattern, props in ROLES if pattern.search(text[max(0, start - 40):start])), None)
                if role:
                    slots.roles[person] = role
                if _segment_negated(text, start, taken):
                    slots.not_people.append(person)
                    slots.people = [p for p in slots.people if p != person]
                else:
                    slots.people.append(person)
                    slots.not_people = [p for p in slots.not_people if p != person]
            else:
                getattr(slots, cue).append(film)
        slots.seen_shown, slots.disliked_shown = clauses["seen_back"], clauses["disliked_back"]
        if slots.seen_shown and slots.disliked_shown:
            slots.disliked_shown = False  # "seen them all" counts; a dislike "of them" is the same exclusion
        for match in self.genre_pattern.finditer(text):
            if not any(a <= match.start() < b for a, b in taken):
                target = slots.not_genres if _segment_negated(text, match.start(), taken) else slots.genres
                genre = self.genres[match.group(1).lower()]
                target.append(genre)
                other = slots.genres if target is slots.not_genres else slots.not_genres
                other[:] = [g for g in other if g != genre]  # the last mention wins
        slots.genres = list(dict.fromkeys(slots.genres))
        slots.not_genres = list(dict.fromkeys(slots.not_genres))
        slots.from_year, slots.to_year, slots.excluded_decades = _period(text, taken)
        slots.person_pronoun = bool(PERSON_PRONOUN.search(text)) and not names
        slots.yes, slots.no = bool(YES.search(text)), bool(NO.search(text))
        slots.any, slots.length = bool(ANY.search(text)), bool(LENGTH.search(text))
        slots.short = slots.length and bool(SHORT.search(text))
        if self.country_pattern:
            for match in self.country_pattern.finditer(text):
                word = match.group(1)
                if not any(a <= match.start() < b for a, b in taken) and (word.lower() != "us" or word == "US"):
                    slots.countries.append(self.countries.get(word.lower(), self.countries.get(word)))
            slots.countries = list(dict.fromkeys(slots.countries))
        if self.subject_pattern:
            slots.subjects = list(dict.fromkeys(self.subjects[m.group(1).lower()]
                                                for m in self.subject_pattern.finditer(text)))
        films = [film for _start, _end, film, _person in names if film]
        slots.last_film = films[-1] if films else None
        slots.opinion = bool(OPINION.search(text)) and not MORE.search(text) and len(films) <= 1
        log.debug("slots: %s", {k: v for k, v in asdict(slots).items() if v})
        return slots

    # --- names ----------------------------------------------------------------

    def _names(self, text: str):
        """(start, end, film or None, person or None) for each name, in text order."""
        words = [(m.start(), m.end()) for m in TOKEN.finditer(text)]
        found, taken = [], set()
        for n in range(min(len(words), MAX_WORDS), 0, -1):
            for i in range(len(words) - n + 1):
                if taken & set(range(i, i + n)):
                    continue
                start, end = words[i][0], words[i + n - 1][1]
                phrase = text[start:end].rstrip("?.!,:;'")
                if not (self._plausible(text, words, i, phrase) or _alone(text, start, start + len(phrase))):
                    continue
                entity = self._entity(text, start, start + len(phrase), phrase.lower())
                if entity:
                    found.append((start, start + len(phrase)) + entity)
                    taken |= set(range(i, i + n))
        for i, j in self._runs(text, words, taken):  # typos: "Ghandi"
            word = lambda k: text[words[k][0]:words[k][1]]
            while j > i and (word(j).lower() in STOPWORDS or word(j) == "I"):
                j -= 1  # "Ghandi and I" -> "Ghandi"
            start, end = words[i][0], words[j][1]
            phrase = text[start:end].rstrip("?.!,:;'")
            if len(phrase) < 5:
                continue
            match = process.extractOne(phrase.lower(), self.fuzzy_labels, scorer=Indel.normalized_similarity,
                                       score_cutoff=FUZZY_CUTOFF)
            entity = match and self._entity(text, start, start + len(phrase), match[0])
            if entity:
                found.append((start, start + len(phrase)) + entity)
        return sorted(found)

    def _entity(self, text: str, start: int, end: int, label: str):
        ids = self.lex.lbl2ent.get(label, [])
        if not label.startswith("the "):  # "Godfather" also means "The Godfather"
            ids = ids + self.lex.lbl2ent.get("the " + label, [])
        films = [q for q in ids if self.lex.is_film(q)]
        people = [q for q in ids if self.lex.is_human(q)]
        if films:  # same title, several films: the best-known one ("The Godfather" of 1972, not a namesake)
            film = self.rank(films)[0]
        elif self.series.get(label):  # "Star Wars": the first film of the series
            film = self.first_film(self.series[label])
        else:
            film = None
        if not (film or people):
            return None
        person = people[0] if people else None
        if film and person:  # "Marie Antoinette": a person only after "by"/"with" or before "movies"
            if PERSON_BEFORE.search(text[:start]) or PERSON_AFTER.search(text[end:]):
                return None, person
            return film, None
        return film, person

    @staticmethod
    def _plausible(text: str, words, i: int, phrase: str) -> bool:
        """A title or name: its content words are capitalised; "I", "Can" and sentence starts alone are not."""
        tokens = phrase.split()
        if not tokens or len(phrase) < 3:
            return False
        content = [t for t in tokens if t.lower().strip("?!.,:;'") not in STOPWORDS]
        if not content or not all(t[0].isupper() or t[0].isdigit() for t in content):
            return False
        if not (tokens[0][0].isupper() or tokens[0][0].isdigit()):
            return False
        capitals = sum(1 for t in content if t != "I")
        initial = text[:words[i][0]].rstrip()[-1:] in ("", ".", "!", "?")
        return capitals >= (2 if initial else 1)

    def _runs(self, text: str, words, taken):
        """Maximal runs of capitalised words that are not already a name."""
        i = 0
        while i < len(words):
            j = i
            while j < len(words) and j not in taken and self._plausible(text, words, i, text[words[i][0]:words[j][1]]):
                j += 1
            if j > i:
                yield i, j - 1
            i = j + 1 if j == i else j

    # --- cues -----------------------------------------------------------------

    @staticmethod
    def _clauses(text: str, names):
        """The cue of each name's clause ("liked", "seen" or "disliked"); whether a clause without names that
        says "them/it" refers back to the films of the clause before, or else to the bot's suggestions."""
        cuts = [0] + [m.end() for m in CLAUSE.finditer(text)
                      if not any(a <= m.start() < b for a, b, *_ in names)] + [len(text) + 1]
        clauses = [text[a:b] for a, b in zip(cuts, cuts[1:])]
        cue_of = lambda c: "disliked" if DISLIKE.search(c) else "seen" if SEEN.search(c) else "liked"
        clause_of = lambda pos: next(k for k in range(len(cuts) - 1) if cuts[k] <= pos < cuts[k + 1])
        cues = [cue_of(clauses[clause_of(start)]) for start, *_ in names]
        result = {"cues": cues, "seen_back": False, "disliked_back": False}
        for k, clause in enumerate(clauses):
            if any(clause_of(start) == k for start, *_ in names) or cue_of(clause) == "liked":
                continue
            if not BACK.search(clause) and not SEEN.search(clause):
                continue
            earlier = [n for n, (start, *_) in enumerate(names) if clause_of(start) == k - 1]
            if earlier:  # "I already watched Nosferatu the Vampyre but I didn't like it."
                for n in earlier:
                    cues[n] = cue_of(clause) if cue_of(clause) == "disliked" else cues[n]
            else:
                result[cue_of(clause) + "_back"] = True
        return result


GIVE_MORE = re.compile(r"\b(?:more|else|other|another|similar|ones)\b", re.IGNORECASE)


def rec_anaphora(text: str) -> bool:
    """A person pronoun sharing a clause with a give-me-more marker ("anything else by him?"):
    the follow-up phrasing a guard may copy as a movie question, but which only the
    recommender can resolve. A bare pronoun ("did he win awards?") stays factual."""
    cuts = [0] + [m.end() for m in CLAUSE.finditer(text)] + [len(text) + 1]
    for match in PERSON_PRONOUN.finditer(text):
        k = max(i for i, c in enumerate(cuts) if c <= match.start())
        if GIVE_MORE.search(text[cuts[k]:cuts[k + 1]]):
            return True
    return False


def _alone(text: str, start: int, end: int) -> bool:
    """Whether a capitalised phrase is the whole message ("Godfather>"), so it may start the sentence."""
    phrase = text[start:end]
    rest = re.sub(r"[\W_]+", "", text[:start] + text[end:])
    return not rest and phrase[:1].isupper() and phrase.lower() not in CHAT_WORDS


def _segment_negated(text: str, pos: int, taken: list) -> bool:
    """Whether a dislike or negation cue governs the feature at `pos`: the cue must lie in the
    feature's own segment (the run since the last comma or conjunction), and name spans and
    indifference idioms are blanked, so cues inside titles ("No Country for Old Men") and in
    "don't mind" do not leak onto later features."""
    blanked = text
    for a, b in list(taken) + [(m.start(), m.end()) for m in ANY.finditer(text)]:
        blanked = blanked[:a] + " " * (b - a) + blanked[b:]
    cuts = [0] + [m.end() for m in SEGMENT.finditer(blanked[:pos])]
    return bool(NEG_CUE.search(blanked[cuts[-1]:pos]))


def _period(text: str, taken: list = ()):
    """(from_year, to_year, excluded_decades): the first positive period wins; a decade under a
    negator ("but not the 90s") becomes an exclusion. Negated ranges are dropped, not inverted."""
    excluded, period = [], None
    cuts = [0] + [m.end() for m in CLAUSE.finditer(text)] + [len(text) + 1]
    for a, b in zip(cuts, cuts[1:]):
        clause = text[a:b]
        match = BETWEEN.search(clause)
        if match and not _segment_negated(text, a + match.start(), taken) and period is None:
            period = (int(match.group(1)), int(match.group(2)))
        for match in DECADE.finditer(clause):
            value = int(match.group(1))
            if value % 10:
                continue
            start = value if value > 99 else (1900 + value if value >= 30 else 2000 + value)
            if not 1880 <= start <= 2090:
                continue
            if _segment_negated(text, a + match.start(), taken):
                excluded.append(start)
            elif period is None:
                period = (start, start + 9)
        if period is not None:
            continue
        after, before = AFTER.search(clause), BEFORE.search(clause)
        start = end = None
        if after and not _segment_negated(text, a + after.start(), taken):
            year = int(after.group(2))
            start = year + 1 if after.group(1).lower() in ("after", "newer than", "later than", "post") else year
        if before and not _segment_negated(text, a + before.start(), taken):
            year = int(before.group(2))
            end = year - 1 if before.group(1).lower() in ("before", "older than", "earlier than", "pre") else year
        if start or end:
            period = (start, end)
            continue
        match = IN_YEAR.search(clause)
        if match and not _segment_negated(text, a + match.start(), taken):
            period = (int(match.group(1)), int(match.group(1)))
            continue
        newer, older = NEWER.search(clause), OLDER.search(clause)
        if newer and not _segment_negated(text, a + newer.start(), taken):
            period = (SPLIT_YEAR, None)
        elif older and not _segment_negated(text, a + older.start(), taken):
            period = (None, SPLIT_YEAR - 1)
    start, end = period or (None, None)
    return start, end, list(dict.fromkeys(excluded))
