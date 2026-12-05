"""Tests for search_guide, the walkthrough store and its build script.

Most tests build a small store with fake vectors, so they run offline and
cost nothing. The last group searches the real store (sample questions #10
and #11) and is skipped when the store or the OpenAI API key is missing.
Every test needs the PokéAPI database, which resolves game names.
"""

import importlib.util
import json
import math
import os
import sqlite3
import sys
from pathlib import Path

import pytest
from dotenv import load_dotenv

from pokeguide import guide, search_guide
from pokeguide.db import DB_PATH

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "build_walkthrough_embeddings.py"

spec = importlib.util.spec_from_file_location("build_walkthrough_embeddings", SCRIPT)
build = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = build
spec.loader.exec_module(build)

pytestmark = pytest.mark.skipif(
    not DB_PATH.exists(), reason=f"{DB_PATH} not built; run scripts/build_pokeapi_db.py"
)

# Fake embeddings: one dimension per keyword, plus a constant so no vector is zero.
KEYWORDS = ("misty", "tunnel", "brock", "nugget", "rival")


def fake_vector(text: str) -> list[float]:
    lower = text.lower()
    return [float(lower.count(word)) for word in KEYWORDS] + [0.1]


class FakeEmbedder:
    def __init__(self):
        self.models = []

    def __call__(self, texts, model):
        self.models.append(model)
        return [fake_vector(text) for text in texts]


def chunk(id_, game, part, headings, body):
    title = {"red-blue": "Pokémon Red and Blue", "yellow": "Pokémon Yellow"}[game]
    heading_line = " › ".join([title, f"Part {part}", *headings])
    return {
        "id": id_, "game": game, "page": f"Walkthrough:{title}/Part {part}", "revision": 1,
        "headings": headings, "text": f"{heading_line}\n\n{body}",
    }


