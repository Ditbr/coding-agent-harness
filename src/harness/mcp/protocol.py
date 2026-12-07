"""JSON-RPC envelopes and shared MCP protocol rules."""

from __future__ import annotations

import json
import math
from typing import Any

JSONRPC_VERSION = "2.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
DEFAULT_MAX_MESSAGE_BYTES = 4 * 1024 * 1024

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

Message = dict[str, Any]
RequestId = int | str


class MCPProtocolError(Exception):
    def __init__(self, message: str, code: int = INVALID_REQUEST) -> None:
        super().__init__(message)
        self.code = code


class MCPTransportError(Exception):
    """The transport could not send or receive a complete message."""


def negotiate_protocol_version(requested: str) -> str:
    return requested if requested in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]


def _unique_object(pairs: list[tuple[str, Any]]) -> Message:
    result: Message = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _finite_float(raw: str) -> float:
    number = float(raw)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def parse_json(data: bytes, max_bytes: int = DEFAULT_MAX_MESSAGE_BYTES) -> Any:
    if len(data) > max_bytes:
        raise MCPTransportError("MCP message exceeds the byte limit")
    try:
        return json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_float=_finite_float, parse_constant=_finite_float,
        )
    except (ValueError, RecursionError):
        raise MCPProtocolError("Invalid UTF-8 JSON", PARSE_ERROR) from None


def validate_message(value: Any) -> Message:
    if not isinstance(value, dict) or value.get("jsonrpc") != JSONRPC_VERSION:
        raise MCPProtocolError("Invalid JSON-RPC envelope")
    request_id = value.get("id")
    if request_id is not None and type(request_id) not in (int, str):
        raise MCPProtocolError("Invalid JSON-RPC id")
    if "method" in value:
        if not isinstance(value["method"], str) or not value["method"]:
            raise MCPProtocolError("Invalid JSON-RPC method")
        if "result" in value or "error" in value or ("id" in value and request_id is None):
            raise MCPProtocolError("Invalid JSON-RPC request")
        if "params" in value and not isinstance(value["params"], dict):
            raise MCPProtocolError("MCP params must be an object", INVALID_PARAMS)
    else:
        has_error = "error" in value
        if ("id" not in value or "params" in value or has_error == ("result" in value)
                or (request_id is None and not has_error)):
            raise MCPProtocolError("Invalid JSON-RPC response")
        if has_error:
            error = value["error"]
            if (not isinstance(error, dict) or type(error.get("code")) is not int
                    or not isinstance(error.get("message"), str)):
                raise MCPProtocolError("Invalid JSON-RPC error")
    return value


def decode_message(data: bytes, max_bytes: int = DEFAULT_MAX_MESSAGE_BYTES) -> Message:
    return validate_message(parse_json(data, max_bytes))


def decode_packet(data: bytes, max_bytes: int = DEFAULT_MAX_MESSAGE_BYTES) -> list[Message]:
    value = parse_json(data, max_bytes)
    if isinstance(value, list):
        if not value:
            raise MCPProtocolError("Empty JSON-RPC batch")
        return [validate_message(message) for message in value]
    return [validate_message(value)]


def encode_message(
    message: Message | list[Message], max_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
) -> bytes:
    if isinstance(message, list):
        if not message:
            raise MCPProtocolError("Empty JSON-RPC batch")
        for entry in message:
            validate_message(entry)
    else:
        validate_message(message)
    encoder = json.JSONEncoder(separators=(",", ":"), allow_nan=False)
    data = bytearray()
    try:
        for chunk in encoder.iterencode(message):
            encoded = chunk.encode("utf-8")
            if len(data) + len(encoded) > max_bytes:
                raise MCPTransportError("MCP message exceeds the byte limit")
            data.extend(encoded)
    except (ValueError, TypeError, RecursionError):
        raise MCPProtocolError("Message cannot be encoded as JSON") from None
    return bytes(data)


def make_request(method: str, request_id: RequestId, params: Message | None = None) -> Message:
    return {**make_notification(method, params), "id": request_id}


def make_notification(method: str, params: Message | None = None) -> Message:
    message = {"jsonrpc": JSONRPC_VERSION, "method": method}
    if params is not None:
        return {**message, "params": params}
    return message


def make_result(request_id: RequestId, result: Any) -> Message:
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "result": result}


def make_error(request_id: RequestId | None, code: int, message: str) -> Message:
    return {"jsonrpc": JSONRPC_VERSION, "id": request_id, "error": {"code": code, "message": message}}


def extract_tool_result(result: Any) -> tuple[str, bool, list[Message]]:
    if not isinstance(result, dict):
        raise MCPProtocolError("Invalid tools/call result")
    content = result.get("content")
    is_error = result.get("isError", False)
    if not isinstance(content, list) or type(is_error) is not bool:
        raise MCPProtocolError("Invalid tools/call content or isError")
    parts = []
    for item in content:
        if not isinstance(item, dict) or not isinstance(kind := item.get("type"), str) or not kind:
            raise MCPProtocolError("Invalid tools/call content item")
        if kind == "text":
            if not isinstance(item.get("text"), str):
                raise MCPProtocolError("Invalid tools/call text")
            parts.append(item["text"])
        else:
            parts.append(f"[Non-text MCP content: {kind}]")
    return "\n".join(parts) or ("MCP tool reported an error" if is_error else ""), is_error, content
