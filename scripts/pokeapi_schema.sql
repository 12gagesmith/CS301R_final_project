-- SQLite schema for the local PokéAPI copy, built by scripts/build_pokeapi_db.py.
--
-- Conventions:
--   name          PokéAPI's slug ('mr-mime', 'red-blue'). Unique per table.
--   display_name  English name ('Mr. Mime'). NULL when PokéAPI has none.
--   Booleans are INTEGER 0/1.
--   Game IDs are version-group names ('red-blue', 'yellow', 'sword-shield'),
--   as SPEC.md asks. A version ('red') maps to its group via version.version_group_id.
--
-- History ("past") tables follow PokéAPI's meaning:
--   last_generation_id          the LAST generation in which the old values applied
--                               (Clefairy: Normal through Gen 5, Fairy from Gen 6).
--   changed_in_version_group_id the game in which the value CHANGED; the row holds
--                               the values from before that game (Thunderbolt:
--                               95 power, changed in X/Y to 90).

-- Games -----------------------------------------------------------------------

CREATE TABLE generation (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL UNIQUE,            -- 'generation-i'
    display_name   TEXT,                            -- 'Generation I'
    main_region_id INTEGER REFERENCES region(id)
);

CREATE TABLE region (
    id                 INTEGER PRIMARY KEY,
    name               TEXT NOT NULL UNIQUE,        -- 'kanto'
    display_name       TEXT,
    main_generation_id INTEGER REFERENCES generation(id)
);

CREATE TABLE version_group (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,             -- 'red-blue': the game ID used across the app
    generation_id INTEGER NOT NULL REFERENCES generation(id),
    sort_order    INTEGER NOT NULL                  -- release order
);

CREATE TABLE version (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE,          -- 'red'
    display_name     TEXT,                          -- 'Red'
    version_group_id INTEGER NOT NULL REFERENCES version_group(id)
);

-- Types -----------------------------------------------------------------------

CREATE TABLE move_damage_class (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,              -- 'physical', 'special', 'status'
    display_name TEXT
);

CREATE TABLE type (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,           -- 'ghost'
    display_name    TEXT,
    generation_id   INTEGER NOT NULL REFERENCES generation(id),  -- introduced in
    damage_class_id INTEGER REFERENCES move_damage_class(id)     -- Gens 1-3: physical/special by type
);

-- Current type chart. Only non-neutral pairs are stored: a missing pair is 1x.
CREATE TABLE type_efficacy (
    attacking_type_id INTEGER NOT NULL REFERENCES type(id),
    defending_type_id INTEGER NOT NULL REFERENCES type(id),
    damage_factor     REAL NOT NULL,                -- 0, 0.5 or 2
    PRIMARY KEY (attacking_type_id, defending_type_id)
);

-- Older type charts, per attacking type. For an attacking type and generation G,
-- the rows with the smallest last_generation_id >= G are that type's full chart
-- for G (missing pairs are 1x). With no such rows, type_efficacy applies.
CREATE TABLE type_efficacy_past (
    attacking_type_id  INTEGER NOT NULL REFERENCES type(id),
    last_generation_id INTEGER NOT NULL REFERENCES generation(id),
    defending_type_id  INTEGER NOT NULL REFERENCES type(id),
    damage_factor      REAL NOT NULL,
    PRIMARY KEY (attacking_type_id, last_generation_id, defending_type_id)
);

-- Pokémon ---------------------------------------------------------------------

CREATE TABLE pokemon_species (
    id                      INTEGER PRIMARY KEY,    -- National Dex number
    name                    TEXT NOT NULL UNIQUE,
    display_name            TEXT,
    genus                   TEXT,                   -- 'Mouse Pokémon'
    generation_id           INTEGER NOT NULL REFERENCES generation(id),
    evolution_chain_id      INTEGER REFERENCES evolution_chain(id),
    evolves_from_species_id INTEGER REFERENCES pokemon_species(id),
    is_baby                 INTEGER NOT NULL,
    is_legendary            INTEGER NOT NULL,
    is_mythical             INTEGER NOT NULL,
    capture_rate            INTEGER,
    base_happiness          INTEGER,
    gender_rate             INTEGER,                -- chance of female in eighths; -1 = genderless
    hatch_counter           INTEGER,
    growth_rate             TEXT,                   -- slug, e.g. 'medium-slow'
    sort_order              INTEGER
);

