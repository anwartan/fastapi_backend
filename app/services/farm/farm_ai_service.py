from __future__ import annotations

import logging
import os
import requests

from app.services.farm.farm_token_utils import estimate_messages_tokens


logger = logging.getLogger("farm_ai.provider")


def ask_farm_ai(messages: list[dict], _token_override: int | None = None):
    """OpenAI-compatible provider khusus Farm AI."""

    api_key = os.getenv("FARM_OPENAI_API_KEY")
    model = os.getenv("FARM_OPENAI_MODEL")

    base_url = os.getenv(
        "FARM_OPENAI_BASE_URL",
        "https://api.openai.com/v1",
    ).rstrip("/")

    if not api_key:
        raise RuntimeError(
            "FARM_OPENAI_API_KEY belum diatur."
        )

    if not model:
        raise RuntimeError(
            "FARM_OPENAI_MODEL belum diatur."
        )

    try:
        max_tokens = int(
            os.getenv("FARM_OPENAI_MAX_COMPLETION_TOKENS", "4000")
        )
        timeout_connect = float(
            os.getenv("FARM_OPENAI_CONNECT_TIMEOUT", "10")
        )
        timeout_read = float(
            os.getenv("FARM_OPENAI_READ_TIMEOUT", "60")
        )
        max_input_tokens = int(
            os.getenv("FARM_HARD_INPUT_TOKENS", "100000")
        )
    except ValueError as exc:
        raise RuntimeError(
            "Konfigurasi token dan timeout Farm AI harus berupa angka."
        ) from exc

    estimated_tokens, token_method = estimate_messages_tokens(messages, model)

    logger.info(
        "[FARM AI PROVIDER] estimated_input_tokens=%s method=%s hard_limit=%s",
        estimated_tokens,
        token_method,
        max_input_tokens,
    )

    if estimated_tokens > max_input_tokens:
        raise RuntimeError(
            "Konteks Farm AI melampaui pengaman ukuran input model: "
            f"perkiraan {estimated_tokens} token, batas teknis {max_input_tokens}. "
            "Perlu ringkasan/agregasi data lebih lanjut; periode analisis tidak dibatasi."
        )

    payload = {
        "model": model,
        "messages": messages,
        "max_completion_tokens": max(256, min(max_tokens, 8000)),
    }

    # OpenAI Prompt Caching is automatic for supported models when the prefix is
    # stable and long enough. Optional key improves routing on older model families.
    cache_key = os.getenv("FARM_PROMPT_CACHE_KEY", "").strip()
    if cache_key and base_url == "https://api.openai.com/v1":
        payload["prompt_cache_key"] = cache_key[:128]

    # Opsional, hanya untuk model reasoning. "low" menghemat token output.
    reasoning_effort = os.getenv("FARM_OPENAI_REASONING_EFFORT", "").strip()
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort

    if _token_override:
        payload["max_completion_tokens"] = _token_override

    logger.info(
        "[FARM AI PROVIDER] max_completion_tokens=%s",
        payload["max_completion_tokens"],
    )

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
        # Some OpenAI-compatible gateways reject OpenAI-only cache routing fields.
        # Retry once without that optional field; prompt caching can still be automatic.
        if (not response.ok and "prompt_cache_key" in payload
                and response.status_code in (400, 422)
                and "prompt_cache_key" in response.text.lower()):
            logger.warning("[FARM AI PROVIDER] Gateway menolak prompt_cache_key; retry tanpa field opsional.")
            payload.pop("prompt_cache_key", None)
            response = requests.post(
                endpoint, headers=headers, json=payload,
                timeout=(timeout_connect, timeout_read),
            )

        if not response.ok:
            logger.error(
                "[FARM AI PROVIDER] HTTP %s: %s",
                response.status_code,
                response.text[:1000],
            )
            raise RuntimeError(
                f"Provider Farm AI HTTP {response.status_code}: "
                f"{response.text[:500]}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError(
                "Provider Farm AI mengembalikan respons bukan JSON."
            ) from exc

        choices = data.get("choices") or []

        if not choices:
            logger.error(
                "[FARM AI PROVIDER] Respons tidak memiliki choices. Keys=%s",
                list(data.keys()),
            )
            raise RuntimeError(
                "Provider Farm AI tidak mengembalikan choices."
            )

        choice = choices[0] or {}
        message = choice.get("message") or {}

        finish_reason = choice.get("finish_reason")
        usage = data.get("usage") or {}

        content = message.get("content")

        if isinstance(content, list):
            text_parts = []

            for item in content:
                if not isinstance(item, dict):
                    continue

                if item.get("type") in ("text", "output_text"):
                    text_value = item.get("text")

                    if isinstance(text_value, str) and text_value.strip():
                        text_parts.append(text_value)

            content = "\n".join(text_parts)

        if not isinstance(content, str) or not content.strip():
            refusal = message.get("refusal")
            message_keys = list(message.keys())

            logger.error(
                "[FARM AI PROVIDER] Jawaban kosong. "
                "finish_reason=%s refusal=%s message_keys=%s usage=%s",
                finish_reason,
                str(refusal)[:300] if refusal else None,
                message_keys,
                usage,
            )

            if refusal:
                raise RuntimeError(
                    f"Provider menolak permintaan: {str(refusal)[:300]}"
                )

            # Jatah output habis: ulangi satu kali dengan batas tertinggi.
            if finish_reason == "length" and payload["max_completion_tokens"] < 8000:
                logger.warning("[FARM AI PROVIDER] Token output habis, mencoba ulang dengan 8000.")
                return ask_farm_ai(messages, _token_override=8000)

            if finish_reason == "length":
                raise RuntimeError(
                    "Provider menghentikan jawaban karena batas token keluaran."
                )

            raise RuntimeError(
                "Provider mengembalikan jawaban kosong. "
                f"finish_reason={finish_reason}; "
                f"message_keys={message_keys}"
            )

        prompt_details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
        cached_tokens = prompt_details.get("cached_tokens", 0) or 0
        prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0
        cache_rate = round((cached_tokens / prompt_tokens) * 100, 2) if prompt_tokens else 0.0
        # Expose provider-observed cache metrics to the Farm chat response so the
        # deployment can be verified from real API usage, not a local assumption.
        usage = dict(usage)
        usage["farm_cached_tokens"] = int(cached_tokens)
        usage["farm_cache_hit_rate_percent"] = cache_rate
        usage["farm_prompt_cache_observed"] = bool(cached_tokens > 0)
        logger.info(
            "[FARM AI PROVIDER] Berhasil. model=%s prompt_tokens=%s cached_tokens=%s "
            "cache_hit_rate=%s%% completion_tokens=%s finish_reason=%s",
            data.get("model") or model,
            prompt_tokens,
            cached_tokens,
            cache_rate,
            usage.get("completion_tokens", usage.get("output_tokens")),
            finish_reason,
        )

        return (
            content.strip(),
            usage,
            str(data.get("model") or model),
        )

    except requests.Timeout as exc:
        logger.exception(
            "[FARM AI PROVIDER] Request timeout."
        )
        raise RuntimeError(
            f"Provider Farm AI timeout setelah {timeout_read:g} detik."
        ) from exc

    except requests.RequestException as exc:
        logger.exception(
            "[FARM AI PROVIDER] Koneksi gagal."
        )
        raise RuntimeError(
            f"Koneksi provider Farm AI gagal: {exc}"
        ) from exc