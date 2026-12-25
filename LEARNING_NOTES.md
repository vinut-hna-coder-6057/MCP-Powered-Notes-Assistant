# MCP Notes Assistant: Stages 1–8

This project is a hands-on MCP server and client built with Python. Stages 1–6 cover MCP and SQLite. Stage 7 adds a Groq host that uses the MCP server's tools. Stage 8 adds direct resource and prompt commands in that host. MCP prompts themselves are reusable messages and instructions; the host sends retrieved prompt text to Groq, which performs the separate LLM step.

## Architecture and communication

```text
Person -> client/client.py -> official MCP ClientSession
                            -> Streamable HTTP at 127.0.0.1:8000/mcp
                            -> server/server.py -> SQLite (data/notes.db)
```

The **host** is the application or script a person uses. The **MCP client** speaks the protocol and owns a session. The **MCP server** advertises capabilities and performs the requested work. Here, `client/client.py` is the host and client; it connects to the independent server process.

This project uses the installed official Python SDK `mcp==2.4.1`: `MCPServer` from `mcp.server.mcpserver`, `ClientSession`, and `streamable_http_client` from `mcp.client.streamable_http`. The v2 SDK uses Python snake_case model attributes such as `resource_templates` and `uri_template`.

### Streamable HTTP lifecycle

1. Start the server. It listens on `http://127.0.0.1:8000/mcp`.
2. The client opens `streamable_http_client` and wraps the returned streams in `ClientSession`.
3. The client sends `initialize`; the server returns its identity, protocol version, and capabilities. The SDK completes the initialized notification.
4. The client asks the server to list tools, resources, resource templates, or prompts.
5. The client calls a tool, reads a resource, or retrieves a prompt through the same session.
6. Exiting the nested async context managers closes the session and HTTP transport.

Streamable HTTP lets the server run independently of its clients. It was chosen here so the command-line client and MCP Inspector can connect to a running local server. The server binds to loopback for this learning project. The original STDIO transport used a child process's stdin/stdout pipes; the current client does not start the server as a subprocess.

## Stage 1 — MCP fundamentals, server, and client

MCP defines a way for clients to discover server capabilities and request them. The client performs initialization first. Capability requests and replies then travel as MCP messages over the Streamable HTTP endpoint. The client session is kept open for an entire interactive menu run.

## Stage 2 — SQLite integration

`database/db.py` owns the SQLite operations. Startup calls `initialize_database()` from the MCP server lifespan. `CREATE TABLE IF NOT EXISTS` preserves existing rows and does not change the schema. Database writes use SQL placeholders (`?`) with a values tuple; functions close their SQLite connections in `finally` blocks. Notes persist in `data/notes.db` across server restarts.

Tests can set `MCP_NOTES_DB_PATH` to a temporary database. Normal use defaults to `data/notes.db`; no test resets the user's database.

## Stage 3 — Tools

Tools perform actions or return application data. The client discovers them using `tools/list` and invokes them using `tools/call`.

| Tool | Inputs | Result |
| --- | --- | --- |
| `add_numbers` | `a`, `b` integers | Their sum. |
| `create_note` | `title`, `content` strings | The saved note; blank fields return an application error object. |
| `list_notes` | none | Saved notes, newest first. |
| `get_note` | `note_id` integer | The note or a not-found error object. |

SDK schema validation rejects values with the wrong declared type. Application validation rejects blank note text. Not-found is represented as a result object so the client can display the message.

## Stage 4 — Resources

Resources expose data that a client can read. This server exposes one dynamic note resource template:

```text
notes://{note_id}
```

Because its URI contains a variable, it appears in `resources/list_templates`; it does not appear in `resources/list`. There is exactly one registration. A client reads a specific note using a concrete URI such as `notes://1` with `resources/read`. A missing note or non-integer ID returns a JSON error message in the resource content.

## Stage 5 — Prompts

Prompts are reusable messages or instructions. Retrieving one returns MCP prompt messages (in this project, a `user` message containing text). The prompt itself does not execute an LLM.

| Prompt | Required argument |
| --- | --- |
| `summarize_notes` | `topic` |
| `analyze_note` | `note_id` |
| `study_guide` | `topic` |

Prompt discovery uses `prompts/list`; retrieval uses `prompts/get`. MCP prompt arguments are represented as strings by the protocol, so the client sends even a numeric looking `note_id` as a string.

