"""Tests for the lookup tools in pokeguide/tools.py, run against the built database.

Build the database first (see README.md). The SPEC.md sample questions each
tool answers are marked with their number.
"""

import inspect
import json

import pytest

from pokeguide import tools
from pokeguide.db import DB_PATH, get_db
from pokeguide.tools import (
    TOOL_FUNCTIONS,
    TOOL_SCHEMAS,
    filter_pokemon,
    get_encounters,
    get_evolution,
    get_pokemon,
    get_type_matchups,
)

pytestmark = pytest.mark.skipif(
    not DB_PATH.exists(), reason=f"{DB_PATH} not built; run scripts/build_pokeapi_db.py"
)


def places(result):
    """{(location, method)} from a get_encounters result."""
    return {(e["location"], e["method"]) for e in result["encounters"]}


# get_pokemon --------------------------------------------------------------------------

def test_gengar_base_stats():  # question 1
    result = get_pokemon("Gengar")
    assert result["types"] == ["Ghost", "Poison"]
    assert result["base_stats"] == {
        "hp": 60, "attack": 65, "defense": 60,
        "special-attack": 130, "special-defense": 75, "speed": 110,
    }
    assert result["base_stat_total"] == 500
    assert result["national_dex"] == 94
    assert result["genus"] == "Shadow Pokémon"
    assert result["abilities"] == [{
        "name": "Cursed Body", "hidden": False,
        "effect": "Has a 30% chance of Disabling any move that hits the Pokémon.",
    }]
    assert result["other_forms"] == ["Mega Gengar", "Gigantamax Gengar"]


def test_lechonk_is_covered():  # question 14
    result = get_pokemon("Lechonk")
    assert result["types"] == ["Normal"]
    assert result["generation_introduced"] == 9
    assert [a["name"] for a in result["abilities"] if a["hidden"]] == ["Thick Fat"]


def test_pikablu_does_not_exist():  # question 16
    assert get_pokemon("Pikablu") == {
        "error": "not_found",
        "message": "No Pokémon named 'Pikablu'.",
        "did_you_mean": [],
    }


def test_typos_get_a_suggestion():
    assert get_pokemon("Gengr")["did_you_mean"] == ["Gengar"]
    assert get_pokemon("Bulbsaur")["did_you_mean"] == ["Bulbasaur"]


@pytest.mark.parametrize("name, expected", [
    ("mr mime", "Mr. Mime"),
    ("Mr. Mime", "Mr. Mime"),
    ("Farfetch'd", "Farfetch’d"),
    ("Nidoran♀", "Nidoran♀"),
    ("nidoran-f", "Nidoran♀"),
    ("Type: Null", "Type: Null"),
    ("Flabebe", "Red Flabébé"),  # PokéAPI's name for the default form
    ("Alolan Raichu", "Alolan Raichu"),
    ("raichu-alola", "Alolan Raichu"),
    ("Mega Charizard X", "Mega Charizard X"),
    ("Deoxys", "Normal Deoxys"),
])
def test_name_variants(name, expected):
    assert get_pokemon(name)["name"] == expected


def test_form_has_its_own_types_and_generation():
    result = get_pokemon("Alolan Raichu")
    assert result["types"] == ["Electric", "Psychic"]
    assert result["species"] == "Raichu"
    assert result["generation_introduced"] == 7
    assert "Raichu" in result["other_forms"]


def test_game_gives_that_generations_data():
    clefairy = get_pokemon("Clefairy", game="red-blue")
    assert clefairy["types"] == ["Normal"]
    assert clefairy["generation"] == 1
    assert get_pokemon("Clefairy")["types"] == ["Fairy"]
    assert get_pokemon("Magnemite", game="yellow")["types"] == ["Electric"]

    pikachu = get_pokemon("Pikachu", game="red")
    assert pikachu["base_stats"] == {"hp": 35, "attack": 55, "defense": 30, "special": 50, "speed": 90}
    assert pikachu["abilities"] == []
    assert pikachu["other_forms"] == []  # no Gigantamax in Red
    assert len(pikachu["notes"]) == 2


def test_hidden_abilities_appear_from_gen5():
    assert [a["name"] for a in get_pokemon("Pikachu", game="diamond-pearl")["abilities"]] == ["Static"]
    assert [a["name"] for a in get_pokemon("Pikachu", game="black-white")["abilities"]] == [
        "Static", "Lightning Rod",
    ]


def test_pokemon_not_in_game():
    assert get_pokemon("Lechonk", game="red-blue") == {
        "error": "not_in_game", "message": "Lechonk is not in Red/Blue.",
    }
    assert get_pokemon("Alolan Raichu", game="red")["error"] == "not_in_game"
    # Only the Hisuian form is in Legends: Arceus.
    growlithe = get_pokemon("Growlithe", game="legends-arceus")
    assert growlithe["error"] == "not_in_game"
    assert growlithe["forms_in_game"] == ["Hisuian Growlithe"]
    assert get_pokemon("Hisuian Growlithe", game="legends-arceus")["types"] == ["Fire", "Rock"]


