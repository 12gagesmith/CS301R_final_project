"""Terminal chat: python -m pokeguide"""

from __future__ import annotations

import argparse
import json
import sys

from openai import OpenAIError

from pokeguide.agent import (
    MissingAPIKey,
    load_settings,
    make_client,
    new_history,
    run_turn,
    user_message,
)

EXIT_WORDS = {"quit", "exit"}


def describe_tool_call(name: str, arguments: dict) -> str:
    """A tool call as code, e.g. get_pokemon(name="Gengar"). Nulls are left out."""
    shown = ", ".join(
        f"{key}={json.dumps(value, ensure_ascii=False)}"
        for key, value in arguments.items()
        if value is not None
    )
    return f"{name}({shown})"


def format_tool_call(name: str, arguments: dict) -> str:
    """One line per tool call, e.g. → get_pokemon(name="Gengar")."""
    return f"→ {describe_tool_call(name, arguments)}"


def print_tool_call(name: str, arguments: dict) -> None:
    print(format_tool_call(name, arguments))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pokeguide", description="Chat with the Pokémon guide.")
    parser.add_argument("--model", help="OpenAI model (default: OPENAI_MODEL in .env, else gpt-6-luna)")
    parser.add_argument("--reasoning", help="reasoning effort (default: OPENAI_REASONING_EFFORT in .env, else low)")
    args = parser.parse_args(argv)

    try:
        settings = load_settings(args.model, args.reasoning)
    except MissingAPIKey as error:
        print(error, file=sys.stderr)
        return 1

    client = make_client()
    history = new_history()
    print(f"Pokémon guide ({settings.model}). Ask a question, or type quit to exit.")

    while True:
        try:
            text = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text.lower() in EXIT_WORDS:
            return 0

        message = user_message(text)
        try:
            turn = run_turn(
                client,
                history + [message],
                model=settings.model,
                reasoning=settings.reasoning,
                on_tool_call=print_tool_call,
            )
        except KeyboardInterrupt:
            print()
            return 0
        except OpenAIError as error:
            print(f"Couldn't reach OpenAI ({type(error).__name__}: {error}). Try again.", file=sys.stderr)
            continue

        history += [message] + turn.items
        print(turn.answer)
