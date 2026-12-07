"""The tools the chat model can call, and their OpenAI definitions.

Five lookup tools read the local PokéAPI database, and search_guide searches
the Bulbapedia walkthroughs (see pokeguide/guide.py). Every tool returns a
JSON-ready dict. A lookup that fails in a way the model should tell the user
about (an unknown Pokémon, a game with no encounter data, ...) returns
{"error": code, "message": ..., "did_you_mean": [...]} instead of raising.
Error codes: not_found, unknown_game, unknown_type, not_in_game,
no_encounter_data, no_walkthrough, no_guide_data, invalid_argument.

TOOL_SCHEMAS holds the definitions in the OpenAI Responses API format with
strict mode on, and TOOL_FUNCTIONS maps each tool name to its function.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Callable
from math import prod

from pokeguide import guide
from pokeguide.db import ToolError, get_db, humanize, key

DEFAULT_LIMIT = 10
MAX_LIMIT = 50
SORT_KEYS = ("hp", "attack", "defense", "special-attack", "special-defense", "speed", "special", "total")


def _tool(fn: Callable[..., dict]) -> Callable[..., dict]:
    """Return ToolErrors raised inside a tool as error dicts."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs) -> dict:
        try:
            return fn(*args, **kwargs)
        except ToolError as error:
            return error.to_dict()

    return wrapper


def _game_fields(game) -> dict:
    return {"game": game.display_name, "generation": game.generation} if game else {}


# get_pokemon ---------------------------------------------------------------------------

@_tool
def get_pokemon(name: str, game: str | None = None) -> dict:
    """One Pokémon's types, base stats, abilities, species info and other forms.

    With a game, types, stats and abilities are the ones from that game's generation.
    """
    db = get_db()
    pokemon = db.resolve_pokemon(name)
    g = db.resolve_game(game) if game else None
    if g:
        db.require_in_game(pokemon, g)
    generation = g.generation if g else None

    species = db.species[pokemon.species_id]
    row = db.pokemon[pokemon.id]
    stats = db.stats_in(pokemon.id, generation)
    form_generation = db.query(
        "SELECT vg.generation_id FROM pokemon_form f "
        "JOIN version_group vg ON vg.id = f.version_group_id "
        "WHERE f.pokemon_id = ? AND f.is_default = 1",
        (pokemon.id,),
    )
    other_forms = [
        db.pokemon[pid]["display_name"]
        for pid in db.species_forms[pokemon.species_id]
        if pid != pokemon.id and (g is None or db.in_game(pid, g))
    ]

    result = {
        "name": pokemon.display_name,
        "id": pokemon.name,
        "species": db.species_name(pokemon.species_id),
        "national_dex": species["id"],
        **_game_fields(g),
        "types": [db.type_name(t) for t in db.types_in(pokemon.id, generation)],
        "base_stats": stats,
        "base_stat_total": sum(stats.values()),
        "abilities": db.abilities_in(pokemon.id, generation),
        "genus": species["genus"],
        "height_m": row["height"] / 10 if row["height"] is not None else None,
        "weight_kg": row["weight"] / 10 if row["weight"] is not None else None,
        "generation_introduced": (
            form_generation[0][0] if form_generation and not pokemon.is_default
            else species["generation_id"]
        ),
        "is_legendary": bool(species["is_legendary"]),
        "is_mythical": bool(species["is_mythical"]),
        "capture_rate": species["capture_rate"],
        "other_forms": other_forms,
    }
    notes = []
    if generation == 1:
        notes.append("Generation I had a single Special stat instead of Special Attack and Special Defense.")
    if generation is not None and generation < 3:
        notes.append("Abilities were introduced in Generation III.")
    if notes:
        result["notes"] = notes
    return result


# filter_pokemon ------------------------------------------------------------------------