-- One row per PokéAPI "pokemon": the default form of each species plus alternate
-- forms with their own stats/types (Megas, regional forms, Gigantamax, ...).
CREATE TABLE pokemon (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,           -- 'raichu-alola'
    display_name    TEXT,                           -- 'Alolan Raichu'
    species_id      INTEGER NOT NULL REFERENCES pokemon_species(id),
    is_default      INTEGER NOT NULL,               -- 1 for the species' main form
    height          INTEGER,                        -- decimetres
    weight          INTEGER,                        -- hectograms
    base_experience INTEGER,
    sort_order      INTEGER
);

-- Every form, including cosmetic ones that share a pokemon row (Vivillon patterns).
CREATE TABLE pokemon_form (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE,          -- 'vivillon-sun'
    display_name     TEXT,                          -- 'Sun Vivillon'
    form_name        TEXT,                          -- 'sun'; '' for the plain form
    pokemon_id       INTEGER NOT NULL REFERENCES pokemon(id),
    is_default       INTEGER NOT NULL,
    is_battle_only   INTEGER NOT NULL,
    is_mega          INTEGER NOT NULL,
    version_group_id INTEGER REFERENCES version_group(id),  -- introduced in
    sort_order       INTEGER
);

CREATE TABLE stat (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL UNIQUE,            -- 'hp', 'attack', ..., 'speed', 'special' (Gen 1)
    display_name   TEXT,
    is_battle_only INTEGER NOT NULL
);

CREATE TABLE pokemon_stat (
    pokemon_id INTEGER NOT NULL REFERENCES pokemon(id),
    stat_id    INTEGER NOT NULL REFERENCES stat(id),
    base_stat  INTEGER NOT NULL,
    effort     INTEGER NOT NULL,                    -- EV yield
    PRIMARY KEY (pokemon_id, stat_id)
);

-- Only the stats that changed are listed. For generation G, each stat comes from
-- the row with the smallest last_generation_id >= G that lists it, else from
-- pokemon_stat. (Pikachu in Gen 1: special 50 from the Gen 1 row, defense 30 from
-- the Gen 5 row.)
CREATE TABLE pokemon_past_stat (
    pokemon_id         INTEGER NOT NULL REFERENCES pokemon(id),
    last_generation_id INTEGER NOT NULL REFERENCES generation(id),
    stat_id            INTEGER NOT NULL REFERENCES stat(id),
    base_stat          INTEGER NOT NULL,
    effort             INTEGER NOT NULL,
    PRIMARY KEY (pokemon_id, last_generation_id, stat_id)
);

CREATE TABLE pokemon_type (
    pokemon_id INTEGER NOT NULL REFERENCES pokemon(id),
    slot       INTEGER NOT NULL,                    -- 1 = primary, 2 = secondary
    type_id    INTEGER NOT NULL REFERENCES type(id),
    PRIMARY KEY (pokemon_id, slot)
);

-- Each last_generation_id holds the full type list. For generation G, use the
-- rows with the smallest last_generation_id >= G, else pokemon_type.
CREATE TABLE pokemon_past_type (
    pokemon_id         INTEGER NOT NULL REFERENCES pokemon(id),
    last_generation_id INTEGER NOT NULL REFERENCES generation(id),
    slot               INTEGER NOT NULL,
    type_id            INTEGER NOT NULL REFERENCES type(id),
    PRIMARY KEY (pokemon_id, last_generation_id, slot)
);

CREATE TABLE ability (
    id             INTEGER PRIMARY KEY,
    name           TEXT NOT NULL UNIQUE,
    display_name   TEXT,
    generation_id  INTEGER NOT NULL REFERENCES generation(id),
    is_main_series INTEGER NOT NULL,
    short_effect   TEXT,
    effect         TEXT
);

CREATE TABLE pokemon_ability (
    pokemon_id INTEGER NOT NULL REFERENCES pokemon(id),
    slot       INTEGER NOT NULL,                    -- 3 = hidden ability slot
    ability_id INTEGER NOT NULL REFERENCES ability(id),
    is_hidden  INTEGER NOT NULL,
    PRIMARY KEY (pokemon_id, slot)
);

-- Only the slots that changed are listed; look up per slot as for pokemon_past_stat.
-- ability_id NULL means the slot was empty (e.g. no hidden ability before Gen 5).
CREATE TABLE pokemon_past_ability (
    pokemon_id         INTEGER NOT NULL REFERENCES pokemon(id),
    last_generation_id INTEGER NOT NULL REFERENCES generation(id),
    slot               INTEGER NOT NULL,
    ability_id         INTEGER REFERENCES ability(id),
    is_hidden          INTEGER NOT NULL,
    PRIMARY KEY (pokemon_id, last_generation_id, slot)
);

