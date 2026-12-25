"""Command-line and interactive clients for the Notes Assistant MCP server."""

import argparse
import asyncio
import json
from typing import Callable

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


SERVER_URL = "http://127.0.0.1:8000/mcp"


def describe_exception(exc: BaseException) -> str:
    """Show the useful nested cause of an SDK ExceptionGroup."""
    if isinstance(exc, BaseExceptionGroup):
        return " | ".join(describe_exception(item) for item in exc.exceptions)
    return f"{type(exc).__name__}: {exc}"


def print_tools(tools) -> None:
    if not tools:
        print("No tools available.")
        return
    for tool in tools:
        print(f"\n{tool.name}: {tool.description or '(no description)'}")
        print(json.dumps(tool.input_schema, indent=2))


def print_resources(resources) -> None:
    if not resources:
        print("No static resources are registered. Note resources are listed as templates.")
        return
    for resource in resources:
        print(f"\n{resource.name}: {resource.uri}")
        print(f"  {resource.description or '(no description)'}")


def print_resource_templates(templates) -> None:
    if not templates:
        print("No resource templates available.")
        return
    for template in templates:
        print(f"\n{template.name}: {template.uri_template}")
        print(f"  {template.description or '(no description)'}")


def print_prompts(prompts) -> None:
    if not prompts:
        print("No prompts available.")
        return
    for prompt in prompts:
        print(f"\n{prompt.name}: {prompt.description or '(no description)'}")
        for argument in prompt.arguments or []:
            required = "required" if argument.required else "optional"
            print(f"  {argument.name} ({required}): {argument.description or ''}")


def _content_value(item):
    if hasattr(item, "text"):
        text = item.text
        try:
            return json.loads(text)
        except (TypeError, json.JSONDecodeError):
            return text
    return item.model_dump(mode="json") if hasattr(item, "model_dump") else item


def print_tool_result(result) -> None:
    """Render tool data without dumping transport metadata."""
    if result.is_error:
        print("Tool returned an error:")
    if result.structured_content is not None:
        value = result.structured_content
        if isinstance(value, dict) and set(value) == {"result"}:
            value = value["result"]
    else:
        values = [_content_value(item) for item in result.content]
        value = values[0] if len(values) == 1 else values
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


def print_prompt_result(result) -> None:
    if not result.messages:
        print("Prompt returned no messages.")
        return
    for message in result.messages:
        print(f"\n{message.role}: {_content_value(message.content)}")


async def execute_command(session: ClientSession, args: argparse.Namespace) -> int:
    """Run one CLI operation using an already initialized MCP session."""
    command = args.command

    if command == "tools":
        result = await session.list_tools()
        print_tools(result.tools)
        return 0
    if command == "resources":
        result = await session.list_resources()
        print_resources(result.resources)
        return 0
    if command == "templates":
        result = await session.list_resource_templates()
        print_resource_templates(result.resource_templates)
        return 0
    if command == "read_resource":
        result = await session.read_resource(args.uri)
        for item in result.contents:
            value = _content_value(item)
            if isinstance(value, (dict, list)):
                print(json.dumps(value, indent=2, ensure_ascii=False, default=str))
            else:
                print(value)
        return 0
    if command == "prompts":
        result = await session.list_prompts()
        print_prompts(result.prompts)
        return 0
    if command == "get_prompt":
        available = await session.list_prompts()
        prompt = next((item for item in available.prompts if item.name == args.prompt_name), None)
        if prompt is None:
            raise ValueError(f"Unknown prompt: {args.prompt_name}")

        supplied = {}
        if args.topic is not None:
            supplied["topic"] = args.topic
        if args.note_id is not None:
            # MCP prompt arguments are strings in the protocol, including IDs.
            supplied["note_id"] = str(args.note_id)
        required = [a.name for a in prompt.arguments or [] if a.required]
        missing = [name for name in required if name not in supplied]
        if missing:
            raise ValueError(
                f"Prompt {prompt.name!r} requires: {', '.join(missing)}"
            )
        result = await session.get_prompt(prompt.name, arguments=supplied)
        print_prompt_result(result)
        return 0

    if command == "add_numbers":
        tool_args = {"a": args.a, "b": args.b}
    elif command == "create_note":
        tool_args = {"title": args.title, "content": args.content}
    elif command == "list_notes":
        tool_args = {}
    elif command == "get_note":
        tool_args = {"note_id": args.note_id}
    else:
        raise ValueError(f"Unsupported command: {command}")

    discovered = await session.list_tools()
    if command not in {tool.name for tool in discovered.tools}:
        raise ValueError(f"Server does not offer tool {command!r}")
    result = await session.call_tool(command, arguments=tool_args)
    print_tool_result(result)
    return 2 if result.is_error else 0


