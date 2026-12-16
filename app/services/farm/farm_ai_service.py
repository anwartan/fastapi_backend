from __future__ import annotations

import logging
import os
import requests


logger = logging.getLogger("farm_ai.provider")


def ask_farm_ai(messages: list[dict]):
    """OpenAI-compatible provider khusus Farm; tidak memakai konfigurasi CoffeeDay."""
    api_key = os.getenv("FARM_OPENAI_API_KEY")
    model = os.getenv("FARM_OPENAI_MODEL")
    base_url = os.getenv(
        "FARM_OPENAI_BASE_URL",
        "https://api.openai.com/v1",
    ).rstrip("/")

    if not api_key:
        raise RuntimeError("FARM_OPENAI_API_KEY belum diatur di environment backend.")
    if not model:
        raise RuntimeError("FARM_OPENAI_MODEL belum diatur di environment backend.")

    try:
        max_tokens = int(os.getenv("FARM_OPENAI_MAX_COMPLETION_TOKENS", "1200"))
        timeout_connect = float(os.getenv("FARM_OPENAI_CONNECT_TIMEOUT", "10"))
        timeout_read = float(os.getenv("FARM_OPENAI_READ_TIMEOUT", "75"))
    except ValueError as exc:
        raise RuntimeError("Konfigurasi timeout/token Farm AI harus berupa angka.") from exc

    payload = {
        "model": model,
        "messages": messages,
        "max_completion_tokens": max(256, min(max_tokens, 8000)),
    }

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
            raise RuntimeError(
                f"Provider Farm AI HTTP {response.status_code}: {response.text[:1200]}"
            )

        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("Provider Farm AI tidak mengembalikan choices.")

        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            # Beberapa provider mengembalikan content sebagai array blok teks.
            content = "\n".join(
                str(item.get("text", ""))
                for item in content
                if isinstance(item, dict) and item.get("type") in {"text", "output_text"}
            )
        if not content or not str(content).strip():
            finish_reason = choices[0].get("finish_reason")
            raise RuntimeError(
                f"Jawaban provider kosong (finish_reason={finish_reason})."
            )

        return (
            str(content).strip(),
            data.get("usage") or {},
            str(data.get("model") or model),
        )

    except requests.Timeout as exc:
        logger.exception("Timeout saat menghubungi provider Farm AI")
        raise RuntimeError(
            f"Provider Farm AI tidak merespons dalam {timeout_read:g} detik."
        ) from exc
    except requests.RequestException as exc:
        logger.exception("Koneksi provider Farm AI gagal")
        raise RuntimeError(f"Gagal menghubungi provider Farm AI: {exc}") from exc
