"""The walkthrough store that search_guide searches.

scripts/build_walkthrough_embeddings.py builds data/bulbapedia/walkthroughs.sqlite
from data/bulbapedia/chunks.jsonl: one row per chunk with its text and its
embedding, plus an FTS5 keyword index of the same text.

A search ranks one game's chunks two ways and merges the rankings:

- Embeddings: the query is embedded with the store's model and compared with
  every chunk by cosine similarity. The vectors are stored normalized to
  length 1, so that is a dot product, done in plain Python.
- Keywords: the query's words, minus common ones, are matched against the
  FTS5 index (any word matches) and ranked by BM25, with heading words
  weighted 3x. Porter stemming and accent folding apply to both sides.

Reciprocal rank fusion merges the top 20 of each: a chunk scores
1/(60 + rank) in each list it is in. Embeddings-only search stays available
as an internal option for comparing the two (scripts/compare_search.py).

The store holds Bulbapedia's text, so it stays in data/bulbapedia/ under
CC BY-NC-SA 2.5 (see data/bulbapedia/NOTICE).
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from array import array
from contextlib import closing
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from urllib.parse import quote

from pokeguide.db import ToolError

ROOT = Path(__file__).resolve().parent.parent
STORE_PATH = ROOT / "data" / "bulbapedia" / "walkthroughs.sqlite"
BUILD_SCRIPT = "scripts/build_walkthrough_embeddings.py"
EMBEDDING_MODEL = "text-embedding-3-small"
RESULT_COUNT = 5
CANDIDATES = 20        # taken from each ranking before merging
RRF_K = 60             # reciprocal rank fusion: 1 / (RRF_K + rank)
HEADING_WEIGHT = 3.0   # BM25 weight of a heading word, relative to a body word
BULBAPEDIA = "https://bulbapedia.bulbagarden.net"
METHODS = ("hybrid", "embeddings")

SCHEMA = """
CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE chunk (
    id        TEXT PRIMARY KEY,  -- red-blue-p05-06
    game      TEXT NOT NULL,     -- PokéAPI version group: red-blue
    page      TEXT NOT NULL,     -- Walkthrough:Pokémon Red and Blue/Part 5
    revision  INTEGER NOT NULL,
    headings  TEXT NOT NULL,     -- JSON list: ["Cerulean City", "Cerulean Gym"]
    text      TEXT NOT NULL,     -- starts with the heading line
    embedding BLOB NOT NULL      -- float32s, normalized to length 1
);
CREATE INDEX chunk_game ON chunk (game);

-- Keyword index; its rowid is the chunk's rowid. The heading column holds the
-- chunk's own headings ("Cerulean City › Cerulean Gym"), without the game title
-- and part every chunk of a game shares. The body is the text after the heading line.
CREATE VIRTUAL TABLE chunk_fts USING fts5(
    heading,
    body,
    tokenize = 'porter unicode61 remove_diacritics 2'
);
"""

# Words dropped from the keyword query: question words and other words that say
# nothing about where to look.
STOPWORDS = frozenset("""
    a about after all also am an and any are as at be been before but by can could
    did do does doing find for from get gets getting go goes going got has have how
    i if in into is it its me my need of on or out should so than that the their
    them then there these this those through to up use using was way we what when
    where which who why will with would you your
""".split())

WORD = re.compile(r"\w+")

Embedder = Callable[[Sequence[str], str], list[list[float]]]


def normalize(vector: Sequence[float]) -> list[float]:
    length = math.sqrt(sum(x * x for x in vector))
    if length == 0:
        raise ValueError("Can't normalize a zero vector.")
    return [x / length for x in vector]


def pack(vector: Sequence[float]) -> bytes:
    """A vector as a BLOB: normalized, then float32s."""
    return array("f", normalize(vector)).tobytes()


def unpack(blob: bytes) -> array:
    vector = array("f")
    vector.frombytes(blob)
    return vector


def page_url(title: str) -> str:
    return f"{BULBAPEDIA}/wiki/{quote(title.replace(' ', '_'), safe=':/')}"


def keyword_terms(query: str) -> list[str]:
    """The query's words for keyword search: lowercased, without common words,
    single letters or repeats. Single digits stay ("Route 2").

    Each pair of neighboring words is also searched joined, because Gen 2 squashes
    item names to fit the screen: "Secret Potion" also searches "secretpotion".
    """
    words = [
        word for word in WORD.findall(query.lower())
        if word not in STOPWORDS and (len(word) > 1 or word.isdigit())
    ]
    terms: list[str] = []
    for term in words + [first + second for first, second in zip(words, words[1:])]:
        if term not in terms:
            terms.append(term)
    return terms


def fts_phrase(term: str) -> str:
    """One term as an FTS5 string, so words like "or" or "not" aren't read as operators."""
    return '"' + term.replace('"', '""') + '"'


def fill_keyword_index(connection: sqlite3.Connection) -> None:
    """Index every chunk's headings and body in chunk_fts."""
    rows = connection.execute("SELECT rowid, headings, text FROM chunk").fetchall()
    connection.executemany(
        "INSERT INTO chunk_fts (rowid, heading, body) VALUES (?, ?, ?)",
        [(rowid, " › ".join(json.loads(headings)), text.partition("\n\n")[2]) for rowid, headings, text in rows],
    )


def embed_openai(texts: Sequence[str], model: str, batch_size: int = 100) -> list[list[float]]:
    """Embed texts with the OpenAI API, in order. Needs OPENAI_API_KEY."""
    from dotenv import load_dotenv
    from openai import OpenAI

    load_dotenv(ROOT / ".env")
    client = OpenAI()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        response = client.embeddings.create(model=model, input=list(texts[start:start + batch_size]))
        vectors += [item.embedding for item in sorted(response.data, key=lambda item: item.index)]
    return vectors


