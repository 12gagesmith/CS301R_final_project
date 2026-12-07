"""The chat loop: the OpenAI model calls the lookup tools until it can answer.

The caller keeps the conversation as a list of Responses API input items and
sends all of it on every request (no previous_response_id). run_turn answers
one user message and returns the items to add to that list.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

from pokeguide.tools import TOOL_FUNCTIONS, TOOL_SCHEMAS

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SYSTEM_PROMPT = Path(__file__).with_name("system_prompt.md").read_text()

DEFAULT_MODEL = "gpt-6-luna"
DEFAULT_REASONING = "low"
MAX_TOOL_ROUNDS = 8
GAVE_UP_MESSAGE = "Sorry, I couldn't finish looking that up. Try asking a narrower question."


class MissingAPIKey(Exception):
    pass


@dataclass
class Settings:
    model: str
    reasoning: str


def load_settings(model: str | None = None, reasoning: str | None = None) -> Settings:
    """Read .env, check for an API key, and pick the model and reasoning effort.

    Arguments win over .env (OPENAI_MODEL, OPENAI_REASONING_EFFORT), which wins
    over the defaults.
    """
    load_dotenv(PROJECT_ROOT / ".env")
    if not os.getenv("OPENAI_API_KEY"):
        raise MissingAPIKey(
            "OPENAI_API_KEY isn't set. Copy .env.example to .env and add your key."
        )
    return Settings(
        model=model or os.getenv("OPENAI_MODEL") or DEFAULT_MODEL,
        reasoning=reasoning or os.getenv("OPENAI_REASONING_EFFORT") or DEFAULT_REASONING,
    )


def make_client() -> OpenAI:
    return OpenAI()


def new_history() -> list:
    return [{"role": "system", "content": SYSTEM_PROMPT}]


def user_message(text: str) -> dict:
    return {"role": "user", "content": text}


def run_tool(name: str, arguments: dict | None) -> dict:
    """Run one tool call. Anything that goes wrong comes back as an error dict."""
    function = TOOL_FUNCTIONS.get(name)
    if function is None:
        return {"error": "tool_failed", "message": f"There is no tool named {name!r}."}
    if not isinstance(arguments, dict):
        return {"error": "tool_failed", "message": f"The arguments for {name} weren't a JSON object."}
    try:
        return function(**arguments)
    except Exception as error:
        return {"error": "tool_failed", "message": f"{name} failed: {type(error).__name__}: {error}"}


def _answer_text(response) -> str:
    """The final answer, leaving out any commentary message the model sent before it.

    response.output_text joins every message, so a commentary message and the
    final answer would print as one doubled answer.
    """
    final = [
        part.text
        for item in response.output
        if item.type == "message" and getattr(item, "phase", None) == "final_answer"
        for part in item.content
        if part.type == "output_text"
    ]
    return "".join(final) if final else response.output_text


def _parse_arguments(arguments: str) -> dict | None:
    try:
        parsed = json.loads(arguments)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


@dataclass
class Turn:
    answer: str
    items: list = field(default_factory=list)  # new history items: output items and tool results
    usage: list = field(default_factory=list)  # (model, ResponseUsage) per request
    finished: bool = True  # False when the round limit was hit


def run_turn(
    client,
    history: list,
    *,
    model: str = DEFAULT_MODEL,
    reasoning: str = DEFAULT_REASONING,
    on_tool_call: Callable[[str, dict], None] | None = None,
    on_tool_result: Callable[[str, dict, dict], None] | None = None,
) -> Turn:
    """Answer the last user message in history, running tools as the model asks.

    history is not changed; add Turn.items to it afterwards. on_tool_call is
    called with each tool's name and arguments before it runs, and
    on_tool_result with its name, arguments and result after it runs.
    """
    items: list = []
    usage: list = []

    for request in range(MAX_TOOL_ROUNDS + 1):
        response = client.responses.create(
            model=model,
            input=history + items,
            reasoning={"effort": reasoning},
            tools=TOOL_SCHEMAS,
        )
        items += response.output
        usage.append((response.model, response.usage))

        calls = [item for item in response.output if item.type == "function_call"]
        if not calls:
            answer = _answer_text(response) or "(The model returned no answer.)"
            return Turn(answer, items, usage)

        out_of_rounds = request == MAX_TOOL_ROUNDS
        for call in calls:
            if out_of_rounds:
                # Every call in the history needs a result, or the next request fails.
                result = {"error": "round_limit", "message": "Stopped: too many tool calls for one question."}
            else:
                arguments = _parse_arguments(call.arguments)
                if on_tool_call:
                    on_tool_call(call.name, arguments or {})
                result = run_tool(call.name, arguments)
                if on_tool_result:
                    on_tool_result(call.name, arguments or {}, result)
            items.append({
                "type": "function_call_output",
                "call_id": call.call_id,
                "output": json.dumps(result, ensure_ascii=False),
            })

    items.append({"role": "assistant", "content": GAVE_UP_MESSAGE})
    return Turn(GAVE_UP_MESSAGE, items, usage, finished=False)


def to_json(item) -> dict:
    """A history item as a plain dict, for saving transcripts."""
    if hasattr(item, "model_dump"):
        return item.model_dump(mode="json", exclude_none=True)
    return item
