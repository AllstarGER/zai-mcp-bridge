#!/usr/bin/env python3
"""Minimal stdio MCP server that exposes z.ai chat completions as a tool."""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


SERVER_NAME = "zai"
SERVER_VERSION = "0.1.0"
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
DEFAULT_CONFIG_FILE = Path("~/.config/zai.env").expanduser()
DEFAULT_MODEL = "glm-5.1"
GENERAL_BASE_URL = "https://api.z.ai/api/paas/v4"
CODING_BASE_URL = "https://api.z.ai/api/coding/paas/v4"
MAX_MESSAGE_BYTES = 8 * 1024 * 1024


TOOL_DEFINITION = {
    "name": "zai_chat",
    "description": (
        "Send a prompt or message list to z.ai and return the assistant reply. "
        "Useful when you want a second model opinion or direct access to GLM models."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": "Convenience single user prompt. Use this or `messages`.",
            },
            "system_prompt": {
                "type": "string",
                "description": "Optional system prompt used with `prompt`.",
            },
            "messages": {
                "type": "array",
                "description": "Optional explicit chat history. Use this or `prompt`.",
                "items": {
                    "type": "object",
                    "properties": {
                        "role": {
                            "type": "string",
                            "enum": ["system", "user", "assistant", "tool"],
                        },
                        "content": {"type": "string"},
                    },
                    "required": ["role", "content"],
                    "additionalProperties": False,
                },
            },
            "model": {
                "type": "string",
                "description": "z.ai model id.",
                "default": DEFAULT_MODEL,
            },
            "use_coding_endpoint": {
                "type": "boolean",
                "description": "Use the dedicated coding endpoint.",
                "default": True,
            },
            "enable_thinking": {
                "type": "boolean",
                "description": "Enable z.ai thinking mode explicitly.",
                "default": True,
            },
            "max_tokens": {
                "type": "integer",
                "minimum": 1,
                "description": "Optional max output tokens.",
            },
            "temperature": {
                "type": "number",
                "description": "Optional sampling temperature.",
            },
            "top_p": {
                "type": "number",
                "description": "Optional nucleus sampling value.",
            },
        },
        "additionalProperties": False,
    },
}


class UserFacingError(Exception):
    """Safe-to-display error for MCP tool callers."""


class ProtocolError(Exception):
    """Fatal stdio framing or JSON-RPC protocol error."""


