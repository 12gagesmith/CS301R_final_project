#!/usr/bin/env python3
"""Build the SQLite database from the PokéAPI cache.

This is step 2 of 2. It reads the raw responses saved by
scripts/download_pokeapi.py and writes the tables defined in
scripts/pokeapi_schema.sql. Only English names and text are kept.

Usage:
    python scripts/build_pokeapi_db.py [--cache-dir data/pokeapi/raw] [--db data/pokeapi/pokeapi.sqlite]

The database is rebuilt from scratch on every run. It is written to a
temporary file first, so a failed build leaves the previous database alone.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE_DIR = ROOT / "data" / "pokeapi" / "raw"
DEFAULT_DB = ROOT / "data" / "pokeapi" / "pokeapi.sqlite"
SCHEMA_PATH = Path(__file__).resolve().parent / "pokeapi_schema.sql"


class BuildError(Exception):
    pass


# Helpers -----------------------------------------------------------------------

def url_id(url: str) -> int:
    """'https://pokeapi.co/api/v2/pokemon/25/' -> 25"""
    return int(url.rstrip("/").rsplit("/", 1)[1])


def ref_id(ref: dict | None) -> int | None:
    """ID of a PokéAPI reference ({"name": ..., "url": ...}), or None."""
    return url_id(ref["url"]) if ref else None


def english(entries: list[dict], key: str = "name") -> str | None:
    """The English value from a list of per-language entries."""
    for entry in entries:
        if entry["language"]["name"] == "en":
            return entry[key]
    return None


def flag(value: object) -> int:
    return 1 if value else 0


def fill_effect_chance(text: str | None, chance: int | None) -> str | None:
    """PokéAPI effect text uses '$effect_chance' as a placeholder for the percentage."""
    if text is None or chance is None:
        return text
    return text.replace("$effect_chance", str(chance))


def insert(db: sqlite3.Connection, table: str, rows: Iterable[dict]) -> None:
    rows = list(rows)
    if not rows:
        return
    columns = list(rows[0])
    sql = (
        f"INSERT INTO {table} ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' * len(columns))})"
    )
    db.executemany(sql, [tuple(row[c] for c in columns) for row in rows])


class Cache:
    """Read access to the raw responses saved by download_pokeapi.py."""

    def __init__(self, root: Path):
        self.root = root

    def all(self, resource: str) -> Iterator[dict]:
        """Every cached entry of a resource, in ID order."""
        paths = sorted((self.root / resource).glob("*.json"), key=lambda p: int(p.stem))
        for path in paths:
            yield json.loads(path.read_text(encoding="utf-8"))

    def check_complete(self) -> None:
        """Refuse to build from a partial download."""
        index_dir = self.root / "_index"
        if not index_dir.is_dir():
            raise BuildError(f"No cache at {self.root}. Run scripts/download_pokeapi.py first.")
        if (self.root / "_failures.json").exists():
            raise BuildError(
                "The last download had failed requests (see _failures.json). "
                "Run scripts/download_pokeapi.py again first."
            )
        expected_counts = {
            path.stem: json.loads(path.read_text(encoding="utf-8"))["count"]
            for path in index_dir.glob("*.json")
        }
        expected_counts["pokemon-encounters"] = expected_counts.get("pokemon", 0)
        for resource, expected in sorted(expected_counts.items()):
            found = len(list((self.root / resource).glob("*.json")))
            if found != expected:
                raise BuildError(
                    f"{resource}: {found} cached files but the index lists {expected}. "
                    "Run scripts/download_pokeapi.py again first."
                )

    def downloaded_at(self) -> str:
        """When the download ran (the time its resource lists were saved)."""
        mtimes = [p.stat().st_mtime for p in (self.root / "_index").glob("*.json")]
        return datetime.fromtimestamp(min(mtimes), timezone.utc).isoformat(timespec="seconds")


# Loaders, one per group of tables ------------------------------------------------

def load_games(db: sqlite3.Connection, cache: Cache) -> None:
    insert(db, "generation", (
        {"id": g["id"], "name": g["name"], "display_name": english(g["names"]),
         "main_region_id": ref_id(g["main_region"])}
        for g in cache.all("generation")
    ))
    insert(db, "region", (
        {"id": r["id"], "name": r["name"], "display_name": english(r["names"]),
         "main_generation_id": ref_id(r["main_generation"])}
        for r in cache.all("region")
    ))
    insert(db, "version_group", (
        {"id": vg["id"], "name": vg["name"], "generation_id": ref_id(vg["generation"]),
         "sort_order": vg["order"]}
        for vg in cache.all("version-group")
    ))
    insert(db, "version", (
        {"id": v["id"], "name": v["name"], "display_name": english(v["names"]),
         "version_group_id": ref_id(v["version_group"])}
        for v in cache.all("version")
    ))


DAMAGE_FACTORS = {"no_damage_to": 0.0, "half_damage_to": 0.5, "double_damage_to": 2.0}


def efficacy_rows(relations: dict) -> Iterator[tuple[int, float]]:
    """(defending type ID, factor) pairs from the attacker's side of damage_relations."""
    for key, factor in DAMAGE_FACTORS.items():
        for defending in relations[key]:
            yield ref_id(defending), factor


