"""Web chat: python -m pokeguide.web

A Gradio page on the same chat loop as the terminal chat. Each tool call shows
as a collapsed box as soon as the model makes it, and opening the box shows the
JSON the tool returned.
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

TITLE = "Pokémon Guide"
DESCRIPTION = (
    "Ask about Pokémon stats, types, matchups, evolutions and where to catch them, "
    "or for strategy from the Red/Blue, Yellow, Gold/Silver and Crystal walkthroughs."
)
EXAMPLES = [
    "What are Gengar's base stats?",  # get_pokemon
    "What's the fastest Water type?",  # filter_pokemon
    "What's strong against Ghost?",  # get_type_matchups
    "How do I evolve Eevee into Espeon?",  # get_evolution
    "Where can I catch Pikachu in Red?",  # get_encounters
    "How do I beat Misty in Blue?",  # search_guide; names the game so it doesn't ask
]
EXAMPLES_LABEL = "Example questions:"
# The empty chat shows EXAMPLES_LABEL (Gradio's placeholder) over the examples.
# - Gradio fits up to 4 examples per row, so the 6 wrap as 4 + 2 in a wide window.
#   Always use 3 columns, for 2 rows of 3.
# - Gradio stretches the placeholder to fill the empty chat, which leaves the label
#   far above the examples. Keep it its own height and center the two together.
# - The label is a little bigger than the examples' text (14px).
CSS = """
#chat .examples { grid-template-columns: repeat(3, minmax(0, 1fr)); margin: 0 auto; }
#chat .placeholder { flex-grow: 0; height: auto; }
#chat .placeholder p { font-size: 1.125rem; }
#chat .placeholder-content { justify-content: center; }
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


def answer(client, settings: Settings, chat: list, history: list, text: str) -> Iterator[tuple[list, list]]:
    """Answer one question, yielding (chat, history) each time the page should change.

    chat is what the page shows and history is the model's Responses API history;
    neither list is changed in place. The history only grows once the model has
    answered, so a question that fails with an OpenAI error isn't kept.
    """
    chat = chat + [{"role": "user", "content": text}]
    yield chat, history

    # run_turn blocks until the answer is ready, so it runs in a thread and reports
    # each tool call and result here, where they can be shown as they happen.
    message = user_message(text)
    events: queue.Queue = queue.Queue()

    def work() -> None:
        try:
            turn = run_turn(
                client,
                history + [message],
                model=settings.model,
                reasoning=settings.reasoning,
                on_tool_call=lambda name, arguments: events.put(("call", name, arguments)),
                on_tool_result=lambda name, arguments, result: events.put(("result", result)),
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

def build_app(client, settings: Settings) -> gr.Blocks:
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
        )
        textbox = gr.Textbox(placeholder="Ask a question", show_label=False, submit_btn=True)
        new_chat = gr.Button("New chat")
        gr.Markdown(CREDIT)

        # The message box is locked while a question is being answered, so a second
        # question can't start from a history that doesn't have the first answer yet.
        def take_typed(text: str):
            return gr.Textbox(value="", interactive=False), text.strip()

        def take_example(example: gr.SelectData):
            return gr.Textbox(value="", interactive=False), example.value["text"]

        def respond(text: str, chat: list, history: list):
            if not text:
                yield chat, history
                return
            yield from answer(client, settings, chat, history, text)

        def unlock():
            return gr.Textbox(interactive=True)

        runs = []
        for trigger in (textbox.submit(take_typed, textbox, [textbox, question]),
                        chatbot.example_select(take_example, None, [textbox, question])):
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
    args = parser.parse_args(argv)

    try:
        settings = load_settings(args.model, args.reasoning)
    except MissingAPIKey as error:
        print(error, file=sys.stderr)
        return 1

    # run_history=False: Gradio would otherwise keep every question and answer in the
    # browser's storage, and chats aren't meant to be saved.
    build_app(make_client(), settings).launch(inbrowser=True, run_history=False, css=CSS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
