"""Streamable HTTP MCP server for the Notes Assistant."""

import argparse
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
import sys
from typing import AsyncIterator

from mcp.server.mcpserver import MCPServer


# Running this file directly sets sys.path[0] to server/, not the project root.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from database.db import (  # noqa: E402
    create_note as db_create_note,
    get_note as db_get_note,
    initialize_database,
    list_notes as db_list_notes,
)


HOST = "127.0.0.1"
PORT = 8000
MCP_PATH = "/mcp"
logger = logging.getLogger(__name__)


@asynccontextmanager
async def server_lifespan(_: MCPServer) -> AsyncIterator[dict[str, object]]:
    """Initialize SQLite before the server handles MCP requests."""
    initialize_database()
    yield {}


mcp = MCPServer(
    name="Notes Assistant",
    instructions="An MCP server that adds numbers and manages saved notes.",
    log_level="WARNING",
    lifespan=server_lifespan,
)


@mcp.tool(
    name="add_numbers",
    description="Add two whole numbers and return their sum.",
)
def add_numbers(a: int, b: int) -> int:
    """Return the sum of two integers."""
    return a + b


@mcp.tool(
    name="create_note",
    description="Create and save a new note with a title and content.",
)
def create_note(title: str, content: str) -> dict:
    """Create a note after validating its title and content."""
    if not title.strip():
        return {"error": "Note title cannot be empty."}
    if not content.strip():
        return {"error": "Note content cannot be empty."}
    return db_create_note(title, content)


@mcp.tool(
    name="list_notes",
    description="Retrieve all saved notes, newest first.",
)
def list_notes() -> list:
    """Return all saved notes."""
    return db_list_notes()


@mcp.tool(
    name="get_note",
    description="Retrieve a specific note using its ID.",
)
def get_note(note_id: int) -> dict:
    """Return a note or an application-level not-found result."""
    note = db_get_note(note_id)
    if note is None:
        return {"error": f"Note with ID {note_id} was not found."}
    return note


@mcp.resource(
    "notes://{note_id}",
    name="Individual Note",
    description="Retrieve a saved note using its unique ID.",
    mime_type="application/json",
)
def read_note_resource(note_id: str) -> str:
    """Read an individual note as JSON, including clear invalid/not-found results."""
    try:
        parsed_id = int(note_id)
    except ValueError:
        return json.dumps({"error": f"Invalid note ID: {note_id}"})

    note = db_get_note(parsed_id)
    if note is None:
        return json.dumps({"error": f"Note with ID {parsed_id} was not found."})
    return json.dumps(note, indent=2)


@mcp.prompt(
    name="summarize_notes",
    description="Generate reusable instructions to summarize notes about a topic.",
)
def summarize_notes(topic: str) -> str:
    """Return a user prompt; an MCP client may pass it to an LLM separately."""
    return (
        f"Summarize the user's notes about {topic}. Identify the main concepts, "
        "important facts, and key takeaways. Organize the summary clearly."
    )


@mcp.prompt(
    name="analyze_note",
    description="Generate reusable instructions to analyze a saved note.",
)
def analyze_note(note_id: int) -> str:
    """Return analysis instructions without executing an LLM."""
    return (
        f"Analyze the saved note with ID {note_id}. Explain its main idea, "
        "important concepts, strengths, missing information, and improvements."
    )


@mcp.prompt(
    name="study_guide",
    description="Generate reusable instructions for a study guide on a topic.",
)
def study_guide(topic: str) -> str:
    """Return study-guide instructions without executing an LLM."""
    return (
        f"Create a structured study guide about {topic}. Include fundamental "
        "concepts, explanations, examples, terminology, and practice questions."
    )


def main() -> None:
    """Run the independent Streamable HTTP server."""
    parser = argparse.ArgumentParser(description="Run the Notes Assistant MCP server.")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()

    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    logger.info("Starting Notes Assistant at http://%s:%s%s", HOST, args.port, MCP_PATH)
    mcp.run(
        transport="streamable-http",
        host=HOST,
        port=args.port,
        streamable_http_path=MCP_PATH,
    )


if __name__ == "__main__":
    main()
