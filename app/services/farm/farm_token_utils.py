from __future__ import annotations

import copy
import json
import logging
import math
from typing import Any

logger = logging.getLogger("farm_ai.tokens")


def estimate_text_tokens(text: str, model: str | None = None) -> tuple[int, str]:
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
        # Fallback konservatif untuk JSON/SQL dan bahasa Indonesia.
        return max(1, math.ceil(len(value) / 2.7)), "chars_fallback_2_7"


def estimate_messages_tokens(messages: list[dict[str, Any]], model: str | None = None) -> tuple[int, str]:
    total, method = 3, "chars_fallback_3"
    for message in messages:
        count, method = estimate_text_tokens(str(message.get("content") or ""), model)
        total += count + 4
    return total, method


def estimate_payload_tokens(payload: Any, model: str | None = None) -> tuple[int, str]:
    serialized = json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))
    return estimate_text_tokens(serialized, model)


_RAW_KEYS = {
    "data_ayam", "ayam_keluar", "produksi_telur", "raw_rows", "raw_data",
    "detail_rows", "rincian_harian", "data_harian", "daily_rows",
    "sql_rows", "query_rows", "records", "debug_rows", "sample_rows",
}
_DETAIL_KEYS = {
    "rincian", "detail", "details", "raw", "rows", "records",
    "data_asli", "data_mentah", "hasil_query_mentah",
}
_HOUSE_KEYS = {"kandang", "nama_kandang", "house", "kandang_name"}


def _is_house_summary_list(value: list[Any]) -> bool:
    return bool(value) and all(
        isinstance(item, dict) and any(k in item for k in _HOUSE_KEYS)
        for item in value
    )


def _compact_tree(value: Any, key: str = "", depth: int = 0) -> Any:
    """Keep all kandang summary rows; remove verbose raw/day-level payload."""
    normalized = key.lower()
    if normalized in _RAW_KEYS:
        return None
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for child_key, child in value.items():
            nk = child_key.lower()
            if nk in _RAW_KEYS:
                continue
            if nk in _DETAIL_KEYS and isinstance(child, (dict, list)):
                continue
            result[child_key] = _compact_tree(child, child_key, depth + 1)
        return result
    if isinstance(value, list):
        if _is_house_summary_list(value):
            # Jangan membuang kandang; hanya ringkas detail di dalam tiap kandang.
            return [_compact_tree(item, key, depth + 1) for item in value]
        # Kandidat umur tetap cukup luas; array detail umum dibatasi.
        limit = 80 if "umur" in normalized or "cohort" in normalized else 30
        return [_compact_tree(item, key, depth + 1) for item in value[:limit]]
    if isinstance(value, str):
        if len(value) > 5000:
            return value[:5000] + "\n[teks tambahan diringkas]"
    return value


def compact_farm_context(context: dict[str, Any], max_chars: int = 100_000) -> dict[str, Any]:
    compact = _compact_tree(context)
    if not isinstance(compact, dict):
        return {}
    data = compact.get("data")
    if isinstance(data, dict):
        # Data mentah tidak perlu dikirim ulang jika hasil agregasi sudah tersedia.
        for key in list(data):
            if key.lower() in _RAW_KEYS:
                data.pop(key, None)
    return compact


def fit_payload_to_token_budget(
    payload: dict[str, Any],
    max_tokens: int,
    model: str | None = None,
) -> tuple[dict[str, Any], int, list[str]]:
    """Compress optional context while preserving calculated metrics and every house summary."""
    fitted = copy.deepcopy(payload)
    changes: list[str] = []

    def count() -> int:
        return estimate_payload_tokens(fitted, model)[0]

    before = count()

    # 1) Hapus baris mentah yang tidak boleh menjadi pengganti agregasi SQL.
    context = fitted.get("konteks_database_farm")
    if isinstance(context, dict):
        data = context.get("data")
        if isinstance(data, dict):
            for key in list(data):
                if key.lower() in _RAW_KEYS:
                    data.pop(key, None)
                    changes.append(f"baris_mentah_dihapus:{key}")
        sql = context.get("text_to_sql")
        if isinstance(sql, dict) and isinstance(sql.get("rows"), list):
            if len(sql["rows"]) > 40:
                sql["rows"] = sql["rows"][:40]
                sql["truncated"] = True
                changes.append("baris_text_to_sql_dibatasi_40")

    # 2) Ringkas pohon payload, termasuk analisa_terhitung (sebelumnya tidak disentuh).
    for key in ("analisa_terhitung", "konteks_database_farm", "rencana_query"):
        if key in fitted:
            fitted[key] = _compact_tree(fitted[key], key)
    if "analisa_terhitung" in fitted:
        changes.append("analisa_terhitung_diringkas_tanpa_membuang_ringkasan_kandang")

    # 3) Hilangkan duplikasi konteks yang sudah tersedia di hasil hitungan.
    context = fitted.get("konteks_database_farm")
    if isinstance(context, dict):
        for key in ("analisa_perbandingan_kandang", "perbandingan_umur_sama"):
            if key in context and key in (fitted.get("analisa_terhitung") or {}):
                context.pop(key, None)
                changes.append(f"konteks_duplikat_dihapus:{key}")

    # 4) Pangkas hanya konteks opsional; semua baris ringkasan per kandang tetap dipertahankan.
    if count() > max_tokens:
        hist = fitted.get("history")
        if isinstance(hist, list) and len(hist) > 1:
            fitted["history"] = hist[-1:]
            changes.append("history_disisakan_1")
    if count() > max_tokens:
        notes = fitted.get("catatan_pembelajaran")
        if isinstance(notes, dict) and isinstance(notes.get("catatan"), list):
            notes["catatan"] = notes["catatan"][:2]
            changes.append("catatan_opsional_dibatasi_2")
    if count() > max_tokens:
        knowledge = fitted.get("pengetahuan_disetujui")
        if isinstance(knowledge, list) and len(knowledge) > 3:
            fitted["pengetahuan_disetujui"] = knowledge[:3]
            changes.append("knowledge_opsional_dibatasi_3")
    if count() > max_tokens:
        warnings = fitted.get("warning_dipilih")
        if isinstance(warnings, list) and len(warnings) > 20:
            fitted["warning_dipilih"] = warnings[:20]
            changes.append("warning_opsional_dibatasi_20")
    if count() > max_tokens:
        research = fitted.get("riset_eksternal")
        if isinstance(research, dict) and isinstance(research.get("konteks"), str):
            research["konteks"] = research["konteks"][:1200]
            changes.append("riset_eksternal_diringkas_1200_karakter")

    # 5) Pangkas teks aturan/catatan panjang; instruksi inti sistem tetap ada di system prompt.
    if count() > max_tokens:
        rules = fitted.get("aturan_dari_pengguna")
        if isinstance(rules, list):
            fitted["aturan_dari_pengguna"] = rules[-10:]
            changes.append("aturan_lama_dibatasi_10")

    after = count()
    logger.info(
        "[FARM AI TOKENS] payload_compression before=%s after=%s budget=%s changes=%s",
        before, after, max_tokens, changes,
    )
    return fitted, after, changes