def test_unknown_game():
    result = get_pokemon("Pikachu", game="Scarlett")
    assert result["error"] == "unknown_game"
    assert result["did_you_mean"] == ["scarlet"]


# filter_pokemon -----------------------------------------------------------------------

def test_fastest_water_type():  # question 2
    result = filter_pokemon("water", "speed")
    top = [(r["rank"], r["name"], r["base_stats"]["speed"]) for r in result["results"][:3]]
    assert top == [(1, "Barraskewda", 136), (1, "Iron Bundle", 136), (3, "Greninja", 122)]
    assert len(result["results"]) == 10
    assert all("Water" in r["types"] for r in result["results"])


def test_forms_only_with_the_flag():
    assert filter_pokemon("water", "speed", include_forms=True)["results"][0]["name"] == "Mega Greninja"
    names = {r["name"] for r in filter_pokemon(None, "total", limit=50, include_forms=True)["results"]}
    assert not any(name.startswith("Gigantamax") for name in names)


def test_ties_at_the_cutoff_are_all_shown():
    result = filter_pokemon("water", "speed", limit=1)
    assert [r["name"] for r in result["results"]] == ["Barraskewda", "Iron Bundle"]
    assert result["notes"]


def test_filter_by_game_uses_that_games_pokemon_and_stats():
    result = filter_pokemon(None, "speed", game="red")
    assert result["matches"] == 151
    assert result["results"][0]["name"] == "Electrode"
    assert result["results"][0]["base_stats"]["speed"] == 140  # 150 from Gen 7 on
    assert filter_pokemon("water", "speed", game="red")["results"][0]["name"] == "Starmie"
    # Clefairy was Normal in Gen 1, and Fairy did not exist.
    assert "Clefairy" in {r["name"] for r in filter_pokemon("normal", "hp", limit=50, game="red")["results"]}
    assert filter_pokemon("fairy", "hp", game="red")["error"] == "not_in_game"


def test_gen1_special():
    result = filter_pokemon("psychic", "special-attack", limit=1, game="red")
    assert result["sort_by"] == "special"
    assert result["results"][0]["name"] == "Mewtwo"
    assert filter_pokemon(None, "special")["error"] == "invalid_argument"


def test_second_type_and_ascending():
    result = filter_pokemon("water", "speed", second_type="ground", ascending=True, limit=50)
    assert all(set(r["types"]) == {"Water", "Ground"} for r in result["results"])
    speeds = [r["base_stats"]["speed"] for r in result["results"]]
    assert speeds == sorted(speeds)


def test_filter_rejects_bad_arguments():
    assert filter_pokemon("watr", "speed")["error"] == "unknown_type"
    assert filter_pokemon("water", "luck")["error"] == "invalid_argument"
    assert filter_pokemon("water", "speed", limit=0)["error"] == "invalid_argument"


# get_type_matchups ----------------------------------------------------------------------

def test_strong_against_ghost():  # question 3
    result = get_type_matchups(["ghost"])
    assert set(result["defending"]["weak_to"]["2x"]) == {"Ghost", "Dark"}
    assert set(result["defending"]["immune_to"]) == {"Normal", "Fighting"}
    attacking = result["attacking"][0]
    assert set(attacking["super_effective_against"]) == {"Ghost", "Psychic"}
    assert attacking["no_effect_against"] == ["Normal"]


def test_counter_to_gengar():  # question 4: types, then matchups, then candidates
    types = get_pokemon("Gengar")["types"]
    matchups = get_type_matchups(types)
    defending = matchups["defending"]
    assert set(defending["weak_to"]["2x"]) == {"Ghost", "Dark", "Psychic", "Ground"}
    assert defending["weak_to"]["4x"] == []
    assert set(defending["resists"]["0.25x"]) == {"Poison", "Bug"}
    assert set(defending["immune_to"]) == {"Normal", "Fighting"}

    candidates = filter_pokemon("ground", "attack", limit=3)["results"]
    assert candidates and all("Ground" in c["types"] for c in candidates)


def test_gen1_type_chart():
    result = get_type_matchups("ghost", game="red")
    assert result["attacking"][0]["no_effect_against"] == ["Normal", "Psychic"]
    assert result["defending"]["weak_to"]["2x"] == ["Ghost"]  # no Dark type yet
    assert get_type_matchups(["fairy"], game="red-blue")["error"] == "not_in_game"


def test_type_matchups_rejects_bad_input():
    assert get_type_matchups([])["error"] == "invalid_argument"
    assert get_type_matchups(["fire", "water", "grass"])["error"] == "invalid_argument"
    assert get_type_matchups(["watr"])["did_you_mean"] == ["Water"]


