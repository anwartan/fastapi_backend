
import requests
import os


def ask_openai(messages):
    api_key = os.getenv("OPENAI_API_KEY")

    if not api_key:
        raise ValueError("OPENAI_API_KEY belum diatur.")

    base_url = os.getenv(
        "OPENAI_BASE_URL",
        "https://api.openai.com/v1"
    )

    model = os.getenv(
        "OPENAI_MODEL",
        "gpt-6.1-terra"
    )

    endpoint = f"{base_url.rstrip('/')}/chat/completions"

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    # Parameter dapat diatur per deployment; tidak ada pemotongan data analisis.
    max_tokens = int(os.getenv("COFFEEDAY_AI_MAX_COMPLETION_TOKENS", "1800"))
    connect_timeout = float(os.getenv("COFFEEDAY_AI_CONNECT_TIMEOUT", "10"))
    read_timeout = float(os.getenv("COFFEEDAY_AI_READ_TIMEOUT", "90"))

    payload = {
        "model": model,
        "messages": messages,
        "max_completion_tokens": max(256, max_tokens),
        "reasoning_effort": os.getenv("COFFEEDAY_AI_REASONING_EFFORT", "low"),
        # Prefix system prompt stabil; OpenAI dapat memakai prompt-cache otomatis.
        "prompt_cache_key": os.getenv("COFFEEDAY_AI_PROMPT_CACHE_KEY", "coffeeday-intelligence-v1"),
    }

    try:
        response = requests.post(
            endpoint,
            headers=headers,
            json=payload,
            timeout=(connect_timeout, read_timeout),
        )

        response.raise_for_status()

        result = response.json()

        choices = result.get("choices", [])

        if not choices:
            raise ValueError("AI tidak memberikan respons.")

        message = choices[0].get("message", {})
        reply = message.get("content")

        if not reply:
            raise ValueError(
                "Respons AI kosong atau tidak memiliki teks."
            )

        usage = result.get("usage", {})

        return reply, usage

    except requests.exceptions.Timeout:
        raise RuntimeError("Permintaan AI mengalami timeout.")

    except requests.exceptions.HTTPError as e:
        error_detail = response.text[:2000]
        raise RuntimeError(
            f"OpenAI API Error: {error_detail}"
        ) from e

    except requests.exceptions.RequestException as e:
        raise RuntimeError(
            f"Gagal menghubungi OpenAI: {str(e)}"
        ) from e
