"""Web chat: python -m pokeguide.web

A Gradio page on the same chat loop as the terminal chat. It shows each question
and its answer. With --show-tools, each tool call also shows as a collapsed box
as soon as the model makes it, and opening the box shows the JSON the tool
returned.
"""

from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
from collections.abc import Iterator

import gradio as gr
from openai import OpenAIError

from pokeguide.agent import (
    MissingAPIKey,
    Settings,
    load_settings,
    make_client,
    new_history,
    run_turn,
    user_message,
)
from pokeguide.chat import describe_tool_call

TITLE = "Pokémon Guide Chatbot"
DESCRIPTION = (
    "Ask about Pokémon stats, types, matchups, evolutions and where to catch them, "
    "or for strategy from the Red/Blue, Yellow, Gold/Silver and Crystal walkthroughs."
)
EXAMPLES = [
    # search_guide first, to put the walkthrough search up front. Each names its game,
    # so it searches without asking, and each asks a different kind of question.
    "How do I beat Misty in Blue?",  # a gym battle
    "How do I get HM01 Cut in Yellow?",  # a key item
    "How do I get past the tree blocking Route 36 in Gold?",  # an obstacle (Sudowoodo)
    # The lookup tools, one each.
    "What are Gengar's base stats?",  # get_pokemon
    "What's the fastest Water type?",  # filter_pokemon
    "What's strong against Psychic type?",  # get_type_matchups
    "How do I evolve Eevee into Espeon?",  # get_evolution
    "Where can I catch Pikachu in Red?",  # get_encounters
]
EXAMPLES_LABEL = "Example questions:"
ASK_PLACEHOLDER = "Ask about a Pokémon, a type, or how to get past part of a game…"
# The empty chat shows EXAMPLES_LABEL (Gradio's placeholder) over the examples.
# - Gradio fits as many examples per row as the window allows, up to 4. Always use
#   4 columns, so the 8 are 2 rows of 4 at any width.
# - Gradio stretches the placeholder to fill the empty chat, which leaves the label
#   far above the examples. Keep it its own height and center the two together.
# - The label is a little bigger than the examples' text (14px).
# The message box (#ask) should be the obvious place to start:
# - Gradio drops a text box's border when it has a send button, so it blends into
#   the page. Outline it in the theme's accent color, with a glow that's stronger
#   while typing. The outline goes on the form wrapper Gradio puts around it.
# - In dark mode, its placeholder is a little brighter than Gradio's (#71717a):
#   halfway to the next shade up.
# - New chat is only as wide as its label, on the right, so it doesn't compete with
#   the box. It's between Gradio's medium and large buttons: large's bold 16px text,
#   scaled to 15px, with padding to match.
CSS = """
#chat .examples { grid-template-columns: repeat(4, minmax(0, 1fr)); margin: 0 auto; }
#chat .placeholder { flex-grow: 0; height: auto; }
#chat .placeholder p { font-size: 1.125rem; }
#chat .placeholder-content { justify-content: center; }
.form:has(#ask) {
    border: 2px solid var(--color-accent);
    box-shadow: 0 0 0 4px color-mix(in srgb, var(--color-accent) 15%, transparent);
}
.form:has(#ask):focus-within {
    box-shadow: 0 0 0 4px color-mix(in srgb, var(--color-accent) 35%, transparent);
}
.dark #ask textarea::placeholder { color: color-mix(in srgb, var(--neutral-500), var(--neutral-400)); }
#new-chat { align-self: flex-end; width: auto; min-width: 0; flex-grow: 0; font-size: 15px; padding: 7px 14px; }
"""
CREDIT = (
    "Walkthrough text from [Bulbapedia](https://bulbapedia.bulbagarden.net), under "
    "[CC BY-NC-SA 2.5](https://creativecommons.org/licenses/by-nc-sa/2.5/)."
)


# Chat messages ---------------------------------------------------------------------------
# The page shows a list of Gradio message dicts. A tool call is an assistant message
# with a metadata title, which Gradio draws as a box that opens to show its content.

def tool_box(name: str, arguments: dict) -> dict:
    """A box for a tool that has been called and is still running (it shows a spinner)."""
    return {
        "role": "assistant",
        "content": "",
        "metadata": {"title": describe_tool_call(name, arguments), "status": "pending"},
    }


def finished_tool_box(box: dict, result: dict) -> dict:
    """The same box once the tool has run, holding its result as indented JSON."""
    shown = json.dumps(result, indent=2, ensure_ascii=False)
    return {
        **box,
        "content": f"```json\n{shown}\n```",
        "metadata": {**box["metadata"], "status": "done"},
    }


def start_chat() -> tuple[list, list]:
    """An empty page and a fresh model history: what New chat resets to."""
    return [], new_history()


def ask(chat: list, text: str) -> list:
    """The page with the question added, shown as soon as it's asked."""
    return chat + [{"role": "user", "content": text}]


