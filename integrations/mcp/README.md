# Academic agent MCP server

A local [MCP](https://modelcontextprotocol.io) server for the API of
[academic-agent.cc](https://academic-agent.cc). It runs over stdio and needs
[uv](https://docs.astral.sh/uv/).

These tools read what is public, or a run whose ID you have. They need no API
key and no account:

| Tool | Returns |
|---|---|
| `list_samples` | The public sample reports: name, title, language, date, scores |
| `read_sample` | One sample report as Markdown |
| `read_assessment` | For a run ID or run link: the state, and once completed the scores, stated conclusion, sources and, if asked for, the report |

These work for your account and need [an access token](#access-token):

| Tool | Does |
|---|---|
| `list_assessments` | Lists your newest assessments: run ID, topic, state, start |
| `preview_topic` | Shows how a topic would be searched: search phrase, aliases, parts, and the paper if the topic is a DOI. One small model call on your key |
| `start_assessment` | Starts an assessment. **This costs money**, see below |

No tool cancels, resumes or deletes anything. A report is not professional
advice.

## Starting costs money

An assessment is billed to the API keys saved with your account and uses one of
the day's assessments. `start_assessment` starts nothing until the assistant
passes `cost_accepted`. Before that it answers with the cost and how many
assessments are left today, and tells the assistant to ask you.

A start is sent once. If its answer is lost, the tool says that the assessment
may have started. Asked for the same start again, it sends the same
`Idempotency-Key`, so the service can't start a second one. It remembers that
key for as long as it runs.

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

## Access token

The three tools for your account read a token from `ACA_TOKEN`. A token with the
permission `read` can only list assessments. Only one with the permission `run`
can preview a topic or start something.

A token can be made only where the deployment offers them, and only by an
account with saved API keys. A place for it in the account settings is planned
in [#1812](https://github.com/shuxiachai/academic-commercialization-agent/issues/1812).

In Claude Desktop and Cursor, add it beside `command` and `args`:

```json
"env": { "ACA_TOKEN": "aca_your_token" }
```

In Claude Code, add it before the two dashes:

```bash
claude mcp add academic-agent --env ACA_TOKEN=aca_your_token -- uv run --directory /path/to/academic-commercialization-agent/integrations/mcp python server.py
```

The client saves the token as it is, so keep that file to yourself. The token is
sent only by these three tools, only to the address in `ACA_BASE_URL`, and only
over https or to localhost.

## Settings

`ACA_BASE_URL` uses another deployment instead of `https://academic-agent.cc`.
Links to any other host are refused.

## Tests

From the root of the repository:

```bash
uv run --project integrations/mcp pytest integrations/mcp/tests
```

The tests use recorded replies and do not touch the network.
