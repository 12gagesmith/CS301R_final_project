# CS301R_final_project

A Pokémon guide agent for CS301R. See [SPEC.md](SPEC.md) for the design.

## Setup

Requires Python 3.13.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## PokéAPI data

The tools read Pokémon data from a local copy and never call PokéAPI live.
Download it once:

```bash
.venv/bin/python scripts/download_pokeapi.py
```

This saves every raw API response to `data/pokeapi/raw/` (gitignored). It makes
about 10,500 requests, 5 at a time by default (`--concurrency` changes that).
If it is interrupted or some requests fail, run it again: files already
downloaded are skipped. To re-download everything, delete `data/pokeapi/raw/`.

Then build the SQLite database from that cache:

```bash
.venv/bin/python scripts/build_pokeapi_db.py
```

This writes `data/pokeapi/pokeapi.sqlite` (about 40 MB, gitignored) in a few
seconds, rebuilding it from scratch each time. Only English names and text are
kept. The tables are described in
[scripts/pokeapi_schema.sql](scripts/pokeapi_schema.sql).

Check the database and the lookup tools against known facts and the SPEC.md
sample questions:

```bash
.venv/bin/python -m pytest tests/
```

## Lookup tools

[pokeguide/tools.py](pokeguide/tools.py) has the five PokéAPI lookup tools the
chat model calls: `get_pokemon`, `filter_pokemon`, `get_type_matchups`,
`get_evolution` and `get_encounters`. They read the database built above and
return JSON-ready dicts. A failed lookup, such as an unknown Pokémon or a game
with no encounter data, returns `{"error": ..., "message": ...}` instead of
raising. `TOOL_SCHEMAS` holds their OpenAI definitions (Responses API, strict
mode), and `TOOL_FUNCTIONS` maps each tool name to its function. See
"Lookup tool design" in [SPEC.md](SPEC.md) for how each one behaves.

```bash
.venv/bin/python -c "from pokeguide import get_encounters; print(get_encounters('Pikachu', 'red'))"
```