# get_evolution ----------------------------------------------------------------------------

def test_eevee_into_espeon():  # question 5
    result = get_evolution("Espeon")
    assert len(result["family"]) == 9
    espeon = [e for e in result["evolutions"] if e["to"] == "Espeon"]
    assert espeon == [{
        "from": "Eevee",
        "to": "Espeon",
        "game": "Gold/Silver",
        "trigger": "Level up",
        "conditions": {"min_happiness": 160, "time_of_day": "day"},
        "summary": "Level up with happiness of at least 160 during the day",
    }]


def test_charmander_evolutions():  # question 9 resolves "its" to Charmander, then calls this
    result = get_evolution("Charmander")
    assert [f["species"] for f in result["family"]] == ["Charmander", "Charmeleon", "Charizard"]
    assert [(e["from"], e["to"], e["summary"]) for e in result["evolutions"]] == [
        ("Charmander", "Charmeleon", "Level up to level 16"),
        ("Charmeleon", "Charizard", "Level up to level 36"),
    ]


def test_methods_differ_by_game():
    leafeon = {e["game"]: e["summary"] for e in get_evolution("Eevee")["evolutions"] if e["to"] == "Leafeon"}
    assert leafeon["Diamond/Pearl"] == "Level up at Eterna Forest near the special rock"
    assert leafeon["Sword/Shield"] == "Use a Leaf Stone"
    raichu = [e for e in get_evolution("Pikachu")["evolutions"] if e["to"] == "Raichu"]
    assert raichu[1]["summary"] == "Use a Thunder Stone in Alola; becomes Alolan Raichu"


def test_pokemon_that_does_not_evolve():
    result = get_evolution("Tauros")
    assert result["evolutions"] == []
    assert result["note"] == "Tauros does not evolve."


def test_evolution_of_unknown_pokemon():
    assert get_evolution("Pikablu")["error"] == "not_found"


# get_encounters ---------------------------------------------------------------------------

def test_pikachu_in_red():  # question 6
    result = get_encounters("Pikachu", "red")
    walking = "Walking in tall grass or a cave"
    assert places(result) == {("Viridian Forest", walking), ("Kanto Power Plant", walking)}
    assert result["versions"] == ["Red"]
    forest = next(e for e in result["encounters"] if e["location"] == "Viridian Forest")
    assert (forest["min_level"], forest["max_level"], forest["chance"]) == (3, 5, 5)


def test_pikachu_in_yellow_is_the_starter():  # question 7
    result = get_encounters("Pikachu", "yellow")
    assert result["encounters"] == [{
        "location": "Pallet Town",
        "method": "Starter (received at the start of the game)",
        "min_level": 5,
        "max_level": 5,
        "chance": 100,
        "conditions": [],
        "versions": ["Yellow"],
    }]


def test_no_encounter_data_for_scarlet():  # question 12
    result = get_encounters("Pikachu", "scarlet")
    assert result["error"] == "no_encounter_data"
    assert "Scarlet" in result["message"]
    assert "Sword/Shield" in result["games_with_encounter_data"]
    assert "Scarlet/Violet" not in result["games_with_encounter_data"]


def test_bulbasaur_in_red():  # question 13 carries "Red" over to Bulbasaur
    assert places(get_encounters("Bulbasaur", "red")) == {("Pallet Town", STARTER)}


STARTER = "Starter (received at the start of the game)"
GIFT = "Receive as a gift"


@pytest.mark.parametrize("pokemon, game, expected", [
    ("Chikorita", "gold", {("New Bark Town", STARTER)}),
    ("Snivy", "black-2", {("Aspertia City", STARTER)}),
    ("Espeon", "colosseum", {("Outskirt Stand", STARTER)}),
    # Gifts that are not the starter in that game.
    ("Bulbasaur", "yellow", {("Cerulean City", GIFT)}),
    ("Charmander", "x", {("Lumiose City", GIFT)}),
    ("Eevee", "red", {("Celadon City", GIFT)}),
    ("Pikachu", "red", {("Viridian Forest", "Walking in tall grass or a cave"),
                        ("Kanto Power Plant", "Walking in tall grass or a cave")}),
])
def test_starters_and_other_gifts(pokemon, game, expected):
    assert places(get_encounters(pokemon, game)) == expected


def test_lets_go_starter_is_per_version():
    pikachu = get_encounters("Pikachu", "lets-go-pikachu-lets-go-eevee")["encounters"]
    starter = [e for e in pikachu if e["method"] == STARTER]
    assert [(e["location"], e["versions"]) for e in starter] == [("Pallet Town", ["Let’s Go, Pikachu!"])]
    assert ("Viridian Forest", "Walking in the overworld") in places({"encounters": pikachu})


