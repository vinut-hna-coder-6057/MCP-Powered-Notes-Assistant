"""Offline tests for Groq/MCP orchestration; no live API calls are made."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from host.groq_host import (
    HostConfigurationError,
    _safe_error,
    convert_mcp_tool,
    convert_mcp_tools,
    load_host_config,
    run_groq_turn,
    run_terminal,
    validate_arguments,
)


def make_tool(name="add_numbers", schema=None):
    return SimpleNamespace(
        name=name,
        description=f"Description for {name}",
        input_schema=schema or {
            "type": "object",
            "properties": {
                "a": {"type": "integer"},
                "b": {"type": "integer"},
            },
            "required": ["a", "b"],
        },
    )


def make_call(name, arguments, call_id):
    serialized = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=serialized),
    )


def make_message(content=None, tool_calls=None):
    calls = tool_calls or []
    dumped = {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                },
            }
            for call in calls
        ],
    }
    return SimpleNamespace(
        content=content,
        tool_calls=calls,
        model_dump=lambda **_kwargs: dumped,
    )


def completion(message):
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def fake_groq(*responses):
    create = AsyncMock(side_effect=list(responses))
    return SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=create)
        )
    )


def test_single_and_collection_tool_conversion_and_validation() -> None:
    tool = make_tool()
    declaration = convert_mcp_tool(tool)
    declarations, discovered = convert_mcp_tools([tool])

    assert declaration == {
        "type": "function",
        "function": {
            "name": "add_numbers",
            "description": "Description for add_numbers",
            "parameters": tool.input_schema,
        },
    }
    assert declarations == [declaration]
    assert discovered == {"add_numbers": tool}
    assert validate_arguments(tool, {"a": 25, "b": 35}) is None
    assert "Missing required" in validate_arguments(tool, {"a": 25})
    assert "must be a integer" in validate_arguments(tool, {"a": "25", "b": 35})
    assert "Unknown arguments" in validate_arguments(
        tool, {"a": 25, "b": 35, "c": 1}
    )


@pytest.mark.anyio
async def test_multiple_tool_calls_and_follow_up_rounds() -> None:
    tools = [
        make_tool(),
        make_tool("list_notes", {"type": "object", "properties": {}, "required": []}),
        make_tool("get_note", {
            "type": "object",
            "properties": {"note_id": {"type": "integer"}},
            "required": ["note_id"],
        }),
    ]
    declarations, tool_map = convert_mcp_tools(tools)
    groq = fake_groq(
        completion(make_message(tool_calls=[
            make_call("add_numbers", {"a": 25, "b": 35}, "call-1"),
            make_call("list_notes", {}, "call-2"),
        ])),
        completion(make_message(tool_calls=[
            make_call("get_note", {"note_id": 1}, "call-3"),
        ])),
        completion(make_message("Added the numbers and checked the notes.")),
    )
    session = SimpleNamespace(call_tool=AsyncMock(side_effect=[
        SimpleNamespace(is_error=False, structured_content={"result": 60}, content=[]),
        SimpleNamespace(is_error=False, structured_content={"result": []}, content=[]),
        SimpleNamespace(is_error=False, structured_content={"result": {"id": 1}}, content=[]),
    ]))
    history = []

    answer = await run_groq_turn(
        groq, session, "test-model", history,
        "Add 25 and 35, then inspect note 1.", declarations, tool_map,
    )

    assert answer == "Added the numbers and checked the notes."
    assert groq.chat.completions.create.await_count == 3
    assert session.call_tool.await_count == 3
    assert [call.args[0] for call in session.call_tool.await_args_list] == [
        "add_numbers", "list_notes", "get_note"
    ]
    assert history[2]["role"] == "tool"
    assert history[2]["tool_call_id"] == "call-1"
    assert json.loads(history[2]["content"]) == {"output": 60}
    assert history[3]["tool_call_id"] == "call-2"
    assert history[-1] == {"role": "assistant", "content": "Added the numbers and checked the notes."}


@pytest.mark.anyio
async def test_invalid_json_unknown_tool_invalid_arguments_and_mcp_errors() -> None:
    tool = make_tool()
    declarations, tool_map = convert_mcp_tools([tool])
    groq = fake_groq(
        completion(make_message(tool_calls=[
            make_call("add_numbers", "{not-json", "bad-json"),
            make_call("unknown_tool", {}, "unknown"),
            make_call("add_numbers", {"a": 5}, "invalid-args"),
        ])),
        completion(make_message(tool_calls=[
            make_call("add_numbers", {"a": 5, "b": 6}, "mcp-error"),
        ])),
        completion(make_message("The tool reported an error.")),
    )
    session = SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(
        is_error=True,
        structured_content=None,
        content=[SimpleNamespace(text="MCP validation failed")],
    )))
    history = []

    answer = await run_groq_turn(
        groq, session, "test-model", history, "Try the tool.", declarations, tool_map
    )

    assert answer == "The tool reported an error."
    assert session.call_tool.await_count == 1
    first_responses = [json.loads(item["content"]) for item in history if item["role"] == "tool"][:3]
    assert "valid JSON" in first_responses[0]["error"]
    assert "Unknown MCP tool" in first_responses[1]["error"]
    assert "Missing required arguments" in first_responses[2]["error"]
    assert json.loads(history[-2]["content"]) == {"error": ["MCP validation failed"]}


@pytest.mark.anyio
async def test_empty_completion_and_empty_assistant_content() -> None:
    declarations, tool_map = convert_mcp_tools([make_tool()])
    session = SimpleNamespace(call_tool=AsyncMock())

    no_choices = await run_groq_turn(
        fake_groq(SimpleNamespace(choices=[])), session, "test-model", [],
        "Say something.", declarations, tool_map,
    )
    empty_text = await run_groq_turn(
        fake_groq(completion(make_message(""))), session, "test-model", [],
        "Say something.", declarations, tool_map,
    )

    assert no_choices == "Groq returned no response choices."
    assert empty_text == "Groq returned an empty response."


@pytest.mark.anyio
async def test_stage8_resource_and_prompt_commands_reuse_session() -> None:
    groq = fake_groq(
        completion(make_message("The note is about MCP.")),
        completion(make_message("Here is a study guide.")),
    )
    prompt = SimpleNamespace(
        name="study_guide",
        description="Study guide instructions",
        arguments=[SimpleNamespace(name="topic", required=True)],
    )
    session = SimpleNamespace(
        list_resources=AsyncMock(return_value=SimpleNamespace(resources=[])),
        list_resource_templates=AsyncMock(return_value=SimpleNamespace(resource_templates=[])),
        list_prompts=AsyncMock(return_value=SimpleNamespace(prompts=[prompt])),
        read_resource=AsyncMock(return_value=SimpleNamespace(
            contents=[SimpleNamespace(text='{"id": 1, "title": "MCP"}')]
        )),
        get_prompt=AsyncMock(return_value=SimpleNamespace(messages=[
            SimpleNamespace(role="user", content=SimpleNamespace(text="Create a guide about MCP."))
        ])),
        call_tool=AsyncMock(),
    )
    declarations, tool_map = convert_mcp_tools([make_tool()])
    inputs = iter([
        "/read notes://1",
        "Explain this note.",
        "/prompt study_guide topic=MCP",
        "/quit",
    ])
    output = []

    await run_terminal(
        session, groq, "test-model", declarations, tool_map,
        input_fn=lambda _prompt: next(inputs),
        output_fn=output.append,
    )

    assert any("Resource content added" in line for line in output)
    first_messages = groq.chat.completions.create.await_args_list[0].kwargs["messages"]
    assert "MCP resource notes://1" in first_messages[0]["content"]
    assert "Explain this note." in first_messages[0]["content"]
    session.get_prompt.assert_awaited_once_with("study_guide", arguments={"topic": "MCP"})
    second_messages = groq.chat.completions.create.await_args_list[1].kwargs["messages"]
    assert any("Create a guide about MCP." in item.get("content", "") for item in second_messages)
    assert groq.chat.completions.create.await_count == 2


def test_groq_configuration_and_secret_redaction(monkeypatch) -> None:
    monkeypatch.setattr("host.groq_host.load_dotenv", lambda *_args, **_kwargs: None)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    with pytest.raises(HostConfigurationError, match="GROQ_API_KEY is missing"):
        load_host_config()

    monkeypatch.setenv("GROQ_API_KEY", "test-secret-value")
    message = _safe_error(RuntimeError("request failed with test-secret-value"))
    assert "test-secret-value" not in message
    assert "[redacted]" in message
