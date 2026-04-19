# z.ai MCP Bridge for Codex

Minimal stdio MCP server that exposes a `zai_chat` tool backed by the z.ai API.

## Files

- `bin/zai_mcp_server.py`: MCP stdio server
- `config/zai.env.example`: example credentials file
- `codex/config.snippet.toml`: minimal Codex MCP configuration snippet
- `.mcp.json`: project-scoped Claude Code MCP configuration

## Setup

1. Copy `config/zai.env.example` to `~/.config/zai.env`.
2. Set your real `ZAI_API_KEY` in `~/.config/zai.env`.
3. Merge the snippet from `codex/config.snippet.toml` into `~/.codex/config.toml`.

## Claude Code

The repo includes a project-scoped `.mcp.json` for Claude Code.

From the repository root, Claude Code can use:

```text
zai
```

Notes:

- The config uses `./bin/zai_mcp_server.py`, so it stays inside the repo and does not depend on `/root/bin`.
- Override the Python executable if needed with `ZAI_MCP_PYTHON`, for example `export ZAI_MCP_PYTHON=python3`.
- The server still reads `ZAI_API_KEY` from the environment or `~/.config/zai.env`.

## Local test

```bash
python3 bin/zai_mcp_server.py --self-test
```

## Notes

- Do not commit your real `~/.config/zai.env`.
- The MCP tool name is `zai_chat`.
