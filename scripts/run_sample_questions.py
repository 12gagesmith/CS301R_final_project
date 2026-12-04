"""Run the SPEC.md sample questions through the chat loop and save the conversations.

Each question runs in a fresh conversation; multi-turn ones (#9, #13) send
their turns in order. Results go to runs/<timestamp>/:

- transcripts.json: every conversation's full history, including tool calls
  and results, plus token counts. For the LLM-as-judge step later.
- transcripts.md: the same conversations to read, with one line per tool call.

There is no grading: read transcripts.md against the "expected" notes.

    .venv/bin/python scripts/run_sample_questions.py            # all 16
    .venv/bin/python scripts/run_sample_questions.py --only 6 7
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openai import OpenAIError  # noqa: E402

from pokeguide.agent import (  # noqa: E402
    PROJECT_ROOT,
    SYSTEM_PROMPT,
    MissingAPIKey,
    load_settings,
    make_client,
    new_history,
    run_turn,
    to_json,
    user_message,
)
from pokeguide.chat import format_tool_call  # noqa: E402

QUESTIONS_FILE = Path(__file__).with_name("sample_questions.json")


def load_questions(only: list[int] | None = None) -> list[dict]:
    questions = json.loads(QUESTIONS_FILE.read_text())
    if only:
        unknown = set(only) - {q["id"] for q in questions}
        if unknown:
            raise SystemExit(f"No sample question with id {sorted(unknown)}")
        questions = [q for q in questions if q["id"] in only]
    return questions


def run_question(client, question: dict, model: str, reasoning: str) -> dict:
    history = new_history()
    answers = []
    tool_calls = []
    input_tokens = output_tokens = 0
    error = None

    for turn_number, text in enumerate(question["turns"], start=1):
        message = user_message(text)
        try:
            turn = run_turn(
                client,
                history + [message],
                model=model,
                reasoning=reasoning,
                on_tool_call=lambda name, args, n=turn_number: tool_calls.append(
                    {"turn": n, "name": name, "arguments": args}
                ),
            )
        except OpenAIError as e:
            error = f"{type(e).__name__}: {e}"
            break
        history += [message] + turn.items
        answers.append(turn.answer)
        for _, usage in turn.usage:
            if usage is None:
                continue
            input_tokens += usage.input_tokens
            output_tokens += usage.output_tokens

    return {
        **question,
        "answers": answers,
        "tool_calls": tool_calls,
        "history": [to_json(item) for item in history[1:]],  # the system prompt is saved once, at the top
        "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        "error": error,
    }


def to_markdown(run: dict) -> str:
    lines = [
        f"# Sample-question run {run['started']}",
        "",
        f"Model: `{run['model']}`, reasoning effort: `{run['reasoning']}`",
        "",
    ]
    for result in run["results"]:
        lines += [f"## #{result['id']}: {result['turns'][0]}", "", f"Expected: {result['expected']}", ""]
        for turn_number, text in enumerate(result["turns"], start=1):
            lines += [f"**User:** {text}", ""]
            calls = [c for c in result["tool_calls"] if c["turn"] == turn_number]
            if calls:
                lines += ["```"] + [format_tool_call(c["name"], c["arguments"]) for c in calls] + ["```", ""]
            if turn_number <= len(result["answers"]):
                lines += ["**Guide:**", "", result["answers"][turn_number - 1], ""]
        if result["error"]:
            lines += [f"**Error:** {result['error']}", ""]
        usage = result["usage"]
        lines += [f"_Tokens: {usage['input_tokens']} in, {usage['output_tokens']} out_", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", type=int, nargs="+", metavar="ID", help="run only these question ids")
    parser.add_argument("--model", help="OpenAI model (default: OPENAI_MODEL in .env, else gpt-6-luna)")
    parser.add_argument("--reasoning", help="reasoning effort (default: OPENAI_REASONING_EFFORT in .env, else low)")
    parser.add_argument("--out", type=Path, default=PROJECT_ROOT / "runs", help="folder for run results")
    args = parser.parse_args()

    questions = load_questions(args.only)
    try:
        settings = load_settings(args.model, args.reasoning)
    except MissingAPIKey as error:
        print(error, file=sys.stderr)
        return 1

    client = make_client()
    started = datetime.now()
    results = []
    for question in questions:
        print(f"#{question['id']}: {question['turns'][0]}", end=" ", flush=True)
        result = run_question(client, question, settings.model, settings.reasoning)
        results.append(result)
        status = f"error: {result['error']}" if result["error"] else f"{len(result['tool_calls'])} tool calls"
        print(f"({status})")

    run = {
        "started": started.isoformat(timespec="seconds"),
        "model": settings.model,
        "reasoning": settings.reasoning,
        "system_prompt": SYSTEM_PROMPT,
        "results": results,
    }
    folder = args.out / started.strftime("%Y-%m-%d_%H-%M-%S")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "transcripts.json").write_text(json.dumps(run, indent=2, ensure_ascii=False) + "\n")
    (folder / "transcripts.md").write_text(to_markdown(run))

    total_in = sum(r["usage"]["input_tokens"] for r in results)
    total_out = sum(r["usage"]["output_tokens"] for r in results)
    print(f"Saved to {folder} ({total_in} input tokens, {total_out} output tokens)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