@_tool
def filter_pokemon(
    type: str | None = None,
    sort_by: str = "total",
    second_type: str | None = None,
    ascending: bool | None = False,
    limit: int | None = DEFAULT_LIMIT,
    game: str | None = None,
    include_forms: bool | None = False,
) -> dict:
    """Pokémon ranked by a base stat, optionally limited to a type (or type pair) and a game.

    Ties share a rank, and every Pokémon tied with the last one shown is included.
    """
    db = get_db()
    g = db.resolve_game(game) if game else None
    generation = g.generation if g else None
    ascending = bool(ascending)
    include_forms = bool(include_forms)
    if limit is None:
        limit = DEFAULT_LIMIT
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ToolError("invalid_argument", "limit must be a positive whole number.")
    limit = min(limit, MAX_LIMIT)

    sort_by = (sort_by or "total").strip().lower().replace("_", "-").replace(" ", "-")
    if sort_by not in SORT_KEYS:
        raise ToolError("invalid_argument", f"sort_by must be one of: {', '.join(SORT_KEYS)}.")
    notes = []
    if sort_by == "special" and generation != 1:
        raise ToolError(
            "invalid_argument",
            "'special' is the Generation I stat. Use special-attack or special-defense, "
            "or pass a Generation I game.",
        )
    if generation == 1 and sort_by in ("special-attack", "special-defense"):
        notes.append("Generation I had one Special stat, so results are sorted by Special.")
        sort_by = "special"

    wanted = {db.resolve_type(t, g) for t in (type, second_type) if t}

    candidates = []
    for pid, row in db.pokemon.items():
        if not include_forms and not row["is_default"]:
            continue
        if row["name"].endswith("-gmax") or "-totem" in row["name"]:
            continue  # same stats as the base form
        if g and not db.in_game(pid, g):
            continue
        types = db.types_in(pid, generation)
        if not wanted <= set(types):
            continue
        stats = db.stats_in(pid, generation)
        total = sum(stats.values())
        value = total if sort_by == "total" else stats.get(sort_by)
        if value is None:
            continue
        candidates.append((value, pid, types, stats, total))

    candidates.sort(key=lambda c: (c[0] if ascending else -c[0], c[1]))
    results = []
    for i, (value, pid, types, stats, total) in enumerate(candidates):
        if i >= limit and value != candidates[i - 1][0]:
            break
        rank = results[-1]["rank"] if results and value == candidates[i - 1][0] else i + 1
        row = db.pokemon[pid]
        results.append({
            "rank": rank,
            "name": row["display_name"],
            "id": row["name"],
            "types": [db.type_name(t) for t in types],
            "base_stats": stats,
            "base_stat_total": total,
        })
    if len(results) > limit:
        notes.append(f"Showing {len(results)} because of a tie at rank {results[-1]['rank']}.")

    result = {
        "type": db.type_name(db.resolve_type(type)) if type else None,
        "second_type": db.type_name(db.resolve_type(second_type)) if second_type else None,
        "sort_by": sort_by,
        "order": "lowest first" if ascending else "highest first",
        **_game_fields(g),
        "include_forms": include_forms,
        "matches": len(candidates),
        "results": results,
    }
    if notes:
        result["notes"] = notes
    return result


# get_type_matchups -----------------------------------------------------------------------

@_tool
def get_type_matchups(types: list[str] | str, game: str | None = None) -> dict:
    """Attacking matchups for each type, and combined defensive multipliers for the pair."""
    db = get_db()
    if isinstance(types, str):
        types = [types]
    if not types or len(types) > 2:
        raise ToolError("invalid_argument", "Give one or two types.")
    g = db.resolve_game(game) if game else None
    generation = g.generation if g else None
    type_ids = list(dict.fromkeys(db.resolve_type(t, g) for t in types))
    chart = db.type_chart(generation)
    names = db.type_name

    attacking = []
    for attacker in type_ids:
        row = chart[attacker]
        attacking.append({
            "type": names(attacker),
            "super_effective_against": [names(d) for d, f in row.items() if f == 2],
            "not_very_effective_against": [names(d) for d, f in row.items() if f == 0.5],
            "no_effect_against": [names(d) for d, f in row.items() if f == 0],
        })

    taken = {a: prod(chart[a][d] for d in type_ids) for a in chart}
    defending = {
        "weak_to": {
            "4x": [names(a) for a, f in taken.items() if f == 4],
            "2x": [names(a) for a, f in taken.items() if f == 2],
        },
        "resists": {
            "0.5x": [names(a) for a, f in taken.items() if f == 0.5],
            "0.25x": [names(a) for a, f in taken.items() if f == 0.25],
        },
        "immune_to": [names(a) for a, f in taken.items() if f == 0],
    }
    return {
        "types": [names(t) for t in type_ids],
        **_game_fields(g),
        "attacking": attacking,
        "defending": defending,
    }


