# Academic agent MCP server

A local, read-only [MCP](https://modelcontextprotocol.io) server for the public
API of [academic-agent.cc](https://academic-agent.cc). It runs over stdio and
needs [uv](https://docs.astral.sh/uv/). No API key or account is needed.

| Tool | Returns |
|---|---|
| `list_samples` | The public sample reports: name, title, language, date, scores |
| `read_sample` | One sample report as Markdown |
| `read_assessment` | For a run ID or run link: the state, and once completed the scores, stated conclusion, sources and, if asked for, the report |

No tool starts, cancels or deletes anything. A report is not professional
advice.

A run ID is the permission to read that run, so share it only with tools you
trust with the report.

## Add it to a client

Replace `/path/to` with where you cloned the repository.

### Claude Desktop

Open Settings, then Developer, then Edit Config, add this and restart the app:

```json
{
  "mcpServers": {
    "academic-agent": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/academic-commercialization-agent/integrations/mcp", "python", "server.py"]
    }
  }
}
```

If the app cannot find `uv`, use the full path that `which uv` prints.

### Claude Code

```bash
claude mcp add academic-agent -- uv run --directory /path/to/academic-commercialization-agent/integrations/mcp python server.py
```

### Cursor

Put the same JSON as for Claude Desktop in `~/.cursor/mcp.json`.

## Settings

`ACA_BASE_URL` reads another deployment instead of `https://academic-agent.cc`.
Links to any other host are refused.

## Tests

From the root of the repository:

```bash
uv run --project integrations/mcp pytest integrations/mcp/tests
```

The tests use recorded replies and do not touch the network.