CHUNKS = [
    chunk("red-blue-p03-05", "red-blue", 3, ["Pewter City", "Pewter Gym"], "Brock uses Rock types."),
    chunk("red-blue-p05-02", "red-blue", 5, ["Route 24", "Nugget Bridge"], "Five trainers, then a Nugget."),
    chunk("red-blue-p05-06", "red-blue", 5, ["Cerulean City", "Cerulean Gym"],
          "Battle: Misty, Cerulean Gym. Misty uses Water types."),
    chunk("red-blue-p05-07", "red-blue", 5, ["Cerulean City", "Rival"], "Your rival waits by the bridge."),
    chunk("red-blue-p08-01", "red-blue", 8, ["Route 10", "Rock Tunnel"], "Rock Tunnel is dark; use Flash."),
    chunk("red-blue-p09-01", "red-blue", 9, ["Lavender Town"], "A quiet town."),
    chunk("yellow-p05-06", "yellow", 5, ["Cerulean City", "Cerulean Gym"], "Misty's Starmie knows Harden."),
]


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A small store with fake vectors, used by search_guide in place of the real one."""
    path = tmp_path / "walkthroughs.sqlite"
    embedder = FakeEmbedder()
    build.build_store(CHUNKS, path, embed=embedder, model="fake-model")
    monkeypatch.setattr(guide, "get_store", lambda: guide.GuideStore(path))
    monkeypatch.setattr(guide, "embed_query", lambda query, model: embedder([query], model)[0])
    return path, embedder


# Building the store -------------------------------------------------------------------------

def test_build_writes_every_chunk_with_a_unit_vector(store):
    path, _ = store
    connection = sqlite3.connect(path)
    rows = connection.execute("SELECT id, game, page, revision, headings, text, embedding FROM chunk ORDER BY id").fetchall()
    meta = dict(connection.execute("SELECT key, value FROM meta"))
    connection.close()
    assert [r[0] for r in rows] == sorted(c["id"] for c in CHUNKS)
    gym = next(r for r in rows if r[0] == "red-blue-p05-06")
    assert gym[1:5] == ("red-blue", "Walkthrough:Pokémon Red and Blue/Part 5", 1, '["Cerulean City", "Cerulean Gym"]')
    assert gym[5].startswith("Pokémon Red and Blue › Part 5 › Cerulean City › Cerulean Gym\n\n")
    for row in rows:
        vector = guide.unpack(row[6])
        assert len(vector) == len(KEYWORDS) + 1
        assert math.isclose(math.sqrt(sum(x * x for x in vector)), 1, rel_tol=1e-6)
    assert meta["model"] == "fake-model"
    assert meta["dimensions"] == str(len(KEYWORDS) + 1)


def test_a_failed_build_leaves_the_old_store(store):
    path, _ = store
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="embeddings for"):
        build.build_store(CHUNKS, path, embed=lambda texts, model: [[1.0]], model="fake-model")
    assert path.read_bytes() == before


# Searching ----------------------------------------------------------------------------------

def test_results_are_the_top_five_best_first(store):
    result = search_guide("How do I beat Misty?", "red-blue")
    assert result["game"] == "Red/Blue"
    assert result["query"] == "How do I beat Misty?"
    assert len(result["results"]) == 5
    top = result["results"][0]
    assert set(top) == {"id", "score", "url", "text"}
    assert top["id"] == "red-blue-p05-06"
    assert top["url"] == "https://bulbapedia.bulbagarden.net/wiki/Walkthrough:Pok%C3%A9mon_Red_and_Blue/Part_5"
    assert top["text"].startswith("Pokémon Red and Blue › Part 5 › Cerulean City › Cerulean Gym")
    scores = [r["score"] for r in result["results"]]
    assert scores == sorted(scores, reverse=True)
    assert all(score == round(score, 3) for score in scores)


def test_a_version_searches_its_whole_game(store):
    result = search_guide("Rock Tunnel", "red")
    assert result["game"] == "Red/Blue"
    assert result["results"][0]["id"] == "red-blue-p08-01"
    assert all(r["id"].startswith("red-blue-") for r in result["results"])


def test_only_the_asked_game_is_searched(store):
    result = search_guide("Misty", "yellow")
    assert result["game"] == "Yellow"
    assert [r["id"] for r in result["results"]] == ["yellow-p05-06"]


def test_query_is_embedded_with_the_store_model(store):
    _, embedder = store
    embedder.models.clear()
    search_guide("Brock", "red-blue")
    assert embedder.models == ["fake-model"]


def test_game_without_a_walkthrough(store):  # question 15
    result = search_guide("Nessa", "sword")
    assert result["error"] == "no_walkthrough"
    assert "Sword" in result["message"]
    assert result["games_with_walkthroughs"] == ["Red/Blue", "Yellow"]


def test_unknown_game(store):
    result = search_guide("Misty", "yelow")
    assert result["error"] == "unknown_game"
    assert result["did_you_mean"] == ["yellow"]


@pytest.mark.parametrize("query, game", [("", "red"), ("   ", "red"), ("Misty", "")])
def test_query_and_game_are_required(store, query, game):
    assert search_guide(query, game)["error"] == "invalid_argument"


def test_missing_store(tmp_path, monkeypatch):
    monkeypatch.setattr(guide, "get_store", lambda: guide.GuideStore(tmp_path / "walkthroughs.sqlite"))
    result = search_guide("Misty", "red")
    assert result["error"] == "no_guide_data"
    assert "scripts/build_walkthrough_embeddings.py" in result["message"]


# The real store -----------------------------------------------------------------------------

load_dotenv(ROOT / ".env")


@pytest.mark.skipif(not guide.STORE_PATH.exists(), reason="walkthroughs.sqlite not built")
@pytest.mark.skipif(not os.getenv("OPENAI_API_KEY"), reason="OPENAI_API_KEY not set")
@pytest.mark.parametrize("query, game, expected", [
    ("How do I beat Misty?", "red", "red-blue-p05-06"),                  # question 10
    ("How do I get through Rock Tunnel?", "red", "red-blue-p08-01"),     # question 11
    ("How do I beat Misty?", "yellow", "yellow-p05-06"),
])
def test_real_store_finds_the_section(query, game, expected):
    result = search_guide(query, game)
    assert expected in [r["id"] for r in result["results"]], json.dumps(result, ensure_ascii=False)[:2000]