# get_evolution ------------------------------------------------------------------------------

_EVOLUTION_SQL = """
SELECT e.*, vg.sort_order AS game_order,
       tr.name AS trigger_name, tr.display_name AS trigger_display,
       it.display_name AS item, hi.display_name AS held_item,
       km.display_name AS known_move, kt.display_name AS known_move_type,
       um.display_name AS used_move, loc.display_name AS location, reg.display_name AS region,
       ps.display_name AS party_species, pt.display_name AS party_type,
       ts.display_name AS trade_species,
       rf.display_name AS from_form, rf.form_name AS from_form_name,
       ef.display_name AS to_form, ef.form_name AS to_form_name,
       (SELECT group_concat(nature, ', ') FROM evolution_allowed_nature n
        WHERE n.evolution_id = e.id) AS natures
FROM evolution e
LEFT JOIN version_group vg       ON vg.id = e.version_group_id
LEFT JOIN evolution_trigger tr   ON tr.id = e.trigger_id
LEFT JOIN item it                ON it.id = e.item_id
LEFT JOIN item hi                ON hi.id = e.held_item_id
LEFT JOIN move km                ON km.id = e.known_move_id
LEFT JOIN type kt                ON kt.id = e.known_move_type_id
LEFT JOIN move um                ON um.id = e.used_move_id
LEFT JOIN location loc           ON loc.id = e.location_id
LEFT JOIN region reg             ON reg.id = e.region_id
LEFT JOIN pokemon_species ps     ON ps.id = e.party_species_id
LEFT JOIN type pt                ON pt.id = e.party_type_id
LEFT JOIN pokemon_species ts     ON ts.id = e.trade_species_id
LEFT JOIN pokemon_form rf        ON rf.id = e.required_form_id
LEFT JOIN pokemon_form ef        ON ef.id = e.evolved_form_id
WHERE e.evolution_chain_id = ?
"""

_TIME_OF_DAY = {"day": "during the day", "night": "at night", "dusk": "at dusk"}
_PHYSICAL_STATS = {1: "Attack > Defense", 0: "Attack = Defense", -1: "Attack < Defense"}


def _with_article(noun: str) -> str:
    return f"{'an' if noun[:1].lower() in 'aeiou' else 'a'} {noun}"


def _evolution_conditions(row) -> dict:
    """Only the conditions that apply to one evolution method."""
    c: dict = {}
    for column in ("min_level", "min_happiness", "min_beauty", "min_affection", "time_of_day",
                   "item", "held_item", "known_move", "known_move_type", "used_move",
                   "min_move_count", "location", "region", "party_species", "party_type",
                   "trade_species", "min_steps", "min_damage_taken"):
        if row[column] not in (None, ""):
            c[column] = row[column]
    if row["gender"] is not None:
        c["gender"] = {1: "female", 2: "male"}.get(row["gender"], row["gender"])
    if row["relative_physical_stats"] is not None:
        c["relative_physical_stats"] = _PHYSICAL_STATS[row["relative_physical_stats"]]
    for flag in ("needs_overworld_rain", "needs_multiplayer", "turn_upside_down", "near_special_rock"):
        if row[flag]:
            c[flag] = True
    if row["natures"]:
        c["natures"] = row["natures"].split(", ")
    if row["from_form_name"]:
        c["from_form"] = row["from_form"]
    if row["to_form_name"]:
        c["to_form"] = row["to_form"]
    if row["condition_expression"]:
        c["random_condition"] = row["condition_expression"]
        if row["condition_chance"] is not None:
            c["random_condition_chance"] = row["condition_chance"]
    return c


