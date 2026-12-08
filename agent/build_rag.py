"""
Builds the ai-safety vector store: parses the three documents, chunks them, embeds the chunks with
bge (AI_SAFETY_EMBED_MODEL) and writes one SQLite file with a sqlite-vec table.

    python -m agent.build_rag                  uses AI_SAFETY_STORE_PATH and the files in data/rag/
    python -m agent.build_rag --script PATH    the course script PDF, if it is not in data/rag/

Chunks: AI Act one article paragraph (long lists one point each: "Article 3(4)", "Article 5(1)(f)") or annex
part, no recitals; encyclical one numbered paragraph; script one section.
Other units longer than MAX_WORDS are split, keeping their locator.
"""

import argparse
import html
import re
import sqlite3
from html.parser import HTMLParser
from pathlib import Path

from agent.config import PROJECT_ROOT, load_settings
from agent.vector_store import Chunk

DOCS = PROJECT_ROOT / "data" / "rag"
MAX_WORDS = 250
MIN_POINTS = 5  # a long unit with at least this many list points is chunked one point each
POINT = re.compile(r"(?:^|(?<=[:;.]) )\(([a-z]{1,4}|\d{1,3})\) ")
ACT_UNIT = re.compile(r"rct_(\d+)|(\d{3})\.(\d{3})|art_(\d+)|anx_([IVXL]+)$")
SKIP_CLASSES = {"oj-ti-art", "oj-note", "oj-note-tag", "oj-doc-ti", "oj-ti-section-1", "oj-ti-section-2"}
SEGMENT = re.compile(r"(?<=[.;:])\s+(?=\(?[A-Za-z0-9]{1,4}[.)]\s|[A-Z])")
SCRIPT_SKIP = re.compile(r"bibliography|references|acknowledg|foreword|preface", re.I)


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text).replace("\xa0", " ")).strip()


def split(text: str, max_words: int = MAX_WORDS) -> list:
    """Packs sentences and list points into pieces of at most about max_words words."""
    pieces, current = [], []
    for segment in SEGMENT.split(text):
        if current and len(" ".join(current + [segment]).split()) > max_words:
            pieces.append(" ".join(current))
            current = []
        current.append(segment)
    return pieces + [" ".join(current)] if current else pieces


def points(text: str):
    """The intro and the top-level list points ("(a) ...", "(1) ..."); roman sub-points stay inside their point."""
    found, expected = [], None
    for match in POINT.finditer(text):
        label = match.group(1)
        if expected is None and label not in ("a", "1"):
            continue
        if expected is not None and label != expected:
            continue
        if label == "i" and "(ii) " in text[match.end():]:  # (h) (i) (ii): roman, not the letter after h
            continue
        found.append((label, match.start(), match.end()))
        expected = str(int(label) + 1) if label.isdigit() else chr(ord(label) + 1)
    if len(found) < MIN_POINTS:
        return text, []
    ends = [start for _, start, _ in found[1:]] + [len(text)]
    return text[:found[0][1]].strip(), [(label, text[end:stop].strip())
                                        for (label, _, end), stop in zip(found, ends)]


def units_to_chunks(source: str, units) -> list:
    """(locator, heading, text) units -> chunks; each piece of a long unit repeats its heading."""
    chunks = []
    for locator, heading, text in units:
        intro, listed = points(text) if len(text.split()) > MAX_WORDS else (text, [])
        if listed:
            lead = f"{heading}\n{' '.join(intro.split()[:40])}".strip()
            chunks += units_to_chunks(source, [(f"{locator}({label})", lead, point) for label, point in listed])
            continue
        for piece in split(text):
            chunks.append(Chunk(source, locator, f"{heading}\n{piece}" if heading else piece))
    return chunks