def load_types(db: sqlite3.Connection, cache: Cache) -> None:
    insert(db, "move_damage_class", (
        {"id": c["id"], "name": c["name"], "display_name": english(c["names"])}
        for c in cache.all("move-damage-class")
    ))
    for t in cache.all("type"):
        insert(db, "type", [{
            "id": t["id"], "name": t["name"], "display_name": english(t["names"]),
            "generation_id": ref_id(t["generation"]),
            "damage_class_id": ref_id(t["move_damage_class"]),
        }])
        insert(db, "type_efficacy", (
            {"attacking_type_id": t["id"], "defending_type_id": defending,
             "damage_factor": factor}
            for defending, factor in efficacy_rows(t["damage_relations"])
        ))
        for past in t["past_damage_relations"]:
            insert(db, "type_efficacy_past", (
                {"attacking_type_id": t["id"],
                 "last_generation_id": ref_id(past["generation"]),
                 "defending_type_id": defending, "damage_factor": factor}
                for defending, factor in efficacy_rows(past["damage_relations"])
            ))


def load_pokemon(db: sqlite3.Connection, cache: Cache) -> None:
    insert(db, "stat", (
        {"id": s["id"], "name": s["name"], "display_name": english(s["names"]),
         "is_battle_only": flag(s["is_battle_only"])}
        for s in cache.all("stat")
    ))
    insert(db, "ability", (
        {"id": a["id"], "name": a["name"], "display_name": english(a["names"]),
         "generation_id": ref_id(a["generation"]),
         "is_main_series": flag(a["is_main_series"]),
         "short_effect": english(a["effect_entries"], "short_effect"),
         "effect": english(a["effect_entries"], "effect")}
        for a in cache.all("ability")
    ))

    species_names: dict[int, str | None] = {}
    for s in cache.all("pokemon-species"):
        species_names[s["id"]] = english(s["names"])
        insert(db, "pokemon_species", [{
            "id": s["id"], "name": s["name"], "display_name": species_names[s["id"]],
            "genus": english(s["genera"], "genus"),
            "generation_id": ref_id(s["generation"]),
            "evolution_chain_id": ref_id(s["evolution_chain"]),
            "evolves_from_species_id": ref_id(s["evolves_from_species"]),
            "is_baby": flag(s["is_baby"]), "is_legendary": flag(s["is_legendary"]),
            "is_mythical": flag(s["is_mythical"]),
            "capture_rate": s["capture_rate"], "base_happiness": s["base_happiness"],
            "gender_rate": s["gender_rate"], "hatch_counter": s["hatch_counter"],
            "growth_rate": s["growth_rate"]["name"] if s["growth_rate"] else None,
            "sort_order": s["order"],
        }])

    # A Pokémon's display name comes from its default form ('Alolan Raichu');
    # plain forms have no form name, so they use the species name ('Pikachu').
    forms = {f["name"]: f for f in cache.all("pokemon-form")}
    pokemon_names: dict[int, str | None] = {}

    for p in cache.all("pokemon"):
        own_forms = [forms[f["name"]] for f in p["forms"]]
        default_form = next((f for f in own_forms if f["is_default"]), own_forms[0])
        species_id = ref_id(p["species"])
        pokemon_names[p["id"]] = english(default_form["names"]) or species_names[species_id]
        pid = p["id"]
        insert(db, "pokemon", [{
            "id": pid, "name": p["name"], "display_name": pokemon_names[pid],
            "species_id": species_id, "is_default": flag(p["is_default"]),
            "height": p["height"], "weight": p["weight"],
            "base_experience": p["base_experience"], "sort_order": p["order"],
        }])
        insert(db, "pokemon_stat", (
            {"pokemon_id": pid, "stat_id": ref_id(s["stat"]),
             "base_stat": s["base_stat"], "effort": s["effort"]}
            for s in p["stats"]
        ))
        insert(db, "pokemon_past_stat", (
            {"pokemon_id": pid, "last_generation_id": ref_id(past["generation"]),
             "stat_id": ref_id(s["stat"]), "base_stat": s["base_stat"], "effort": s["effort"]}
            for past in p["past_stats"] for s in past["stats"]
        ))
        insert(db, "pokemon_type", (
            {"pokemon_id": pid, "slot": t["slot"], "type_id": ref_id(t["type"])}
            for t in p["types"]
        ))
        insert(db, "pokemon_past_type", (
            {"pokemon_id": pid, "last_generation_id": ref_id(past["generation"]),
             "slot": t["slot"], "type_id": ref_id(t["type"])}
            for past in p["past_types"] for t in past["types"]
        ))
        insert(db, "pokemon_ability", (
            {"pokemon_id": pid, "slot": a["slot"], "ability_id": ref_id(a["ability"]),
             "is_hidden": flag(a["is_hidden"])}
            for a in p["abilities"]
        ))
        insert(db, "pokemon_past_ability", (
            {"pokemon_id": pid, "last_generation_id": ref_id(past["generation"]),
             "slot": a["slot"], "ability_id": ref_id(a["ability"]),
             "is_hidden": flag(a["is_hidden"])}
            for past in p["past_abilities"] for a in past["abilities"]
        ))
        insert(db, "pokemon_move", (
            {"pokemon_id": pid, "move_id": ref_id(m["move"]),
             "version_group_id": ref_id(d["version_group"]),
             "learn_method_id": ref_id(d["move_learn_method"]),
             "level_learned_at": d["level_learned_at"], "sort_order": d["order"],
             "enhancement_level": d.get("enhancement_level")}
            for m in p["moves"] for d in m["version_group_details"]
        ))

    for f in forms.values():
        insert(db, "pokemon_form", [{
            "id": f["id"], "name": f["name"],
            "display_name": english(f["names"]) or pokemon_names[ref_id(f["pokemon"])],
            "form_name": f["form_name"], "pokemon_id": ref_id(f["pokemon"]),
            "is_default": flag(f["is_default"]), "is_battle_only": flag(f["is_battle_only"]),
            "is_mega": flag(f["is_mega"]), "version_group_id": ref_id(f["version_group"]),
            "sort_order": f["order"],
        }])