def _evolution_summary(trigger: str | None, trigger_display: str | None, c: dict) -> str:
    """A one-line English description built from the conditions."""
    if trigger == "level-up":
        head = f"Level up to level {c['min_level']}" if "min_level" in c else "Level up"
    elif trigger == "use-item" and "item" in c:
        head = f"Use {_with_article(c['item'])}"
    elif trigger == "trade":
        head = f"Trade it for {c['trade_species']}" if "trade_species" in c else "Trade it"
    elif trigger == "use-move" and "used_move" in c:
        head = f"Use {c['used_move']}"
        if "min_move_count" in c:
            head += f" {c['min_move_count']} times"
    else:
        head = trigger_display or "Evolve"
        if "min_level" in c:
            head += f" (level {c['min_level']}+)"

    parts = [head]
    if "min_happiness" in c:
        parts.append(f"with happiness of at least {c['min_happiness']}")
    if "min_affection" in c:
        parts.append(f"with at least {c['min_affection']} hearts of affection")
    if "min_beauty" in c:
        parts.append(f"with beauty of at least {c['min_beauty']}")
    if "held_item" in c:
        parts.append(f"while holding {_with_article(c['held_item'])}")
    if "known_move" in c:
        parts.append(f"while knowing {c['known_move']}")
    if "known_move_type" in c:
        parts.append(f"while knowing a {c['known_move_type']}-type move")
    if "used_move" in c and trigger != "use-move":
        times = f" {c['min_move_count']} times" if "min_move_count" in c else ""
        parts.append(f"after using {c['used_move']}{times}")
    if "party_species" in c:
        parts.append(f"with {c['party_species']} in the party")
    if "party_type" in c:
        parts.append(f"with a {c['party_type']}-type Pokémon in the party")
    if "relative_physical_stats" in c:
        parts.append(f"when its {c['relative_physical_stats']}")
    if "min_steps" in c:
        parts.append(f"after walking {c['min_steps']} steps")
    if "min_damage_taken" in c:
        parts.append(f"after taking at least {c['min_damage_taken']} damage")
    if "location" in c:
        parts.append(f"at {c['location']}")
    if c.get("near_special_rock"):
        parts.append("near the special rock")
    if "region" in c:
        parts.append(f"in {c['region']}")
    if "time_of_day" in c:
        parts.append(_TIME_OF_DAY.get(c["time_of_day"], f"during {c['time_of_day']}"))
    if c.get("needs_overworld_rain"):
        parts.append("while it is raining")
    if c.get("turn_upside_down"):
        parts.append("while holding the console upside down")
    if c.get("needs_multiplayer"):
        parts.append("while playing with other players")
    if "natures" in c:
        parts.append(f"with one of these natures: {', '.join(c['natures'])}")
    if "gender" in c:
        parts.append(f"({c['gender']} only)")
    if "random_condition" in c:
        chance = c.get("random_condition_chance")
        parts.append(f"({chance}% chance, set by a hidden value)" if chance is not None
                     else f"(condition: {c['random_condition']})")

    summary = " ".join(parts)
    if "from_form" in c:
        summary = f"{c['from_form']}: {summary}"
    if "to_form" in c:
        summary += f"; becomes {c['to_form']}"
    return summary


@_tool
def get_evolution(pokemon: str) -> dict:
    """The whole evolution family and every evolution method, each labeled with its game."""
    db = get_db()
    p = db.resolve_pokemon(pokemon)
    chain_id = db.species[p.species_id]["evolution_chain_id"]
    members = sorted(
        (s for s in db.species.values() if s["evolution_chain_id"] == chain_id),
        key=lambda s: s["id"],
    ) if chain_id is not None else [db.species[p.species_id]]

    # Order the family from the base stage outward.
    order: list[int] = [s["id"] for s in members if s["evolves_from_species_id"] is None]
    for species_id in order:
        order.extend(s["id"] for s in members if s["evolves_from_species_id"] == species_id)
    position = {species_id: i for i, species_id in enumerate(order)}

    rows = db.query(_EVOLUTION_SQL, (chain_id,)) if chain_id is not None else []
    rows = sorted(rows, key=lambda r: (position.get(r["from_species_id"], 0),
                                        position.get(r["to_species_id"], 0),
                                        r["game_order"] or 0, r["id"]))
    evolutions = []
    for r in rows:
        conditions = _evolution_conditions(r)
        evolutions.append({
            "from": db.species_name(r["from_species_id"]),
            "to": db.species_name(r["to_species_id"]),
            "game": db.group_display.get(r["version_group_id"]),
            "trigger": r["trigger_display"] or (humanize(r["trigger_name"]) if r["trigger_name"] else None),
            "conditions": conditions,
            "summary": _evolution_summary(r["trigger_name"], r["trigger_display"], conditions),
        })

    result = {
        "pokemon": p.display_name,
        "family": [
            {
                "species": db.species_name(species_id),
                "evolves_from": (db.species_name(db.species[species_id]["evolves_from_species_id"])
                                 if db.species[species_id]["evolves_from_species_id"] else None),
            }
            for species_id in order
        ],
        "evolutions": evolutions,
    }
    if evolutions:
        result["note"] = (
            "Each method is labeled with the game PokéAPI lists it under, usually the game "
            "where it first appeared. It can still apply in later games unless a later "
            "entry for the same evolution replaces it."
        )
    else:
        result["note"] = f"{db.species_name(p.species_id)} does not evolve."
    return result


