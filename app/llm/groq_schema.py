"""Translate supported Pydantic shapes to the Groq strict JSON Schema contract."""

from __future__ import annotations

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
        key: value for key, value in node.items() if key not in {"default", "title"}
    }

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
