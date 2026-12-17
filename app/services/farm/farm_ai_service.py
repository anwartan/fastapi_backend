from __future__ import annotations

import logging
import os
import requests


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
            os.getenv("FARM_MAX_INPUT_TOKENS", "50000")
        )
    except ValueError as exc:
        raise RuntimeError(
            "Konfigurasi token dan timeout Farm AI harus berupa angka."
        ) from exc

    # Perkiraan konservatif: 1 token sekitar 3 karakter.
    # Ini bukan tokenizer persis, tetapi pengaman sebelum request dikirim.
    total_chars = sum(
        len(str(item.get("content") or ""))
        for item in messages
    )
    estimated_tokens = total_chars // 3

    logger.info(
        "[FARM AI PROVIDER] Input chars=%s estimated_tokens=%s limit=%s",
        total_chars,
        estimated_tokens,
        max_input_tokens,
    )

    if estimated_tokens > max_input_tokens:
        raise RuntimeError(
            "Konteks Farm AI masih terlalu besar: "
            f"perkiraan {estimated_tokens} token, "
            f"batas aplikasi {max_input_tokens}. "
            "Perkecil konteks database dan riwayat percakapan."
        )

    payload = {
        "model": model,
        "messages": messages,
        "max_completion_tokens": max(256, min(max_tokens, 8000)),
    }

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
        response = requests.post(
            f"{base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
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

        logger.info(
            "[FARM AI PROVIDER] Berhasil. model=%s prompt_tokens=%s "
            "completion_tokens=%s finish_reason=%s",
            data.get("model") or model,
            usage.get("prompt_tokens"),
            usage.get("completion_tokens"),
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