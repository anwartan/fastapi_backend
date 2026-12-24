from __future__ import annotations

import logging
import os
import time
from contextvars import ContextVar
from typing import Literal
import requests

from app.services.farm.farm_token_utils import estimate_messages_tokens

logger = logging.getLogger("farm_ai.provider")

ModelTier = Literal["fast", "smart"]


def resolve_farm_model(tier: ModelTier = "fast") -> str:
    """Pilih model sesuai tingkat kompleksitas tugas. Fallback ke FARM_OPENAI_MODEL (mis. GPT Terra)."""
    if tier == "smart":
        model = os.getenv("FARM_OPENAI_MODEL_SMART") or os.getenv("FARM_OPENAI_MODEL")
    else:
        model = os.getenv("FARM_OPENAI_MODEL_FAST") or os.getenv("FARM_OPENAI_MODEL")

    if not model:
        raise RuntimeError(
            "FARM_OPENAI_MODEL (atau FARM_OPENAI_MODEL_FAST / FARM_OPENAI_MODEL_SMART) belum diatur."
        )
    return model.strip()


def pick_tier_for_question(
    question: str,
    has_warning: bool = False,
    has_research: bool = False,
) -> ModelTier:
    """Tentukan apakah pertanyaan cukup dijawab mode hemat (fast) atau butuh analisis dalam (smart)."""
    if has_warning or has_research:
        return "smart"

    q = (question or "").lower()
    complex_keywords = (
        "analisis", "bandingkan", "kenapa", "mengapa", "penyebab", "akar masalah",
        "prediksi", "proyeksi", "rekomendasi", "saran", "strategi", "anomali",
        "evaluasi", "kesimpulan", "tren", "turun", "naik drastis", "selisih",
    )
    if len(q) > 220 or any(kw in q for kw in complex_keywords):
        return "smart"
    return "fast"


class FarmAITimeout(RuntimeError):
    pass


_BATAS: ContextVar[float | None] = ContextVar("farm_ai_batas", default=None)


def atur_batas_waktu(detik: float) -> None:
    _BATAS.set(time.monotonic() + detik)


def sisa_waktu() -> float:
    batas = _BATAS.get()
    return float("inf") if batas is None else batas - time.monotonic()


