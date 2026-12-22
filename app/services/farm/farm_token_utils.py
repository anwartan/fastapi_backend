from __future__ import annotations

import json
import logging
import math
from typing import Any

logger = logging.getLogger("farm_ai.tokens")


def estimate_text_tokens(text: str, model: str | None = None) -> tuple[int, str]:
    """Estimate token count with tiktoken when installed; otherwise conservative fallback."""
    value = text or ""
    try:
        import tiktoken  # type: ignore

        encoding = None
        if model:
            try:
                encoding = tiktoken.encoding_for_model(model)
            except Exception:
                encoding = None
        if encoding is None:
            encoding = tiktoken.get_encoding("cl100k_base")
        return len(encoding.encode(value)), "tiktoken"
    except Exception:
        # Indonesian, JSON and SQL often tokenize more densely than plain English.
        # 2.7 chars/token is intentionally conservative, not an exact tokenizer.
        return max(1, math.ceil(len(value) / 2.7)), "chars_fallback_2_7"


def estimate_messages_tokens(messages: list[dict[str, Any]], model: str | None = None) -> tuple[int, str]:
    total = 3
    method = "chars_fallback_3"
    for message in messages:
        content = str(message.get("content") or "")
        count, method = estimate_text_tokens(content, model)
        total += count + 4  # role/message framing estimate
    return total, method


def estimate_payload_tokens(payload: Any, model: str | None = None) -> tuple[int, str]:
    serialized = json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))
    return estimate_text_tokens(serialized, model)


def compact_farm_context(context: dict[str, Any], max_chars: int = 180_000) -> dict[str, Any]:
    """Reduce detail payload while preserving period summaries and source-quality metadata."""
    compact = dict(context)
    data = dict(compact.get("data") or {})
    # Preserve age/cycle context, but trim verbose row-level arrays first.
    priority = {"umur_semua_kandang", "benchmark_eksternal_isa_brown"}
    for key, value in list(data.items()):
        if isinstance(value, list) and key not in priority:
            data[key] = value[:200]
    compact["data"] = data
    text_to_sql = compact.get("text_to_sql")
    if isinstance(text_to_sql, dict) and isinstance(text_to_sql.get("rows"), list):
        text_to_sql = dict(text_to_sql)
        text_to_sql["rows"] = text_to_sql["rows"][:300]
        compact["text_to_sql"] = text_to_sql

    def size() -> int:
        return len(json.dumps(compact, ensure_ascii=False, default=str))

    if size() > max_chars:
        for key, value in list(data.items()):
            if isinstance(value, list) and key not in priority:
                data[key] = value[:40]
        compact["data"] = data

    if size() > max_chars:
        # Keep only the most useful age candidates, never remove the SQL historical summary.
        if isinstance(data.get("umur_semua_kandang"), list):
            data["umur_semua_kandang"] = data["umur_semua_kandang"][:80]
        compact["data"] = data

    return compact


def fit_payload_to_token_budget(
    payload: dict[str, Any],
    max_tokens: int,
    model: str | None = None,
) -> tuple[dict[str, Any], int, list[str]]:
    """Shrink optional detail while preserving the question and SQL historical aggregates.

    The monthly SQL summary is deliberately never truncated here. Row-level details,
    notes, and external prose are reduced first so long date ranges remain analyzable.
    """
    import copy

    fitted = copy.deepcopy(payload)
    changes: list[str] = []

    def token_count() -> int:
        return estimate_payload_tokens(fitted, model)[0]

    context = fitted.get("konteks_database_farm")
    if not isinstance(context, dict):
        context = {}
        fitted["konteks_database_farm"] = context

    data = context.get("data")
    if not isinstance(data, dict):
        data = {}
        context["data"] = data
    sql_context = context.get("text_to_sql")
    if isinstance(sql_context, dict) and isinstance(sql_context.get("rows"), list):
        for sql_limit in (60, 30, 10, 0):
            if token_count() <= max_tokens:
                break
            if len(sql_context["rows"]) > sql_limit:
                sql_context["rows"] = sql_context["rows"][:sql_limit]
                sql_context["truncated"] = True
                changes.append(f"text_to_sql_rows_dibatasi_{sql_limit}")

    # The selected pen's cohort/age matching is important; keep it larger than
    # ordinary detail arrays, but never replace the SQL monthly aggregate.
    for limit in (120, 60, 30, 12, 5, 0):
        if token_count() <= max_tokens:
            break
        changed = False
        for key, value in list(data.items()):
            if not isinstance(value, list) or key in {"benchmark_eksternal_isa_brown"}:
                continue
            keep = min(limit, 80) if key == "umur_semua_kandang" else limit
            if len(value) > keep:
                data[key] = value[:keep]
                changed = True
        if changed:
            changes.append(f"detail_database_dibatasi_{limit}")

    if token_count() > max_tokens:
        knowledge = fitted.get("pengetahuan_disetujui")
        if isinstance(knowledge, list) and len(knowledge) > 1:
            fitted["pengetahuan_disetujui"] = knowledge[:1]
            changes.append("pengetahuan_dikurangi")

    if token_count() > max_tokens:
        notes = fitted.get("catatan_pembelajaran")
        if isinstance(notes, dict) and isinstance(notes.get("catatan"), list):
            notes["catatan"] = notes["catatan"][:1]
            changes.append("catatan_pembelajaran_dikurangi")

    if token_count() > max_tokens:
        warnings = fitted.get("warning_dipilih")
        if isinstance(warnings, list) and len(warnings) > 1:
            fitted["warning_dipilih"] = warnings[:1]
            changes.append("warning_dikurangi")

    if token_count() > max_tokens:
        research = fitted.get("riset_eksternal")
        if isinstance(research, dict):
            prose = research.get("konteks")
            if isinstance(prose, str) and len(prose) > 2500:
                research["konteks"] = prose[:2500] + "\n[Ringkasan riset dipotong untuk batas konteks.]"
                changes.append("prosa_riset_diringkas")

    return fitted, token_count(), changes
