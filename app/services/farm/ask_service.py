from __future__ import annotations

import json

from app.services.farm.farm_query_engine import build_question_context
from app.services.farm.farm_ai_service import ask_farm_ai as _provider_ask


async def ask_farm_ai(session, question: str, days: int = 60):
    if not question or not question.strip():
        raise ValueError("Pertanyaan tidak boleh kosong.")
    if days < 1 or days > 365:
        raise ValueError("days harus antara 1 sampai 365.")

    # Endpoint /farm-ai/ask juga memakai data live dan pemetaan yang sama
    # dengan endpoint percakapan /ai/chat.
    context = build_question_context(
        session=session,
        question=question.strip(),
        days=days,
    )
    system_prompt = (
        "Kamu Ternak AI Intelligence, analis operasional peternakan. "
        "Jawab dalam Bahasa Indonesia yang jelas dan terstruktur. "
        "Gunakan hanya fakta yang disediakan dari database live. "
        "Jangan mengarang angka, kandang, tanggal, satuan, atau relasi. "
        "Bedakan fakta database, perhitungan, indikasi, hipotesis, dan rekomendasi. "
        "Jika data tidak ditemukan atau sumber error, katakan dengan jelas; jangan menganggapnya nol. "
        "Untuk populasi gunakan catatan tanggal terbaru, bukan jumlah lintas tanggal. "
        "Data telur gudang umum tidak boleh dianggap berasal dari satu kandang. "
        "Jangan menghitung saldo telur masuk-keluar jika pembelian, telur pecah, retur, "
        "dan penyesuaian lainnya belum lengkap; gunakan catatan Telursisa sebagai saldo tercatat. "
        "Jelaskan batasan relasi yang belum memiliki foreign key. "
        "Jangan memberikan diagnosis penyakit hewan. "
        "Jangan menampilkan JSON mentah. Berikan jawaban langsung, bukti angka dan tanggal, "
        "kesimpulan, lalu langkah pemeriksaan.\n\n"
        "KONTEKS DATABASE FARM:\n"
        + json.dumps(context, ensure_ascii=False, default=str)
    )

    reply, usage, model = _provider_ask([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": question.strip()},
    ])
    return {
        "reply": reply,
        "provider": "farm_openai",
        "model": model,
        "usage": usage,
        "context_generated_at": context.get("generated_at"),
        "selected_kandang": context.get("selected_kandang"),
        "sources_checked": context.get("source_status", {}),
    }