# get_encounters -----------------------------------------------------------------------------

# Each version's starter Pokémon (species names), for the versions that have encounter
# data. PokéAPI lists a starter as an ordinary gift, the same as Eevee in Celadon City,
# so this list is the one hand-written fact in the tools. Gifts of these species in
# other games (Bulbasaur in Cerulean City in Yellow) are not starters.
_KANTO = ("bulbasaur", "charmander", "squirtle")
_JOHTO = ("chikorita", "cyndaquil", "totodile")
_HOENN = ("treecko", "torchic", "mudkip")
_SINNOH = ("turtwig", "chimchar", "piplup")
_UNOVA = ("snivy", "tepig", "oshawott")
_KALOS = ("chespin", "fennekin", "froakie")
_ALOLA = ("rowlet", "litten", "popplio")
_GALAR = ("grookey", "scorbunny", "sobble")
STARTERS: dict[str, tuple[str, ...]] = {
    "red-japan": _KANTO, "green-japan": _KANTO, "blue-japan": _KANTO,
    "red": _KANTO, "blue": _KANTO, "yellow": ("pikachu",),
    "gold": _JOHTO, "silver": _JOHTO, "crystal": _JOHTO,
    "ruby": _HOENN, "sapphire": _HOENN, "emerald": _HOENN,
    "colosseum": ("espeon", "umbreon"), "xd": ("eevee",),
    "firered": _KANTO, "leafgreen": _KANTO,
    "diamond": _SINNOH, "pearl": _SINNOH, "platinum": _SINNOH,
    "heartgold": _JOHTO, "soulsilver": _JOHTO,
    "black": _UNOVA, "white": _UNOVA, "black-2": _UNOVA, "white-2": _UNOVA,
    "x": _KALOS, "y": _KALOS,
    "omega-ruby": _HOENN, "alpha-sapphire": _HOENN,
    "sun": _ALOLA, "moon": _ALOLA, "ultra-sun": _ALOLA, "ultra-moon": _ALOLA,
    "lets-go-pikachu": ("pikachu",), "lets-go-eevee": ("eevee",),
    "sword": _GALAR, "shield": _GALAR,
}
STARTER_METHOD = "Starter (received at the start of the game)"


def _place_key(name: str) -> str:
    """'Road 4' and 'Route 4', or 'Mount Moon' and 'Mt. Moon', compare equal."""
    return key(re.sub(r"^Road ", "Route ", name).replace("Mount ", "Mt. "))


