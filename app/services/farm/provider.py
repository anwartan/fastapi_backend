from __future__ import annotations

import os
import httpx


class FarmAIProviderError(RuntimeError):
    pass


async def ask_provider(system_prompt: str, user_prompt: str) -> str:
    """Provider untuk service analisis Farm, terpisah dari konfigurasi CoffeeDay."""
    api_key = os.getenv("FARM_OPENAI_API_KEY")
    model = os.getenv("FARM_OPENAI_MODEL")
    base_url = os.getenv("FARM_OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    if not api_key or not model:
        raise FarmAIProviderError(
            "FARM_OPENAI_API_KEY atau FARM_OPENAI_MODEL belum diatur."
        )

    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    timeout = float(os.getenv("FARM_OPENAI_TIMEOUT", "120"))
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            f"{base_url}/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
    if response.is_error:
        raise FarmAIProviderError(
            f"Farm AI provider gagal ({response.status_code}): {response.text[:500]}"
        )
    data = response.json()
    try:
        content = data["choices"][0]["message"]["content"]
        if not content or not str(content).strip():
            raise ValueError("Jawaban kosong")
        return str(content).strip()
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise FarmAIProviderError("Format respons provider Farm AI tidak dikenali.") from exc
