"""Spot-checks of the built PokéAPI database against known facts and SPEC.md.

Build the database first:
    python scripts/download_pokeapi.py
    python scripts/build_pokeapi_db.py
"""

import sqlite3
from pathlib import Path

import pytest

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "pokeapi" / "pokeapi.sqlite"


@pytest.fixture(scope="module")
def db():
    if not DB_PATH.exists():
        pytest.skip(f"{DB_PATH} not built; run scripts/build_pokeapi_db.py")
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    yield conn
    conn.close()


def encounters(db, pokemon, version):
    """{(area display name, method)} for a Pokémon in one version."""
    rows = db.execute(
        """
        SELECT DISTINCT la.display_name, m.name
        FROM encounter e
        JOIN pokemon p          ON p.id = e.pokemon_id
        JOIN version v          ON v.id = e.version_id
        JOIN location_area la   ON la.id = e.location_area_id
        JOIN encounter_method m ON m.id = e.method_id
        WHERE p.name = ? AND v.name = ?
        """,
        (pokemon, version),
    )
    return set(rows)


def types_of(db, pokemon):
    rows = db.execute(
        """
        SELECT t.name FROM pokemon_type pt
        JOIN pokemon p ON p.id = pt.pokemon_id
        JOIN type t    ON t.id = pt.type_id
        WHERE p.name = ? ORDER BY pt.slot
        """,
        (pokemon,),
    )
    return [name for (name,) in rows]


def current_factor(db, attacking, defending):
    row = db.execute(
        """
        SELECT te.damage_factor FROM type_efficacy te
        JOIN type a ON a.id = te.attacking_type_id
        JOIN type d ON d.id = te.defending_type_id
        WHERE a.name = ? AND d.name = ?
        """,
        (attacking, defending),
    ).fetchone()
    return row[0] if row else 1.0


# Counts ---------------------------------------------------------------------------

def test_every_pokemon_and_form_is_stored(db):
    assert db.execute("SELECT count(*) FROM pokemon_species").fetchone()[0] == 1025
    assert db.execute("SELECT count(*) FROM pokemon").fetchone()[0] == 1351
    # Each species has exactly one default Pokémon.
    assert db.execute("SELECT count(*) FROM pokemon WHERE is_default = 1").fetchone()[0] == 1025


def test_alternate_forms_have_english_names(db):
    row = db.execute(
        """
        SELECT p.display_name, p.is_default, s.name FROM pokemon p
        JOIN pokemon_species s ON s.id = p.species_id WHERE p.name = 'raichu-alola'
        """
    ).fetchone()
    assert row == ("Alolan Raichu", 0, "raichu")
    assert db.execute("SELECT count(*) FROM pokemon WHERE display_name IS NULL").fetchone()[0] == 0


# SPEC.md sample questions --------------------------------------------------------

def test_pikachu_in_red_is_a_wild_catch(db):  # question 6
    assert encounters(db, "pikachu", "red") == {
        ("Viridian Forest", "walk"),
        ("Power Plant", "walk"),
    }


def test_pikachu_in_yellow_is_the_starter_gift(db):  # question 7
    assert encounters(db, "pikachu", "yellow") == {("Pallet Town", "gift")}


def test_espeon_evolution(db):  # question 5
    rows = db.execute(
        """
        SELECT f.name, tr.name, ev.min_happiness, ev.time_of_day, vg.name
        FROM evolution ev
        JOIN pokemon_species f   ON f.id = ev.from_species_id
        JOIN pokemon_species t   ON t.id = ev.to_species_id
        JOIN evolution_trigger tr ON tr.id = ev.trigger_id
        JOIN version_group vg    ON vg.id = ev.version_group_id
        WHERE t.name = 'espeon'
        """
    ).fetchall()
    assert rows == [("eevee", "level-up", 160, "day", "gold-silver")]


def test_gen9_pokemon_are_covered(db):  # question 14
    assert types_of(db, "lechonk") == ["normal"]


def test_gengar_types(db):  # questions 1 and 4
    assert types_of(db, "gengar") == ["ghost", "poison"]


def test_fastest_water_type_default_forms(db):  # question 2
    row = db.execute(
        """
        SELECT p.name, ps.base_stat FROM pokemon p
        JOIN pokemon_type pt ON pt.pokemon_id = p.id
        JOIN type t          ON t.id = pt.type_id AND t.name = 'water'
        JOIN pokemon_stat ps ON ps.pokemon_id = p.id
        JOIN stat s          ON s.id = ps.stat_id AND s.name = 'speed'
        WHERE p.is_default = 1
        ORDER BY ps.base_stat DESC LIMIT 1
        """
    ).fetchone()
    assert row[1] == 136  # Barraskewda and Iron Bundle tie


def test_encounter_data_stops_at_sword_shield(db):  # question 12
    def has_encounters(version):
        return db.execute(
            """
            SELECT count(*) FROM encounter e JOIN version v ON v.id = e.version_id
            WHERE v.name = ?
            """,
            (version,),
        ).fetchone()[0] > 0

    assert has_encounters("sword")
    for version in ("brilliant-diamond", "legends-arceus", "scarlet", "violet"):
        assert not has_encounters(version), version