The earlier `prompts` CLI error was wrapped in an SDK `ExceptionGroup`. The underlying problems were visible in the code: the server called its blocking `main()` before reaching the prompt decorators, so a launched server had not registered them; and the client had no `prompts` branch, so it fell through into tool lookup. Prompt registrations now occur before server startup, and the client handles prompt discovery and retrieval directly. The client reports nested exception details instead of showing only the generic `TaskGroup` wrapper.

## Stage 6 — Interactive client

Run `interactive` to open one initialized MCP session and reuse it across menu operations. Menu entries cover arithmetic, note tools, resource discovery, resource templates, prompt discovery, prompt retrieval, and exit. Inputs are checked before sending requests; an operation error is shown and the menu remains available.

The command-based CLI remains available. The interactive menu reuses the same `execute_command` implementation as those commands where possible.

## Stage 7 — Groq MCP host and function calling

`host/groq_host.py` loads `GROQ_API_KEY` and `GROQ_MODEL` through `python-dotenv` from the root `.env` file. It never prints the key. The model is selected in `.env` so it can match the account's available Groq models.

The host opens one Streamable HTTP MCP session, calls `tools/list`, and converts each returned name, description, and JSON input schema into Groq's OpenAI-compatible function format. There are no hardcoded note-tool declarations in the host. The host sends those dynamic declarations with a Groq chat-completions request and handles requested calls itself instead of passing Python callbacks to the SDK.

For every user turn, the host keeps chat message history. If Groq returns one or more tool calls, the host checks each name against the discovered MCP tools, parses JSON arguments, validates required fields and basic JSON types, and invokes valid calls with `ClientSession.call_tool()`. It appends the assistant's tool-call message and matching tool responses, then asks Groq to continue. This supports multiple calls per response and multiple rounds, limited to eight calls per round and eight tool-calling rounds. Unknown tools, malformed arguments, and MCP errors are returned as tool-result errors; unauthorized names never execute.

The host uses `AsyncGroq` as an async context manager, handles empty responses and API/tool errors, and closes the Groq client and MCP contexts on exit. Error output redacts the configured API key.

## Stage 8 — MCP resources and prompts in the Groq host

The project has no prior Stage 8 roadmap or README defining this stage. **Documented assumption:** Stage 8 means letting a learner inspect and use existing MCP resources and prompts from the Groq host, alongside Stage 7's tool calls. The implementation stays within the existing single local MCP server and adds no authentication, multi-server support, or other architecture.

The Groq terminal accepts these commands:

| Command | Action |
| --- | --- |
| `/tools` | Show dynamically discovered MCP tools. |
| `/resources` | List static resources. Notes are dynamic, so this list is empty here. |
| `/templates` | List dynamic resource templates such as `notes://{note_id}`. |
| `/read notes://1` | Read the resource through MCP and stage its content for the next Groq turn. |
| `/prompts` | Discover the registered MCP prompts and arguments. |
| `/prompt summarize_notes topic=MCP` | Retrieve a prompt through MCP and send its user-message text to Groq. Quote values with spaces, for example `topic="Model Context Protocol"`. |
| `/help` | Show command help. |
| `/quit` | Close the host. |

Reading a resource does not itself run Groq; its data is included as context with the next user request. Retrieving a prompt returns MCP messages; the host then deliberately sends those instructions as a user turn to Groq. MCP supplies reusable prompt content, while Groq performs model generation.

## Groq configuration and installation

Install all declared dependencies and create a local environment file from the placeholder template:

```powershell
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env } else { Write-Output '.env already exists; leaving it unchanged.' }
```

Edit `.env` locally and set `GROQ_API_KEY` and `GROQ_MODEL`. `MCP_SERVER_URL` can optionally select another local endpoint; it defaults to `http://127.0.0.1:8000/mcp`. `.env` and other `.env.*` files are ignored by Git; `.env.example` contains placeholders only. Never paste the key into source, terminal commands, chat, or logs. The current project folder has no Git repository, but the ignore rule is ready if one is initialized.

Groq uses an OpenAI-compatible chat-completions tool-call format. The host preserves the assistant message containing calls, invokes MCP for each discovered and validated tool, appends matching `role: tool` messages with their call IDs, then sends the conversation history back to Groq for a final response.

## Start and use the project

Open two PowerShell terminals from the project root. Start the server in the first terminal; leave it running:

```powershell
& .\.venv\Scripts\python.exe .\server\server.py
```

Use the second terminal for the client. These commands exercise each feature:

