# MCP Notes Assistant

A beginner learning project that combines an MCP Streamable HTTP server, a Python MCP client, SQLite notes, and a terminal Groq host.

## Setup

Use Python 3.11 or later. From PowerShell in the project root:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env } else { Write-Output '.env already exists; leaving it unchanged.' }
```

Open `.env` in an editor and set `GROQ_API_KEY` and `GROQ_MODEL` to values available to your account. Do not paste the key into chat or commit `.env`. The `.env.example` file contains placeholders only.

## Run

Start the MCP server in one PowerShell terminal:

```powershell
& .\.venv\Scripts\python.exe .\server\server.py
```

It serves MCP at `http://127.0.0.1:8000/mcp`. In a second terminal, the direct MCP client remains available:

```powershell
& .\.venv\Scripts\python.exe .\client\client.py interactive
```

For Groq function calling, start the host in the second terminal:

```powershell
& .\.venv\Scripts\python.exe .\host\groq_host.py
```

Ask naturally, for example `Add 25 and 35.` or `Create a note titled MCP Learning with content I completed function calling.` The host discovers MCP tools at startup and returns Groq's requested calls to the MCP server.

Groq host commands include `/tools`, `/resources`, `/templates`, `/prompts`, `/read notes://1`, and `/prompt summarize_notes topic=MCP`. Resource content from `/read` is included with the next Groq request. `/quit` exits.

## Tests

```powershell
& .\.venv\Scripts\python.exe -m pytest -q -W error
& .\.venv\Scripts\python.exe -m compileall -q server client database host tests
```

See [LEARNING_NOTES.md](LEARNING_NOTES.md) for Stages 1–8, architecture, test coverage, and manual examples. Groq tests use mocks and do not make live API calls.
