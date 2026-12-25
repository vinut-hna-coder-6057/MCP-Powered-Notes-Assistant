"""End-to-end Streamable HTTP tests using the official MCP Python SDK client."""

import anyio
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from client.client import execute_command, interactive_menu
from host.groq_host import convert_mcp_tools, run_groq_turn


ROOT = Path(__file__).resolve().parents[1]
SERVER_FILE = ROOT / "server" / "server.py"
HOST = "127.0.0.1"


def tool_payload(result):
    """Read either structured MCP output or the SDK's JSON text representation."""
    if result.structured_content is not None:
        payload = result.structured_content
    else:
        payload = json.loads(result.content[0].text)
    return payload.get("result", payload) if isinstance(payload, dict) else payload


def content_records(result):
    """Lists are returned as one JSON text content item per note in MCP."""
    return [json.loads(item.text) for item in result.content]


def start_server(port: int, database_path: Path) -> subprocess.Popen:
    env = os.environ.copy()
    env["MCP_NOTES_DB_PATH"] = str(database_path)
    process = subprocess.Popen(
        [sys.executable, str(SERVER_FILE), "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    for _ in range(50):
        if process.poll() is not None:
            raise RuntimeError(f"MCP server exited with status {process.returncode}")
        try:
            with socket.create_connection((HOST, port), timeout=0.2):
                return process
        except OSError:
            time.sleep(0.1)
    process.terminate()
    process.wait(timeout=5)
    raise RuntimeError("MCP server did not open its HTTP port")


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        process.wait(timeout=5)


def test_streamable_http_tools_and_sqlite_persistence(tmp_path: Path) -> None:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        port = probe.getsockname()[1]
    url = f"http://{HOST}:{port}/mcp"
    database_path = tmp_path / "notes.sqlite3"

    async def exercise_server() -> None:
        process = start_server(port, database_path)
        try:
            # The fixture terminates this disposable server process directly, so
            # an MCP DELETE session request is unnecessary during HTTP teardown.
            async with streamable_http_client(
                url, terminate_on_close=False
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    initialized = await session.initialize()
                    assert initialized.server_info.name == "Notes Assistant"

                    tools = await session.list_tools()
                    tool_map = {tool.name: tool for tool in tools.tools}
                    assert set(tool_map) == {
                        "add_numbers", "create_note", "list_notes", "get_note"
                    }
                    assert tool_map["create_note"].input_schema["required"] == [
                        "title", "content"
                    ]

                    groq_tools, groq_tool_map = convert_mcp_tools(tools.tools)
                    call = SimpleNamespace(
                        id="e2e-call",
                        function=SimpleNamespace(
                            name="add_numbers", arguments='{"a":25,"b":35}'
                        ),
                    )
                    assistant_call = SimpleNamespace(
                        content=None,
                        tool_calls=[call],
                        model_dump=lambda **_kwargs: {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "e2e-call",
                                "type": "function",
                                "function": {
                                    "name": "add_numbers",
                                    "arguments": '{"a":25,"b":35}',
                                },
                            }],
                        },
                    )
                    call_response = SimpleNamespace(
                        choices=[SimpleNamespace(message=assistant_call)]
                    )
                    final_response = SimpleNamespace(choices=[SimpleNamespace(
                        message=SimpleNamespace(content="The sum is 60.", tool_calls=None)
                    )])
                    fake_groq = SimpleNamespace(chat=SimpleNamespace(
                        completions=SimpleNamespace(
                            create=AsyncMock(side_effect=[call_response, final_response])
                        )
                    ))
                    groq_history = []
                    final_text = await run_groq_turn(
                        fake_groq, session, "test-model", groq_history,
                        "Add 25 and 35.", groq_tools, groq_tool_map,
                    )
                    assert final_text == "The sum is 60."
                    assert json.loads(groq_history[2]["content"]) == {"output": 60}

                    total = await session.call_tool(
                        "add_numbers", arguments={"a": 10, "b": 20}
                    )
                    assert not total.is_error
                    assert total.content[0].text == "30"
                    invalid_total = await session.call_tool(
                        "add_numbers", arguments={"a": "ten", "b": 20}
                    )
                    assert invalid_total.is_error

                    created = await session.call_tool(
                        "create_note",
                        arguments={"title": "HTTP test", "content": "Saved through MCP"},
                    )
                    assert not created.is_error
                    note = tool_payload(created)
                    note_id = note["id"]

                    listed = await session.call_tool("list_notes", arguments={})
                    assert any(n["id"] == note_id for n in content_records(listed))

                    retrieved = await session.call_tool(
                        "get_note", arguments={"note_id": note_id}
                    )
                    assert tool_payload(retrieved)["title"] == "HTTP test"

                    missing = await session.call_tool(
                        "get_note", arguments={"note_id": 999999}
                    )
                    assert "not found" in tool_payload(missing)["error"]

                    invalid_note = await session.call_tool(
                        "create_note", arguments={"title": "  ", "content": "text"}
                    )
                    assert "cannot be empty" in tool_payload(invalid_note)["error"]

                    resources = await session.list_resources()
                    assert resources.resources == []
                    templates = await session.list_resource_templates()
                    assert len(templates.resource_templates) == 1
                    assert templates.resource_templates[0].uri_template == "notes://{note_id}"

                    resource = await session.read_resource(f"notes://{note_id}")
                    resource_note = json.loads(resource.contents[0].text)
                    assert resource_note["id"] == note_id
                    invalid_resource = await session.read_resource("notes://not-an-integer")
                    assert "Invalid note ID" in invalid_resource.contents[0].text

                    prompts = await session.list_prompts()
                    prompt_map = {prompt.name: prompt for prompt in prompts.prompts}
                    assert set(prompt_map) == {
                        "summarize_notes", "analyze_note", "study_guide"
                    }
                    assert len(prompts.prompts) == 3
                    assert [a.name for a in prompt_map["summarize_notes"].arguments] == [
                        "topic"
                    ]
                    assert [a.name for a in prompt_map["analyze_note"].arguments] == [
                        "note_id"
                    ]
                    assert all(
                        argument.required
                        for prompt in prompts.prompts
                        for argument in prompt.arguments
                    )
                    try:
                        await execute_command(
                            session,
                            argparse.Namespace(
                                command="get_prompt",
                                prompt_name="study_guide",
                                topic=None,
                                note_id=None,
                            ),
                        )
                    except ValueError as exc:
                        assert "requires: topic" in str(exc)
                    else:
                        raise AssertionError("Missing required prompt argument was accepted")
                    prompt_arguments = {
                        "summarize_notes": {"topic": "MCP"},
                        "analyze_note": {"note_id": str(note_id)},
                        "study_guide": {"topic": "MCP"},
                    }
                    for name, arguments in prompt_arguments.items():
                        prompt_result = await session.get_prompt(name, arguments=arguments)
                        assert len(prompt_result.messages) == 1
                        assert prompt_result.messages[0].role == "user"
                        assert prompt_result.messages[0].content.text
                    assert "MCP" in prompt_result.messages[0].content.text

                    # This exercises menu validation and multiple calls in the same session.
                    inputs = iter(["bad", "1", "10", "20", "9"])
                    await interactive_menu(session, lambda _prompt: next(inputs))
        finally:
            stop_server(process)

        # Reopen the same SQLite file from a new server process and verify persistence.
        process = start_server(port, database_path)
        try:
            async with streamable_http_client(
                url, terminate_on_close=False
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    persisted = await session.call_tool(
                        "list_notes", arguments={}
                    )
                    notes = content_records(persisted)
                    assert any(n["title"] == "HTTP test" for n in notes)
        finally:
            stop_server(process)

    anyio.run(exercise_server)
