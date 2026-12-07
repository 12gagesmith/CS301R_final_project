"""Tests for the chat loop in pokeguide/agent.py, with a fake OpenAI client.

No API calls and no API key needed. The tools are replaced with stubs, so
these don't need the database either.
"""

import json
from types import SimpleNamespace

import pytest
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

from pokeguide import agent
from pokeguide.agent import (
    GAVE_UP_MESSAGE,
    MAX_TOOL_ROUNDS,
    MissingAPIKey,
    load_settings,
    new_history,
    run_turn,
    to_json,
    user_message,
)
from pokeguide.chat import describe_tool_call, format_tool_call


# Fakes ---------------------------------------------------------------------------------

def call(tool, call_id="call_1", /, **arguments):
    return ResponseFunctionToolCall(
        type="function_call", name=tool, call_id=call_id, arguments=json.dumps(arguments)
    )


def bad_call(name, arguments, call_id="call_1"):
    return ResponseFunctionToolCall(type="function_call", name=name, call_id=call_id, arguments=arguments)


def text(answer, phase=None):
    return ResponseOutputMessage(
        id="msg_1",
        type="message",
        role="assistant",
        status="completed",
        phase=phase,
        content=[ResponseOutputText(type="output_text", text=answer, annotations=[])],
    )


def response(*output):
    answer = "".join(
        part.text for item in output if item.type == "message" for part in item.content
    )
    usage = SimpleNamespace(input_tokens=10, output_tokens=5)
    return SimpleNamespace(output=list(output), output_text=answer, model="fake-model", usage=usage)


class FakeClient:
    """Returns the scripted responses in order and records every request."""

    def __init__(self, *responses, repeat_last=False):
        self._responses = list(responses)
        self._repeat_last = repeat_last
        self.requests = []
        self.responses = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.requests.append({**kwargs, "input": list(kwargs["input"])})
        if self._repeat_last and len(self._responses) == 1:
            return self._responses[0]
        return self._responses.pop(0)


@pytest.fixture
def stub_tools(monkeypatch):
    """Replace the real tools with stubs that record their calls."""
    calls = []

    def get_pokemon(name, game=None):
        calls.append(("get_pokemon", name, game))
        return {"name": name, "types": ["Ghost", "Poison"]}

    def get_type_matchups(types, game=None):
        calls.append(("get_type_matchups", types, game))
        return {"types": types}

    def crashes(name):
        raise ValueError("boom")

    monkeypatch.setattr(agent, "TOOL_FUNCTIONS", {
        "get_pokemon": get_pokemon,
        "get_type_matchups": get_type_matchups,
        "crashes": crashes,
    })
    return calls


def ask(text_):
    return new_history() + [user_message(text_)]


def outputs(request):
    """{call_id: parsed output} for the tool results sent in a request."""
    return {
        item["call_id"]: json.loads(item["output"])
        for item in request["input"]
        if isinstance(item, dict) and item.get("type") == "function_call_output"
    }


# The loop ------------------------------------------------------------------------------

def test_text_answer_ends_the_loop(stub_tools):
    client = FakeClient(response(text("Hi! Ask me about Pokémon.")))
    turn = run_turn(client, ask("hello"))

    assert turn.answer == "Hi! Ask me about Pokémon."
    assert turn.finished
    assert len(client.requests) == 1
    assert stub_tools == []


def test_request_sends_history_tools_model_and_reasoning(stub_tools):
    client = FakeClient(response(text("ok")))
    history = ask("hello")
    run_turn(client, history, model="some-model", reasoning="low")

    request = client.requests[0]
    assert request["input"] == history
    assert request["model"] == "some-model"
    assert request["reasoning"] == {"effort": "low"}
    assert [t["name"] for t in request["tools"]] == [t["name"] for t in agent.TOOL_SCHEMAS]


