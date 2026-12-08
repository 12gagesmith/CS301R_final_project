# CS301R_final_project

A Pokémon guide agent for CS301R. See [SPEC.md](SPEC.md) for the design.

The walkthrough text in `data/bulbapedia/` is adapted from
[Bulbapedia](https://bulbapedia.bulbagarden.net) and licensed under
[CC BY-NC-SA 2.5](https://creativecommons.org/licenses/by-nc-sa/2.5/), not
under the terms of the code. See [data/bulbapedia/NOTICE](data/bulbapedia/NOTICE)
for the source pages and what was changed.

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
chat model calls, plus `search_guide` (see [Walkthrough text](#walkthrough-text)): `get_pokemon`, `filter_pokemon`, `get_type_matchups`,
`get_evolution` and `get_encounters`. They read the database built above and
return JSON-ready dicts. A failed lookup, such as an unknown Pokémon or a game
with no encounter data, returns `{"error": ..., "message": ...}` instead of
raising. `TOOL_SCHEMAS` holds their OpenAI definitions (Responses API, strict
mode), and `TOOL_FUNCTIONS` maps each tool name to its function. See
"Lookup tool design" in [SPEC.md](SPEC.md) for how each one behaves.

```bash
.venv/bin/python -c "from pokeguide import get_encounters; print(get_encounters('Pikachu', 'red'))"
```

## Walkthrough text

`search_guide` searches Bulbapedia's Red/Blue, Yellow, Gold/Silver and Crystal
walkthroughs (CC BY-NC-SA 2.5). Bulbapedia blocks scripted downloads, so the 96
pages were exported by hand through Special:Export, one file for Gen 1 and one
for Gen 2, and committed in `data/bulbapedia/raw/`. "Walkthrough collection" and
"Gen 2 walkthroughs" in [SPEC.md](SPEC.md) list the pages and the export settings.

Split the export into chunks for search:

```bash
.venv/bin/python scripts/build_walkthrough_chunks.py
```

This writes `data/bulbapedia/chunks.jsonl`, one chunk per walkthrough section,
and `data/bulbapedia/NOTICE`, which credits Bulbapedia and lists the source
pages. Both are committed. It also lists any templates it had no rule for.
Rerun it after changing the export or the script. "Walkthrough parsing and chunking" in
[SPEC.md](SPEC.md) has the rules.

Then embed the chunks for search. This needs the OpenAI API key from `.env`
(see [Chat](#chat)) and costs well under a cent:

```bash
.venv/bin/python scripts/build_walkthrough_embeddings.py
```

This writes `data/bulbapedia/walkthroughs.sqlite` (about 8 MB, gitignored): each
chunk with its `text-embedding-3-small` embedding, plus an FTS5 keyword index of
the same text. Rerun it after rebuilding the chunks. Until it's built,
`search_guide` returns a `no_guide_data` error and the other tools work as usual.

`search_guide(query, game)` in [pokeguide/tools.py](pokeguide/tools.py) ranks the
game's sections two ways, by embedding similarity to the query and by keyword
matches, and merges the rankings. It returns the top 5, each with its similarity
score, the query words found in it, its Bulbapedia link and its text. The store
and the search are in [pokeguide/guide.py](pokeguide/guide.py). See
"`search_guide` design", "Walkthrough embeddings" and "Keyword search" in
[SPEC.md](SPEC.md).

Compare embeddings-only and hybrid search on the 28 hand-written cases in
[scripts/search_cases.json](scripts/search_cases.json). It prints where each
case's right section ranks with each method. A case marked `known_miss` is one
hybrid search is known not to find, with the reason:

```bash
.venv/bin/python scripts/compare_search.py
```

### Adding a game

1. On Bulbapedia's Special:Export page, export the walkthrough's main page and
   every `/Part N` page, with "Include only the current revision" and "Save as
   file" ticked and "Include templates" off. Save the file in
   `data/bulbapedia/raw/` next to the others.
2. Add the main page and its PokéAPI game ID to `WALKTHROUGHS` in
   [scripts/build_walkthrough_chunks.py](scripts/build_walkthrough_chunks.py),
   and its version letters (the flags its item lists use) to `GAME_VERSIONS`.
3. Run the chunk build. Give each template it lists as having no rule a rule
   in `Renderer.template`, or add it to `SKIP_TEMPLATES` if it carries no text.
   Rerun until the list is empty.
4. Rebuild the embeddings, then add search cases for the new game.

`search_guide` picks up the new game from the store, with no other code change.

## Chat

The chat uses the OpenAI Responses API. Copy `.env.example` to `.env` and add
your OpenAI API key (`.env` is gitignored). It defaults to `gpt-6-luna` with
reasoning effort `low`. `OPENAI_MODEL` and `OPENAI_REASONING_EFFORT` in `.env`,
or `--model` and `--reasoning`, change that.

Chat in the terminal. Each tool the model calls prints as one line before the
answer. Type `quit`, or press Ctrl-D, to leave.

```bash
.venv/bin/python -m pokeguide
```

Run the SPEC.md sample questions and save the conversations to
`runs/<timestamp>/`. `transcripts.md` is for reading, and `transcripts.json`
also holds every tool result. `--only 6 7` runs some of them.

```bash
.venv/bin/python scripts/run_sample_questions.py
```

The loop is in [pokeguide/agent.py](pokeguide/agent.py) and the system prompt is
in [pokeguide/system_prompt.md](pokeguide/system_prompt.md). See "Chat loop" in
[SPEC.md](SPEC.md) for the design.

## Web chat

Chat in the browser instead. This starts a Gradio page on your machine only, at
http://localhost:7860, and opens it in a new tab. It takes the same `--model`
and `--reasoning` flags as the terminal chat. Press Ctrl-C to stop it.

```bash
.venv/bin/python -m pokeguide.web
```

The page shows the questions and answers. To also see the tool calls, start it
with `--show-tools`: each tool the model calls then shows above the answer as a
box as soon as the model calls it, and opening a box shows the JSON the tool
returned. The example questions in the empty chat start with three walkthrough
questions, then one for each lookup tool. New chat, or the chat's own Clear
button, starts over and forgets the game. Chats aren't saved, and refreshing the
page also starts a new one.

The page is in [pokeguide/web.py](pokeguide/web.py). See "Web UI" in
[SPEC.md](SPEC.md) for the design.