def ask_farm_ai(
    messages: list[dict],
    tier: ModelTier = "smart",
    _token_override: int | None = None,
    timeout: float | None = None,
    effort: str | None = None,
):
    """OpenAI-compatible provider khusus Farm AI (kompatibel GPT Terra & OpenAI)."""
    api_key = os.getenv("FARM_OPENAI_API_KEY")
    model = resolve_farm_model(tier)
    base_url = os.getenv("FARM_OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")

    if not api_key:
        raise RuntimeError("FARM_OPENAI_API_KEY belum diatur.")

    try:
        default_max = "2500" if tier == "fast" else "4000"
        max_tokens = int(os.getenv("FARM_OPENAI_MAX_COMPLETION_TOKENS", default_max))
        timeout_connect = float(os.getenv("FARM_OPENAI_CONNECT_TIMEOUT", "10"))
        timeout_read = float(os.getenv("FARM_OPENAI_READ_TIMEOUT", "60"))
        max_input_tokens = int(os.getenv("FARM_HARD_INPUT_TOKENS", "100000"))
    except ValueError as exc:
        raise RuntimeError("Konfigurasi token dan timeout Farm AI harus berupa angka.") from exc

    if timeout:
        timeout_read = timeout
    sisa = sisa_waktu()
    if sisa < 3:
        raise FarmAITimeout("Batas waktu total Farm AI habis.")
    timeout_read = min(timeout_read, sisa)

    estimated_tokens, token_method = estimate_messages_tokens(messages, model)
    logger.info(
        "[FARM AI PROVIDER] tier=%s model=%s estimated_input_tokens=%s method=%s hard_limit=%s",
        tier, model, estimated_tokens, token_method, max_input_tokens,
    )

    if estimated_tokens > max_input_tokens:
        raise RuntimeError(
            "Konteks Farm AI melampaui pengaman ukuran input model: "
            f"perkiraan {estimated_tokens} token, batas teknis {max_input_tokens}. "
            "Perlu ringkasan/agregasi data lebih lanjut; periode analisis tidak dibatasi."
        )

    payload: dict = {
        "model": model,
        "messages": messages,
        "max_completion_tokens": max(256, min(max_tokens, 8000)),
    }

    cache_key = os.getenv("FARM_PROMPT_CACHE_KEY", "").strip()
    if cache_key and base_url == "https://api.openai.com/v1":
        payload["prompt_cache_key"] = f"{cache_key}:{tier}"[:128]

    reasoning_effort = os.getenv("FARM_OPENAI_REASONING_EFFORT", "").strip()
    reasoning_effort = effort or reasoning_effort
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort

    if _token_override:
        payload["max_completion_tokens"] = _token_override

    try:
        endpoint = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        response = requests.post(
            endpoint, headers=headers, json=payload,
            timeout=(timeout_connect, timeout_read),
        )

        if (
            not response.ok
            and "prompt_cache_key" in payload
            and response.status_code in (400, 422)
            and "prompt_cache_key" in response.text.lower()
        ):
            payload.pop("prompt_cache_key", None)
            response = requests.post(
                endpoint, headers=headers, json=payload,
                timeout=(timeout_connect, timeout_read),
            )

        if not response.ok and response.status_code in (400, 422) and "reasoning_effort" in response.text:
            payload.pop("reasoning_effort", None)
            response = requests.post(
                endpoint, headers=headers, json=payload,
                timeout=(timeout_connect, timeout_read),
            )

        if not response.ok:
            logger.error("[FARM AI PROVIDER] HTTP %s: %s", response.status_code, response.text[:1000])
            raise RuntimeError(f"Provider Farm AI HTTP {response.status_code}: {response.text[:500]}")

        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError("Provider Farm AI mengembalikan respons bukan JSON.") from exc

        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("Provider Farm AI tidak mengembalikan choices.")

        choice = choices[0] or {}
        message = choice.get("message") or {}
        finish_reason = choice.get("finish_reason")
        usage = data.get("usage") or {}
        content = message.get("content")

        if isinstance(content, list):
            content = "\n".join(
                item["text"]
                for item in content
                if isinstance(item, dict)
                and item.get("type") in ("text", "output_text")
                and isinstance(item.get("text"), str)
                and item.get("text").strip()
            )

        if not isinstance(content, str) or not content.strip():
            refusal = message.get("refusal")
            if refusal:
                raise RuntimeError(f"Provider menolak permintaan: {str(refusal)[:300]}")
            if finish_reason == "length" and payload["max_completion_tokens"] < 8000:
                return ask_farm_ai(messages, tier=tier, _token_override=8000, timeout=timeout, effort=effort)
            if finish_reason == "length":
                raise RuntimeError("Provider menghentikan jawaban karena batas token keluaran.")
            raise RuntimeError(f"Provider mengembalikan jawaban kosong. finish_reason={finish_reason}")

        prompt_details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
        cached_tokens = prompt_details.get("cached_tokens", 0) or 0
        prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0
        cache_rate = round((cached_tokens / prompt_tokens) * 100, 2) if prompt_tokens else 0.0

        usage = dict(usage)
        usage["farm_cached_tokens"] = int(cached_tokens)
        usage["farm_cache_hit_rate_percent"] = cache_rate
        usage["farm_prompt_cache_observed"] = bool(cached_tokens > 0)
        usage["farm_model_tier"] = tier

        logger.info(
            "[FARM AI PROVIDER] Berhasil. tier=%s model=%s prompt_tokens=%s cached_tokens=%s "
            "cache_hit_rate=%s%% completion_tokens=%s",
            tier, data.get("model") or model, prompt_tokens, cached_tokens, cache_rate,
            usage.get("completion_tokens", usage.get("output_tokens")),
        )

        return content.strip(), usage, str(data.get("model") or model)

    except requests.Timeout as exc:
        raise FarmAITimeout(f"Provider Farm AI timeout setelah {timeout_read:g} detik.") from exc
    except requests.RequestException as exc:
        raise RuntimeError(f"Koneksi provider Farm AI gagal: {exc}") from exc