def _encounters(db, pokemon_ids: list[int], versions) -> list[dict]:
    """Encounter slots grouped by place, method and conditions, then merged across versions.

    pokemon_ids[0] is the Pokémon asked about; entries for its other forms are labeled.
    """
    if not pokemon_ids or not versions:
        return []
    version_ids = [v.id for v in versions]
    rows = db.query(
        f"""
        SELECT e.id, e.pokemon_id, e.version_id, e.location_area_id, la.display_name AS area,
               l.display_name AS location,
               (SELECT count(*) FROM location_area la2 WHERE la2.location_id = l.id) AS area_count,
               e.method_id, m.display_name AS method, m.name AS method_name,
               e.min_level, e.max_level, e.chance,
               (SELECT group_concat(cl.condition_value_id) FROM encounter_condition_link cl
                WHERE cl.encounter_id = e.id) AS condition_ids
        FROM encounter e
        JOIN location_area la   ON la.id = e.location_area_id
        JOIN location l         ON l.id = la.location_id
        JOIN encounter_method m ON m.id = e.method_id
        WHERE e.pokemon_id IN ({','.join('?' * len(pokemon_ids))})
          AND e.version_id IN ({','.join('?' * len(version_ids))})
        ORDER BY e.id
        """,
        [*pokemon_ids, *version_ids],
    )
    if not rows:
        return []
    condition_names = {r["id"]: r["display_name"] or humanize(r["name"]) for r in db.query(
        "SELECT id, name, display_name FROM encounter_condition_value"
    )}

    # 1. Add up slots with the same Pokémon, version, place, method and conditions.
    slots: dict[tuple, dict] = {}
    for r in rows:
        conditions = tuple(sorted(int(c) for c in r["condition_ids"].split(","))) if r["condition_ids"] else ()
        k = (r["pokemon_id"], r["version_id"], r["location_area_id"], r["method_id"], conditions)
        slot = slots.setdefault(k, {"row": r, "min": None, "max": None, "chance": 0})
        if r["min_level"] is not None:
            slot["min"] = r["min_level"] if slot["min"] is None else min(slot["min"], r["min_level"])
        if r["max_level"] is not None:
            slot["max"] = r["max_level"] if slot["max"] is None else max(slot["max"], r["max_level"])
        slot["chance"] += r["chance"] or 0

    # 2. Merge identical entries across versions (Red and Blue share most of them).
    version_order = {v.id: i for i, v in enumerate(versions)}
    show_form = any(k[0] != pokemon_ids[0] for k in slots)
    merged: dict[tuple, dict] = {}
    for (pokemon_id, version_id, area_id, method_id, conditions), slot in slots.items():
        version = db.versions[version_id]
        species = db.species[db.pokemon[pokemon_id]["species_id"]]["name"]
        starter = slot["row"]["method_name"] == "gift" and species in STARTERS.get(version.name, ())
        mk = (pokemon_id, area_id, method_id, conditions, slot["min"], slot["max"], slot["chance"],
              version.dlc, starter)
        entry = merged.get(mk)
        if entry is None:
            r = slot["row"]
            entry = {}
            if show_form:
                entry["form"] = db.pokemon[pokemon_id]["display_name"]
            # Location names are the official ones ("Route 4", "Mt. Moon"); PokéAPI's area
            # names are not always ("Road 4"), so the area is added only when it narrows
            # the place down ("Mt. Moon" -> "Mount Moon (B1F)").
            entry["location"] = r["location"] or r["area"]
            if r["area_count"] > 1 and _place_key(r["area"]) != _place_key(entry["location"]):
                entry["area"] = r["area"]
            entry.update({
                "method": STARTER_METHOD if starter else (r["method"] or humanize(r["method_name"])),
                "min_level": slot["min"],
                "max_level": slot["max"],
                "chance": slot["chance"],
                "conditions": [condition_names[c] for c in conditions],
                "versions": [],
            })
            if version.dlc:
                entry["dlc"] = version.dlc
            merged[mk] = entry
        entry["versions"].append(version)
    for entry in merged.values():
        entry["versions"] = [v.display_name for v in sorted(entry["versions"], key=lambda v: version_order[v.id])]
    return list(merged.values())


@_tool
def get_encounters(pokemon: str, game: str) -> dict:
    """Where and how to get a Pokémon in one game.

    A species name covers all its forms; a form name covers only that form. A base
    game includes its DLC. If the Pokémon has no encounters there, its
    pre-evolutions' encounters are included.
    """
    db = get_db()
    p = db.resolve_pokemon(pokemon)
    if not game:
        raise ToolError("invalid_argument", "A game is required. Ask the user which game they are playing.")
    g = db.resolve_game(game)
    if not db.has_encounter_data(g):
        raise ToolError(
            "no_encounter_data",
            f"PokéAPI has no encounter data for {g.display_name}, so where to find "
            f"{p.display_name} there is unknown.",
            games_with_encounter_data=db.games_with_encounter_data(),
        )
    db.require_in_game(p, g, any_form=p.by_species)

    pokemon_ids = db.species_forms[p.species_id] if p.by_species else [p.id]
    result = {
        "pokemon": p.display_name,
        "game": g.display_name,
        "versions": [v.display_name for v in g.versions],
        "encounters": _encounters(db, pokemon_ids, g.versions),
    }
    if not result["encounters"]:
        result["note"] = (
            f"PokéAPI lists no wild encounters or gifts for {p.display_name} in {g.display_name}. "
            "It may come from evolving, trading, breeding or an event."
        )
        pre_evolutions = []
        species_id = db.species[p.species_id]["evolves_from_species_id"]
        while species_id:
            pre_evolutions.append({
                "pokemon": db.species_name(species_id),
                "encounters": _encounters(db, db.species_forms[species_id], g.versions),
            })
            species_id = db.species[species_id]["evolves_from_species_id"]
        result["pre_evolutions"] = pre_evolutions
    return result