```powershell
& .\.venv\Scripts\python.exe .\client\client.py tools
& .\.venv\Scripts\python.exe .\client\client.py add_numbers 10 20
& .\.venv\Scripts\python.exe .\client\client.py create_note "MCP basics" "My first note"
& .\.venv\Scripts\python.exe .\client\client.py list_notes
& .\.venv\Scripts\python.exe .\client\client.py get_note 1
& .\.venv\Scripts\python.exe .\client\client.py get_note 999999
& .\.venv\Scripts\python.exe .\client\client.py resources
& .\.venv\Scripts\python.exe .\client\client.py templates
& .\.venv\Scripts\python.exe .\client\client.py read_resource notes://1
& .\.venv\Scripts\python.exe .\client\client.py read_resource notes://not-an-integer
& .\.venv\Scripts\python.exe .\client\client.py prompts
& .\.venv\Scripts\python.exe .\client\client.py get_prompt summarize_notes --topic MCP
& .\.venv\Scripts\python.exe .\client\client.py get_prompt analyze_note --note-id 1
& .\.venv\Scripts\python.exe .\client\client.py get_prompt study_guide --topic MCP
& .\.venv\Scripts\python.exe .\client\client.py interactive
```

MCP Inspector can connect by selecting **Streamable HTTP** and entering `http://127.0.0.1:8000/mcp` while the Python server is running.

In a third terminal (or instead of the direct MCP client), start the Groq host:

```powershell
& .\.venv\Scripts\python.exe .\host\groq_host.py
```

Try natural-language requests such as:

```text
Add 25 and 35.
Create a note titled MCP Learning with content I completed function calling.
Show all my notes.
Get note 1.
Summarize my notes about MCP.
```

The host can only answer note-specific questions accurately when the model chooses the relevant discovered tools. Use `/prompt summarize_notes topic=MCP` to explicitly retrieve an MCP prompt and pass it into the Groq conversation. Use `/read notes://1` to add one note resource to the next turn's context.

## Tests

Run all automated tests:

```powershell
& .\.venv\Scripts\python.exe -m pytest -q
```

The HTTP integration test launches the real server process on an available local port with a temporary SQLite file. It checks initialization, tools and validation, note CRUD, the resource template and resource reading, all prompt definitions and prompt messages, interactive menu input, and persistence after restarting the server. The database unit test also uses a temporary file.

The Groq host tests use mocks and do not send live API requests. They test schema conversion, argument validation, unknown tools, multiple calls and rounds, tool-response history, Stage 8 resource and prompt commands, missing configuration, and key redaction.

To test the live host manually, start the MCP server first, then run `host/groq_host.py`. Enter `Add 25 and 35.` and look for a normal-language answer with `60`; then try a note creation or listing request. For Stage 8, enter `/templates`, `/read notes://1`, then ask Groq to summarize the note; try `/prompts` and `/prompt study_guide topic=MCP` as well.

## Common errors

- **Connection refused / server unavailable:** start `server.py` first and confirm the client URL is `http://127.0.0.1:8000/mcp`.
- **Port 8000 is occupied:** stop the other local server before starting this one.
- **Only a `TaskGroup` error is shown:** inspect its nested exception. Here, the concrete cause was a missing client command branch and prompt registrations below the blocking server startup.
- **No static note resources listed:** note IDs are dynamic, so browse resource templates and read a concrete URI such as `notes://1`.
- **Prompt `note_id` type error:** MCP prompt arguments are strings; the client converts the CLI integer to a string for `prompts/get`.
- **Tests creating data:** the current tests use temporary SQLite files. Keep `MCP_NOTES_DB_PATH` unset for normal use so the app uses `data/notes.db`.
- **Groq host says `GROQ_API_KEY is missing`:** copy `.env.example` to `.env` only if `.env` does not already exist, then edit it locally. Do not put a key in a command-line argument.
- **Groq model/API error:** confirm `GROQ_MODEL` is available to the account and that the API key has Groq API access. The host displays API errors while redacting the configured key.
- **Groq's tool request does not execute:** only tools returned by this server's `tools/list` are accepted, and their discovered required argument/type schemas are checked before `tools/call`.
- **Groq returns no text:** the host reports an empty reply instead of printing a raw response object; try a shorter request or check the model/API error.
- **Pytest cache permission warning:** this project disables pytest's optional cache provider in `pytest.ini`; assertions and test execution remain enabled.
