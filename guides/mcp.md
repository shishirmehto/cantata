# Use Cantata from other agents (MCP)

`cantata mcp` serves MCP over stdio. For HTTP, set `CANTATA_MCP_TOKEN` to a random secret generated with `openssl rand -hex 32`, start `cantata mcp --http 127.0.0.1:8766`, and send `Authorization: Bearer <token>` on every request to `http://127.0.0.1:8766/mcp`. Put your provider keys in the environment the server starts in. If a client cannot find `cantata`, use the full path from `command -v cantata`.

Claude Code:

```bash
claude mcp add cantata -- cantata mcp
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.cantata]
command = "cantata"
args = ["mcp"]
```

Cursor (`.cursor/mcp.json`):

```json
{ "mcpServers": { "cantata": { "command": "cantata", "args": ["mcp"] } } }
```

Tools:

| Tool | What it does |
|---|---|
| `cantata_observe` | Latest screen frame plus label, mode and tasks |
| `cantata_run_task` | Start a task (`text`, `mode`, optional `provider` and `decider`); returns a task id |
| `cantata_task_status`, `cantata_tasks` | Follow one task or list them |
| `cantata_act` | Send command lines, validated and passed through the safety gate |
| `cantata_decide` | Ask the decision model typed questions about the current frame |
| `cantata_point` | Hand one mouse step (`Click the "Apply" button`) to the optional pointer lane |
| `cantata_stop` | Stop the planner and cancel pending commands |
| `cantata_set_mode` | Switch between `dry-run`, `background`, `drive` and `guide` while idle |

Run `cantata serve` with the app connected and the MCP server drives the app through the same brain. With no app connected, it captures the screen itself and runs in dry-run only.
