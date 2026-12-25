"""Validasi argumen MCP terhadap JSON Schema sebelum tool menyentuh database."""
from __future__ import annotations

import json
from typing import Any


def validate_arguments(schema: dict[str, Any], raw_arguments: str | dict[str, Any]) -> dict[str, Any]:
    try:
        args = json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
    except (TypeError, ValueError) as exc:
        raise ValueError("Argumen tool bukan JSON yang valid.") from exc
    if not isinstance(args, dict):
        raise ValueError("Argumen tool harus berupa object JSON.")
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    missing = [key for key in required if key not in args]
    if missing:
        raise ValueError("Parameter wajib belum diisi: " + ", ".join(missing))
    unknown = [key for key in args if properties and key not in properties]
    if unknown:
        raise ValueError("Parameter tidak dikenal: " + ", ".join(unknown))
    for key, value in args.items():
        spec = properties.get(key, {})
        expected = spec.get("type")
        if value is None:
            continue
        valid = True
        if expected == "string":
            valid = isinstance(value, str)
            if valid and len(value) > 500:
                raise ValueError(f"Parameter {key} terlalu panjang.")
        elif expected == "integer":
            valid = isinstance(value, int) and not isinstance(value, bool)
        elif expected == "number":
            valid = isinstance(value, (int, float)) and not isinstance(value, bool)
        elif expected == "boolean":
            valid = isinstance(value, bool)
        elif expected == "array":
            valid = isinstance(value, list) and len(value) <= 100
        elif expected == "object":
            valid = isinstance(value, dict)
        if not valid:
            raise ValueError(f"Tipe parameter {key} tidak sesuai schema ({expected}).")
        if "enum" in spec and value not in spec["enum"]:
            raise ValueError(f"Nilai parameter {key} tidak termasuk pilihan yang diizinkan.")
    return args
