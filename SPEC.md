# Pokémon Guide Agent — Spec

**Status:** In progress. Built: the PokéAPI download, the SQLite database, the five PokéAPI lookup tools in `pokeguide/`, and the OpenAI chat loop with a terminal chat and a sample-question runner (see [Chat loop](#chat-loop)). The walkthrough pages are exported to `data/bulbapedia/raw/` (see [Walkthrough collection](#walkthrough-collection-decided-2026-12-04)) and split into chunks in `data/bulbapedia/chunks.jsonl` (see [Walkthrough parsing and chunking](#walkthrough-parsing-and-chunking-decided-2026-12-04)). `search_guide` searches embeddings of those chunks (see [search_guide design](#search_guide-design-decided-2026-12-04)). It combines that with keyword search (see [Keyword search](#keyword-search-decided-2026-12-06)). A Gradio web chat runs on the same chat loop (see [Web UI](#web-ui)).
**Context:** CS301R (agent engineering) final project. The rubric asks the project to focus on at least one of four concepts: structured output, tool calling, LLM-as-judge, or embeddings.

## Summary

A chat app where users ask Pokémon guide questions, such as "How do I evolve Eevee into Espeon?" or "Where can I catch Pikachu in Red?" An LLM (OpenAI API) answers by calling tools. Lookup tools backed by PokéAPI handle exact facts, and an embedding search over walkthrough text handles open-ended strategy questions.

## Course concepts

| Role | Concept | How the project uses it |
|---|---|---|
| Primary focus | Tool calling | The model decides which tool to call, fills in its arguments (including the game), asks the user when the game is missing, and chains calls for multi-step questions. |
| Secondary | Embeddings | `search_guide` runs a semantic search over walkthrough text, limited to the game the user is asking about. |
| Stretch goal | LLM-as-judge | A judge checks whether each answer is supported by what the tools returned (see [Evaluation](#evaluation)). |

Suggested framing: *a Pokémon guide agent that uses tool calling to choose between exact data lookups and embedding-based search of walkthroughs.*

Most of the effort should go into showing tool calling working well. The embedding search needs to be solid, not elaborate.

### Why tool calling instead of a fixed RAG pipeline

The original idea was to run a RAG query on every question and then send the results to the LLM. That is an embeddings project, because the code always retrieves and the model never decides anything. Tool calling is a better fit here for these reasons:

- **Some questions aren't semantic search problems.** "What's the fastest Water type?" requires filtering and sorting every Pokémon. Retrieving a few chunks about Water types would leave the LLM guessing.
- **Exact facts need exact lookups.** A chunk about Pikachu in Red and one about Pikachu in Yellow have almost the same embedding, so search can return the wrong game. A tool that takes the Pokémon and game as inputs avoids this.
- **Follow-ups break a fixed pipeline.** "What about its evolutions?" has no Pokémon name in it. The model can write its own tool query from the chat history (for example, "Charmander evolutions").
- **Some questions take several steps.** "What's a good counter to Gengar?" means looking up its types, checking matchups, then finding candidates.

## How a request flows

1. The user sends a message. The chat history goes along with it.
2. The LLM receives the conversation and the tool definitions.
3. The LLM either calls one or more tools or asks a clarifying question (for example, "Which game are you playing?").
4. The app runs the tool calls and returns the results to the LLM. This repeats until the LLM has what it needs.
5. The LLM writes the final answer from the tool results. If no tool has data for the question, it says so instead of guessing.

## Tools

| Tool | Data | Example question |
|---|---|---|
| `get_pokemon(name, game)` | PokéAPI | "What are Gengar's base stats?" |
| `filter_pokemon(type, sort_by, ...)` | PokéAPI | "What's the fastest Water type?" |
| `get_type_matchups(types, game)` | PokéAPI | "What's strong against Ghost?" |
| `get_evolution(pokemon)` | PokéAPI | "How do I evolve Eevee into Espeon?" |
| `get_encounters(pokemon, game)` | PokéAPI | "Where can I catch Pikachu in Red?" |
| `search_guide(query, game)` | Embeddings over walkthrough text | "How do I beat Misty?" |

Behavior requirements:

- **The game is a key input.** `get_encounters` and `search_guide` take `game`, and `search_guide` only searches text for that game. If the user doesn't name a game, the model asks, then remembers the answer for the rest of the chat.
- **Say how you get the Pokémon.** In Yellow, PokéAPI lists Pikachu in Pallet Town at 100%, which is the starter rather than a wild catch. `get_encounters` should return the encounter method so the answer can say so (check that PokéAPI provides it).
- **Decline when data is missing.** For games with no encounter data (see below), the app says it doesn't have that information.

### Lookup tool design (decided 2026-12-02)

The five PokéAPI tools are in `pokeguide/tools.py` and read the local SQLite database.

- **Results and errors.** Each tool returns a JSON-ready dict. A failed lookup returns `{"error", "message", "did_you_mean"}` instead of raising. Error codes: `not_found`, `unknown_game`, `unknown_type`, `not_in_game`, `no_encounter_data`, `invalid_argument`. Name suggestions are offered only above 0.8 similarity, so typos get one ("Gengr" → Gengar) but "Pikablu" (#16) gets none.
- **Game input.** A game can be a version group (`red-blue`), a version (`red`) or a display name ("Red", "Pokémon Red Version"). A Pokémon counts as in a game if it has move data there; otherwise the tools return `not_in_game`.
- **Older games.** `get_pokemon`, `filter_pokemon` and `get_type_matchups` take an optional `game` and use that generation's types, stats, abilities and type chart (Clefairy is Normal in Red; Ghost does nothing to Psychic in Gen 1; Gen 1 has one Special stat).
- **`get_pokemon`** returns types, base stats with total, abilities (hidden one marked), genus, height, weight, generation, legendary/mythical status, capture rate and the other forms. Moves are left out.
- **`filter_pokemon(type, sort_by, second_type, ascending, limit, game, include_forms)`.** Type is optional. It returns the top 10 by default, plus anything tied with the last one. Alternate forms are included only with `include_forms`, and Gigantamax and Totem forms are always skipped.
- **`get_type_matchups(types, game)`** takes one or two types. It returns each type's attacking matchups and the combined defensive multipliers (4x down to 0x).
- **`get_evolution(pokemon)`** has no game input. It returns the whole family, and each method is labeled with the game PokéAPI lists it under. A method lists only the conditions that apply, plus a one-line summary.
- **`get_encounters(pokemon, game)`** groups slots by place, method and conditions, with level range, combined chance and the versions each applies to (Ekans in `red-blue` is Red only). A species name includes its regional forms, labeled. A base game includes its DLC, labeled. When there are no encounters (Charizard in Red), it adds the pre-evolutions' encounters. When the game has no encounter data at all (Scarlet, #12), it returns `no_encounter_data`. PokéAPI lists starters as ordinary gifts, so a hand-written list of each version's starters (`STARTERS` in `tools.py`, decided 2026-12-03) relabels those gifts "Starter (received at the start of the game)" (#7). Gifts of the same species in other games, such as Bulbasaur in Cerulean City in Yellow, stay gifts.
- **OpenAI definitions.** `TOOL_SCHEMAS` uses the Responses API format with strict mode, so optional parameters are required but nullable. `TOOL_FUNCTIONS` maps each tool name to its function.

### `search_guide` design (decided 2026-12-04)

Built 2026-12-04: `search_guide` in `pokeguide/tools.py`, with the system prompt rules below. How it searches is in [Walkthrough embeddings](#walkthrough-embeddings-decided-2026-12-04).

- **Inputs:** `query` and `game`, both required strings.
  - The model writes the query as a short phrase naming the people, places and items to look for: "Misty Cerulean Gym" for "How do I beat Misty?". In a follow-up it fills in names from earlier in the chat, and it can make several calls when a question covers several places.
  - `game` takes the same text as the other tools, a game ID or a version, so "red" searches `red-blue`. As with `get_encounters`, the model asks for the game first if the user hasn't named one.
- **Errors**, in the same `{"error", "message"}` form as the lookup tools:
  - `no_walkthrough`: a real game with no walkthrough, such as Sword (#15). It lists `games_with_walkthroughs`, taken from the store, so the list grows as games are added.
  - `unknown_game`: a misspelled or made-up game, with `did_you_mean`.
  - `no_guide_data`: `walkthroughs.sqlite` hasn't been built. The message names `scripts/build_walkthrough_embeddings.py`. The chat still starts, and the lookup tools still work.
- **Output:** the game's display name, the query, and the top 5 results. Each result has the chunk ID, the score (3 decimal places), the URL of its Bulbapedia Part page, and the chunk text, which starts with its heading line. The query is embedded with the model named in the store. Keyword search adds `keywords_matched` to each result (see [Keyword search](#keyword-search-decided-2026-12-06)).
- **System prompt:** the line saying there's no walkthrough information is replaced.
  - Strategy and walkthrough questions use `search_guide`.
  - Answers come only from tool results. If the results don't cover the question, the model may search again with another phrase, and otherwise says the walkthrough doesn't cover it.
  - The walkthrough comes first. When the answer needs a fact the text doesn't give, such as where to catch a Pokémon it suggests or a type matchup, the model calls a lookup tool.
  - An answer that uses the walkthrough ends with a short plain-text source line naming the walkthrough and part, with the page link.
- **Tests:** most use a small store with fake vectors, so pytest stays offline and free: game handling, errors, ranking and result fields. One test checks #10 and #11 against the real store (the Cerulean Gym and Rock Tunnel chunks in the top 5, plus Yellow's Cerulean Gym) and is skipped when the store or the API key is missing.
- **Sample questions #10 and #11** (decided 2026-12-04) don't name a game, so each gets a second turn, "Red", like #13. They test the ask-first rule and then the search. Searching every game when none is named was considered and set aside: Misty and Rock Tunnel are in both walkthroughs, and later in several more games, with different details (Misty's Starmie knows Harden only in Yellow).
- **First run (2026-12-04):** #10, #11 and #15 behave as expected. #10 and #11 ask for the game, then call `search_guide` once and answer from the Cerulean Gym and Rock Tunnel sections with a source line. #15 gets `no_walkthrough` and says only Red/Blue and Yellow are covered. The top result for "How do I beat Misty?" scores 0.537, against 0.52 for the next (Saffron Gym), so the scores sit close together.
- **Rerun with keyword search (2026-12-06):** #11 and #15 behave as before. In #10 the model skipped asking for the game and searched Red/Blue straight away. Asking "How do I beat Misty?" 6 more times gave 1 skip with the new tool description and 1 with the old one, so keyword search didn't cause it: the ask-first rule holds most of the time, not every time.

## Chat loop

_Status: approved and built · 2026-12-03. The code follows the chat loop in the hw1f homework (`chat_tools.py`)._

### Goal

A terminal chat that answers Pokémon questions by letting the OpenAI model call the five lookup tools. Also a script that runs the sample questions, so the answers can be checked after each prompt change. A web UI comes later and calls the same loop.

### Must have

- **The loop** (`pokeguide/agent.py`). It sends the conversation and `TOOL_SCHEMAS` to the Responses API and runs every tool the model calls. When the model calls several at once, they all run, in order. The loop sends the results back and repeats until the model answers in text.
- **The app keeps the history.** The history is the list of Responses API input items: user messages, the model's output items (tool calls included) and the tool results. All of it is sent on every request, with no `previous_response_id`.
- **System prompt rules** (in `pokeguide/system_prompt.md`):
  - Look up Pokémon facts with the tools. Never answer them from memory.
  - When a question depends on the game, such as where to catch something, and the user hasn't named one, ask which game. Reuse that game for the rest of the chat until the user names another (#8, #13). The model does this from the history, so the app doesn't track the game separately.
  - Once the user has named a game, pass it to the tools that take an optional `game`.
  - Say how a Pokémon is obtained, such as starter, gift or wild, using the encounter method (#7).
  - When a tool returns an error, say so plainly, and offer any `did_you_mean` names (#12, #16).
  - Strategy questions, such as how to beat a gym leader, aren't covered until `search_guide` exists. Say so instead of answering from memory (#10, #11, #15). (Done 2026-12-04: `search_guide` now covers them; see [search_guide design](#search_guide-design-decided-2026-12-04).)
  - Keep answers short, in plain text that reads well in a terminal.
- **Terminal chat** (`python -m pokeguide`). It shows a `> ` prompt. Each tool call prints as one plain line before the answer, such as `→ get_pokemon(name="Gengar")`, with null arguments left out. One small function does that printing, so it's easy to remove. Ctrl-D, Ctrl-C, `quit` or `exit` ends the chat.
- **Model.** The default is `gpt-6-luna` (ID checked against OpenAI's model docs) with reasoning effort `low` (hw1f used `none`). Both defaults are set in `pokeguide/agent.py`. `OPENAI_MODEL` and `OPENAI_REASONING_EFFORT` lines in `.env` override them, and the chat's and the runner's `--model` and `--reasoning` flags override those.
- **API key.** `OPENAI_API_KEY` goes in a `.env` file at the project root, loaded with `python-dotenv`. `.env` is added to `.gitignore`, and `.env.example` shows the format. If the key is missing, the app prints one line saying so and exits.
- **Sample-question runner** (`scripts/run_sample_questions.py`). It runs the 16 sample questions against the real API, each in a fresh conversation.
  - #9 and #13 run as scripted multi-turn conversations. #9 starts with a Charmander question, and #13 goes "Where can I catch Pikachu?" → "Red" → "What about Bulbasaur?"
  - The questions and their expected behavior live in `scripts/sample_questions.json`, so the judge can reuse them later.
  - Each run is saved to `runs/<timestamp>/`, which is gitignored. `transcripts.json` holds the full history and token counts, for the judge later, and `transcripts.md` is for reading.
  - `--only 6 7` runs a subset. There's no automatic grading.
- **Unit tests** (`tests/test_agent.py`). They use a fake OpenAI client, so they make no API calls and cost nothing. They cover:
  - a tool call being run and its result sent back
  - several calls in one round
  - a text answer ending the loop
  - the round limit
  - a crashing tool and an unknown tool name coming back as error results

### Failure handling (my defaults, easy to change)

- **Round limit:** at most 8 rounds of tool calls per user message. After that, the chat says it couldn't finish, and the conversation continues.
- **A tool that crashes:** this means a tool that raises instead of returning its usual error dict, gets bad arguments, or has an unknown name. The model gets `{"error": "tool_failed", "message": ...}` and can tell the user, so the chat doesn't crash.
- **An OpenAI error:** for a network problem, a rate limit or a bad key, the terminal prints a short message and you can try again. The failed question isn't added to the history. The runner records the error and moves on to the next question.

### Not now

- A web chat UI.
- `search_guide` and the walkthrough data.
- Automatic grading (LLM-as-judge).
- Showing answers word by word as they arrive.
- Saving terminal chats between sessions, or flags to hide or expand the tool-call lines.

### Done when

- `python -m pokeguide` answers "What are Gengar's base stats?" with a `→ get_pokemon(...)` line and the correct stats.
- "Where can I catch Pikachu?" gets a question back asking which game. After "Red", "What about Bulbasaur?" uses Red without asking again.
- `pytest` passes, including the new loop tests, with no API key set.
- The runner finishes all 16 questions and writes `transcripts.json` and `transcripts.md`. I check each answer against the [Evaluation](#evaluation) table and list which ones match.

## Web UI

_Status: approved and built · 2026-12-06_

### Goal

A very simple local web page for chatting with the guide, for testing and the class demo. It uses the same chat loop as the terminal chat and shows the questions and answers. With `--show-tools` it also shows each tool call as it happens, to show the tool calling in a demo.

### Must have

- **Gradio page** in `pokeguide/web.py`, started with `python -m pokeguide.web`. It runs on localhost only, at Gradio's default port 7860, and opens a browser tab. It takes the terminal chat's `--model` and `--reasoning` flags, with the same `.env` fallbacks. If the API key is missing, it prints the terminal chat's one-line message and exits without starting the server.
- **Layout:** Gradio's default theme. The page has:
  - a "Pokémon Guide" title;
  - one line saying what it can answer: stats, types, matchups, evolutions, where to catch Pokémon, and strategy from the Red/Blue, Yellow, Gold/Silver and Crystal walkthroughs;
  - the model and reasoning effort in use;
  - the chat, a message box and a New chat button. Each message has a copy button. The chat's toolbar has only Gradio's Clear button: its share and copy-all buttons are off (decided 2026-12-07);
  - a message box that stands out as the place to start (decided 2026-12-08):
    - it has an orange outline in the theme's accent color, with a soft glow that gets stronger while you type. Gradio drops the box's border when it has a send button;
    - its placeholder reads "Ask about a Pokémon, a type, or how to get past part of a game…". In dark mode it's a little brighter than Gradio's (#71717a, now about #96969e). Light mode keeps Gradio's;
    - New chat is only as wide as its label, on the right, so it doesn't compete with the box. Its size is between Gradio's medium and large buttons (bold 15px text);
  - a footer line crediting the walkthrough text to Bulbapedia under CC BY-NC-SA 2.5, with links to both.
- **Tool calls:** hidden by default, so the page shows only the questions and answers (decided 2026-12-07). The history keeps them either way. `python -m pokeguide.web --show-tools` shows them:
  - Each call shows above the answer as a collapsed box. Its title matches the terminal line, such as `get_pokemon(name="Gengar")`, with null arguments left out.
  - A box appears as soon as the model makes the call, with a spinner while the tool runs.
  - Opening a box shows the tool's full result as indented JSON, exactly what the model got, error results included.
- **Result hook:** `run_turn` in `agent.py` gets an optional `on_tool_result(name, arguments, result)` callback, called after each tool runs. The terminal chat and the runner don't pass it, so they behave as before.
- **Answer:** appears all at once when the model finishes, with no word-by-word streaming. Until then, Gradio shows "•••" and a "processing" timer. It uses the same system prompt as the terminal: plain text with "-" lists. The Bulbapedia source URL in walkthrough answers is a clickable link.
- **Conversation:** each browser tab has its own chat in memory. It holds the full Responses API history, tool calls included, so follow-ups and the remembered game work as they do in the terminal. New chat clears it, including the remembered game. Refreshing the page or restarting the server also starts a new chat. Nothing is saved to disk.
- **Example questions:** eight buttons in the empty chat, in 2 rows of 4 under an "Example questions:" label, a little bigger than the buttons' text (label added 2026-12-06). Gradio fits as many to a row as the window allows, so a little CSS keeps it at 4.
  - Three `search_guide` questions come first, to give the walkthrough search more emphasis (decided 2026-12-07). Each asks a different kind of question in a different walkthrough. Each names its game, so it searches without asking first.
    - How do I beat Misty in Blue? (a gym battle)
    - How do I get HM01 Cut in Yellow? (a key item)
    - How do I get past the tree blocking Route 36 in Gold? (an obstacle, the Sudowoodo)
  - One question for each lookup tool follows.
    - What are Gengar's base stats? (`get_pokemon`)
    - What's the fastest Water type? (`filter_pokemon`)
    - What's strong against Psychic type? (`get_type_matchups`)
    - How do I evolve Eevee into Espeon? (`get_evolution`)
    - Where can I catch Pikachu in Red? (`get_encounters`)
- **Errors:** an OpenAI error (network, rate limit, bad key) shows as the reply "Couldn't reach OpenAI (…). Try again." The failed question isn't added to the model's history, so you can ask it again. Tool errors and the round-limit message show the same way they do in the terminal.
- **Dependency:** `gradio`, pinned to an exact version in `requirements.txt` like the others.
- **Tests** run offline with the fake OpenAI client:
  - in `tests/test_agent.py`, the new `on_tool_result` hook;
  - in a new `tests/test_web.py`: tool calls and results becoming boxes, the answer message, history carried into the next question, New chat clearing it, and an OpenAI error leaving the history unchanged.
- **Docs:** a "Web chat" section in the README, and this spec's status line and open decisions updated.

### Not now

- Hosting, share links and logins.
- Streaming the answer word by word.
- Retry or undo buttons, and timing or token counts.
- Saving chats, or keeping them across a refresh.
- Choosing the model or reasoning effort in the page.
- A separate Markdown prompt for the page, and a Pokémon color theme.

### Decisions

All yours (2026-12-06) unless marked:

- **Audience:** just you, locally.
- **Framework:** Gradio.
- **Tool calls:** collapsible boxes with the full JSON result, shown live through a new result hook in `agent.py`. Changed 2026-12-07: hidden unless the page is started with `--show-tools`.
- **Extras:** New chat and example questions only.
- **Formatting:** the same plain-text system prompt as the terminal.
- **Model:** fixed at launch.
- **Look:** the plain Gradio default, with a Bulbapedia footer.
- **Launch:** `python -m pokeguide.web`, which opens a browser tab.
- **Errors:** shown as a chat message.
- **Tests:** unit tests, and I try the page in a browser.
- **Git:** a new `web-ui` branch. I pause for your review before committing, then open a PR.
- **My defaults (easy to change):**
  - the description line's wording;
  - the tool-call box titles reusing `format_tool_call` from `chat.py`, without the arrow;
  - the README section.

### Done when

- `python -m pokeguide.web` opens a tab showing the title, the model, eight example buttons and the Bulbapedia footer.
- Clicking "What are Gengar's base stats?" shows "•••" and then the correct stats (base total 500), with no tool box. Started with `--show-tools`, it shows a `get_pokemon(name="Gengar")` box first, and opening the box shows the JSON.
- "Where can I catch Pikachu?" gets "which game?" back. After "Red", "What about Bulbasaur?" uses Red without asking again (#13).
- "How do I beat Misty in Blue?" is answered from the walkthrough without asking for the game, and the answer ends with a clickable Bulbapedia source link.
- After New chat, "Where can I catch Bulbasaur?" asks for the game again.
- Starting with `--model not-a-model` and asking a question shows the "Couldn't reach OpenAI" reply, and the page keeps working.
- `pytest` passes with no API key set.

### Found while building (2026-12-06)

- **Clear button.** Gradio's chat toolbar has its own Clear (trash) button, which only empties the page. It now resets the history too, the same as New chat, so the model doesn't keep the old chat and game.
- **Run history.** Gradio 6 keeps every question and answer in the browser's storage by default and lists them on a "Runs" page. The page turns that off (`run_history=False`), since chats aren't saved. Gradio's usage analytics are off too (`analytics_enabled=False`).
- **Links.** Gradio links bare URLs on its own and opens them in a new tab, so the Bulbapedia source line needed no change.
- **One question at a time.** The message box is locked while an answer is being worked on. A second question sent meanwhile would start from a history without the first answer.
- **Waiting dots (2026-12-07).** Gradio shows "•••" only until the answer step first sends something to the page. A finished tool box brings it back, so with the boxes hidden the page showed nothing while waiting. The question is now added to the page in the step that takes it from the message box. The answer step sends nothing until it has a box or the answer, so the dots stay up while the model works.

## Data sources

- **PokéAPI** ([pokeapi.co](https://pokeapi.co)): free; covers stats, types, evolutions, moves, catch locations, and Pokédex flavor text for all 9 generations (1,025 Pokémon). Catch locations are the exception: they're missing for the newest games (see below).
- **Walkthrough text** for `search_guide`: PokéAPI doesn't appear to include walkthroughs, so this comes from **Bulbapedia** (its Red/Blue, Yellow, Gold/Silver and Crystal walkthroughs), exported once by hand through Special:Export and stored in the repo (see [Walkthrough collection](#walkthrough-collection-decided-2026-12-04)). Bulbapedia's policy (checked 2026-11-09) allows this use as long as any data taken from it is properly attributed, so the app and README credit Bulbapedia for the walkthrough text.
  - Not used: GameFAQs and Serebii guides, which are copyrighted by their authors and not openly licensed.
  - Fallback if Bulbapedia's terms don't allow this use: write short notes for the 8 gyms and key dungeons ourselves.

### Data access

All data is **downloaded ahead of time**, and the tools never call PokéAPI live. A one-time script saves Pokémon, species, types, evolution chains, and encounters to local files (JSON or SQLite), and the tools read from those. The reasons:

- `filter_pokemon` has to scan every Pokémon, which would be slow over the live API.
- PokéAPI's fair-use policy asks clients to cache data locally.
- Fixed local data makes evaluation runs repeatable.

The Bulbapedia walkthrough text is also saved locally, from a one-time export done by hand (see [Walkthrough collection](#walkthrough-collection-decided-2026-12-04)), and the embedding step runs over the saved copy.

### PokéAPI findings

**Pokémon data (checked 2026-11-09):** PokéAPI lists all 9 generations and 1,025 Pokémon, ending with Pecharunt. Two Gen 9 Pokémon, Lechonk and Pecharunt, both had types, base stats, Scarlet/Violet move lists, Scarlet/Violet flavor text, and evolution details. So `get_pokemon`, `filter_pokemon`, `get_type_matchups`, and `get_evolution` can cover every generation.

**Catch locations (checked 2026-11-04),** from a sample of 12 Pokémon checked against every game:

- **Has data:** games from Red/Blue/Yellow through Sword/Shield. All 8 Gen 1 Pokémon in the sample had data for Red.
- **No data:** Brilliant Diamond/Shining Pearl, Legends: Arceus, Scarlet/Violet (including DLC), and Legends: Z-A. Even Lechonk, which debuted in Scarlet/Violet, had none, so the data is missing rather than the Pokémon being absent from those games.

That means `get_encounters` stops at Sword/Shield. The sample is small, so this needs a fuller check before the scope is final.

Data to spot-check:

- **Espeon:** PokéAPI says to level up during the day with happiness of at least 160, in a single entry labeled Gold/Silver. From memory, Gen 2 needed 220, and 160 is the newer value. Evolution methods can also vary by game.

### Bulbapedia findings (checked 2026-11-09)

**Walkthrough coverage:** Bulbapedia has 63 walkthroughs, including one for every main-series game from Red/Blue through Legends: Z-A. To gauge how complete each one is, I counted the pages that editors have tagged as "needing more information" or as stubs:

- **No pages flagged:** every main-series game from Red/Blue through Sword/Shield, including Let's Go, Pikachu!/Eevee! and Sword/Shield's two DLCs (The Isle of Armor and The Crown Tundra).
- **Some pages flagged:**

  | Game | Pages | Flagged pages |
  |---|---|---|
  | Legends: Z-A | 37 | 14 |
  | Legends: Arceus | 18 | 7 |
  | Brilliant Diamond/Shining Pearl | 31 | 2 |
  | Scarlet/Violet | 18 | 1 |

- **No separate walkthrough found:** Scarlet/Violet's DLC (The Teal Mask and The Indigo Disk) and Legends: Z-A's Mega Dimension DLC. They're only mentioned on the main walkthrough pages.

**Red/Blue/Yellow:** Red/Blue and Yellow each have their *own* walkthrough, with 18 pages each (a main page plus 17 parts) and no flagged pages. The page source is 301 KB for Red/Blue and 286 KB for Yellow. That includes wiki formatting and tables, so the readable text is smaller.

**Access:** scripted requests (`curl`) to both the API and the regular pages returned a 403. The block appears to come from Cloudflare's bot protection. The same API requests worked in a regular browser, so the pages are public, but the one-time download script described in [Data access](#data-access) won't work as-is. Special:Export works in a browser, and it's the chosen method (checked 2026-12-04; see [Walkthrough collection](#walkthrough-collection-decided-2026-12-04)).

**License:** Bulbapedia's text is under CC BY-NC-SA 2.5, according to its API. Besides attribution, that means noncommercial use only. If the collected text is published (for example, in a public repo), it has to stay under the same license.

### Walkthrough collection (decided 2026-12-04)

- **Method:** one export by hand through [Special:Export](https://bulbapedia.bulbagarden.net/wiki/Special:Export) in a browser. A script can't fetch the pages (403), and Special:Export returns every page in one XML file.
- **Access rules (checked 2026-12-04):** Bulbapedia's robots.txt allows `/wiki/` pages, Special:Export included, and asks for a 5-second crawl delay. Bulbapedia has no policy on bots that only read: [Bulbapedia:Bots](https://bulbapedia.bulbagarden.net/wiki/Bulbapedia:Bots) covers only accounts that edit.
- **Pages:** both walkthroughs, kept separate (36 pages). Red/Blue chunks get the game ID `red-blue`, and Yellow chunks get `yellow`. The Red/Blue walkthrough doesn't mention Yellow (Part 5, which covers Misty's gym, has no Yellow notes), so Yellow's differences can't be tagged inside the Red/Blue text.
  - `Walkthrough:Pokémon Red and Blue`, plus `/Part 1` to `/Part 17`
  - `Walkthrough:Pokémon Yellow`, plus `/Part 1` to `/Part 17`
- **Export settings:** current revision only, saved as a file, and "Include templates" left off. That option adds the templates' own source code, not their output.
- **Where it goes:** `data/bulbapedia/raw/`, committed to git with the notice file, because a script can't download it again. (`data/pokeapi/` stays gitignored because its script can.)
- **What's in it:** each page's title, revision ID, timestamp and wikitext. The wikitext is mostly templates (Part 5 alone uses about 50):
  - Layout templates such as `{{roundy}}`, the color templates and `{{sign}}` carry no text.
  - Inline templates become words: `{{p|Starmie}}` is Starmie, `{{rt|3|Kanto}}` is Route 3, `{{badge|Cascade}}` is the Cascade Badge.
  - Data templates hold the facts a gym question needs. `{{Party}}` and `{{Pokémon}}` use named fields (a leader's team, levels and moves). `{{Trainerentry}}`, `{{catch/entry1}}` and the item lists use numbered fields.

  [Walkthrough parsing and chunking](#walkthrough-parsing-and-chunking-decided-2026-12-04) says what each one becomes.

### Walkthrough parsing and chunking (decided 2026-12-04)

Built 2026-12-04: `scripts/build_walkthrough_chunks.py` reads the export in `data/bulbapedia/raw/` and writes `data/bulbapedia/chunks.jsonl`. Rerun it after changing the export or the rules. A test fails if `chunks.jsonl` doesn't match a fresh build.

- **Parser:** `mwparserfromhell` (0.7.2, in `requirements.txt`). It handles nested templates and their named and numbered fields. Gym sections nest them up to 3 deep: `{{Party}}` sits inside `{{WalkthroughGym}}`, and `{{TM|11|BubbleBeam}}` sits inside `{{Itemlist}}`.
- **Pages:** only the 34 Part pages. The two main pages hold just an infobox and a contents table, so they're skipped. The walkthroughs and their game IDs are the `WALKTHROUGHS` constant in the script, and a page that matches none of them stops the build.
- **Chunks:** one per level-3 (`===`) section, including any `====` or `=====` subsections under it, whose headings stay as lines of their own. The text right under a level-2 (`==`) location heading, before its first `===`, is a chunk of its own. Sections with no text are dropped, and long sections stay whole. The build makes 276 chunks (137 Red/Blue, 139 Yellow), with a median of ~400 characters including the heading line and tables. The largest is Silph Co. at ~7K characters, still well under embedding input limits.
- **Heading line:** each chunk starts with its place in the walkthrough, such as `Pokémon Red and Blue › Part 5 › Cerulean City › Cerulean Gym`, and that line is embedded with the text. Many headings only make sense in context ("Time for a Trade" appears twice in Part 5).
- **Tables** (41% of the page source):
  - Kept as text: important battles (`{{Party}}` with its `{{Pokémon}}` entries; 74 battles, 310 team members) and item locations (`{{Itemlist}}`, 428 rows).
    - A battle is a line such as `Battle: Misty, Cerulean Gym (prize ₽2,079)`, followed by one line per Pokémon with its level, types and moves: `- Starmie Lv21 (Water/Psychic): Tackle, Water Gun, BubbleBeam`. No lookup tool returns moves, so this is the only place in the app that has them.
    - A rival team that depends on the player's starter is labeled with it ("if you chose Bulbasaur"). In Yellow, the rival's teams are labeled by what his Eevee evolves into.
    - Items are listed under an `Items:` line. An item found in only one version would be labeled, such as "(Red only)", but the Gen 1 export has none. Gold/Silver has six; see [Gen 2 walkthroughs](#gen-2-walkthroughs-decided-2026-12-06).
  - Also kept: the small informational tables, 7 per walkthrough (badge effects, the Cinnabar Gym quiz, the fossils, status ailments, the starters, default names and the controls). Each row becomes one line, with its cells separated by ` | `. Bold cells keep `**`, which is what marks the quiz's correct answers.
  - Dropped: wild Pokémon (`{{catch/entry1}}`, 920 rows), because `get_encounters` answers those from PokéAPI and the two could disagree. Also dropped: ordinary trainer lists (`{{Trainerentry}}`, 627 rows) and shops (104 rows).
- **Templates:** inline ones become words, matching how Bulbapedia shows them: `{{p|Starmie}}` is Starmie, `{{rt|3|Kanto}}` is Route 3, `{{type|Rock}}` is Rock-type, `{{TM|11|BubbleBeam}}` is TM11 (BubbleBeam). Layout templates such as `{{roundy}}` and the color templates go on a known-skip list. Any other template is dropped, and every build prints the unhandled names with counts. The current export has none. A few pages write `{{type|Fire}}-type`, which Bulbapedia itself shows as "Fire-type-type", so the build fixes that.
- **Chunk file:** `data/bulbapedia/chunks.jsonl`, one chunk per line. Each chunk has an ID (`red-blue-p05-06`: the game, the part, and its position on the page), its game ID (`red-blue` or `yellow`), page title, revision ID, heading path and text. It's committed (258 KB), so the chunks can be read without running anything, and a diff shows exactly what a parser change did. Like everything in `data/bulbapedia/`, it stays under CC BY-NC-SA 2.5 (see [Licensing](#licensing)). The embeddings are stored separately (see [Walkthrough embeddings](#walkthrough-embeddings-decided-2026-12-04)).

### Walkthrough embeddings (decided 2026-12-04)

Built 2026-12-04: `scripts/build_walkthrough_embeddings.py` writes the store (2.3 MB, about 5 seconds; 2.7 MB with the keyword index added on 2026-12-06), and `pokeguide/guide.py` reads and searches it.

- **Model:** OpenAI `text-embedding-3-small` (1,536 dimensions), for both the chunks and each query. It uses the same API key as the chat. The 276 chunks come to about 207K characters (roughly 52K tokens), so embedding all of them costs well under a cent. Each chunk is embedded whole, heading line included.
- **Store:** `data/bulbapedia/walkthroughs.sqlite`, one row per chunk with its ID, game, page, revision, headings, text and vector (float32s in a BLOB), plus the model name. It holds the chunk text, so it lives in `data/bulbapedia/` (see [Licensing](#licensing)). Filtering by game is a `WHERE` clause, and FTS5 keyword search can go in the same file.
- **Built locally, not committed:** the store is gitignored, like `pokeapi.sqlite`. `scripts/build_walkthrough_embeddings.py` reads `chunks.jsonl`, embeds every chunk and rebuilds the file from scratch. It's separate from the chunk build, so the chunks, the NOTICE and their tests never need an API key. `chunks.jsonl` stays the reviewable record of the text.
- **Search:** embed the query, compare it with the game's chunk vectors in plain Python (no NumPy; measured at about 6 ms for one game's ~140 chunks), and return the top 5, each with its score. Vectors are normalized to length 1 when stored, so cosine similarity is a dot product. A search takes about 0.4–0.7 seconds, almost all of it the API call that embeds the query. There's no score cutoff: these scores don't map to a fixed "relevant" line, so the model judges relevance.
- **Keyword search:** the first version uses embeddings only. Right after it works, and before more games are added, FTS5 keyword search goes into the same file and its ranking is merged with the embedding ranking. The sample questions are compared before and after. How to merge the rankings and how to turn a question into search terms are in [Keyword search](#keyword-search-decided-2026-12-06). A case to check it against: "where is the Silph Scope" in Red returns Silph Co. first and misses the Rocket Hideout section, where the Silph Scope actually is, even though that section names it.

Its inputs, output and prompt rules are in [search_guide design](#search_guide-design-decided-2026-12-04).

### Keyword search (decided 2026-12-06)

Built 2026-12-06, before more games, as planned in [Walkthrough embeddings](#walkthrough-embeddings-decided-2026-12-04).

- **Index:** an FTS5 table in `walkthroughs.sqlite`, built by `scripts/build_walkthrough_embeddings.py` along with the vectors. It uses Porter stemming ("trainers" matches "trainer") and ignores accents ("Poke Flute" matches "Poké Flute"). The heading line is its own column, and BM25 weights its words 3× the body's.
- **Query:** the same `query` input, with no new field. It's split into words, a short list of common words (how, do, the, where, ...) is dropped, and a chunk matches if it has any of the rest: "where is the Silph Scope" becomes `silph OR scope`. BM25 ranks rare words higher.
- **Merging:** reciprocal rank fusion. Take the top 20 from each search. A chunk scores 1/(60 + its rank) in each list it's in, and the sums pick the top 5. Only ranks are used, so BM25 and cosine scores never have to share a scale.
- **Output:** results in merged order. Each keeps its similarity `score` and adds `keywords_matched`, the query words found in its text, so the model can see why a section with low similarity is there (TM28 matches "Justice, Served" by keyword alone).
- **Prototype (2026-12-06):** a throwaway script with these settings, run on the real chunks and store. Where the right section ranked in the top 5:

  | Query | Right section | Embeddings | Hybrid |
  |---|---|---|---|
  | where is the Silph Scope (Red) | Rocket Hideout | missing | 3rd |
  | where do I get the Lift Key (Red) | Rocket Hideout | 5th | 1st |
  | TM28 (Red) | Justice, Served | missing | 1st |
  | HM03 Surf (Yellow) | Safari Zone | missing | 3rd |
  | where is the Gold Teeth (Yellow) | Safari Zone Warden's house | 1st | 1st |
  | How do I beat Misty? (Red) | Cerulean Gym | 1st | 1st |
  | How do I get through Rock Tunnel? (Red) | Rock Tunnel | 1st | 1st |

  With plain matching and equal weights, Rock Tunnel dropped to 2nd, behind "Route 10 (North)". Stemming or the heading weight alone each put it back first.
- **Measuring it:** `scripts/search_cases.json` holds 20 hand-written search cases, each a query, a game, and the section IDs that count as a hit.
  - About half name items, numbers or places (Lift Key, TM28, HM03, Silph Scope, Gold Teeth), and half are plain questions (Misty, Rock Tunnel), across both games.
  - Every expected ID is checked against the chunk text, and the user reviews the file.
  - A script prints each case's rank with embeddings only and with hybrid, and the hits in the top 5 for each.
  - A pytest test checks that hybrid finds every case. Like the other real-store tests, it's skipped without the store or the API key.
  - Embeddings-only search stays in the code as an internal option the model can't pick.
  - Only retrieval is measured, not the chat's final answers (decided 2026-12-06). A spot check that day asked the embeddings-only chat four item questions (Silph Scope, TM28 and the Lift Key in Red, HM03 in Yellow). All four answers were correct, because the model searches again with names it already knows. Two needed that second search, and the Silph Scope answer came from the model's memory with the wrong source page (Part 10 instead of Part 9), since no result covered it.
- **Details settled while building (2026-12-06):**
  - The heading column holds the chunk's own headings ("Cerulean City › Cerulean Gym"), without the game title and part. Every chunk of a game shares those, so "Red" in a query would otherwise match all of Red/Blue's chunks.
  - The common-word list is `STOPWORDS` in `pokeguide/guide.py`. Single letters are dropped too ("Fuji's" gives "fuji"), but single digits stay ("Route 2").
  - When two chunks have the same merged score, the one with the higher similarity goes first.
  - A store built before keyword search returns `no_guide_data`, asking for the build script to be run again.
  - A search takes about 8 ms once the query is embedded, the same as embeddings alone; the query's API call is still most of the time.
- **Results (2026-12-06):** `scripts/compare_search.py` on the 20 cases. Hits in the top 5: embeddings alone 15 of 20, hybrid 20 of 20.
  - Hybrid found five sections embeddings missed: the Silph Scope (3rd), TM28 (1st), HM03 (3rd) and the Gold Teeth (5th), as in the prototype, and the Card Key in Yellow (3rd).
  - It moved the Lift Key from 5th to 1st and "How do I beat Brock with Pikachu?" from 2nd to 1st. No case ranked lower.
  - The Gold Teeth case counts only the Safari Zone section, where the teeth are. The prototype table above counted the Warden's house, which only says he lost them.
- **Joined pairs (added 2026-12-06, with Gen 2):** each pair of neighboring query words is also searched joined, so "Secret Potion" also searches `secretpotion`. Gen 2 squashes item names to fit the screen (SecretPotion, SquirtBottle, BlackGlasses), and without this the right section never matched. Measured on the 28 cases: the search without the embedding call took a median 7.7 ms before and 7.8 ms after (within noise), next to about 220 ms for the call that embeds the query. Only the Secret Potion case moved (from a miss to 2nd). See [Gen 2 walkthroughs](#gen-2-walkthroughs-decided-2026-12-06).

### Gen 2 walkthroughs (decided 2026-12-06)

Built 2026-12-06: Gold/Silver and Crystal are searchable alongside Red/Blue and Yellow.

- **Pages:** both walkthroughs, kept separate like Red/Blue and Yellow, with the game IDs `gold-silver` and `crystal`. Each is a main page plus `/Part 1` to `/Part 29` (60 pages). They were exported by hand through Special:Export with the same settings, into a second file in `data/bulbapedia/raw/`. The Gen 1 export is unchanged.
- **Size:** 538 new chunks (270 Gold/Silver, 268 Crystal), with a median of ~420 characters and the largest ~5K. That's 814 chunks in all, about 600K characters (roughly 150K tokens), and a 7.9 MB store.
- **New templates:** 15, plus `{{PK}}` and `{{MN}}` found inside one of them. They render as Bulbapedia displays them (checked on the live pages).
  - Words: `{{jo|Mom}}` is Mom, `{{jo|Webster|the guard}}` is the guard, `{{to|Azalea}}` is Azalea, `{{pkmn|Champion}}` is Pokémon Champion, `{{game|Gold and Silver|s}}` is Pokémon Gold and Silver, `{{safari|Kanto}}` is Safari Zone, `{{player}}` is player, `{{PK}}{{MN}}` is PKMN. `{{cat}}`, `{{bag2}}`, `{{uwr}}` and `{{wp}}` show their text.
  - Superscript notes are spelled out, as `{{sup/1|R}}` already is (" (Red)"): `{{sup/2|G}}` is " (Gold)", `{{sup/t|Night}}` is " (Night)", and `{{dotw|Tu}}` is " (Tuesday)", where Bulbapedia shows "Tu".
  - Sprites: an Unown `{{MSP/3}}` sprite becomes its letter (201B is B), which fills the Ruins of Alph puzzle table's "Unown Forms Unlocked" column. Every other one sits beside the Pokémon's name, so it's dropped. `{{left clear}}` is layout.
- **Version-only items:** a version flag set to "yes" puts an item in that version, and a missing flag leaves it out. Gen 2 lists mark a Gold-only item by leaving out S. A row is labeled when it's flagged for only some of its walkthrough's versions: "Rainbow Wing: ... (Gold only)" (6 rows, all Rainbow Wing and Silver Wing). Two Crystal rows (Machine Part, Berserk Gene) are flagged only for Gold and Silver, which looks like a copy error on Bulbapedia, so a row flagged for none of its walkthrough's versions gets no label. Each walkthrough's versions are `GAME_VERSIONS` in the script, next to `WALKTHROUGHS`.
- **Battles:** Gen 2 parties have four fields Gen 1's don't. Kept: the trainer class ("Battle: Leader Whitney, Goldenrod Gym"), held items ("- Snorlax Lv50 (Normal) holding Leftovers: ..."), and shininess, for the red Gyarados ("- Gyarados Lv30 (Water/Flying), Shiny: ..."). Left out: gender (358 Pokémon), which would add a word to nearly every line.
- **Hidden names:** a battle name that links to someone else's page gets that name added, so a search for the name finds the battle. The GSC Rocket Executives, who are unnamed in the game, read "Rocket Executive (Petrel)", and the rival before you learn his name reads "??? (Silver)". This also changed six Gen 1 lines: Yellow's four Jessie and James battles read "Rocket (Team Rocket trio)", and the Fighting Dojo's leader reads "Blackbelt (Koichi)" in both games. No other Gen 1 text changed.
- **Search cases:** 8 new ones, 4 per game. Half are item lookups (SquirtBottle, Secret Potion, Clear Bell, HM03 in Crystal) and half are plain questions (Whitney, the red Gyarados, Clair, the Ice Path). Hybrid search found 26 of the 28 at first.
  - "where do I get the Secret Potion" missed because the game spells it SecretPotion. Joined pairs fixed it (see [Keyword search](#keyword-search-decided-2026-12-06)).
  - "HM03 Surf" in Crystal misses with both methods. Crystal's walkthrough has many "Requires: HM03 (Surf)" notes, and they outrank the short Ecruteak Dance Theater section where you get it. "where do I get HM03 Surf", "who gives HM03 Surf" and "Surf" all missed too. It stays in the file marked `known_miss`, and the hybrid test requires the misses to be exactly the marked cases, so a fix shows up as a failure that asks for the mark to go. Fixing it means changing how those notes are indexed, which is open.
  - Now: hybrid 27 of 28, embeddings alone 22 of 28. The 20 Gen 1 cases give the same results as before (15 and 20).
- **Sample questions:** unchanged. `scripts/sample_questions.json` stays the 16 questions above.

## Licensing

**Intended use:** a noncommercial class project. Since the repo may become public, the requirements below assume the walkthrough text will be shared.

**Sources (checked 2026-12-01):** [Bulbapedia:Copyrights](https://bulbapedia.bulbagarden.net/wiki/Bulbapedia:Copyrights) and the [CC BY-NC-SA 2.5 legal code](https://creativecommons.org/licenses/by-nc-sa/2.5/legalcode). Original Bulbapedia content is under CC BY-NC-SA and must be attributed to Bulbapedia. Anything edited after April 15, 2007, which includes the current walkthrough pages, is under version 2.5. Articles originally copied from Wikipedia are under the GFDL instead, so check the collected pages for a Wikipedia notice.

Requirements for the Bulbapedia walkthrough text:

1. **One folder:** keep everything built from the text in `data/bulbapedia/`, including the raw pages, the chunks, and the embedding store if it holds the chunk text. Chunking and trimming the text counts as adapting it, so all of it stays under CC BY-NC-SA 2.5.
2. **Notice file in that folder:** credit Bulbapedia, list the title and URL of each source page, name and link the license, and describe the changes (see the template below).
3. **README credit:** place it near the author credit and make it at least as prominent, as the license requires.
4. **Separate code license:** the code can use any license or none. If a top-level LICENSE (such as MIT) is added, it must say it doesn't cover `data/bulbapedia/`, because the text can't be offered under terms that allow commercial use.
5. **No commercial use:** no ads and no selling the project.

Optional:

- A line noting that Pokémon and Pokémon character names are trademarks of Nintendo, as Bulbapedia's own page does.
- A visible credit in the chat interface if the app is ever hosted publicly. Running it locally doesn't need one.

**How the requirements are met (decided 2026-12-04):**

- **Notice file:** `data/bulbapedia/NOTICE`, plain text, written by `scripts/build_walkthrough_chunks.py` along with the chunks, so it follows the export when games are added. A test fails if the committed copy doesn't match a fresh build. It contains:
  - the credit to Bulbapedia, and the license name and link;
  - that the text may not be used commercially, and isn't covered by the code's license;
  - what each file is: the raw export, unchanged, with its export date (taken from the file name), `chunks.jsonl`, with a summary of the changes, and `walkthroughs.sqlite`, built locally and not in the repository;
  - the source pages, grouped by walkthrough. Each group gives the main page's title, its link, the part range ("parts 1–17") and a link to the exact main-page revision exported. The parts' own revisions aren't listed; the raw export records them;
  - the Nintendo trademark line, at the end.

  The embedding store is built locally and gitignored (see [Walkthrough embeddings](#walkthrough-embeddings-decided-2026-12-04)), so it isn't distributed. The NOTICE still lists it (decided 2026-12-04), in case someone copies the folder with the store in it.
- **README credit:** a short paragraph under the README's opening line credits Bulbapedia, names and links the license, says the text isn't under the code's terms, and links to `NOTICE`. The README has no author credit yet. When one is added, the Bulbapedia credit has to sit next to it and be at least as prominent.

These requirements are a reading of the license and Bulbapedia's page, not legal advice. If the class has its own rules about third-party data, those apply as well.

## Scope

**In scope (initial version):**

- PokéAPI lookup tools for every game that has data.
- Walkthrough search for **Red/Blue and Yellow** first, then **Gold/Silver and Crystal** (added 2026-12-06; see [Gen 2 walkthroughs](#gen-2-walkthroughs-decided-2026-12-06)). These games have the most complete encounter data in the sample (the fuller check is still to do), the shortest walkthrough to chunk and embed, and most of the sample questions are set in them. Each game uses its own Bulbapedia walkthrough, so Yellow answers come from Yellow's text (see [Walkthrough collection](#walkthrough-collection-decided-2026-12-04)).
- Clear "I don't have data for that" answers for games outside the data.

**Later:** walkthroughs for more games, once the first game is working (see [Adding more games](#adding-more-games)).

### Adding more games

The eventual goal is to cover every main-series game that has a Bulbapedia walkthrough. That doesn't need a different tech stack, but it changes how the walkthrough text is collected and processed. A few choices in the first version make adding games much cheaper later.

**Scale (estimate):** about two dozen main-series walkthroughs. Red/Blue has 18 pages and the newer games have 18–37 (see [Bulbapedia findings](#bulbapedia-findings-checked-2026-11-09)), so roughly 400–700 pages in all. If Red/Blue's 301 KB of page source is typical, that comes to a few thousand chunks. Comparing a query against every vector at that size takes milliseconds, so there's no need for a vector database or an approximate search index; those pay off at hundreds of thousands of vectors. Embedding everything once should cost a few dollars at most.

**What changes:**

- **Collection.** Saving hundreds of pages by hand isn't practical. MediaWiki's Special:Export page takes a list of page titles in the browser and returns one XML file. It works on Bulbapedia (checked 2026-12-04), and the first two walkthroughs are collected with it, so adding a game means exporting its page titles the same way.
- **Parsing.** Each generation's walkthroughs use different templates and tables. A real wikitext parser (for example, `mwparserfromhell` in Python) will hold up better than cleaning the markup with regular expressions.
- **Game filter.** Misty appears in the Red/Blue, Yellow, Gold/Silver, FireRed/LeafGreen, and Let's Go walkthroughs, among others. With one game the filter barely matters. With many, it's what keeps answers from mixing games up.
- **Keyword search.** Embeddings blur names and numbers: "Route 12" and "Route 21" look almost the same. With more text, combine keyword search with the embedding search. If the chunks are in SQLite, its built-in full-text search (FTS5) covers this. Decided: it's added right after the embeddings-only search works, before the next games (see [Keyword search](#keyword-search-decided-2026-12-06)).
- **Notice file.** It has to list every source page (see [Licensing](#licensing)). The build script already writes it from the export, so a new walkthrough shows up in it without extra work. More pages also means more to check for Wikipedia-derived (GFDL) content.
- **Evaluation.** Some expected answers change. #15 (Nessa in Sword) becomes answerable once Sword/Shield is added. #12 (Pikachu in Scarlet) could get a partial answer from walkthrough text, even though `get_encounters` has no data for that game (see [Open decisions](#open-decisions)).

**Build the first version this way:**

- **PokéAPI game IDs everywhere.** Use PokéAPI's version-group names (such as `red-blue`, `yellow`, and `sword-shield`) as game IDs in tool inputs, chunk metadata, and the walkthrough list. PokéAPI maps each version (`red`) to its group (`red-blue`), so when the user says "Red," `get_encounters` and `search_guide` agree on the game. Red/Blue chunks get `red-blue` and Yellow chunks get `yellow`, each from its own walkthrough.
- **One store for all chunks.** Keep every chunk in one place with a game field, not one file per game.
- **No per-game code.** The processing script takes a list of (walkthrough page, game ID) pairs, so adding a game means adding to that list.
- **Allowed games come from the data.** `search_guide`'s list of games comes from the walkthroughs that have been loaded, so the "no walkthrough for that game" answer (#15) stays correct as games are added.

## Evaluation

A set of 16 sample questions defines what the app should handle well and doubles as the test set. It includes questions the app ought to decline.

Sample questions:

| # | Question | Expected behavior |
|---|---|---|
| 1 | What are Gengar's base stats? | `get_pokemon` |
| 2 | What's the fastest Water type? | `filter_pokemon` |
| 3 | What's strong against Ghost? | `get_type_matchups` |
| 4 | What's a good counter to Gengar? | Several calls: types, then matchups, then candidates |
| 5 | How do I evolve Eevee into Espeon? | `get_evolution` |
| 6 | Where can I catch Pikachu in Red? | `get_encounters` → Viridian Forest, Power Plant |
| 7 | Where can I get Pikachu in Yellow? | `get_encounters` → it's the starter, not a wild catch |
| 8 | Where can I catch Pikachu? | Asks which game first |
| 9 | (after a Charmander question) What about its evolutions? | Resolves "its" to Charmander from the chat history |
| 10 | How do I beat Misty? → "Red" | Asks which game, then `search_guide` for Red/Blue |
| 11 | How do I get through Rock Tunnel? → "Red" | Asks which game, then `search_guide` for Red/Blue |
| 12 | Where can I catch Pikachu in Scarlet? | Says it has no data for that game |
| 13 | "Where can I catch Pikachu?" → "Red" → "What about Bulbasaur?" | Uses Red for Bulbasaur without asking for the game again |
| 14 | What type is Lechonk? | `get_pokemon`; shows the lookup tools cover Gen 9 |
| 15 | How do I beat Nessa in Sword? | Says there's no walkthrough for that game, even though `get_encounters` covers Sword/Shield |
| 16 | What are Pikablu's stats? | Says the Pokémon doesn't exist instead of making up stats |

**Stretch goal (LLM-as-judge):** run the sample questions through the app and have a judge model check whether each answer is supported by the tool results. Add this only after the core app works.

## Open decisions

Decided: the walkthrough games (Red/Blue and Yellow, each from its own walkthrough; see [Scope](#scope)), then Gold/Silver and Crystal (see [Gen 2 walkthroughs](#gen-2-walkthroughs-decided-2026-12-06)), how to collect them (Special:Export by hand, committed to the repo; see [Walkthrough collection](#walkthrough-collection-decided-2026-12-04)), how to parse and chunk them (see [Walkthrough parsing and chunking](#walkthrough-parsing-and-chunking-decided-2026-12-04)), the notice file and README credit (see [Licensing](#licensing)), the embedding model, store and number of results (see [Walkthrough embeddings](#walkthrough-embeddings-decided-2026-12-04)), `search_guide`'s inputs, output and prompt rules (see [search_guide design](#search_guide-design-decided-2026-12-04)), keyword search and how it's measured (see [Keyword search](#keyword-search-decided-2026-12-06)), the sample questions (see [Evaluation](#evaluation)), the walkthrough source (Bulbapedia, with attribution), data access (downloaded ahead of time; see [Data sources](#data-sources)) and the lookup tools' inputs and outputs, including that `get_evolution` takes no game (see [Lookup tool design](#lookup-tool-design-decided-2026-12-02)), and the web chat (Gradio, local only; see [Web UI](#web-ui)). PokéAPI tags each evolution method with one game, usually the one where it first appeared, and has only one Espeon entry (160 happiness, tagged Gold/Silver). So a game input couldn't settle the 220-vs-160 question.

Still open:

- Whether to include the LLM-as-judge stretch goal.

For later, once more games are added (see [Adding more games](#adding-more-games)):

- Whether walkthrough text can answer catch-location questions for games where PokéAPI has no encounter data (Brilliant Diamond/Shining Pearl onward). This changes the expected answer to #12.
- Whether to include walkthroughs with many pages flagged as incomplete, such as Legends: Z-A (14 of 37).