class _ActParser(HTMLParser):
    """Collects the text of every recital, article paragraph, article body and annex by its element id."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.texts, self.titles, self.order = [], {}, {}, []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        unit = ACT_UNIT.match(attrs.get("id") or "")
        skip = bool(SKIP_CLASSES & set((attrs.get("class") or "").split()))
        self.stack.append((tag, unit.group(0) if unit else None, skip, attrs.get("class") == "oj-sti-art"))
        if unit and unit.group(0) not in self.texts:
            self.texts[unit.group(0)] = []
            self.order.append(unit.group(0))
        if attrs.get("class") == "oj-super":
            self.handle_data("^")  # 10^25

    def handle_endtag(self, tag):
        while self.stack:
            if self.stack.pop()[0] == tag:
                break

    def handle_data(self, data):
        if any(skip for _, _, skip, _ in self.stack):
            return
        unit = next((u for _, u, _, _ in reversed(self.stack) if u), None)
        if unit is None:
            return
        if any(title for _, _, _, title in self.stack):
            self.titles[unit] = self.titles.get(unit, "") + data
        else:
            self.texts[unit].append(data)


def act_units(path: Path):
    parser = _ActParser()
    parser.feed(path.read_text(encoding="utf-8"))
    for unit in parser.order:
        text = clean("".join(parser.texts[unit]))
        recital, article, paragraph, body, annex = ACT_UNIT.match(unit).groups()
        if not text:
            continue
        if recital:
            continue  # the preamble explains the articles; answers cite the articles themselves
        if article:
            number = int(article)
            title = clean(parser.titles.get(f"art_{number}", "")).strip("`")
            yield f"Article {number}({int(paragraph)})", f"Article {number}: {title}", \
                re.sub(r"^\d+\.\s*", "", text)
        elif body:
            yield f"Article {body}", f"Article {body}: {clean(parser.titles.get(unit, '')).strip('`')}", text
        else:
            yield f"Annex {annex}", f"Annex {annex}", text


def encyclical_units(path: Path):
    """Numbered paragraphs from the introduction on; unnumbered text joins the paragraph before,
    short unpunctuated lines are section headings."""
    page = path.read_text(encoding="utf-8")
    paragraphs = [clean(re.sub(r"<[^>]+>", "", re.sub(r"<a [^>]*>\[\d+\]</a>", "", body)))
                  for attrs, body in re.findall(r"<p([^>]*)>(.*?)</p>", page, re.S)
                  if "MsoFootnote" not in attrs and "copyright" not in attrs]
    first = next(i for i, p in enumerate(paragraphs) if p.startswith("1. "))
    start = max(i for i in range(first) if paragraphs[i] == "INTRODUCTION")  # after the table of contents
    units, section = [], ""
    for text in paragraphs[start:]:
        numbered = re.match(r"(\d+)\.\s+(.*)", text)
        if text.startswith("Given in Rome"):
            break
        if numbered:
            units.append([f"paragraph {numbered.group(1)}", section, numbered.group(2)])
        elif text and len(text) < 120 and not text.endswith((".", ":", ";", "”", "?", "!")):
            section = text.title() if text.isupper() else text
        elif text and units:
            units[-1][2] += " " + text
    return [tuple(unit) for unit in units]


def script_units(path: Path):
    """One unit per lowest table-of-contents section; page headers and hyphenation removed."""
    import pymupdf
    doc = pymupdf.open(path)
    toc = [(level, title.strip(), page) for level, title, page in doc.get_toc()]
    chapter = ""
    for i, (level, title, page) in enumerate(toc):
        if SCRIPT_SKIP.search(title) or (i + 1 < len(toc) and toc[i + 1][0] > level):
            continue
        end = next((p for _, _, p in toc[i + 1:] if p >= page), doc.page_count + 1)
        pages = [doc[p - 1].get_text() for p in range(page, max(page + 1, end))]
        found = re.match(r"CHAPTER (\d+)\.", pages[0]) or re.search(r"\n(\d+)\.\d+(?:\.\d+)?\n", pages[0])
        chapter = found.group(1) if found else chapter
        text = " ".join(re.sub(r"^CHAPTER \d+\..*\n\d+\n", "", p) for p in pages)
        text = clean(re.sub(r"-\n(?=[a-z])", "", text))
        start = text.find(title)
        yield f"Ch. {chapter}: {title}", title, text[start + len(title):] if start >= 0 else text


def build(store_path: Path, script: Path, model: str, revision: str) -> None:
    from agent.embedder import BgeEmbedder
    import sqlite_vec
    chunks = (units_to_chunks("act", act_units(DOCS / "regulation_eu.html"))
              + units_to_chunks("encyclical", encyclical_units(DOCS / "leo.html")))
    if script.exists():
        chunks += units_to_chunks("script", script_units(script))
    else:
        print(f"No course script at {script}: building without it")
    print(f"{len(chunks)} chunks: " + ", ".join(f"{s} {sum(c.source == s for c in chunks)}"
                                               for s in ("act", "encyclical", "script")))
    embedder = BgeEmbedder(model, revision)
    vectors = embedder.embed_passages([chunk.text for chunk in chunks])

    store_path.parent.mkdir(parents=True, exist_ok=True)
    partial = store_path.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    db = sqlite3.connect(partial)
    db.enable_load_extension(True)
    sqlite_vec.load(db)
    db.executescript(f"""
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE chunks(id INTEGER PRIMARY KEY, source TEXT, locator TEXT, text TEXT);
        CREATE VIRTUAL TABLE vectors USING vec0(
            id INTEGER PRIMARY KEY, source TEXT PARTITION KEY,
            embedding float[{len(vectors[0])}] distance_metric=cosine);""")
    db.executemany("INSERT INTO meta VALUES (?, ?)", [("model", model), ("revision", revision)])
    for i, (chunk, vector) in enumerate(zip(chunks, vectors)):
        db.execute("INSERT INTO chunks VALUES (?, ?, ?, ?)", (i, chunk.source, chunk.locator, chunk.text))
        db.execute("INSERT INTO vectors VALUES (?, ?, ?)", (i, chunk.source, sqlite_vec.serialize_float32(vector)))
    db.commit()
    db.close()
    partial.replace(store_path)
    print(f"Wrote {store_path} ({store_path.stat().st_size / 1e6:.1f} MB)")


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--script", type=Path, default=DOCS / "script-2026.pdf", help="course script PDF")
    args = parser.parse_args(argv)
    settings = load_settings()
    build(Path(settings.ai_safety_store_path), args.script,
          settings.ai_safety_embed_model, settings.ai_safety_embed_revision)


if __name__ == "__main__":
    main()