# search_guide ----------------------------------------------------------------------------------

@_tool
def search_guide(query: str, game: str) -> dict:
    """The walkthrough sections for one game that best match the query, best first.

    Embedding and keyword rankings are merged; see pokeguide/guide.py.
    """
    if not query or not query.strip():
        raise ToolError("invalid_argument", "A query is required: the people, places or items to look for.")
    if not game:
        raise ToolError("invalid_argument", "A game is required. Ask the user which game they are playing.")
    db = get_db()
    g = db.resolve_game(game)
    store = guide.get_store()
    if g.group_name not in store.games:
        group_ids = {db.groups[group_id]["name"]: group_id for group_id in db.groups}
        covered = sorted((group_ids[name] for name in store.games), key=lambda i: db.groups[i]["sort_order"])
        raise ToolError(
            "no_walkthrough",
            f"There is no walkthrough for {g.display_name} yet.",
            games_with_walkthroughs=[db.group_display[i] for i in covered],
        )
    results = store.search(query, guide.embed_query(query, store.model), g.group_name)
    return {
        "game": db.group_display[g.group_id],
        "query": query,
        "results": [
            {
                "id": r.chunk.id,
                "score": round(r.score, 3),
                "keywords_matched": r.keywords_matched,
                "url": r.chunk.url,
                "text": r.chunk.text,
            }
            for r in results
        ],
    }


# OpenAI tool definitions -----------------------------------------------------------------------

# Version-group IDs in release order (tests check this against the database).
GAME_IDS = (
    "red-green-japan", "blue-japan", "red-blue", "yellow", "gold-silver", "crystal",
    "ruby-sapphire", "emerald", "colosseum", "xd", "firered-leafgreen", "diamond-pearl",
    "platinum", "heartgold-soulsilver", "black-white", "black-2-white-2", "x-y",
    "omega-ruby-alpha-sapphire", "sun-moon", "ultra-sun-ultra-moon",
    "lets-go-pikachu-lets-go-eevee", "sword-shield", "the-isle-of-armor", "the-crown-tundra",
    "brilliant-diamond-shining-pearl", "legends-arceus", "scarlet-violet", "the-teal-mask",
    "the-indigo-disk", "legends-za", "mega-dimension", "champions",
)
TYPE_NAMES = (
    "normal", "fighting", "flying", "poison", "ground", "rock", "bug", "ghost", "steel",
    "fire", "water", "grass", "electric", "psychic", "ice", "dragon", "dark", "fairy",
)

_GAME_TEXT = (
    "Game ID (one of: " + ", ".join(GAME_IDS) + "), or a single version such as 'red', "
    "'blue' or 'sword'."
)
_OPTIONAL_GAME = {
    "type": ["string", "null"],
    "description": _GAME_TEXT + " Use the user's game when they have named one; null for current data.",
}


def _function(name: str, description: str, properties: dict) -> dict:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "strict": True,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        },
    }


