"""Tests for search_guide, the walkthrough store, its build script and the search cases.

Most tests build a small store with fake vectors, so they run offline and
cost nothing. The last group searches the real store (sample questions #10
and #11, and every case in scripts/search_cases.json) and is skipped when the
store or the OpenAI API key is missing. Every test needs the PokéAPI
database, which resolves game names.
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


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


build = load_script("build_walkthrough_embeddings")
compare = load_script("compare_search")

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
    chunk("red-blue-p09-01", "red-blue", 9, ["Lavender Town"], "A quiet town. Mr. Fuji gives you the Poké Flute."),
    # Its fake vector is far from a "Lift Key" query, so only keyword search finds it.
    chunk("red-blue-p09-08", "red-blue", 9, ["Celadon City", "Rocket Hideout"],
          "Brock and your rival say Brock saw the Lift Key on B4F."),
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


def test_build_indexes_headings_and_body_for_keywords(store):
    path, _ = store
    connection = sqlite3.connect(path)
    indexed = connection.execute(
        "SELECT c.id, f.heading, f.body FROM chunk_fts f JOIN chunk c ON c.rowid = f.rowid"
    ).fetchall()
    connection.close()
    assert len(indexed) == len(CHUNKS)
    gym = next(row for row in indexed if row[0] == "red-blue-p05-06")
    # The game title and part are left out: every chunk of a game shares them.
    assert gym[1:] == ("Cerulean City › Cerulean Gym", "Battle: Misty, Cerulean Gym. Misty uses Water types.")


def test_a_failed_build_leaves_the_old_store(store):
    path, _ = store
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="embeddings for"):
        build.build_store(CHUNKS, path, embed=lambda texts, model: [[1.0]], model="fake-model")
    assert path.read_bytes() == before


# Keyword terms ------------------------------------------------------------------------------

@pytest.mark.parametrize("query, terms", [
    ("where is the Silph Scope", ["silph", "scope", "silphscope"]),
    ("How do I get through Rock Tunnel?", ["rock", "tunnel", "rocktunnel"]),
    ("TM28", ["tm28"]),
    ("Route 2, then Route 2 again", ["route", "2", "again", "route2", "2route", "2again"]),
    ("Mr. Fuji's house", ["mr", "fuji", "house", "mrfuji", "fujihouse"]),
    ("Poké Flute", ["poké", "flute", "pokéflute"]),
    ("where do I get the Secret Potion", ["secret", "potion", "secretpotion"]),  # SecretPotion in Gen 2
    ("how do I do it?", []),
])
def test_keyword_terms(query, terms):
    assert guide.keyword_terms(query) == terms


# Searching ----------------------------------------------------------------------------------

def test_results_are_the_top_five_best_first(store):
    result = search_guide("How do I beat Misty?", "red-blue")
    assert result["game"] == "Red/Blue"
    assert result["query"] == "How do I beat Misty?"
    assert len(result["results"]) == 5
    top = result["results"][0]
    assert list(top) == ["id", "score", "keywords_matched", "url", "text"]
    assert top["id"] == "red-blue-p05-06"
    assert top["keywords_matched"] == ["misty"]
    assert top["url"] == "https://bulbapedia.bulbagarden.net/wiki/Walkthrough:Pok%C3%A9mon_Red_and_Blue/Part_5"
    assert top["text"].startswith("Pokémon Red and Blue › Part 5 › Cerulean City › Cerulean Gym")
    assert all(r["score"] == round(r["score"], 3) for r in result["results"])


def test_keyword_search_finds_what_embeddings_miss(store):
    path, embedder = store
    store_ = guide.GuideStore(path)
    vector = embedder(["Lift Key"], "fake-model")[0]
    embeddings = store_.search("Lift Key", vector, "red-blue", method="embeddings")
    assert "red-blue-p09-08" not in [r.chunk.id for r in embeddings]

    result = search_guide("Lift Key", "red")
    top = result["results"][0]
    assert top["id"] == "red-blue-p09-08"
    assert top["keywords_matched"] == ["lift", "key"]
    # Its similarity stays low; the keywords are why it's first.
    assert top["score"] < max(r["score"] for r in result["results"])


def test_keyword_matches_use_stems_and_ignore_accents(store):
    path, embedder = store
    store_ = guide.GuideStore(path)
    query = "trainer poke flute"
    results = {r.chunk.id: r for r in store_.search(query, embedder([query], "m")[0], "red-blue")}
    assert results["red-blue-p05-02"].keywords_matched == ["trainer"]           # "Five trainers"
    assert results["red-blue-p09-01"].keywords_matched == ["poke", "flute"]     # "Poké Flute"


def test_embeddings_only_ignores_keywords(store):
    path, embedder = store
    store_ = guide.GuideStore(path)
    vector = embedder(["Rock Tunnel"], "m")[0]
    results = store_.search("Rock Tunnel", vector, "red-blue", method="embeddings")
    scores = [r.score for r in results]
    assert scores == sorted(scores, reverse=True)
    with pytest.raises(ValueError, match="method"):
        store_.search("Rock Tunnel", vector, "red-blue", method="keywords")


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


def test_store_built_before_keyword_search(tmp_path, monkeypatch):
    path = tmp_path / "walkthroughs.sqlite"
    connection = sqlite3.connect(path)
    connection.executescript("CREATE TABLE meta (key TEXT, value TEXT); CREATE TABLE chunk (id TEXT);")
    connection.close()
    monkeypatch.setattr(guide, "get_store", lambda: guide.GuideStore(path))
    result = search_guide("Misty", "red")
    assert result["error"] == "no_guide_data"
    assert "again" in result["message"]


# The search cases ---------------------------------------------------------------------------

def test_search_cases_point_at_real_sections():
    chunks = {c["id"]: c for c in map(json.loads, (ROOT / "data/bulbapedia/chunks.jsonl").read_text().splitlines())}
    cases = compare.load_cases()
    assert len(cases) == 28
    for case in cases:
        assert {"query", "game", "expected", "why"} <= set(case) <= {"query", "game", "expected", "why", "known_miss"}
        assert case["game"] in {"red-blue", "yellow", "gold-silver", "crystal"}
        assert case["expected"]
        for section in case["expected"]:
            assert chunks[section]["game"] == case["game"], section


# The real store -----------------------------------------------------------------------------

load_dotenv(ROOT / ".env")
needs_real_store = pytest.mark.skipif(
    not guide.STORE_PATH.exists() or not os.getenv("OPENAI_API_KEY"),
    reason="needs the built walkthroughs.sqlite and OPENAI_API_KEY",
)


@pytest.mark.parametrize("query, game, expected", [
    ("How do I beat Misty?", "red", "red-blue-p05-06"),                  # question 10
    ("How do I get through Rock Tunnel?", "red", "red-blue-p08-01"),     # question 11
    ("How do I beat Misty?", "yellow", "yellow-p05-06"),
])
@needs_real_store
def test_real_store_finds_the_section(query, game, expected):
    result = search_guide(query, game)
    assert expected in [r["id"] for r in result["results"]], json.dumps(result, ensure_ascii=False)[:2000]


@pytest.fixture(scope="module")
def real_cases():
    """The real store, the search cases, and their query vectors (one API call)."""
    store = guide.GuideStore()
    cases = compare.load_cases()
    vectors = guide.embed_openai([case["query"] for case in cases], store.model)
    return store, cases, vectors


@needs_real_store
def test_hybrid_finds_every_search_case(real_cases):
    """Every case but the known misses. A known miss that starts being found fails
    too, so its mark gets removed."""
    store, cases, vectors = real_cases
    ranks = compare.compare(store, cases, vectors)["hybrid"]
    label = lambda case: case["query"] + f" ({case['game']})"
    missed = [label(case) for case, rank in zip(cases, ranks) if rank is None]
    assert missed == [label(case) for case in cases if "known_miss" in case]