def test_tool_call_runs_and_result_is_sent_back(stub_tools):
    client = FakeClient(
        response(call("get_pokemon", name="Gengar", game=None)),
        response(text("Gengar is Ghost/Poison.")),
    )
    turn = run_turn(client, ask("What type is Gengar?"))

    assert stub_tools == [("get_pokemon", "Gengar", None)]
    assert outputs(client.requests[1]) == {"call_1": {"name": "Gengar", "types": ["Ghost", "Poison"]}}
    assert turn.answer == "Gengar is Ghost/Poison."
    assert len(turn.usage) == 2


def test_several_calls_in_one_round_all_run_in_order(stub_tools):
    client = FakeClient(
        response(
            call("get_pokemon", "call_a", name="Gengar", game=None),
            call("get_type_matchups", "call_b", types=["ghost", "poison"], game=None),
        ),
        response(text("done")),
    )
    run_turn(client, ask("counter to Gengar?"))

    assert [c[0] for c in stub_tools] == ["get_pokemon", "get_type_matchups"]
    sent = [i for i in client.requests[1]["input"] if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert [i["call_id"] for i in sent] == ["call_a", "call_b"]


def test_chained_calls_over_several_rounds(stub_tools):
    client = FakeClient(
        response(call("get_pokemon", "call_a", name="Gengar", game=None)),
        response(call("get_type_matchups", "call_b", types=["ghost", "poison"], game=None)),
        response(text("Use a Dark type.")),
    )
    turn = run_turn(client, ask("counter to Gengar?"))

    assert len(client.requests) == 3
    assert turn.answer == "Use a Dark type."
    # The last request carries both earlier rounds.
    assert set(outputs(client.requests[2])) == {"call_a", "call_b"}


def test_on_tool_call_gets_name_and_arguments(stub_tools):
    seen = []
    client = FakeClient(response(call("get_pokemon", name="Gengar", game="red")), response(text("ok")))
    run_turn(client, ask("Gengar in Red"), on_tool_call=lambda name, args: seen.append((name, args)))

    assert seen == [("get_pokemon", {"name": "Gengar", "game": "red"})]


def test_on_tool_result_follows_each_call_with_its_result(stub_tools):
    seen = []
    client = FakeClient(
        response(
            call("get_pokemon", "call_1", name="Gengar", game=None),
            call("crashes", "call_2", name="Gengar"),
        ),
        response(text("ok")),
    )
    run_turn(
        client,
        ask("Gengar"),
        on_tool_call=lambda name, args: seen.append(("call", name)),
        on_tool_result=lambda name, args, result: seen.append(("result", name, args, result)),
    )

    assert seen == [
        ("call", "get_pokemon"),
        ("result", "get_pokemon", {"name": "Gengar", "game": None}, {"name": "Gengar", "types": ["Ghost", "Poison"]}),
        ("call", "crashes"),
        ("result", "crashes", {"name": "Gengar"}, outputs(client.requests[1])["call_2"]),
    ]
    assert seen[-1][3]["error"] == "tool_failed"


def test_round_limit(stub_tools):
    client = FakeClient(response(call("get_pokemon", name="Gengar", game=None)), repeat_last=True)
    turn = run_turn(client, ask("loop forever"))

    assert not turn.finished
    assert turn.answer == GAVE_UP_MESSAGE
    assert len(stub_tools) == MAX_TOOL_ROUNDS
    assert len(client.requests) == MAX_TOOL_ROUNDS + 1
    # The history stays valid for the next request: every call has a result,
    # and it ends with the message the user saw.
    call_ids = [i.call_id for i in turn.items if getattr(i, "type", None) == "function_call"]
    result_ids = [i["call_id"] for i in turn.items if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert len(call_ids) == len(result_ids) == MAX_TOOL_ROUNDS + 1
    assert json.loads(turn.items[-2]["output"])["error"] == "round_limit"
    assert turn.items[-1] == {"role": "assistant", "content": GAVE_UP_MESSAGE}


@pytest.mark.parametrize("bad", [
    call("crashes", name="x"),
    call("no_such_tool", name="x"),
    bad_call("get_pokemon", "{not json"),
    bad_call("get_pokemon", '["a list"]'),
    call("get_pokemon", wrong_argument="x"),
])
def test_tool_failures_come_back_as_errors(stub_tools, bad):
    client = FakeClient(response(bad), response(text("Sorry, that lookup failed.")))
    turn = run_turn(client, ask("question"))

    result = outputs(client.requests[1])["call_1"]
    assert result["error"] == "tool_failed"
    assert result["message"]
    assert turn.answer == "Sorry, that lookup failed."


def test_history_is_not_changed(stub_tools):
    client = FakeClient(response(call("get_pokemon", name="Gengar", game=None)), response(text("ok")))
    history = ask("Gengar?")
    before = list(history)
    turn = run_turn(client, history)

    assert history == before
    assert [getattr(i, "type", None) or i.get("type") for i in turn.items] == [
        "function_call", "function_call_output", "message",
    ]


def test_commentary_is_left_out_of_the_answer(stub_tools):
    client = FakeClient(response(
        text("Which game are you playing?", phase="commentary"),
        text("Which game are you playing?", phase="final_answer"),
    ))
    assert run_turn(client, ask("Where can I catch Pikachu?")).answer == "Which game are you playing?"


def test_empty_answer_gets_a_placeholder(stub_tools):
    client = FakeClient(response())
    assert run_turn(client, ask("hello")).answer == "(The model returned no answer.)"


def test_to_json_turns_items_into_dicts():
    item = to_json(call("get_pokemon", name="Gengar", game=None))
    assert item == {
        "type": "function_call", "name": "get_pokemon", "call_id": "call_1",
        "arguments": '{"name": "Gengar", "game": null}',
    }
    assert to_json({"role": "user", "content": "hi"}) == {"role": "user", "content": "hi"}


# Settings ------------------------------------------------------------------------------

@pytest.fixture
def no_env_file(monkeypatch, tmp_path):
    monkeypatch.setattr(agent, "PROJECT_ROOT", tmp_path)
    for name in ("OPENAI_API_KEY", "OPENAI_MODEL", "OPENAI_REASONING_EFFORT"):
        monkeypatch.delenv(name, raising=False)


def test_missing_api_key(no_env_file):
    with pytest.raises(MissingAPIKey, match="OPENAI_API_KEY"):
        load_settings()


def test_settings_defaults_env_file_and_arguments(no_env_file, tmp_path):
    (tmp_path / ".env").write_text("OPENAI_API_KEY=test-key\nOPENAI_MODEL=model-from-env\n")
    settings = load_settings()
    assert (settings.model, settings.reasoning) == ("model-from-env", agent.DEFAULT_REASONING)

    settings = load_settings(model="model-from-flag", reasoning="low")
    assert (settings.model, settings.reasoning) == ("model-from-flag", "low")


# Terminal display ----------------------------------------------------------------------

def test_tool_call_line():
    assert format_tool_call("get_pokemon", {"name": "Gengar", "game": None}) == '→ get_pokemon(name="Gengar")'
    assert (
        format_tool_call("get_type_matchups", {"types": ["ghost", "poison"], "game": "Red"})
        == '→ get_type_matchups(types=["ghost", "poison"], game="Red")'
    )
    assert format_tool_call("get_pokemon", {}) == "→ get_pokemon()"
    assert describe_tool_call("get_pokemon", {"name": "Gengar", "game": None}) == 'get_pokemon(name="Gengar")'


def test_sample_questions_file():
    questions = json.loads((agent.PROJECT_ROOT / "scripts" / "sample_questions.json").read_text())
    assert [q["id"] for q in questions] == list(range(1, 17))
    assert all(q["turns"] and q["expected"] for q in questions)
    assert [q["turns"] for q in questions if len(q["turns"]) > 1] == [
        ["What type is Charmander?", "What about its evolutions?"],
        ["How do I beat Misty?", "Red"],
        ["How do I get through Rock Tunnel?", "Red"],
        ["Where can I catch Pikachu?", "Red", "What about Bulbasaur?"],
    ]
