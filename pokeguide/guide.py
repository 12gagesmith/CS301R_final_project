"""The walkthrough embedding store that search_guide searches.

scripts/build_walkthrough_embeddings.py builds data/bulbapedia/walkthroughs.sqlite
from data/bulbapedia/chunks.jsonl: one row per chunk with its text and its
embedding. Searching embeds the query with the same model and ranks one game's
chunks by cosine similarity. The vectors are stored normalized to length 1, so
that is a dot product, done in plain Python (a few ms for one game's chunks).

The store holds Bulbapedia's text, so it stays in data/bulbapedia/ under
CC BY-NC-SA 2.5 (see data/bulbapedia/NOTICE).
"""

from __future__ import annotations

import math
import sqlite3
from array import array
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
BULBAPEDIA = "https://bulbapedia.bulbagarden.net"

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
"""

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
    id: str
    game: str
    page: str
    text: str
    vector: array

    @property
    def url(self) -> str:
        return page_url(self.page)


class GuideStore:
    """The built store, read into memory once."""

    def __init__(self, path: Path = STORE_PATH):
        if not path.exists():
            raise ToolError(
                "no_guide_data",
                f"Walkthrough search isn't set up: {path.name} hasn't been built. "
                f"Run {BUILD_SCRIPT}.",
            )
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            meta = dict(connection.execute("SELECT key, value FROM meta"))
            rows = connection.execute("SELECT id, game, page, text, embedding FROM chunk ORDER BY id")
            self.chunks = [Chunk(i, game, page, text, unpack(blob)) for i, game, page, text, blob in rows]
        finally:
            connection.close()
        self.model: str = meta["model"]
        self.games: set[str] = {chunk.game for chunk in self.chunks}

    def search(self, query_vector: Sequence[float], game: str, count: int = RESULT_COUNT) -> list[tuple[float, Chunk]]:
        """The game's chunks most similar to the query, best first, with their scores."""
        query = normalize(query_vector)
        scored = [
            (sum(q * c for q, c in zip(query, chunk.vector)), chunk)
            for chunk in self.chunks
            if chunk.game == game
        ]
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        return scored[:count]


@cache
def get_store() -> GuideStore:
    """The shared store, read on first use. A missing store isn't cached, so building it later works."""
    return GuideStore()


def embed_query(query: str, model: str) -> list[float]:
    return embed_openai([query], model)[0]
