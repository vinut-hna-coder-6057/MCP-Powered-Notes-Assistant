
"""Groq host for the local Notes Assistant MCP server.

Stage 7: Groq function calling through MCP tools.
Stage 8: MCP resources, resource templates, and prompts.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
import shlex
from typing import Any, Callable, Mapping

from dotenv import load_dotenv
from groq import AsyncGroq
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


ROOT = Path(__file__).resolve().parents[1]
SERVER_URL = "http://127.0.0.1:8000/mcp"
MAX_TOOL_ROUNDS = 8
MAX_TOOL_CALLS_PER_ROUND = 8


class HostConfigurationError(RuntimeError):
    """Raised when required configuration is missing."""


def load_host_config() -> tuple[str, str]:
    """Load Groq API key and model."""
    load_dotenv(ROOT / ".env")

    api_key = os.getenv("GROQ_API_KEY", "").strip()
    model = os.getenv("GROQ_MODEL", "").strip()

    if not api_key:
        raise HostConfigurationError(
            "GROQ_API_KEY is missing. Set it in your .env file."
        )

    if not model:
        raise HostConfigurationError(
            "GROQ_MODEL is missing. Set a supported Groq model in your .env file."
        )

    return api_key, model


def convert_mcp_tool(tool) -> dict[str, Any]:
    """Convert an MCP tool into Groq's OpenAI-compatible function format."""
    schema = tool.input_schema

    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError(
            f"MCP tool {tool.name!r} has no object input schema."
        )

    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": schema,
        },
    }


