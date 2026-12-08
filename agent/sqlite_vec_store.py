"""The VectorStore adapter over the SQLite file written by agent.build_rag: exact cosine search with sqlite-vec,
one partition per source. One read-only connection, shared by all chatrooms behind a lock."""

import sqlite3
import threading
from typing import List, Sequence

import sqlite_vec

from agent.vector_store import ScoredChunk

QUERY = """
WITH knn AS (SELECT id, distance FROM vectors WHERE embedding MATCH ? AND source = ? AND k = ?)
SELECT chunks.source, chunks.locator, chunks.text, knn.distance
FROM knn JOIN chunks USING (id) ORDER BY knn.distance"""


class SqliteVecStore:
    def __init__(self, path: str):
        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.db.enable_load_extension(True)
        sqlite_vec.load(self.db)
        self.db.enable_load_extension(False)
        self.model = dict(self.db.execute("SELECT key, value FROM meta").fetchall()).get("model", "")
        self.lock = threading.Lock()

    def search(self, source: str, vector: Sequence[float], n: int) -> List[ScoredChunk]:
        if n <= 0:
            return []
        with self.lock:
            rows = self.db.execute(QUERY, (sqlite_vec.serialize_float32(vector), source, n)).fetchall()
        return [ScoredChunk(source, locator, text, 1.0 - distance) for source, locator, text, distance in rows]