-- Moves -----------------------------------------------------------------------

CREATE TABLE move (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,
    display_name    TEXT,
    type_id         INTEGER REFERENCES type(id),
    damage_class_id INTEGER REFERENCES move_damage_class(id),
    power           INTEGER,
    accuracy        INTEGER,
    pp              INTEGER,
    priority        INTEGER,
    effect_chance   INTEGER,
    short_effect    TEXT,                           -- PokéAPI effect text ($effect_chance filled in)
    effect          TEXT,
    description     TEXT,                           -- newest English in-game description
    target          TEXT,                           -- slug, e.g. 'selected-pokemon'
    generation_id   INTEGER NOT NULL REFERENCES generation(id)
);

-- Values a move had before it changed. NULL = that value did not change.
CREATE TABLE move_past_value (
    move_id                     INTEGER NOT NULL REFERENCES move(id),
    changed_in_version_group_id INTEGER NOT NULL REFERENCES version_group(id),
    type_id                     INTEGER REFERENCES type(id),
    power                       INTEGER,
    accuracy                    INTEGER,
    pp                          INTEGER,
    effect_chance               INTEGER,
    effect                      TEXT,
    PRIMARY KEY (move_id, changed_in_version_group_id)
);

CREATE TABLE move_learn_method (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,              -- 'level-up', 'machine', 'egg', 'tutor', ...
    display_name TEXT
);

-- How each Pokémon learns each move in each game.
CREATE TABLE pokemon_move (
    pokemon_id        INTEGER NOT NULL REFERENCES pokemon(id),
    move_id           INTEGER NOT NULL REFERENCES move(id),
    version_group_id  INTEGER NOT NULL REFERENCES version_group(id),
    learn_method_id   INTEGER NOT NULL REFERENCES move_learn_method(id),
    level_learned_at  INTEGER NOT NULL,             -- 0 unless learned by level
    sort_order        INTEGER,
    enhancement_level INTEGER                       -- Legends: Arceus and Z-A only
);

-- Evolution -------------------------------------------------------------------

CREATE TABLE evolution_chain (
    id INTEGER PRIMARY KEY
);

CREATE TABLE evolution_trigger (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,              -- 'level-up', 'use-item', 'trade', ...
    display_name TEXT
);

-- Only the items named in evolution methods (evolution stones, held items).
CREATE TABLE item (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,
    display_name TEXT
);

-- One row per way of evolving, tagged with the game PokéAPI lists it under.
-- A species pair can have several rows (different games or different methods).
-- Columns are NULL (or 0 for flags) when the condition does not apply.
CREATE TABLE evolution (
    id                      INTEGER PRIMARY KEY,
    evolution_chain_id      INTEGER NOT NULL REFERENCES evolution_chain(id),
    from_species_id         INTEGER NOT NULL REFERENCES pokemon_species(id),
    to_species_id           INTEGER NOT NULL REFERENCES pokemon_species(id),
    version_group_id        INTEGER REFERENCES version_group(id),
    is_default              INTEGER NOT NULL,
    trigger_id              INTEGER REFERENCES evolution_trigger(id),
    min_level               INTEGER,
    min_happiness           INTEGER,
    min_beauty              INTEGER,
    min_affection           INTEGER,
    time_of_day             TEXT,                   -- 'day', 'night', 'dusk', ...
    gender                  INTEGER,                -- 1 = female, 2 = male
    item_id                 INTEGER REFERENCES item(id),          -- item used on it
    held_item_id            INTEGER REFERENCES item(id),          -- item it holds
    known_move_id           INTEGER REFERENCES move(id),
    known_move_type_id      INTEGER REFERENCES type(id),
    used_move_id            INTEGER REFERENCES move(id),
    min_move_count          INTEGER,                -- times used_move must be used
    location_id             INTEGER REFERENCES location(id),
    region_id               INTEGER REFERENCES region(id),
    party_species_id        INTEGER REFERENCES pokemon_species(id),
    party_type_id           INTEGER REFERENCES type(id),
    trade_species_id        INTEGER REFERENCES pokemon_species(id),
    relative_physical_stats INTEGER,                -- 1: Atk > Def, 0: equal, -1: Atk < Def
    min_steps               INTEGER,
    min_damage_taken        INTEGER,
    needs_overworld_rain    INTEGER NOT NULL,
    needs_multiplayer       INTEGER NOT NULL,
    turn_upside_down        INTEGER NOT NULL,
    near_special_rock       INTEGER NOT NULL,
    required_form_id        INTEGER REFERENCES pokemon_form(id),  -- form that must evolve
    evolved_form_id         INTEGER REFERENCES pokemon_form(id),  -- form it becomes
    condition_expression    TEXT,                   -- PokéAPI's raw expression (Alcremie spins, ...)
    condition_chance        INTEGER                 -- percent chance attached to the expression
);

