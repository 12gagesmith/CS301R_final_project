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