def answer(
    client, settings: Settings, chat: list, history: list, text: str, *, show_tools: bool = False
) -> Iterator[tuple[list, list]]:
    """Answer the question text, yielding (chat, history) each time the page should change.

    chat is what the page shows, already ending with the question (see ask), and
    history is the model's Responses API history; neither list is changed in place.
    The history only grows once the model has answered, so a question that fails
    with an OpenAI error isn't kept. With show_tools, each tool call is added to
    chat as a box when the model makes it. The history keeps the tool calls either way.

    Nothing is yielded until there's a box or an answer to show: Gradio shows its
    "•••" while waiting only until the first yield.
    """
    # run_turn blocks until the answer is ready, so it runs in a thread and reports
    # each tool call and result here, where they can be shown as they happen.
    message = user_message(text)
    events: queue.Queue = queue.Queue()
    hooks = {}
    if show_tools:
        hooks = {
            "on_tool_call": lambda name, arguments: events.put(("call", name, arguments)),
            "on_tool_result": lambda name, arguments, result: events.put(("result", result)),
        }

    def work() -> None:
        try:
            turn = run_turn(
                client,
                history + [message],
                model=settings.model,
                reasoning=settings.reasoning,
                **hooks,
            )
        except Exception as error:
            events.put(("error", error))
        else:
            events.put(("done", turn))

    threading.Thread(target=work, daemon=True).start()

    while True:
        kind, *data = events.get()
        if kind == "call":
            chat = chat + [tool_box(*data)]
        elif kind == "result":
            # Tools run one at a time, so the newest box is the one that just finished.
            chat = chat[:-1] + [finished_tool_box(chat[-1], data[0])]
        elif kind == "done":
            turn = data[0]
            yield chat + [{"role": "assistant", "content": turn.answer}], history + [message] + turn.items
            return
        else:
            error = data[0]
            if not isinstance(error, OpenAIError):
                raise error
            reply = f"Couldn't reach OpenAI ({type(error).__name__}: {error}). Try again."
            yield chat + [{"role": "assistant", "content": reply}], history
            return
        yield chat, history


# The page ---------------------------------------------------------------------------------

def build_app(client, settings: Settings, show_tools: bool = False) -> gr.Blocks:
    with gr.Blocks(title=TITLE, analytics_enabled=False) as app:
        empty_chat, fresh_history = start_chat()
        history = gr.State(fresh_history)
        question = gr.State("")

        gr.Markdown(
            f"# {TITLE}\n{DESCRIPTION}\n\n"
            f"Model: `{settings.model}`, reasoning effort `{settings.reasoning}`"
        )
        chatbot = gr.Chatbot(
            empty_chat,
            placeholder=EXAMPLES_LABEL,
            examples=[{"text": example} for example in EXAMPLES],
            show_label=False,
            height="60vh",
            elem_id="chat",
            # A copy button on each message only: no share or copy-all buttons in the
            # toolbar. Gradio's Clear button stays there regardless.
            buttons=["copy"],
        )
        textbox = gr.Textbox(placeholder=ASK_PLACEHOLDER, show_label=False, submit_btn=True, elem_id="ask")
        new_chat = gr.Button("New chat", elem_id="new-chat")
        gr.Markdown(CREDIT)

        # Taking a question shows it on the page straight away, and locks the message
        # box while it's answered, so a second question can't start from a history
        # that doesn't have the first answer yet.
        def take(text: str, chat: list):
            text = text.strip()
            return gr.Textbox(value="", interactive=False), text, ask(chat, text) if text else chat

        def take_example(chat: list, example: gr.SelectData):
            return take(example.value["text"], chat)

        def respond(text: str, chat: list, history: list):
            if not text:
                yield chat, history
                return
            yield from answer(client, settings, chat, history, text, show_tools=show_tools)

        def unlock():
            return gr.Textbox(interactive=True)

        taken = [textbox, question, chatbot]
        runs = []
        for trigger in (textbox.submit(take, [textbox, chatbot], taken),
                        chatbot.example_select(take_example, chatbot, taken)):
            run = trigger.then(respond, [question, chatbot, history], [chatbot, history])
            run.then(unlock, None, textbox)
            runs.append(run)

        # Gradio's own Clear button in the chat's toolbar only empties the page, so it
        # resets the history too, the same as New chat.
        def reset():
            return (*start_chat(), gr.Textbox(value="", interactive=True))

        for clicked in (new_chat.click, chatbot.clear):
            clicked(reset, None, [chatbot, history, textbox], cancels=runs)

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m pokeguide.web", description="Chat with the Pokémon guide in your browser."
    )
    parser.add_argument("--model", help="OpenAI model (default: OPENAI_MODEL in .env, else gpt-6-luna)")
    parser.add_argument("--reasoning", help="reasoning effort (default: OPENAI_REASONING_EFFORT in .env, else low)")
    parser.add_argument(
        "--show-tools", action="store_true", help="show each tool call and the JSON it returned above the answer"
    )
    args = parser.parse_args(argv)

    try:
        settings = load_settings(args.model, args.reasoning)
    except MissingAPIKey as error:
        print(error, file=sys.stderr)
        return 1

    # run_history=False: Gradio would otherwise keep every question and answer in the
    # browser's storage, and chats aren't meant to be saved.
    app = build_app(make_client(), settings, show_tools=args.show_tools)
    app.launch(inbrowser=True, run_history=False, css=CSS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