TOOL_SCHEMAS = [
    _function(
        "get_pokemon",
        "Look up one Pokémon: types, base stats, abilities, species info (genus, height, "
        "weight, generation, legendary status, capture rate) and its other forms. With a "
        "game, types, stats and abilities are the ones from that game's generation (Clefairy "
        "is Normal type in Red/Blue). Returns an error if the Pokémon does not exist or is "
        "not in that game; never make up data for it.",
        {
            "name": {
                "type": "string",
                "description": "Pokémon name, e.g. 'Gengar' or 'Mr. Mime', or a form such as "
                               "'Alolan Raichu' or 'Mega Gengar'.",
            },
            "game": _OPTIONAL_GAME,
        },
    ),
    _function(
        "filter_pokemon",
        "List Pokémon ranked by a base stat, optionally filtered by type and game, e.g. "
        "'fastest Water type' or 'Dark types with the highest Attack'. Ties share a rank. "
        "Alternate forms (Megas, regional forms) are left out unless include_forms is true.",
        {
            "type": {
                "type": ["string", "null"],
                "enum": [*TYPE_NAMES, None],
                "description": "Only Pokémon with this type; null for any type.",
            },
            "sort_by": {
                "type": "string",
                "enum": list(SORT_KEYS),
                "description": "Base stat to rank by, or 'total' for the base stat total. "
                               "'special' exists only in Generation I games.",
            },
            "second_type": {
                "type": ["string", "null"],
                "enum": [*TYPE_NAMES, None],
                "description": "Also require this type (e.g. type 'water' + second_type "
                               "'ground'); null for none.",
            },
            "ascending": {
                "type": ["boolean", "null"],
                "description": "true for lowest first (slowest, weakest); false or null for highest first.",
            },
            "limit": {
                "type": ["integer", "null"],
                "description": f"How many to return (1-{MAX_LIMIT}); null for {DEFAULT_LIMIT}.",
            },
            "game": {
                **_OPTIONAL_GAME,
                "description": _GAME_TEXT + " Only Pokémon in that game, with that game's types "
                               "and stats; null for all Pokémon and current data.",
            },
            "include_forms": {
                "type": ["boolean", "null"],
                "description": "true to include alternate forms such as Megas and regional forms.",
            },
        },
    ),
    _function(
        "get_type_matchups",
        "Type effectiveness for one type or a dual-type pair. 'attacking' lists what each "
        "type's moves are super effective, not very effective and useless against. "
        "'defending' gives the combined multipliers taken by a Pokémon with these types "
        "(Ghost/Poison is weak to Ghost, Dark, Psychic and Ground). With a game, uses that "
        "generation's type chart.",
        {
            "types": {
                "type": "array",
                "items": {"type": "string", "enum": list(TYPE_NAMES)},
                "minItems": 1,
                "maxItems": 2,
                "description": "One type, or a Pokémon's two types.",
            },
            "game": _OPTIONAL_GAME,
        },
    ),
    _function(
        "get_evolution",
        "A Pokémon's whole evolution family and how each evolution happens (level, item, "
        "happiness, time of day, trade, location, ...). Each method is labeled with the game "
        "PokéAPI lists it under, usually the game where it first appeared; choose the one "
        "that fits the user's game.",
        {
            "pokemon": {
                "type": "string",
                "description": "Any Pokémon in the family, e.g. 'Eevee' or 'Espeon'.",
            },
        },
    ),
    _function(
        "get_encounters",
        "Where and how to get a Pokémon in one game: location, method (walking, surfing, "
        "fishing, gift, starter, ...), level range, chance and conditions (time of day, weather, ...). "
        "A species name includes its regional forms; a base game includes its DLC. When the "
        "Pokémon has no encounters there, its pre-evolutions' encounters are included. "
        "PokéAPI has no encounter data from Brilliant Diamond/Shining Pearl onward, and the "
        "tool returns an error for those games. If the user has not said which game, ask "
        "before calling.",
        {
            "pokemon": {
                "type": "string",
                "description": "Pokémon name, e.g. 'Pikachu', or a form such as 'Galarian Meowth'.",
            },
            "game": {"type": "string", "description": _GAME_TEXT},
        },
    ),
    _function(
        "search_guide",
        "Search Bulbapedia's walkthrough for one game: how to beat gym leaders, the rival and "
        "other important battles (their teams, levels and moves), how to get through caves "
        "and buildings, puzzles, story steps and where items are. Combines meaning-based and "
        "keyword search and returns the 5 best walkthrough sections, best first. Each has a "
        "similarity score, the query words found in it (keywords_matched; a section can rank "
        "high on an exact name such as 'TM28' even with a low similarity), its Bulbapedia page "
        "link and its text. Returns an error for games with no walkthrough, listing the games "
        "that have one. If the user has not said which game, ask before calling.",
        {
            "query": {
                "type": "string",
                "description": "A short phrase naming the people, places and items to look for, "
                               "e.g. 'Misty Cerulean Gym' for 'How do I beat Misty?'. Fill in names "
                               "from earlier in the conversation instead of 'her' or 'there'.",
            },
            "game": {"type": "string", "description": _GAME_TEXT},
        },
    ),
]

TOOL_FUNCTIONS: dict[str, Callable[..., dict]] = {
    "get_pokemon": get_pokemon,
    "filter_pokemon": filter_pokemon,
    "get_type_matchups": get_type_matchups,
    "get_evolution": get_evolution,
    "get_encounters": get_encounters,
    "search_guide": search_guide,
}
