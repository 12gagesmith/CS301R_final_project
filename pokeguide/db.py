"""Shared access to the local PokéAPI database for the lookup tools.

Resolves what users type ("Mr. Mime", "Alolan Raichu", "Red", "Let's Go Pikachu")
to database rows, and applies PokéAPI's history tables so an older game gets the
types, stats, abilities and type chart it actually had. The rules for reading
those tables are documented in scripts/pokeapi_schema.sql.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "pokeapi" / "pokeapi.sqlite"

# Unknown names get "did you mean" suggestions only above this similarity, so
# typos get one (Gengr -> Gengar scores 0.91) but "Pikablu" (0.71 to Pikachu) does not.
SUGGESTION_CUTOFF = 0.8

# The 18 types used in battle. Stellar (Tera only), ??? and Shadow have no type chart.
BATTLE_TYPE_IDS = range(1, 19)

# DLC version groups and the game they extend.
DLC_BASE_GROUP = {
    "the-isle-of-armor": "sword-shield",
    "the-crown-tundra": "sword-shield",
    "the-teal-mask": "scarlet-violet",
    "the-indigo-disk": "scarlet-violet",
    "mega-dimension": "legends-za",
}

MAIN_STATS = ("hp", "attack", "defense", "special-attack", "special-defense", "speed")
GEN1_STATS = ("hp", "attack", "defense", "special", "speed")  # Gen 1 had one Special stat


class ToolError(Exception):
    """A failed lookup the model should explain to the user: unknown name, no data, ..."""

    def __init__(self, code: str, message: str, did_you_mean: list[str] | None = None, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.did_you_mean = did_you_mean
        self.extra = extra

    def to_dict(self) -> dict:
        result = {"error": self.code, "message": self.message}
        if self.did_you_mean is not None:
            result["did_you_mean"] = self.did_you_mean
        result.update(self.extra)
        return result


def key(text: str) -> str:
    """Normalize a name for lookup: 'Mr. Mime', 'mr-mime' and 'MR MIME' all become 'mrmime'."""
    text = text.replace("♀", "f").replace("♂", "m")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", text.lower())


def game_key(text: str) -> str:
    """key() that also drops 'Pokémon ... Version': 'Pokémon Red Version' -> 'red'."""
    k = key(text)
    k = re.sub(r"^pokemon", "", k)
    return re.sub(r"versions?$", "", k)


def suggest(text_key: str, labels: dict[str, str]) -> list[str]:
    """Display names whose lookup key is close to text_key (at most 3)."""
    matches = difflib.get_close_matches(text_key, labels.keys(), n=10, cutoff=SUGGESTION_CUTOFF)
    result: list[str] = []
    for match in matches:
        if labels[match] not in result:
            result.append(labels[match])
    return result[:3]


def humanize(slug: str) -> str:
    return slug.replace("-", " ").capitalize()


@dataclass(frozen=True)
class PokemonRef:
    id: int
    name: str           # slug: 'raichu-alola'
    display_name: str   # 'Alolan Raichu'
    species_id: int
    is_default: bool
    by_species: bool    # the user named the species ('Raichu'), not one form of it


@dataclass(frozen=True)
class Version:
    id: int
    name: str           # 'red', 'the-isle-of-armor-sword'
    display_name: str   # 'Red', 'Sword: The Isle of Armor'
    group_id: int
    dlc: str | None     # 'The Isle of Armor' for DLC versions


@dataclass(frozen=True)
class Game:
    """A game the user asked about."""

    group_id: int
    group_name: str           # version group: the game ID used across the app ('red-blue')
    display_name: str         # what was asked about: 'Red', 'Red/Blue', 'The Isle of Armor'
    generation: int
    move_group_id: int        # group whose move data lists the game's Pokémon (DLC -> base game)
    versions: tuple[Version, ...]  # versions to search for encounters, DLC included for a base game


class PokeDB:
    """Read-only access to data/pokeapi/pokeapi.sqlite, with lookup indexes."""

    def __init__(self, path: Path = DB_PATH):
        if not path.exists():
            raise FileNotFoundError(f"{path} not found; build it with scripts/build_pokeapi_db.py")
        self.conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._load_pokemon_names()
        self._load_games()
        self._load_types()
        self._load_types_and_stats()
        self._moves_by_group: dict[int, set[int]] = {}
        self._has_moves: set[int] | None = None
        self._chart_cache: dict[int | None, dict[int, dict[int, float]]] = {}
        self._games_with_encounters: list[str] | None = None

    def query(self, sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    # Pokémon names ---------------------------------------------------------------

    def _load_pokemon_names(self) -> None:
        self.species = {r["id"]: r for r in self.query(
            "SELECT id, name, display_name, genus, generation_id, evolution_chain_id, "
            "evolves_from_species_id, is_legendary, is_mythical, capture_rate, sort_order "
            "FROM pokemon_species"
        )}
        pokemon_rows = self.query(
            "SELECT id, name, display_name, species_id, is_default, height, weight "
            "FROM pokemon ORDER BY is_default DESC, id"
        )
        self.pokemon = {r["id"]: r for r in pokemon_rows}
        self.default_pokemon = {r["species_id"]: r["id"] for r in pokemon_rows if r["is_default"]}
        self.species_forms: dict[int, list[int]] = defaultdict(list)  # default form first
        for r in pokemon_rows:
            self.species_forms[r["species_id"]].append(r["id"])

        index: dict[str, tuple[int, bool]] = {}  # key -> (pokemon id, named the species)
        labels: dict[str, str] = {}

        def add(text: str | None, pokemon_id: int, by_species: bool, label: str) -> None:
            k = key(text or "")
            if k and k not in index:
                index[k] = (pokemon_id, by_species)
                labels[k] = label

        # Earlier entries win: slugs first, then species names, then form names.
        for r in pokemon_rows:
            species = self.species[r["species_id"]]
            add(r["name"], r["id"], bool(r["is_default"]) and r["name"] == species["name"],
                r["display_name"])
        for s in self.species.values():
            default = self.default_pokemon[s["id"]]
            add(s["name"], default, True, s["display_name"] or s["name"])
            add(s["display_name"], default, True, s["display_name"] or s["name"])
        for r in pokemon_rows:
            add(r["display_name"], r["id"], False, r["display_name"])
        for f in self.query(
            "SELECT name, display_name, pokemon_id FROM pokemon_form ORDER BY is_default DESC, id"
        ):
            label = self.pokemon[f["pokemon_id"]]["display_name"]
            add(f["name"], f["pokemon_id"], False, label)
            add(f["display_name"], f["pokemon_id"], False, label)
        self._name_index = index
        self._name_labels = labels

    def resolve_pokemon(self, text: str | None) -> PokemonRef:
        k = key(text or "")
        hit = self._name_index.get(k)
        if hit is None:
            raise ToolError(
                "not_found",
                f"No Pokémon named '{text}'.",
                did_you_mean=suggest(k, self._name_labels) if k else [],
            )
        pokemon_id, by_species = hit
        row = self.pokemon[pokemon_id]
        return PokemonRef(
            id=pokemon_id,
            name=row["name"],
            display_name=row["display_name"],
            species_id=row["species_id"],
            is_default=bool(row["is_default"]),
            by_species=by_species,
        )

    def species_name(self, species_id: int) -> str:
        row = self.species[species_id]
        return row["display_name"] or humanize(row["name"])

    # Games -------------------------------------------------------------------------

    def _load_games(self) -> None:
        self.groups = {r["id"]: r for r in self.query(
            "SELECT id, name, generation_id, sort_order FROM version_group ORDER BY sort_order"
        )}
        group_by_name = {r["name"]: r["id"] for r in self.groups.values()}
        self.generation_names = {r["id"]: r["display_name"] for r in self.query(
            "SELECT id, display_name FROM generation"
        )}

        self.versions: dict[int, Version] = {}
        self.group_versions: dict[int, list[Version]] = defaultdict(list)
        for r in self.query("SELECT id, name, display_name, version_group_id FROM version ORDER BY id"):
            group_name = self.groups[r["version_group_id"]]["name"]
            display = r["display_name"] or humanize(r["name"])
            if r["name"].endswith("-japan"):
                display += " (Japan)"
            dlc = display.split(": ", 1)[-1] if group_name in DLC_BASE_GROUP else None
            version = Version(r["id"], r["name"], display, r["version_group_id"], dlc)
            self.versions[version.id] = version
            self.group_versions[version.group_id].append(version)

        self.group_display: dict[int, str] = {}
        for group_id, versions in self.group_versions.items():
            if self.groups[group_id]["name"] in DLC_BASE_GROUP:
                self.group_display[group_id] = versions[0].dlc
            else:
                self.group_display[group_id] = "/".join(v.display_name for v in versions)

        # DLC versions that belong to each base version ('sword' -> IoA Sword, CT Sword).
        self.base_group: dict[int, int] = {}
        self.dlc_versions: dict[int, list[Version]] = defaultdict(list)
        for dlc_name, base_name in DLC_BASE_GROUP.items():
            dlc_id, base_id = group_by_name.get(dlc_name), group_by_name.get(base_name)
            if dlc_id is None or base_id is None:
                continue
            self.base_group[dlc_id] = base_id
            base_versions = {v.name: v for v in self.group_versions[base_id]}
            for v in self.group_versions[dlc_id]:
                suffix = v.name[len(dlc_name) + 1:]
                if suffix in base_versions:
                    base = base_versions[suffix]
                elif len(base_versions) == 1:
                    base = next(iter(base_versions.values()))
                else:
                    continue
                self.dlc_versions[base.id].append(v)

        index: dict[str, tuple[int, int | None]] = {}  # key -> (group id, version id or None)
        labels: dict[str, str] = {}

        def add(text: str, group_id: int, version_id: int | None, label: str) -> None:
            k = game_key(text)
            if k and k not in index:
                index[k] = (group_id, version_id)
                labels[k] = label

        for group_id, group in self.groups.items():
            add(group["name"], group_id, None, group["name"])
        for v in self.versions.values():
            add(v.name, v.group_id, v.id, v.name)
        for v in self.versions.values():
            add(v.display_name, v.group_id, v.id, v.name)
        for group_id, display in self.group_display.items():
            add(display, group_id, None, self.groups[group_id]["name"])
        self._game_index = index
        self._game_labels = labels

    def resolve_game(self, text: str | None) -> Game:
        k = game_key(text or "")
        hit = self._game_index.get(k)
        if hit is None:
            raise ToolError(
                "unknown_game",
                f"No game named '{text}'. Use a game ID such as 'red-blue', 'yellow' "
                "or 'sword-shield', or a version such as 'red'.",
                did_you_mean=suggest(k, self._game_labels) if k else [],
            )
        group_id, version_id = hit
        if version_id is None:
            asked = list(self.group_versions[group_id])
            display = self.group_display[group_id]
        else:
            asked = [self.versions[version_id]]
            display = asked[0].display_name
        versions = []
        for v in asked:
            versions.append(v)
            versions.extend(self.dlc_versions.get(v.id, []))  # a base game includes its DLC
        return Game(
            group_id=group_id,
            group_name=self.groups[group_id]["name"],
            display_name=display,
            generation=self.groups[group_id]["generation_id"],
            move_group_id=self.base_group.get(group_id, group_id),
            versions=tuple(versions),
        )

    def in_game(self, pokemon_id: int, game: Game) -> bool:
        """Whether a Pokémon is in a game, judged by that game's move data.

        The only forms with no move data anywhere are the Gigantamax forms. They
        count as in the game introducing them (Sword/Shield and its DLC) when their
        species' default form is.
        """
        if game.move_group_id not in self._moves_by_group:
            self._moves_by_group[game.move_group_id] = {r[0] for r in self.query(
                "SELECT DISTINCT pokemon_id FROM pokemon_move WHERE version_group_id = ?",
                (game.move_group_id,),
            )}
        if self._has_moves is None:
            self._has_moves = {r[0] for r in self.query("SELECT DISTINCT pokemon_id FROM pokemon_move")}
            self._form_game = {r[0]: r[1] for r in self.query(
                "SELECT pokemon_id, version_group_id FROM pokemon_form WHERE is_default = 1"
            )}
        if pokemon_id not in self._has_moves:
            if self._form_game.get(pokemon_id) != game.move_group_id:
                return False
            pokemon_id = self.default_pokemon[self.pokemon[pokemon_id]["species_id"]]
        return pokemon_id in self._moves_by_group[game.move_group_id]

    def require_in_game(self, pokemon: PokemonRef, game: Game, any_form: bool = False) -> None:
        """Raise not_in_game unless the Pokémon (or, with any_form, one of its forms) is in the game."""
        ids = self.species_forms[pokemon.species_id] if any_form else [pokemon.id]
        if any(self.in_game(pid, game) for pid in ids):
            return
        others = [self.pokemon[pid]["display_name"] for pid in self.species_forms[pokemon.species_id]
                  if pid not in ids and self.in_game(pid, game)]
        message = f"{pokemon.display_name} is not in {game.display_name}."
        if others:
            message += f" These forms are: {', '.join(others)}."
            raise ToolError("not_in_game", message, forms_in_game=others)
        raise ToolError("not_in_game", message)

    def games_with_encounter_data(self) -> list[str]:
        if self._games_with_encounters is None:
            rows = self.query(
                "SELECT DISTINCT v.version_group_id FROM encounter e "
                "JOIN version v ON v.id = e.version_id"
            )
            ids = sorted((r[0] for r in rows), key=lambda g: self.groups[g]["sort_order"])
            self._games_with_encounters = [self.group_display[g] for g in ids]
        return self._games_with_encounters

    def has_encounter_data(self, game: Game) -> bool:
        ids = [v.id for v in game.versions]
        sql = f"SELECT 1 FROM encounter WHERE version_id IN ({','.join('?' * len(ids))}) LIMIT 1"
        return bool(self.query(sql, ids))

    # Types ---------------------------------------------------------------------------

    def _load_types(self) -> None:
        self.types = {r["id"]: r for r in self.query(
            "SELECT id, name, display_name, generation_id FROM type"
        ) if r["id"] in BATTLE_TYPE_IDS}
        self._type_index = {}
        self._type_labels = {}
        for t in self.types.values():
            for text in (t["name"], t["display_name"]):
                self._type_index[key(text)] = t["id"]
                self._type_labels[key(text)] = t["display_name"]

    def type_name(self, type_id: int) -> str:
        return self.types[type_id]["display_name"]

    def resolve_type(self, text: str | None, game: Game | None = None) -> int:
        k = key(text or "")
        k = re.sub(r"type$", "", k) if k not in self._type_index else k
        type_id = self._type_index.get(k)
        if type_id is None:
            raise ToolError(
                "unknown_type",
                f"No type named '{text}'. Types: "
                + ", ".join(t["display_name"] for t in self.types.values()) + ".",
                did_you_mean=suggest(k, self._type_labels) if k else [],
            )
        if game is not None and self.types[type_id]["generation_id"] > game.generation:
            t = self.types[type_id]
            raise ToolError(
                "not_in_game",
                f"The {t['display_name']} type is not in {game.display_name}; it was added in "
                f"{self.generation_names[t['generation_id']]}.",
            )
        return type_id

    def type_chart(self, generation: int | None = None) -> dict[int, dict[int, float]]:
        """chart[attacking][defending] -> damage factor, over the types that exist in the generation."""
        if generation in self._chart_cache:
            return self._chart_cache[generation]
        type_ids = [t for t, row in self.types.items()
                    if generation is None or row["generation_id"] <= generation]
        current: dict[int, dict[int, float]] = defaultdict(dict)
        for r in self.query("SELECT attacking_type_id, defending_type_id, damage_factor FROM type_efficacy"):
            current[r[0]][r[1]] = r[2]
        past: dict[int, dict[int, dict[int, float]]] = defaultdict(lambda: defaultdict(dict))
        for r in self.query(
            "SELECT attacking_type_id, last_generation_id, defending_type_id, damage_factor "
            "FROM type_efficacy_past"
        ):
            past[r[0]][r[1]][r[2]] = r[3]

        chart = {}
        for attacker in type_ids:
            factors = current[attacker]
            if generation is not None:
                # The rows with the smallest last_generation_id >= generation are the
                # attacking type's whole chart for that generation.
                covering = [g for g in past.get(attacker, {}) if g >= generation]
                if covering:
                    factors = past[attacker][min(covering)]
            chart[attacker] = {d: factors.get(d, 1.0) for d in type_ids}
        self._chart_cache[generation] = chart
        return chart

    # Types, stats and abilities by generation ----------------------------------------

    def _load_types_and_stats(self) -> None:
        self._types_now: dict[int, list[int]] = defaultdict(list)
        for r in self.query("SELECT pokemon_id, type_id FROM pokemon_type ORDER BY pokemon_id, slot"):
            self._types_now[r[0]].append(r[1])
        self._types_past: dict[int, dict[int, list[int]]] = defaultdict(lambda: defaultdict(list))
        for r in self.query(
            "SELECT pokemon_id, last_generation_id, type_id FROM pokemon_past_type "
            "ORDER BY pokemon_id, last_generation_id, slot"
        ):
            self._types_past[r[0]][r[1]].append(r[2])

        stat_names = {r["id"]: r["name"] for r in self.query("SELECT id, name FROM stat")}
        self._stats_now: dict[int, dict[str, int]] = defaultdict(dict)
        for r in self.query("SELECT pokemon_id, stat_id, base_stat FROM pokemon_stat"):
            self._stats_now[r[0]][stat_names[r[1]]] = r[2]
        self._stats_past: dict[int, dict[str, list[tuple[int, int]]]] = defaultdict(lambda: defaultdict(list))
        for r in self.query("SELECT pokemon_id, last_generation_id, stat_id, base_stat FROM pokemon_past_stat"):
            self._stats_past[r[0]][stat_names[r[2]]].append((r[1], r[3]))

    def types_in(self, pokemon_id: int, generation: int | None = None) -> list[int]:
        """Type IDs in slot order. For a generation, the rows with the smallest
        last_generation_id >= generation in pokemon_past_type, else the current types."""
        past = self._types_past.get(pokemon_id)
        if generation is not None and past:
            covering = [g for g in past if g >= generation]
            if covering:
                return past[min(covering)]
        return self._types_now[pokemon_id]

    def stats_in(self, pokemon_id: int, generation: int | None = None) -> dict[str, int]:
        """Base stats by stat name. Each stat that changed comes from the past row with
        the smallest last_generation_id >= generation. Generation 1 gets one Special stat."""
        stats = dict(self._stats_now[pokemon_id])
        if generation is not None:
            for stat, rows in self._stats_past.get(pokemon_id, {}).items():
                covering = [(g, value) for g, value in rows if g >= generation]
                if covering:
                    stats[stat] = min(covering)[1]
        if generation == 1:
            stats.setdefault("special", stats.get("special-attack"))
            names = GEN1_STATS
        else:
            names = MAIN_STATS
        return {name: stats[name] for name in names if stats.get(name) is not None}

    def abilities_in(self, pokemon_id: int, generation: int | None = None) -> list[dict]:
        """Abilities in slot order (slot 3 is hidden). None before Generation III."""
        if generation is not None and generation < 3:
            return []
        slots = {r["slot"]: (r["ability_id"], r["is_hidden"]) for r in self.query(
            "SELECT slot, ability_id, is_hidden FROM pokemon_ability WHERE pokemon_id = ?",
            (pokemon_id,),
        )}
        if generation is not None:
            past: dict[int, list[tuple[int, int | None, int]]] = defaultdict(list)
            for r in self.query(
                "SELECT slot, last_generation_id, ability_id, is_hidden FROM pokemon_past_ability "
                "WHERE pokemon_id = ?",
                (pokemon_id,),
            ):
                past[r["slot"]].append((r["last_generation_id"], r["ability_id"], r["is_hidden"]))
            for slot, rows in past.items():
                covering = [row for row in rows if row[0] >= generation]
                if covering:
                    _, ability_id, is_hidden = min(covering, key=lambda row: row[0])
                    if ability_id is None:
                        slots.pop(slot, None)
                    else:
                        slots[slot] = (ability_id, is_hidden)
        result = []
        for slot in sorted(slots):
            ability_id, is_hidden = slots[slot]
            a = self.query(
                "SELECT name, display_name, short_effect FROM ability WHERE id = ?", (ability_id,)
            )[0]
            result.append({
                "name": a["display_name"] or humanize(a["name"]),
                "hidden": bool(is_hidden),
                "effect": a["short_effect"],
            })
        return result


@cache
def get_db() -> PokeDB:
    """The shared database, opened on first use."""
    return PokeDB()