def load_moves(db: sqlite3.Connection, cache: Cache) -> None:
    insert(db, "move_learn_method", (
        {"id": m["id"], "name": m["name"], "display_name": english(m["names"])}
        for m in cache.all("move-learn-method")
    ))
    version_group_order = dict(db.execute("SELECT id, sort_order FROM version_group"))

    def newest_description(move: dict) -> str | None:
        entries = [e for e in move["flavor_text_entries"] if e["language"]["name"] == "en"]
        if not entries:
            return None
        newest = max(entries, key=lambda e: version_group_order[ref_id(e["version_group"])])
        return " ".join(newest["flavor_text"].split())  # in-game text has hard line breaks

    for m in cache.all("move"):
        chance = m["effect_chance"]
        insert(db, "move", [{
            "id": m["id"], "name": m["name"], "display_name": english(m["names"]),
            "type_id": ref_id(m["type"]), "damage_class_id": ref_id(m["damage_class"]),
            "power": m["power"], "accuracy": m["accuracy"], "pp": m["pp"],
            "priority": m["priority"], "effect_chance": chance,
            "short_effect": fill_effect_chance(english(m["effect_entries"], "short_effect"), chance),
            "effect": fill_effect_chance(english(m["effect_entries"], "effect"), chance),
            "description": newest_description(m),
            "target": m["target"]["name"] if m["target"] else None,
            "generation_id": ref_id(m["generation"]),
        }])
        insert(db, "move_past_value", (
            {"move_id": m["id"],
             "changed_in_version_group_id": ref_id(past["version_group"]),
             "type_id": ref_id(past["type"]), "power": past["power"],
             "accuracy": past["accuracy"], "pp": past["pp"],
             "effect_chance": past["effect_chance"],
             "effect": fill_effect_chance(
                 english(past["effect_entries"], "effect"),
                 past["effect_chance"] if past["effect_chance"] is not None else chance,
             )}
            for past in m["past_values"]
        ))