@dataclass(frozen=True)
class Chunk:
    rowid: int
    id: str
    game: str
    page: str
    text: str
    vector: array

    @property
    def url(self) -> str:
        return page_url(self.page)


@dataclass(frozen=True)
class Result:
    chunk: Chunk
    score: float                 # cosine similarity to the query
    keywords_matched: list[str]  # the query's keyword terms found in the chunk


class GuideStore:
    """The built store. Chunks and vectors are read into memory once; keyword
    searches query the file."""

    def __init__(self, path: Path = STORE_PATH):
        if not path.exists():
            raise ToolError(
                "no_guide_data",
                f"Walkthrough search isn't set up: {path.name} hasn't been built. "
                f"Run {BUILD_SCRIPT}.",
            )
        self.path = path
        with self._connect() as connection:
            tables = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "chunk_fts" not in tables:
                raise ToolError(
                    "no_guide_data",
                    f"Walkthrough search isn't set up: {path.name} was built before keyword "
                    f"search was added. Run {BUILD_SCRIPT} again.",
                )
            meta = dict(connection.execute("SELECT key, value FROM meta"))
            rows = connection.execute("SELECT rowid, id, game, page, text, embedding FROM chunk ORDER BY id")
            self.chunks = [Chunk(rowid, i, game, page, text, unpack(blob)) for rowid, i, game, page, text, blob in rows]
        self.model: str = meta["model"]
        self.games: set[str] = {chunk.game for chunk in self.chunks}
        self._by_rowid = {chunk.rowid: chunk for chunk in self.chunks}

    def _connect(self) -> closing[sqlite3.Connection]:
        # A short-lived read-only connection per use, so the store works from any thread.
        return closing(sqlite3.connect(f"file:{self.path}?mode=ro", uri=True))

    def similarities(self, query_vector: Sequence[float], game: str) -> list[tuple[float, Chunk]]:
        """Every chunk of the game with its cosine similarity to the query, best first."""
        query = normalize(query_vector)
        scored = [
            (sum(q * c for q, c in zip(query, chunk.vector)), chunk)
            for chunk in self.chunks
            if chunk.game == game
        ]
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        return scored

    def keyword_ranking(self, terms: Sequence[str], game: str, count: int = CANDIDATES) -> list[Chunk]:
        """The game's chunks that contain any of the terms, best BM25 first."""
        if not terms:
            return []
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT c.rowid FROM chunk_fts JOIN chunk c ON c.rowid = chunk_fts.rowid "
                "WHERE chunk_fts MATCH ? AND c.game = ? "
                "ORDER BY bm25(chunk_fts, ?, 1.0), c.id LIMIT ?",
                (" OR ".join(fts_phrase(t) for t in terms), game, HEADING_WEIGHT, count),
            ).fetchall()
        return [self._by_rowid[rowid] for (rowid,) in rows]

    def matched_terms(self, terms: Sequence[str], chunks: Sequence[Chunk]) -> dict[int, list[str]]:
        """For each chunk's rowid, the terms it contains (stemmed, accents ignored)."""
        found: dict[int, list[str]] = {chunk.rowid: [] for chunk in chunks}
        if not terms or not chunks:
            return found
        marks = ",".join("?" * len(chunks))
        with self._connect() as connection:
            for term in terms:
                rows = connection.execute(
                    f"SELECT rowid FROM chunk_fts WHERE chunk_fts MATCH ? AND rowid IN ({marks})",
                    (fts_phrase(term), *found),
                )
                for (rowid,) in rows:
                    found[rowid].append(term)
        return found

    def search(
        self,
        query: str,
        query_vector: Sequence[float],
        game: str,
        count: int = RESULT_COUNT,
        method: str = "hybrid",
    ) -> list[Result]:
        """The game's best chunks for the query, best first.

        method "hybrid" merges the embedding and keyword rankings with reciprocal
        rank fusion; "embeddings" uses the embedding ranking alone (for comparisons).
        """
        if method not in METHODS:
            raise ValueError(f"method must be one of {METHODS}, not {method!r}")
        similarities = self.similarities(query_vector, game)
        similarity = {chunk.id: score for score, chunk in similarities}
        terms = keyword_terms(query)

        if method == "embeddings":
            top = [chunk for _, chunk in similarities[:count]]
        else:
            fused: dict[str, float] = {}
            chunks: dict[str, Chunk] = {}
            embedding_ranking = [chunk for _, chunk in similarities[:CANDIDATES]]
            for ranking in (embedding_ranking, self.keyword_ranking(terms, game)):
                for rank, chunk in enumerate(ranking, start=1):
                    fused[chunk.id] = fused.get(chunk.id, 0.0) + 1 / (RRF_K + rank)
                    chunks[chunk.id] = chunk
            # Ties (rank r in one list only, on both sides) go to the higher similarity.
            order = sorted(fused, key=lambda i: (-fused[i], -similarity[i], i))
            top = [chunks[i] for i in order[:count]]

        matched = self.matched_terms(terms, top)
        return [Result(chunk, similarity[chunk.id], matched[chunk.rowid]) for chunk in top]


@cache
def get_store() -> GuideStore:
    """The shared store, read on first use. A missing store isn't cached, so building it later works."""
    return GuideStore()


def embed_query(query: str, model: str) -> list[float]:
    return embed_openai([query], model)[0]