def log_error(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key:
            values[key] = value
    return values


def load_config_value(key: str) -> str | None:
    direct = os.environ.get(key)
    if direct and direct.strip():
        return direct.strip()

    config_path = Path(
        os.environ.get("ZAI_CONFIG_FILE", str(DEFAULT_CONFIG_FILE))
    ).expanduser()
    values = read_env_file(config_path)
    value = values.get(key)
    if value and value.strip():
        return value.strip()
    return None


def parse_bool_argument(name: str, value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in {0, 1}:
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    raise UserFacingError(f"`{name}` must be a boolean.")


def parse_optional_int_argument(name: str, value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise UserFacingError(f"`{name}` must be an integer.")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = int(value.strip())
        except ValueError as exc:
            raise UserFacingError(f"`{name}` must be an integer.") from exc
    else:
        raise UserFacingError(f"`{name}` must be an integer.")

    return parsed


def parse_optional_float_argument(name: str, value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise UserFacingError(f"`{name}` must be a number.")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError as exc:
            raise UserFacingError(f"`{name}` must be a number.") from exc
    raise UserFacingError(f"`{name}` must be a number.")


def render_text_content(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def build_messages(arguments: dict[str, Any]) -> list[dict[str, str]]:
    prompt = arguments.get("prompt")
    messages = arguments.get("messages")
    system_prompt = arguments.get("system_prompt")

    if (prompt is None) == (messages is None):
        raise UserFacingError("Provide exactly one of `prompt` or `messages`.")

    if messages is not None:
        if not isinstance(messages, list):
            raise UserFacingError("`messages` must be an array.")
        normalized: list[dict[str, str]] = []
        for index, item in enumerate(messages):
            if not isinstance(item, dict):
                raise UserFacingError(f"`messages[{index}]` must be an object.")
            role = item.get("role")
            content = item.get("content")
            if role not in {"system", "user", "assistant", "tool"}:
                raise UserFacingError(f"`messages[{index}].role` is invalid.")
            if not isinstance(content, str) or not content.strip():
                raise UserFacingError(
                    f"`messages[{index}].content` must be a non-empty string."
                )
            normalized.append({"role": role, "content": content})
        if not normalized:
            raise UserFacingError("`messages` must not be empty.")
        return normalized

    built: list[dict[str, str]] = []
    if isinstance(system_prompt, str) and system_prompt.strip():
        built.append({"role": "system", "content": system_prompt})
    if not isinstance(prompt, str) or not prompt.strip():
        raise UserFacingError("`prompt` must be a non-empty string.")
    built.append({"role": "user", "content": prompt})
    return built


def call_zai(arguments: dict[str, Any]) -> dict[str, Any]:
    api_key = load_config_value("ZAI_API_KEY")
    if not api_key:
        raise UserFacingError(
            "Missing ZAI_API_KEY. Set it in the environment or via ZAI_CONFIG_FILE."
        )

    model = arguments.get("model") or DEFAULT_MODEL
    if not isinstance(model, str) or not model.strip():
        raise UserFacingError("`model` must be a non-empty string.")
    use_coding_endpoint = parse_bool_argument(
        "use_coding_endpoint", arguments.get("use_coding_endpoint"), True
    )
    enable_thinking = parse_bool_argument(
        "enable_thinking", arguments.get("enable_thinking"), True
    )
    messages = build_messages(arguments)
    max_tokens = parse_optional_int_argument("max_tokens", arguments.get("max_tokens"))
    if max_tokens is not None and max_tokens < 1:
        raise UserFacingError("`max_tokens` must be at least 1.")
    temperature = parse_optional_float_argument("temperature", arguments.get("temperature"))
    top_p = parse_optional_float_argument("top_p", arguments.get("top_p"))

    base_url = CODING_BASE_URL if use_coding_endpoint else GENERAL_BASE_URL
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
    }

    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    if temperature is not None:
        payload["temperature"] = temperature
    if top_p is not None:
        payload["top_p"] = top_p

    payload["thinking"] = {"type": "enabled" if enable_thinking else "disabled"}

    request = urllib.request.Request(
        url=f"{base_url}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Language": "en-US,en",
            "User-Agent": "codex-zai-mcp/0.1.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            raw_body = response.read().decode("utf-8")
    except socket.timeout as exc:
        log_error("z.ai request timed out")
        raise UserFacingError("z.ai request timed out.") from exc
    except urllib.error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        log_error(f"z.ai HTTP {exc.code}: {error_body}")
        raise UserFacingError(f"z.ai request failed with HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        log_error(f"Could not reach z.ai: {exc.reason}")
        raise UserFacingError("Could not reach z.ai.") from exc

    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        log_error(f"z.ai returned invalid JSON: {raw_body[:500]!r}")
        raise UserFacingError("z.ai returned invalid JSON.") from exc
    if not isinstance(data, dict):
        log_error(f"z.ai returned unexpected JSON type: {type(data).__name__}")
        raise UserFacingError("z.ai returned an unexpected response shape.")

    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        log_error(f"z.ai response missing usable choices: {data!r}")
        raise UserFacingError("z.ai response did not include a usable completion.")

    choice = choices[0]
    message = choice.get("message") or {}
    if not isinstance(message, dict):
        log_error(f"z.ai response message had unexpected type: {type(message).__name__}")
        raise UserFacingError("z.ai response did not include a usable message.")

    return {
        "provider": "z.ai",
        "endpoint": "coding" if use_coding_endpoint else "general",
        "model": data.get("model") or model,
        "assistant": render_text_content(message.get("content")),
        "reasoning_content": render_text_content(message.get("reasoning_content")),
        "finish_reason": choice.get("finish_reason"),
        "usage": data.get("usage"),
        "id": data.get("id"),
    }


def encode_message(message: dict[str, Any]) -> bytes:
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


def read_message() -> dict[str, Any] | None:
    headers: dict[str, str] = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in {b"\r\n", b"\n"}:
            break
        try:
            decoded = line.decode("ascii")
        except UnicodeDecodeError:
            continue
        if ":" not in decoded:
            continue
        key, value = decoded.split(":", 1)
        headers[key.strip().lower()] = value.strip()

    content_length = headers.get("content-length")
    if content_length is None:
        return None
    try:
        body_length = int(content_length)
    except ValueError as exc:
        raise ProtocolError("invalid Content-Length header") from exc
    if body_length < 0:
        raise ProtocolError("negative Content-Length header")
    if body_length > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"message too large: {body_length} bytes")

    body = sys.stdin.buffer.read(body_length)
    if len(body) < body_length:
        raise ProtocolError("unexpected EOF while reading message body")
    try:
        message = json.loads(body.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ProtocolError("message body is not valid JSON") from exc
    if not isinstance(message, dict):
        raise ProtocolError("message body must decode to a JSON object")
    return message


def write_message(message: dict[str, Any]) -> None:
    sys.stdout.buffer.write(encode_message(message))
    sys.stdout.buffer.flush()


def write_result(request_id: Any, result: dict[str, Any]) -> None:
    write_message({"jsonrpc": "2.0", "id": request_id, "result": result})


def write_error(request_id: Any, code: int, message: str) -> None:
    write_message(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }
    )


def handle_request(message: dict[str, Any]) -> None:
    request_id = message.get("id")
    method = message.get("method")
    raw_params = message.get("params")

    if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
        write_error(request_id, -32600, "Invalid Request")
        return

    if raw_params is None:
        params: dict[str, Any] = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        write_error(request_id, -32600, "Invalid Request")
        return

    if method == "initialize":
        protocol_version = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
        write_result(
            request_id,
            {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )
        return

    if method == "notifications/initialized":
        return

    if method == "ping":
        write_result(request_id, {})
        return

    if method == "tools/list":
        write_result(request_id, {"tools": [TOOL_DEFINITION]})
        return

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            write_error(request_id, -32600, "Invalid Request")
            return
        if name != TOOL_DEFINITION["name"]:
            write_error(request_id, -32602, f"Unknown tool: {name}")
            return

        try:
            result = call_zai(arguments)
        except UserFacingError as exc:
            write_result(
                request_id,
                {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            )
            return
        except Exception as exc:  # noqa: BLE001
            log_error(f"tools/call failed: {exc!r}")
            write_result(
                request_id,
                {
                    "content": [{"type": "text", "text": "Internal error. See server stderr."}],
                    "isError": True,
                },
            )
            return

        write_result(
            request_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(result, ensure_ascii=False, indent=2),
                    }
                ]
            },
        )
        return

    if request_id is not None:
        write_error(request_id, -32601, f"Method not found: {method}")


def run_stdio_server() -> int:
    while True:
        message: dict[str, Any] | None = None
        try:
            message = read_message()
            if message is None:
                return 0
            handle_request(message)
        except ProtocolError as exc:
            log_error(f"stdio protocol error: {exc}")
            return 1
        except Exception as exc:  # noqa: BLE001
            log_error(f"unexpected server error: {exc!r}")
            request_id = message.get("id") if isinstance(message, dict) else None
            if request_id is not None:
                write_error(request_id, -32603, "Internal error")


def run_self_test() -> int:
    try:
        assert TOOL_DEFINITION["name"] == "zai_chat"
        assert build_messages({"prompt": "hi"}) == [{"role": "user", "content": "hi"}]
        assert build_messages({"messages": [{"role": "user", "content": "hi"}]}) == [
            {"role": "user", "content": "hi"}
        ]
        assert read_env_file(Path("/definitely/missing/file")) == {}
        assert parse_bool_argument("flag", "false", True) is False
        assert parse_bool_argument("flag", 1, False) is True
        assert parse_optional_int_argument("max_tokens", "12") == 12
        assert parse_optional_float_argument("temperature", "0.5") == 0.5
    except AssertionError as exc:
        print(f"self-test failed: {exc}", file=sys.stderr)
        return 1
    print("ok")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()
    return run_stdio_server()


if __name__ == "__main__":
    raise SystemExit(main())