CREATE TABLE evolution_allowed_nature (
    evolution_id INTEGER NOT NULL REFERENCES evolution(id),
    nature       TEXT NOT NULL,                     -- slug, e.g. 'hardy'
    PRIMARY KEY (evolution_id, nature)
);

-- Encounters ------------------------------------------------------------------

CREATE TABLE location (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,              -- 'viridian-forest'
    display_name TEXT,
    region_id    INTEGER REFERENCES region(id)
);

-- display_name is PokéAPI's English name. When it has none, it is built from
-- the location's name plus the rest of the slug ('Route 3 (north)').
CREATE TABLE location_area (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,              -- 'viridian-forest-area'
    display_name TEXT,
    location_id  INTEGER NOT NULL REFERENCES location(id)
);

CREATE TABLE encounter_method (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,              -- 'walk', 'surf', 'gift', 'old-rod', ...
    display_name TEXT,
    sort_order   INTEGER
);

CREATE TABLE encounter_condition (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,              -- 'time', 'swarm', 'season', ...
    display_name TEXT
);

CREATE TABLE encounter_condition_value (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,              -- 'time-day'
    display_name TEXT,
    condition_id INTEGER NOT NULL REFERENCES encounter_condition(id)
);

-- One row per encounter slot. Slots with the same Pokémon, place, game and
-- method add up: sum(chance) is the overall rate.
CREATE TABLE encounter (
    id               INTEGER PRIMARY KEY,
    pokemon_id       INTEGER NOT NULL REFERENCES pokemon(id),
    version_id       INTEGER NOT NULL REFERENCES version(id),
    location_area_id INTEGER NOT NULL REFERENCES location_area(id),
    method_id        INTEGER NOT NULL REFERENCES encounter_method(id),
    min_level        INTEGER,
    max_level        INTEGER,
    chance           INTEGER,                       -- percent
    min_perfect_ivs  INTEGER,                       -- set only for some newer games
    always_shiny     INTEGER,
    never_shiny      INTEGER,
    is_alpha         INTEGER
);

-- Conditions an encounter needs (time of day, season, swarm, ...); all must hold.
CREATE TABLE encounter_condition_link (
    encounter_id       INTEGER NOT NULL REFERENCES encounter(id),
    condition_value_id INTEGER NOT NULL REFERENCES encounter_condition_value(id),
    PRIMARY KEY (encounter_id, condition_value_id)
);

-- Build metadata ----------------------------------------------------------------

CREATE TABLE build_info (
    key   TEXT PRIMARY KEY,                         -- 'built_at', 'downloaded_at'
    value TEXT NOT NULL
);

-- Indexes for the tools' lookups --------------------------------------------------

CREATE INDEX pokemon_species_idx        ON pokemon (species_id);
CREATE INDEX pokemon_form_pokemon_idx   ON pokemon_form (pokemon_id);
CREATE INDEX pokemon_type_type_idx      ON pokemon_type (type_id);
CREATE INDEX pokemon_stat_stat_idx      ON pokemon_stat (stat_id, base_stat);
CREATE INDEX pokemon_move_pokemon_idx   ON pokemon_move (pokemon_id, version_group_id);
CREATE INDEX pokemon_move_move_idx      ON pokemon_move (move_id);
CREATE INDEX species_chain_idx          ON pokemon_species (evolution_chain_id);
CREATE INDEX evolution_chain_idx        ON evolution (evolution_chain_id);
CREATE INDEX evolution_from_idx         ON evolution (from_species_id);
CREATE INDEX evolution_to_idx           ON evolution (to_species_id);
CREATE INDEX encounter_pokemon_idx      ON encounter (pokemon_id, version_id);
CREATE INDEX encounter_area_idx         ON encounter (location_area_id);
CREATE INDEX location_area_location_idx ON location_area (location_id);
