"""Tests for the web chat in pokeguide/web.py, with the fake OpenAI client from test_agent.

No API calls, no API key and no browser needed: these check what the page is
given to show, not how Gradio draws it.
"""

import json
from types import SimpleNamespace

import gradio as gr
import httpx
import openai
import pytest

from pokeguide.agent import Settings, new_history
from pokeguide.web import EXAMPLES, answer, ask, build_app, start_chat
from test_agent import FakeClient, call, response, stub_tools, text  # noqa: F401 (stub_tools is a fixture)

SETTINGS = Settings(model="fake-model", reasoning="low")


def run(client, text_, chat=None, history=None, show_tools=False):
    """Every (chat, history) the page would be shown while answering text_, after asking it."""
    asked = ask(chat or [], text_)
    return list(answer(client, SETTINGS, asked, history or new_history(), text_, show_tools=show_tools))


def failing_client(error):
    def create(**kwargs):
        raise error

    return SimpleNamespace(responses=SimpleNamespace(create=create))


def connection_error():
    return openai.APIConnectionError(request=httpx.Request("POST", "https://api.openai.com/v1/responses"))


def box_json(message):
    content = message["content"]
    assert content.startswith("```json\n") and content.endswith("\n```")
    return json.loads(content.removeprefix("```json\n").removesuffix("\n```"))


def test_asking_adds_the_question_to_the_page():
    chat = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello!"}]

    assert ask(chat, "What type is Gengar?") == chat + [{"role": "user", "content": "What type is Gengar?"}]
    assert len(chat) == 2


def test_tool_calls_are_hidden_by_default_but_kept_in_history(stub_tools):
    client = FakeClient(
        response(call("get_pokemon", name="Gengar", game=None)),
        response(text("Gengar is Ghost/Poison.")),
    )
    steps = run(client, "What type is Gengar?")

    # One change only, the answer, so Gradio's "•••" shows until then.
    assert [chat for chat, _ in steps] == [
        [
            {"role": "user", "content": "What type is Gengar?"},
            {"role": "assistant", "content": "Gengar is Ghost/Poison."},
        ],
    ]
    history = steps[-1][1]
    assert len(history) == 5  # system, question, tool call, tool result, answer
    assert history[2].type == "function_call"
    assert history[3]["type"] == "function_call_output"


def test_tool_call_shows_as_a_box_then_fills_with_its_result(stub_tools):
    client = FakeClient(
        response(call("get_pokemon", name="Gengar", game=None)),
        response(text("Gengar is Ghost/Poison.")),
    )
    steps = [chat for chat, _ in run(client, "What type is Gengar?", show_tools=True)]

    assert all(chat[0] == {"role": "user", "content": "What type is Gengar?"} for chat in steps)

    running = steps[0][-1]
    assert running["metadata"] == {"title": 'get_pokemon(name="Gengar")', "status": "pending"}
    assert running["content"] == ""

    finished = steps[1][-1]
    assert finished["metadata"] == {"title": 'get_pokemon(name="Gengar")', "status": "done"}
    assert box_json(finished) == {"name": "Gengar", "types": ["Ghost", "Poison"]}

    assert steps[2][1:] == [finished, {"role": "assistant", "content": "Gengar is Ghost/Poison."}]
    assert len(steps) == 3


def test_several_tool_calls_get_a_box_each(stub_tools):
    client = FakeClient(
        response(
            call("get_pokemon", "call_1", name="Gengar", game=None),
            call("get_type_matchups", "call_2", types=["ghost", "poison"], game=None),
        ),
        response(text("ok")),
    )
    chat, _ = run(client, "Counter to Gengar?", show_tools=True)[-1]

    boxes = [message for message in chat if "metadata" in message]
    assert [box["metadata"]["title"] for box in boxes] == [
        'get_pokemon(name="Gengar")',
        'get_type_matchups(types=["ghost", "poison"])',
    ]
    assert all(box["metadata"]["status"] == "done" for box in boxes)
    assert box_json(boxes[1]) == {"types": ["ghost", "poison"]}


def test_tool_errors_show_in_the_box(stub_tools):
    client = FakeClient(response(call("crashes", name="Gengar")), response(text("Sorry.")))
    chat, _ = run(client, "Gengar?", show_tools=True)[-1]

    assert box_json(chat[1])["error"] == "tool_failed"


def test_history_carries_into_the_next_question(stub_tools):
    client = FakeClient(
        response(call("get_pokemon", name="Charmander", game=None)),
        response(text("Charmander is Fire.")),
        response(text("It evolves into Charmeleon.")),
    )
    chat, history = run(client, "What type is Charmander?")[-1]
    assert history[0] == new_history()[0]
    assert history[1] == {"role": "user", "content": "What type is Charmander?"}
    assert len(history) == 5  # system, question, tool call, tool result, answer

    chat, history = run(client, "What about its evolutions?", chat, history)[-1]

    assert client.requests[2]["input"] == history[:5] + [{"role": "user", "content": "What about its evolutions?"}]
    assert chat[-1] == {"role": "assistant", "content": "It evolves into Charmeleon."}
    assert len(chat) == 4  # question, answer, question, answer


def test_openai_error_is_a_reply_and_the_question_isnt_kept():
    history = new_history()
    steps = run(failing_client(connection_error()), "What type is Gengar?", history=history)
    chat, kept = steps[-1]

    assert chat[-1]["role"] == "assistant"
    assert chat[-1]["content"].startswith("Couldn't reach OpenAI (APIConnectionError: ")
    assert chat[-1]["content"].endswith("Try again.")
    assert kept == history


def test_other_errors_are_raised():
    with pytest.raises(ZeroDivisionError):
        run(failing_client(ZeroDivisionError("bug")), "What type is Gengar?")


def test_start_chat_is_empty_with_a_fresh_history():
    chat, history = start_chat()

    assert chat == []
    assert history == new_history()


def test_page_has_the_eight_examples_with_a_label():
    app = build_app(FakeClient(), SETTINGS)
    (chatbot,) = [block for block in app.blocks.values() if isinstance(block, gr.Chatbot)]

    assert chatbot.placeholder == "Example questions:"
    assert [example["text"] for example in chatbot.examples] == EXAMPLES
    assert len(EXAMPLES) == 8
    # The three walkthrough questions come first, each naming its game.
    assert EXAMPLES[:3] == [
        "How do I beat Misty in Blue?",
        "How do I get HM01 Cut in Yellow?",
        "How do I get past the tree blocking Route 36 in Gold?",
    ]
