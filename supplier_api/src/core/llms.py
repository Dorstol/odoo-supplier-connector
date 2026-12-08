"""Render the OpenAPI schema as Markdown for /llms.txt, so the text can't drift from the code."""

from __future__ import annotations

from typing import Any

from beartype import beartype

Schema = dict[str, Any]

WEBHOOKS = """\
## Webhooks

Every order change is sent as `POST` to the client's webhook URL:

    {"event_id": "<uuid>", "type": "order.updated", "created_at": "...", "order": {OrderResponse}}

- `X-Supplier-Timestamp`: Unix time of this attempt.
- `X-Supplier-Signature`: `sha256=` + hex HMAC-SHA256 of `<timestamp>.<raw body>`, keyed with the
  webhook secret.
- Any answer outside 2xx is retried after 10, 30, 60, 120 and then six times 240 seconds. The event
  ID stays the same.
- Events can arrive late or twice. Apply an order only if its `version` is higher than yours.
"""


def _type_name(schema: Schema) -> str:
    if "$ref" in schema:
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    if "anyOf" in schema:
        return " or ".join(dict.fromkeys(_type_name(option) for option in schema["anyOf"]))
    if schema.get("type") == "array":
        return f"list of {_type_name(schema['items'])}"
    return str(schema.get("format") or schema.get("type", "any"))


def _field(name: str, schema: Schema, required: bool, description: str = "") -> str:
    description = description or schema.get("description", "")
    suffix = f": {description}" if description else ""
    return f"- `{name}` ({_type_name(schema)}, {'required' if required else 'optional'}){suffix}"


def _body_type(message: Schema) -> str:
    for media_type in message.get("content", {}).values():
        return _type_name(media_type["schema"])
    return ""


def _operation(method: str, path: str, operation: Schema) -> list[str]:
    lines = [f"## {method.upper()} {path}", "", operation.get("summary", ""), ""]
    for parameter in operation.get("parameters", []):
        place = f"{parameter['in']} parameter"
        lines.append(
            _field(parameter["name"], parameter["schema"], parameter.get("required", False), place)
        )
    if "requestBody" in operation:
        lines.append(f"- Body: {_body_type(operation['requestBody'])}")
    for status, response in operation["responses"].items():
        body = _body_type(response)
        lines.append(f"- {status}: {response['description']}" + (f" ({body})" if body else ""))
    return [*lines, ""]


def _model(name: str, schema: Schema) -> list[str]:
    if "enum" in schema:
        return [f"### {name}", "", "One of: " + ", ".join(map(str, schema["enum"])), ""]
    required = schema.get("required", [])
    fields = [_field(key, value, key in required) for key, value in schema["properties"].items()]
    return [f"### {name}", "", *fields, ""]


@beartype
def render_llms_txt(openapi: Schema) -> str:
    info = openapi["info"]
    lines = [f"# {info['title']} {info['version']}", "", info["description"], ""]
    lines += [
        "Send your key in the `X-API-Key` header; `/api/v1/admin` takes `X-Admin-Key` instead.",
        "Prices are decimal strings. Errors look like",
        '`{"detail": {"code": "ORDER_NOT_FOUND", "message": "..."}}`.',
        "",
    ]
    for path, operations in openapi["paths"].items():
        for method, operation in operations.items():
            lines += _operation(method, path, operation)
    lines += [WEBHOOKS, "## Data types", ""]
    for name, schema in openapi["components"]["schemas"].items():
        lines += _model(name, schema)
    return "\n".join(lines)