def load_evolutions(db: sqlite3.Connection, cache: Cache) -> None:
    insert(db, "evolution_trigger", (
        {"id": t["id"], "name": t["name"], "display_name": english(t["names"])}
        for t in cache.all("evolution-trigger")
    ))
    insert(db, "item", (
        {"id": i["id"], "name": i["name"], "display_name": english(i["names"])}
        for i in cache.all("item")
    ))

    evolutions: list[dict] = []
    natures: list[dict] = []

    def walk(chain_id: int, node: dict) -> None:
        from_species = ref_id(node["species"])
        for child in node["evolves_to"]:
            to_species = ref_id(child["species"])
            for d in child["evolution_details"]:
                evolution_id = len(evolutions) + 1
                condition = d.get("condition_expression") or {}
                evolutions.append({
                    "id": evolution_id, "evolution_chain_id": chain_id,
                    "from_species_id": from_species, "to_species_id": to_species,
                    "version_group_id": ref_id(d.get("version_group")),
                    "is_default": flag(d.get("is_default")),
                    "trigger_id": ref_id(d["trigger"]),
                    "min_level": d["min_level"], "min_happiness": d["min_happiness"],
                    "min_beauty": d["min_beauty"], "min_affection": d["min_affection"],
                    "time_of_day": d["time_of_day"] or None, "gender": d["gender"],
                    "item_id": ref_id(d["item"]), "held_item_id": ref_id(d["held_item"]),
                    "known_move_id": ref_id(d["known_move"]),
                    "known_move_type_id": ref_id(d["known_move_type"]),
                    "used_move_id": ref_id(d.get("used_move")),
                    "min_move_count": d.get("min_move_count"),
                    "location_id": ref_id(d["location"]), "region_id": ref_id(d.get("region")),
                    "party_species_id": ref_id(d["party_species"]),
                    "party_type_id": ref_id(d["party_type"]),
                    "trade_species_id": ref_id(d["trade_species"]),
                    "relative_physical_stats": d["relative_physical_stats"],
                    "min_steps": d.get("min_steps"),
                    "min_damage_taken": d.get("min_damage_taken"),
                    "needs_overworld_rain": flag(d["needs_overworld_rain"]),
                    "needs_multiplayer": flag(d.get("needs_multiplayer")),
                    "turn_upside_down": flag(d["turn_upside_down"]),
                    "near_special_rock": flag(d.get("near_special_rock")),
                    "required_form_id": ref_id(d.get("required_pokemon_form")),
                    "evolved_form_id": ref_id(d.get("evolved_pokemon_form")),
                    "condition_expression": condition.get("expression"),
                    "condition_chance": condition.get("percentage_chance"),
                })
                natures.extend(
                    {"evolution_id": evolution_id, "nature": n["name"]}
                    for n in d.get("allowed_natures") or []
                )
            walk(chain_id, child)

    for chain in cache.all("evolution-chain"):
        insert(db, "evolution_chain", [{"id": chain["id"]}])
        walk(chain["id"], chain["chain"])
    insert(db, "evolution", evolutions)
    insert(db, "evolution_allowed_nature", natures)


def area_display_name(area: dict, location_slug: str, location_name: str | None) -> str | None:
    """PokéAPI's English area name, else '<location> (<rest of the slug>)'."""
    name = english(area["names"])
    if name or location_name is None:
        return name
    suffix = area["name"].removeprefix(location_slug).strip("-")
    if suffix in ("", "area"):
        return location_name
    return f"{location_name} ({suffix.replace('-', ' ')})"