# Type chart -----------------------------------------------------------------------

def test_current_type_chart(db):  # question 3
    assert current_factor(db, "ghost", "psychic") == 2.0
    assert current_factor(db, "ghost", "normal") == 0.0
    assert current_factor(db, "fire", "grass") == 2.0
    assert current_factor(db, "water", "fire") == 2.0
    assert current_factor(db, "electric", "ground") == 0.0
    assert current_factor(db, "dragon", "fairy") == 0.0
    assert current_factor(db, "normal", "fire") == 1.0


def test_gen1_ghost_did_nothing_to_psychic(db):
    row = db.execute(
        """
        SELECT tp.damage_factor FROM type_efficacy_past tp
        JOIN type a       ON a.id = tp.attacking_type_id
        JOIN type d       ON d.id = tp.defending_type_id
        JOIN generation g ON g.id = tp.last_generation_id
        WHERE a.name = 'ghost' AND d.name = 'psychic' AND g.name = 'generation-i'
        """
    ).fetchone()
    assert row == (0.0,)


# History --------------------------------------------------------------------------

def test_clefairy_was_normal_before_gen6(db):
    assert types_of(db, "clefairy") == ["fairy"]
    rows = db.execute(
        """
        SELECT g.name, t.name FROM pokemon_past_type pt
        JOIN pokemon p    ON p.id = pt.pokemon_id
        JOIN type t       ON t.id = pt.type_id
        JOIN generation g ON g.id = pt.last_generation_id
        WHERE p.name = 'clefairy'
        """
    ).fetchall()
    assert rows == [("generation-v", "normal")]


def test_pikachu_gen1_stats_follow_the_lookup_rule(db):
    """For Gen 1, each stat comes from the earliest past row that covers Gen 1."""
    rows = db.execute(
        """
        SELECT s.name, ps.base_stat FROM pokemon_past_stat ps
        JOIN pokemon p    ON p.id = ps.pokemon_id
        JOIN stat s       ON s.id = ps.stat_id
        WHERE p.name = 'pikachu' AND ps.last_generation_id = (
            SELECT min(ps2.last_generation_id) FROM pokemon_past_stat ps2
            WHERE ps2.pokemon_id = ps.pokemon_id AND ps2.stat_id = ps.stat_id
              AND ps2.last_generation_id >= 1
        )
        """
    ).fetchall()
    assert dict(rows) == {"special": 50, "defense": 30, "special-defense": 40}


def test_thunderbolt_power_before_xy(db):
    row = db.execute(
        """
        SELECT m.power, mp.power, vg.name FROM move m
        JOIN move_past_value mp ON mp.move_id = m.id
        JOIN version_group vg   ON vg.id = mp.changed_in_version_group_id
        WHERE m.name = 'thunderbolt'
        """
    ).fetchone()
    assert row == (90, 95, "x-y")


# Moves, abilities, places ------------------------------------------------------------

def test_pikachu_learns_thundershock_in_red_blue(db):
    row = db.execute(
        """
        SELECT lm.name FROM pokemon_move pm
        JOIN pokemon p            ON p.id = pm.pokemon_id
        JOIN move m               ON m.id = pm.move_id
        JOIN version_group vg     ON vg.id = pm.version_group_id
        JOIN move_learn_method lm ON lm.id = pm.learn_method_id
        WHERE p.name = 'pikachu' AND m.name = 'thunder-shock' AND vg.name = 'red-blue'
        """
    ).fetchone()
    assert row == ("level-up",)


def test_effect_chance_is_filled_in(db):
    assert db.execute(
        "SELECT count(*) FROM move WHERE short_effect LIKE '%$effect_chance%'"
    ).fetchone()[0] == 0


def test_gen9_moves_have_a_description(db):
    row = db.execute("SELECT description FROM move WHERE name = 'tera-blast'").fetchone()
    assert row[0] and "Terastallized" in row[0]


def test_pikachu_abilities(db):
    rows = db.execute(
        """
        SELECT a.name, pa.is_hidden FROM pokemon_ability pa
        JOIN pokemon p ON p.id = pa.pokemon_id
        JOIN ability a ON a.id = pa.ability_id
        WHERE p.name = 'pikachu' ORDER BY pa.slot
        """
    ).fetchall()
    assert rows == [("static", 0), ("lightning-rod", 1)]


def test_area_names_built_when_pokeapi_has_none(db):
    names = dict(db.execute(
        """
        SELECT name, display_name FROM location_area
        WHERE name IN ('alola-route-3-north', 'mahalo-trail-area')
        """
    ))
    assert names == {"alola-route-3-north": "Route 3 (north)", "mahalo-trail-area": "Mahalo Trail"}


def test_red_maps_to_red_blue(db):
    row = db.execute(
        """
        SELECT vg.name FROM version v JOIN version_group vg ON vg.id = v.version_group_id
        WHERE v.name = 'red'
        """
    ).fetchone()
    assert row == ("red-blue",)
