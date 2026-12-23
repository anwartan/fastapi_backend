"""Ukur kecepatan provider Farm AI. Jalankan dari folder di atas app:  python -m app.cek_ai"""
import os
import time

from dotenv import load_dotenv

load_dotenv()

from app.services.farm.farm_ai_service import ask_farm_ai, resolve_farm_model  # noqa: E402

print("base_url:", os.getenv("FARM_OPENAI_BASE_URL", "(default OpenAI)"))
for tier in ("fast", "smart"):
    mulai = time.perf_counter()
    try:
        print(f"{tier}: {resolve_farm_model(tier)}")
        ask_farm_ai([{"role": "user", "content": "Balas satu kata: halo"}], tier=tier, timeout=90)
        print(f"  OK {time.perf_counter() - mulai:.1f} detik")
    except Exception as exc:
        print(f"  GAGAL {time.perf_counter() - mulai:.1f} detik: {exc}")