def convert_mcp_tools(tools) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build Groq function declarations from discovered MCP tools."""
    by_name = {tool.name: tool for tool in tools}
    declarations = [convert_mcp_tool(tool) for tool in tools]
    return declarations, by_name


def validate_arguments(tool, arguments: Any) -> str | None:
    """Validate function arguments against the MCP input schema."""
    if not isinstance(arguments, Mapping):
        return "Function arguments must be a JSON object."

    schema = tool.input_schema
    properties = schema.get("properties", {})
    required = schema.get("required", [])

    missing = [name for name in required if name not in arguments]
    if missing:
        return f"Missing required arguments: {', '.join(missing)}"

    unknown = [name for name in arguments if name not in properties]
    if unknown:
        return f"Unknown arguments: {', '.join(str(x) for x in unknown)}"

    expected_types = {
        "string": lambda v: isinstance(v, str),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "object": lambda v: isinstance(v, Mapping),
        "array": lambda v: isinstance(v, list),
    }

    for name, value in arguments.items():
        expected = properties.get(name, {}).get("type")
        checker = expected_types.get(expected)

        if checker and not checker(value):
            return f"Argument {name!r} must be a {expected}."

    return None


def mcp_result_payload(result) -> dict[str, Any]:
    """Convert an MCP result into JSON-safe data for Groq."""
    if result.is_error:
        return {
            "error": [
                getattr(item, "text", str(item))
                for item in result.content
            ]
        }

    structured = result.structured_content

    if structured is not None:
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return {"output": structured["result"]}
        return {"output": structured}

    values = []

    for item in result.content:
        item_text = getattr(item, "text", None)

        if item_text is None:
            if hasattr(item, "model_dump"):
                values.append(item.model_dump(mode="json"))
            else:
                values.append(str(item))
            continue

        try:
            values.append(json.loads(item_text))
        except json.JSONDecodeError:
            values.append(item_text)

    output = values[0] if len(values) == 1 else values

    if isinstance(output, dict) and "error" in output:
        return {"error": output["error"]}

    return {"output": output}


def _safe_error(exc: Exception) -> str:
    """Redact the configured API key from error messages."""
    message = str(exc)
    secret = os.getenv("GROQ_API_KEY", "")

    if secret:
        message = message.replace(secret, "[redacted]")

    return f"{type(exc).__name__}: {message}"


async def run_groq_turn(
    groq_client: AsyncGroq,
    session: ClientSession,
    model: str,
    history: list[dict[str, Any]],
    user_text: str,
    groq_tools: list[dict[str, Any]],
    tools_by_name: Mapping[str, Any],
    *,
    max_rounds: int = MAX_TOOL_ROUNDS,
    max_calls_per_round: int = MAX_TOOL_CALLS_PER_ROUND,
) -> str:
    """Send a user message to Groq and execute requested MCP tools."""

    history.append({
        "role": "user",
        "content": user_text,
    })

    for round_number in range(max_rounds + 1):
        response = await groq_client.chat.completions.create(
            model=model,
            messages=history,
            tools=groq_tools,
            tool_choice="auto",
        )

        if not response.choices:
            return "Groq returned no response choices."

        message = response.choices[0].message
        tool_calls = message.tool_calls or []

        if not tool_calls:
            answer = message.content or ""
            history.append({
                "role": "assistant",
                "content": answer,
            })
            return answer.strip() or "Groq returned an empty response."

        if round_number >= max_rounds:
            return (
                f"Stopped after {max_rounds} tool-calling rounds. "
                "Please narrow the request."
            )

        if len(tool_calls) > max_calls_per_round:
            return (
                f"Groq requested {len(tool_calls)} tool calls in one round; "
                f"the limit is {max_calls_per_round}."
            )

        # Preserve the assistant's complete tool-call message.
        history.append(message.model_dump(exclude_none=True))

        for tool_call in tool_calls:
            name = tool_call.function.name

            try:
                arguments = json.loads(tool_call.function.arguments or "{}")
            except json.JSONDecodeError:
                payload = {"error": "Function arguments were not valid JSON."}
            else:
                tool = tools_by_name.get(name)

                if tool is None:
                    payload = {
                        "error": f"Unknown MCP tool {name!r}; no operation was run."
                    }
                else:
                    validation_error = validate_arguments(tool, arguments)

                    if validation_error:
                        payload = {"error": validation_error}
                    else:
                        try:
                            mcp_result = await session.call_tool(
                                name,
                                arguments=dict(arguments),
                            )
                            payload = mcp_result_payload(mcp_result)
                        except Exception as exc:
                            payload = {
                                "error": (
                                    f"MCP tool call failed: "
                                    f"{type(exc).__name__}: {exc}"
                                )
                            }

            history.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": json.dumps(payload, ensure_ascii=False),
            })

    return "Groq tool-calling loop ended without a final response."


def _prompt_text(result) -> str:
    """Extract text from an MCP prompt result."""
    messages = []

    for message in result.messages:
        content = message.content

        if getattr(content, "text", None):
            messages.append(content.text)

    return "\n\n".join(messages)


def _resource_text(result) -> str:
    """Extract text from an MCP resource result."""
    values = []

    for item in result.contents:
        content_text = getattr(item, "text", None)

        if content_text is not None:
            values.append(content_text)
        elif hasattr(item, "model_dump"):
            values.append(
                json.dumps(item.model_dump(mode="json"), ensure_ascii=False)
            )

    return "\n\n".join(values)


def _parse_prompt_command(line: str) -> tuple[str, dict[str, str]]:
    """Parse /prompt NAME name=value arguments."""
    tokens = shlex.split(line)

    if len(tokens) < 2:
        raise ValueError(
            "Usage: /prompt PROMPT_NAME name=value [name=value ...]"
        )

    name = tokens[1]
    arguments = {}

    for token in tokens[2:]:
        if "=" not in token:
            raise ValueError(
                f"Prompt argument {token!r} must use name=value syntax."
            )

        key, value = token.split("=", 1)

        if not key or key in arguments:
            raise ValueError(f"Invalid or repeated prompt argument {key!r}.")

        arguments[key] = value

    return name, arguments


async def run_terminal(
    session: ClientSession,
    groq_client: AsyncGroq,
    model: str,
    groq_tools: list[dict[str, Any]],
    tools_by_name: Mapping[str, Any],
    *,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> None:
    """Interactive Groq chat with MCP resource and prompt commands."""

    history: list[dict[str, Any]] = []
    pending_resource_context: list[str] = []

    output_fn(
        f"Groq MCP host using {model}. "
        "Type /help for commands; /quit exits."
    )

    while True:
        try:
            line = input_fn("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            output_fn("Goodbye.")
            return

        if not line:
            continue

        if line in {"/quit", "/exit"}:
            output_fn("Goodbye.")
            return

        if line == "/help":
            output_fn(
                "Commands: /tools, /resources, /templates, /prompts, "
                "/read URI, /prompt NAME name=value, /quit. "
                "Other input is sent to Groq."
            )
            continue

        if line == "/tools":
            for name, tool in tools_by_name.items():
                output_fn(
                    f"{name}: {tool.description or '(no description)'}"
                )
            continue

        if line == "/resources":
            result = await session.list_resources()

            if not result.resources:
                output_fn("No static resources are registered.")

            for resource in result.resources:
                output_fn(f"{resource.name}: {resource.uri}")

            continue

        if line == "/templates":
            result = await session.list_resource_templates()

            if not result.resource_templates:
                output_fn("No resource templates are registered.")

            for template in result.resource_templates:
                output_fn(f"{template.name}: {template.uri_template}")

            continue

        if line == "/prompts":
            result = await session.list_prompts()

            if not result.prompts:
                output_fn("No prompts are registered.")

            for prompt in result.prompts:
                args = ", ".join(
                    arg.name for arg in prompt.arguments or []
                )
                output_fn(
                    f"{prompt.name}({args}): {prompt.description or ''}"
                )

            continue

        if line.startswith("/read "):
            uri = line[6:].strip()

            if not uri:
                output_fn("Usage: /read RESOURCE_URI")
                continue

            try:
                resource = await session.read_resource(uri)
                content = _resource_text(resource)

                output_fn(content or "Resource returned no text content.")

                if content:
                    pending_resource_context.append(
                        f"MCP resource {uri}:\n{content}"
                    )
                    output_fn(
                        "Resource content added to Groq conversation context."
                    )

            except Exception as exc:
                output_fn(f"Resource read failed: {_safe_error(exc)}")

            continue

        if line.startswith("/prompt"):
            try:
                name, arguments = _parse_prompt_command(line)

                available = await session.list_prompts()
                prompt = next(
                    (item for item in available.prompts if item.name == name),
                    None,
                )

                if prompt is None:
                    raise ValueError(f"Unknown MCP prompt {name!r}.")

                declared = {
                    item.name for item in prompt.arguments or []
                }

                unknown = set(arguments) - declared

                missing = {
                    item.name
                    for item in prompt.arguments or []
                    if item.required and item.name not in arguments
                }

                if unknown:
                    raise ValueError(
                        f"Unknown prompt arguments: {', '.join(sorted(unknown))}"
                    )

                if missing:
                    raise ValueError(
                        f"Missing required prompt arguments: "
                        f"{', '.join(sorted(missing))}"
                    )

                result = await session.get_prompt(
                    name,
                    arguments=arguments,
                )

                prompt_text = _prompt_text(result)

                if not prompt_text:
                    output_fn("MCP prompt returned no text messages.")
                    continue

                output_fn(
                    f"Retrieved MCP prompt {name}; sending it to Groq."
                )

                if pending_resource_context:
                    prompt_text = (
                        "Reference material from MCP resources:\n"
                        + "\n\n".join(pending_resource_context)
                        + "\n\nInstructions from the retrieved MCP prompt:\n"
                        + prompt_text
                    )
                    pending_resource_context.clear()

                answer = await run_groq_turn(
                    groq_client,
                    session,
                    model,
                    history,
                    prompt_text,
                    groq_tools,
                    tools_by_name,
                )

                output_fn(answer)

            except Exception as exc:
                output_fn(f"Prompt request failed: {_safe_error(exc)}")

            continue

        try:
            if pending_resource_context:
                line = (
                    "Reference material from MCP resources:\n"
                    + "\n\n".join(pending_resource_context)
                    + "\n\nUser request:\n"
                    + line
                )
                pending_resource_context.clear()

            answer = await run_groq_turn(
                groq_client,
                session,
                model,
                history,
                line,
                groq_tools,
                tools_by_name,
            )

            output_fn(answer)

        except Exception as exc:
            output_fn(f"Groq request failed: {_safe_error(exc)}")


async def run_host() -> None:
    """Connect to the MCP server and start the Groq terminal host."""

    api_key, model = load_host_config()

    server_url = (
        os.getenv("MCP_SERVER_URL", SERVER_URL).strip() or SERVER_URL
    )

    async with streamable_http_client(server_url) as (
        read_stream,
        write_stream,
    ):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            discovered = await session.list_tools()

            if not discovered.tools:
                raise RuntimeError(
                    "The MCP server did not advertise any tools."
                )

            groq_tools, tools_by_name = convert_mcp_tools(
                discovered.tools
            )

            async with AsyncGroq(api_key=api_key) as groq_client:
                await run_terminal(
                    session,
                    groq_client,
                    model,
                    groq_tools,
                    tools_by_name,
                )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Groq host for the Notes Assistant MCP server"
    )
    parser.parse_args()

    try:
        asyncio.run(run_host())
    except Exception as exc:
        print(f"Groq host stopped: {_safe_error(exc)}")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
