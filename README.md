# z.ai MCP Bridge for Codex

Minimal stdio MCP server that exposes a `zai_chat` tool backed by the z.ai API.

## Files

- `bin/zai_mcp_server.py`: MCP stdio server
- `config/zai.env.example`: example credentials file
- `codex/config.snippet.toml`: minimal Codex MCP configuration snippet

## Setup

1. Copy `config/zai.env.example` to `~/.config/zai.env`.
2. Set your real `ZAI_API_KEY` in `~/.config/zai.env`.
3. Merge the snippet from `codex/config.snippet.toml` into `~/.codex/config.toml`.

## Local test

```bash
python3 bin/zai_mcp_server.py --self-test
```

## Notes

- Do not commit your real `~/.config/zai.env`.
- The MCP tool name is `zai_chat`.
