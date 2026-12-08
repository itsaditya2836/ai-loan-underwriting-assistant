"""Translate supported Pydantic shapes to the Groq strict JSON Schema contract.

Groq's constrained decoding enforces structure (types, required keys, enums) but
not length limits: a string longer than ``maxLength`` is generated and then
rejected with HTTP 400 ``json_validate_failed``. Live runs on 8 December 2026
showed this was the main cause of failed Groq advisories. The wire schema
therefore states length limits as descriptions, and ``clip_to_schema`` trims
the reply to the Pydantic limits before local validation.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, PydanticInvalidForJsonSchema

from app.llm.exceptions import LLMErrorCode, LLMProviderError

_SCHEMA_KEYS = {
    "$defs",
    "$ref",
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "anyOf",
    "enum",
    "const",
    "title",
    "description",
    "default",
    "minLength",
    "maxLength",
    "pattern",
    "minItems",
    "maxItems",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
}
# Limits Groq validates after generation instead of enforcing during it.
_UNENFORCED_LIMITS = {"maxLength", "maxItems"}
_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}


def build_groq_strict_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """Require closed objects and retain local constraints without mutating the DTO."""
    try:
        root = schema.model_json_schema(mode="validation")
        definitions = root.get("$defs", {})
        if root.get("type") != "object":
            raise ValueError
        return _normalize_node(root, definitions)
    except (ValueError, PydanticInvalidForJsonSchema):
        raise LLMProviderError(
            "The response contract is incompatible with Groq strict JSON Schema.",
            error_code=LLMErrorCode.SCHEMA_INCOMPATIBLE,
            provider="groq",
        ) from None


def _normalize_node(
    node: dict[str, Any], definitions: dict[str, Any]
) -> dict[str, Any]:
    if not isinstance(node, dict) or node.keys() - _SCHEMA_KEYS:
        raise ValueError

    kind = node.get("type")
    if kind is not None and (not isinstance(kind, str) or kind not in _TYPES):
        raise ValueError
    normalized = {
        key: value
        for key, value in node.items()
        if key not in {"default", "title"} | _UNENFORCED_LIMITS
    }
    hints = []
    if "maxLength" in node:
        hints.append(f"At most {node['maxLength']} characters.")
    if "maxItems" in node:
        hints.append(f"At most {node['maxItems']} items.")
    if hints:
        normalized["description"] = " ".join(
            filter(None, [node.get("description"), *hints])
        )

    if "$ref" in node:
        ref = node["$ref"]
        if (
            not isinstance(ref, str)
            or not ref.startswith("#/$defs/")
            or ref.removeprefix("#/$defs/") not in definitions
            or node.keys() - {"$ref", "description", "title", "default"}
        ):
            raise ValueError
    if "$defs" in node:
        normalized["$defs"] = {
            name: _normalize_node(definition, definitions)
            for name, definition in node["$defs"].items()
        }
    if "anyOf" in node:
        normalized["anyOf"] = [
            _normalize_node(branch, definitions) for branch in node["anyOf"]
        ]
    if kind == "object":
        properties = node.get("properties")
        if not properties or node.get("additionalProperties", False) is not False:
            raise ValueError
        normalized["properties"] = {
            name: _normalize_node(prop, definitions)
            for name, prop in properties.items()
        }
        normalized["required"] = list(properties)
        normalized["additionalProperties"] = False
    if kind == "array":
        if "items" not in node:
            raise ValueError
        normalized["items"] = _normalize_node(node["items"], definitions)
    if kind is None and not ({"$ref", "anyOf", "enum", "const"} & node.keys()):
        # Untyped fields such as Any would permit unrestricted values.
        raise ValueError
    return normalized


def clip_to_schema(raw_json: str, schema: type[BaseModel]) -> str:
    """Trim strings and lists in a JSON reply to the Pydantic length limits.

    Only over-long values change; everything else, including invalid JSON, is
    returned unchanged so local validation still reports real contract errors.
    """
    try:
        data = json.loads(raw_json)
        root = schema.model_json_schema(mode="validation")
    except (ValueError, PydanticInvalidForJsonSchema):
        return raw_json
    clipped = _clip(data, root, root.get("$defs", {}))
    return json.dumps(clipped, ensure_ascii=False) if clipped != data else raw_json


def _clip(value: Any, node: dict[str, Any], definitions: dict[str, Any]) -> Any:
    if "$ref" in node:
        node = definitions.get(node["$ref"].removeprefix("#/$defs/"), {})
    if "anyOf" in node:
        for branch in node["anyOf"]:
            if _matches(value, branch, definitions):
                return _clip(value, branch, definitions)
        return value
    if isinstance(value, str) and isinstance(node.get("maxLength"), int):
        limit = node["maxLength"]
        if len(value) > limit:
            return value[: max(limit - 1, 0)].rstrip() + "\u2026"
        return value
    if isinstance(value, list) and node.get("type") == "array":
        limit = node.get("maxItems")
        items = value[:limit] if isinstance(limit, int) else value
        return [_clip(item, node.get("items", {}), definitions) for item in items]
    if isinstance(value, dict) and node.get("type") == "object":
        props = node.get("properties", {})
        return {
            key: _clip(item, props[key], definitions) if key in props else item
            for key, item in value.items()
        }
    return value


def _matches(value: Any, node: dict[str, Any], definitions: dict[str, Any]) -> bool:
    if "$ref" in node:
        node = definitions.get(node["$ref"].removeprefix("#/$defs/"), {})
    kind = node.get("type")
    return {
        "string": isinstance(value, str),
        "array": isinstance(value, list),
        "object": isinstance(value, dict),
        "null": value is None,
        "boolean": isinstance(value, bool),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
    }.get(kind, False)