def _read_integer(input_fn: Callable[[str], str], label: str) -> int:
    raw = input_fn(label).strip()
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError("Please enter a whole number.") from exc


async def interactive_menu(
    session: ClientSession,
    input_fn: Callable[[str], str] | None = None,
) -> int:
    """Run Stage 6's menu over the caller's existing MCP session."""
    ask = input_fn or input
    while True:
        print(
            "\nMCP Notes Assistant\n"
            "1. Add two numbers\n"
            "2. Create a note\n"
            "3. List all notes\n"
            "4. Get a note by ID\n"
            "5. Browse resources\n"
            "6. Browse resource templates\n"
            "7. Browse prompts\n"
            "8. Retrieve a prompt\n"
            "9. Exit"
        )
        choice = ask("Select 1-9: ").strip()
        if choice == "9":
            print("Goodbye.")
            return 0
        try:
            if choice == "1":
                args = argparse.Namespace(
                    command="add_numbers",
                    a=_read_integer(ask, "First integer: "),
                    b=_read_integer(ask, "Second integer: "),
                )
            elif choice == "2":
                title = ask("Title: ").strip()
                content = ask("Content: ").strip()
                if not title or not content:
                    raise ValueError("Title and content must not be blank.")
                args = argparse.Namespace(command="create_note", title=title, content=content)
            elif choice == "3":
                args = argparse.Namespace(command="list_notes")
            elif choice == "4":
                args = argparse.Namespace(
                    command="get_note", note_id=_read_integer(ask, "Note ID: ")
                )
            elif choice == "5":
                args = argparse.Namespace(command="resources")
            elif choice == "6":
                args = argparse.Namespace(command="templates")
            elif choice == "7":
                args = argparse.Namespace(command="prompts")
            elif choice == "8":
                prompt_name = ask("Prompt name: ").strip()
                prompt_list = await session.list_prompts()
                prompt = next((p for p in prompt_list.prompts if p.name == prompt_name), None)
                if prompt is None:
                    raise ValueError(f"Unknown prompt: {prompt_name}")
                supplied = {}
                for argument in prompt.arguments or []:
                    raw = ask(f"{argument.name}: ").strip()
                    if argument.name == "note_id":
                        try:
                            int(raw)
                        except ValueError as exc:
                            raise ValueError("Note ID must be a whole number.") from exc
                        supplied[argument.name] = raw
                    elif raw:
                        supplied[argument.name] = raw
                    elif argument.required:
                        raise ValueError(f"{argument.name} must not be blank.")
                args = argparse.Namespace(
                    command="get_prompt",
                    prompt_name=prompt_name,
                    topic=supplied.get("topic"),
                    note_id=supplied.get("note_id"),
                )
            else:
                print("Choose a menu item from 1 through 9.")
                continue

            await execute_command(session, args)
        except Exception as exc:
            print(f"Operation failed: {describe_exception(exc)}")


async def run(args: argparse.Namespace) -> int:
    """Open one HTTP MCP session and reuse it for the chosen workflow."""
    async with streamable_http_client(SERVER_URL) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            initialized = await session.initialize()
            print(f"Connected to {initialized.server_info.name} at {SERVER_URL}")
            if args.command == "interactive":
                return await interactive_menu(session)
            return await execute_command(session, args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Discover and interact with Notes Assistant over Streamable HTTP."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("interactive", help="open the single-session interactive menu")
    commands.add_parser("tools", help="list tools and their input schemas")
    add = commands.add_parser("add_numbers", help="add two integers")
    add.add_argument("a", type=int)
    add.add_argument("b", type=int)
    create = commands.add_parser("create_note", help="save a note")
    create.add_argument("title")
    create.add_argument("content")
    commands.add_parser("list_notes", help="show saved notes")
    get = commands.add_parser("get_note", help="retrieve a note by ID")
    get.add_argument("note_id", type=int)
    commands.add_parser("resources", help="list static resources")
    commands.add_parser("templates", help="list resource templates")
    read = commands.add_parser("read_resource", help="read a resource by URI")
    read.add_argument("uri", help="for example notes://1")
    commands.add_parser("prompts", help="list prompts and their arguments")
    prompt = commands.add_parser("get_prompt", help="retrieve a prompt")
    prompt.add_argument("prompt_name")
    prompt.add_argument("--topic")
    prompt.add_argument("--note-id", type=int)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return asyncio.run(run(args))
    except Exception as exc:
        print(
            f"Could not complete the MCP request at {SERVER_URL}. "
            "Is the server running? Start it with "
            "'.\\.venv\\Scripts\\python.exe .\\server\\server.py'.\n"
            f"Details: {describe_exception(exc)}"
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