def load_encounters(db: sqlite3.Connection, cache: Cache) -> None:
    locations = {}
    for loc in cache.all("location"):
        locations[loc["id"]] = loc
        insert(db, "location", [{
            "id": loc["id"], "name": loc["name"], "display_name": english(loc["names"]),
            "region_id": ref_id(loc["region"]),
        }])
    for area in cache.all("location-area"):
        loc = locations[ref_id(area["location"])]
        insert(db, "location_area", [{
            "id": area["id"], "name": area["name"],
            "display_name": area_display_name(area, loc["name"], english(loc["names"])),
            "location_id": loc["id"],
        }])
    insert(db, "encounter_method", (
        {"id": m["id"], "name": m["name"], "display_name": english(m["names"]),
         "sort_order": m["order"]}
        for m in cache.all("encounter-method")
    ))
    insert(db, "encounter_condition", (
        {"id": c["id"], "name": c["name"], "display_name": english(c["names"])}
        for c in cache.all("encounter-condition")
    ))
    insert(db, "encounter_condition_value", (
        {"id": v["id"], "name": v["name"], "display_name": english(v["names"]),
         "condition_id": ref_id(v["condition"])}
        for v in cache.all("encounter-condition-value")
    ))

    # pokemon-encounters/<id>.json holds no ID of its own, so read it by file name.
    encounters: list[dict] = []
    links: list[dict] = []
    for path in sorted((cache.root / "pokemon-encounters").glob("*.json"), key=lambda p: int(p.stem)):
        pokemon_id = int(path.stem)
        for area in json.loads(path.read_text(encoding="utf-8")):
            for version in area["version_details"]:
                for e in version["encounter_details"]:
                    details = e.get("pokemon_details") or {}
                    encounter_id = len(encounters) + 1
                    encounters.append({
                        "id": encounter_id, "pokemon_id": pokemon_id,
                        "version_id": ref_id(version["version"]),
                        "location_area_id": ref_id(area["location_area"]),
                        "method_id": ref_id(e["method"]),
                        "min_level": e["min_level"], "max_level": e["max_level"],
                        "chance": e["chance"],
                        "min_perfect_ivs": details.get("min_perfect_ivs"),
                        "always_shiny": details.get("always_shiny"),
                        "never_shiny": details.get("never_shiny"),
                        "is_alpha": details.get("is_alpha"),
                    })
                    links.extend(
                        {"encounter_id": encounter_id, "condition_value_id": ref_id(cv)}
                        for cv in e["condition_values"]
                    )
    insert(db, "encounter", encounters)
    insert(db, "encounter_condition_link", links)


# Build ---------------------------------------------------------------------------

def check_foreign_keys(db: sqlite3.Connection) -> None:
    problems = db.execute("PRAGMA foreign_key_check").fetchall()
    if problems:
        summary: dict[tuple[str, str], int] = {}
        for table, _rowid, parent, _fk in problems:
            summary[(table, parent)] = summary.get((table, parent), 0) + 1
        lines = [f"  {table} -> {parent}: {n} rows" for (table, parent), n in summary.items()]
        raise BuildError("Rows point at missing data:\n" + "\n".join(lines))


def build(cache_dir: Path, db_path: Path) -> None:
    cache = Cache(cache_dir)
    cache.check_complete()

    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_name(db_path.name + ".tmp")
    tmp_path.unlink(missing_ok=True)
    db = sqlite3.connect(tmp_path)
    try:
        db.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        with db:  # one transaction
            for loader in (load_games, load_types, load_pokemon, load_moves,
                           load_evolutions, load_encounters):
                print(f"{loader.__name__}...", flush=True)
                loader(db, cache)
            insert(db, "build_info", [
                {"key": "built_at",
                 "value": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                {"key": "downloaded_at", "value": cache.downloaded_at()},
            ])
            check_foreign_keys(db)
        db.execute("ANALYZE")
        tables = [row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        )]
        counts = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}
    except BaseException:
        db.close()
        tmp_path.unlink(missing_ok=True)
        raise
    db.close()
    os.replace(tmp_path, db_path)

    print(f"\nWrote {db_path} ({db_path.stat().st_size / 1e6:.1f} MB)")
    for table, count in counts.items():
        print(f"  {table:28} {count:>8,}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR,
                        help=f"raw responses from download_pokeapi.py (default: {DEFAULT_CACHE_DIR})")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB,
                        help=f"database to write (default: {DEFAULT_DB})")
    args = parser.parse_args()
    try:
        build(args.cache_dir, args.db)
    except BuildError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
