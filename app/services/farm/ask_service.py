# from __future__ import annotations

# import json

# from app.services.farm.farm_query_engine import build_question_context
# from app.services.farm.farm_ai_service import ask_farm_ai as _provider_ask


# async def ask_farm_ai(session, question: str, days: int = 60):
#     if not question or not question.strip():
#         raise ValueError("Pertanyaan tidak boleh kosong.")
#     if days < 1 or days > 365:
#         raise ValueError("days harus antara 1 sampai 365.")

#     # Endpoint /farm-ai/ask juga memakai data live dan pemetaan yang sama
#     # dengan endpoint percakapan /ai/chat.
#     context = build_question_context(
#         session=session,
#         question=question.strip(),
#         days=days,
#     )
#     system_prompt = (
#         "Kamu Ternak AI Intelligence, analis operasional peternakan. "
#         "Jawab dalam Bahasa Indonesia yang jelas dan terstruktur. "
#         "Gunakan hanya fakta yang disediakan dari database live. "
#         "Jangan mengarang angka, kandang, tanggal, satuan, atau relasi. "
#         "Bedakan fakta database, perhitungan, indikasi, hipotesis, dan rekomendasi. "
#         "Jika data tidak ditemukan atau sumber error, katakan dengan jelas; jangan menganggapnya nol. "
#         "Gunakan hanya 15 tabel yang tercantum pada konteks Farm AI. "
#         "Relasi ayam: Ayam.ID_Mini = Ayammini.ID dan Ayammini.ID_kcl = Mskanakayam.ID. "
#         "Relasi vaksin: ID_Kcl ke Mskanakayam.ID, ID_Mini ke Ayammini.ID, ID_Bsr ke Ayam.ID. "
#         "Relasi pakan: InpAyammini.ID ke Ayammini.ID dan InpHarAnakAyam.ID ke Mskanakayam.ID. "
#         "Pakan dalam kg; jangan campur dengan jumlah ekor. JmlhKlr ayammini adalah mati, JmlhJual adalah dijual. "
#         "Telurpro.Jmlh adalah butir, Telurpro.Persen gunakan apa adanya. 30 butir = 1 papan dan 300 butir = 1 ikat. "
#         "Umur dihitung dari Mskanakayam.TglMsk; cocokkan datapebanding.Day/Week dan gunakan Persen sebagai standar produksi. "
#         "Populasi gunakan JmlhSkrg terbaru per Ayam.ID dari PerubahanDataAyam, jangan jumlahkan histori. "
#         "Jangan memberikan diagnosis penyakit hewan. "
#         "Jangan menampilkan JSON mentah. Berikan jawaban langsung, bukti angka dan tanggal, "
#         "kesimpulan, lalu langkah pemeriksaan.\n\n"
#         "KONTEKS DATABASE FARM:\n"
#         + json.dumps(context, ensure_ascii=False, default=str)
#     )

#     session.commit()  # lepas koneksi DB selama menunggu model AI
#     reply, usage, model = _provider_ask([
#         {"role": "system", "content": system_prompt},
#         {"role": "user", "content": question.strip()},
#     ])
#     return {
#         "reply": reply,
#         "provider": "farm_openai",
#         "model": model,
#         "usage": usage,
#         "context_generated_at": context.get("generated_at"),
#         "selected_kandang": context.get("selected_kandang"),
#         "sources_checked": context.get("source_status", {}),
#     }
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
        "Gunakan hanya 15 tabel yang tercantum pada konteks Farm AI. "
        "Relasi ayam: Ayam.ID_Mini = Ayammini.ID dan Ayammini.ID_kcl = Mskanakayam.ID. "
        "Relasi vaksin: ID_Kcl ke Mskanakayam.ID, ID_Mini ke Ayammini.ID, ID_Bsr ke Ayam.ID. "
        "Relasi pakan: InpAyammini.ID ke Ayammini.ID dan InpHarAnakAyam.ID ke Mskanakayam.ID. "
        "Pakan dalam kg; jangan campur dengan jumlah ekor. JmlhKlr ayammini adalah mati, JmlhJual adalah dijual. "
        "Telurpro.Jmlh adalah butir, Telurpro.Persen gunakan apa adanya. 30 butir = 1 papan dan 300 butir = 1 ikat. "
        "Umur dihitung dari Mskanakayam.TglMsk; cocokkan datapebanding.Day/Week dan gunakan Persen sebagai standar produksi. "
        "Populasi gunakan JmlhSkrg terbaru per Ayam.ID dari PerubahanDataAyam, jangan jumlahkan histori. "
        "Jangan memberikan diagnosis penyakit hewan. "
        "Jangan menampilkan JSON mentah. Berikan jawaban langsung, bukti angka dan tanggal, "
        "kesimpulan, lalu langkah pemeriksaan.\n\n"
        "KONTEKS DATABASE FARM:\n"
        + json.dumps(context, ensure_ascii=False, default=str)
    )

    session.commit()  # lepas koneksi DB selama menunggu model AI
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