def test_starter_list_matches_the_database():
    db = get_db()
    version_names = {v.name for v in db.versions.values()}
    species_names = {s["name"] for s in db.species.values()}
    assert set(tools.STARTERS) <= version_names
    assert {s for starters in tools.STARTERS.values() for s in starters} <= species_names
    with_data = {
        r["name"] for r in db.query(
            "SELECT DISTINCT v.name FROM encounter e JOIN version v ON v.id = e.version_id WHERE v.name NOT LIKE 'the-%'"
        )
    }
    assert with_data == set(tools.STARTERS)


@pytest.mark.parametrize("game", ["red", "Red", "Pokémon Red Version", "red-blue", "Red/Blue"])
def test_game_names(game):
    assert ("Viridian Forest", "Walking in tall grass or a cave") in places(get_encounters("pikachu", game))


def test_version_exclusives():
    result = get_encounters("Ekans", "red-blue")
    assert result["versions"] == ["Red", "Blue"]
    assert {v for e in result["encounters"] for v in e["versions"]} == {"Red"}
    assert all(e["versions"] == ["Red", "Blue"] for e in get_encounters("Pikachu", "red-blue")["encounters"])


def test_conditions_and_areas():
    gold = get_encounters("Pikachu", "gold")["encounters"]
    assert {tuple(e["conditions"]) for e in gold} == {("In the morning",), ("During the day",), ("At night",)}
    assert {e["chance"] for e in gold} == {5}
    zubat = get_encounters("Zubat", "red")["encounters"]
    assert ("Mt. Moon", "Mount Moon (B1F)") in {(e["location"], e.get("area")) for e in zubat}


def test_species_name_includes_regional_forms():
    result = get_encounters("Meowth", "sword")
    forms = {e["form"] for e in result["encounters"]}
    assert {"Meowth", "Galarian Meowth"} <= forms
    only_galarian = get_encounters("Galarian Meowth", "sword")["encounters"]
    assert only_galarian and all("form" not in e for e in only_galarian)


def test_base_game_includes_dlc():
    sword = get_encounters("Pikachu", "sword")
    assert sword["versions"] == ["Sword", "Sword: The Isle of Armor", "Sword: The Crown Tundra"]
    assert {e.get("dlc") for e in sword["encounters"]} == {None, "The Isle of Armor"}
    dlc = get_encounters("Pikachu", "the-isle-of-armor")
    assert dlc["encounters"] and all(e["dlc"] == "The Isle of Armor" for e in dlc["encounters"])


def test_no_encounters_shows_pre_evolutions():
    result = get_encounters("Charizard", "red")
    assert result["encounters"] == []
    assert "evolving" in result["note"]
    assert [p["pokemon"] for p in result["pre_evolutions"]] == ["Charmeleon", "Charmander"]
    assert places(result["pre_evolutions"][1]) == {("Pallet Town", STARTER)}


def test_encounter_errors():
    assert get_encounters("Lechonk", "red")["error"] == "not_in_game"
    assert get_encounters("Pikablu", "red")["error"] == "not_found"
    assert get_encounters("Pikachu", "")["error"] == "invalid_argument"
    assert get_encounters("Pikachu", "the-teal-mask")["error"] == "no_encounter_data"


# OpenAI tool definitions --------------------------------------------------------------------

def test_every_schema_matches_its_function():
    assert [s["name"] for s in TOOL_SCHEMAS] == list(TOOL_FUNCTIONS)
    for schema in TOOL_SCHEMAS:
        assert schema["type"] == "function"
        assert schema["strict"] is True
        params = schema["parameters"]
        assert params["additionalProperties"] is False
        assert params["required"] == list(params["properties"])  # strict mode needs all
        signature = inspect.signature(TOOL_FUNCTIONS[schema["name"]])
        assert list(params["properties"]) == list(signature.parameters), schema["name"]
    json.dumps(TOOL_SCHEMAS)


def test_schema_enums_match_the_database():
    db = get_db()
    assert list(tools.GAME_IDS) == [g["name"] for g in db.groups.values()]
    assert list(tools.TYPE_NAMES) == [t["name"] for t in db.types.values()]


def test_tools_accept_the_nulls_strict_mode_sends():
    result = filter_pokemon(type=None, sort_by="speed", second_type=None, ascending=None,
                            limit=None, game=None, include_forms=None)
    assert len(result["results"]) == 10
    assert get_pokemon(name="Gengar", game=None)["name"] == "Gengar"
    assert get_type_matchups(types=["ghost"], game=None)["types"] == ["Ghost"]


def test_results_are_json():
    for result in (get_pokemon("Gengar"), filter_pokemon("water", "speed"),
                   get_type_matchups(["ghost", "poison"]), get_evolution("Eevee"),
                   get_encounters("Pikachu", "sword")):
        json.dumps(result)
