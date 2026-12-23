"""Supaya chat tidak gagal karena model lambat: kecilkan data, coba model cepat, lalu jawab dari database."""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import date
from typing import Any

from sqlmodel import Session

from app.services.farm.farm_ai_service import ask_farm_ai
from app.services.farm.farm_metrics import tambah_pakan_vaksin
from app.services.farm.farm_query_engine import _period_from_question
from app.services.farm.farm_token_utils import fit_payload_to_token_budget

logger = logging.getLogger("farm_ai.timeout")


def buang_rincian(data: Any, pertanyaan: str) -> Any:
    """Rincian per hari memperbesar prompt; hanya dikirim bila memang diminta."""
    if re.search(r"harian|per hari|tiap hari|setiap hari|tanggal|grafik|tren", pertanyaan.lower()):
        return data
    if isinstance(data, dict):
        return {k: buang_rincian(v, pertanyaan) for k, v in data.items() if k != "rincian_harian"}
    if isinstance(data, list):
        return [buang_rincian(v, pertanyaan) for v in data]
    return data


def jawab_cadangan(analisa: dict[str, Any]) -> str:
    """Tabel langsung dari angka yang sudah dihitung, dipakai bila model tidak menjawab."""
    bagian: list[str] = []

    def telusuri(nilai: Any, judul: str) -> None:
        if isinstance(nilai, dict):
            for k, v in nilai.items():
                if k != "rincian_harian":
                    telusuri(v, k)
        elif isinstance(nilai, list) and nilai and isinstance(nilai[0], dict) and "kandang" in nilai[0]:
            kolom = [k for k, v in nilai[0].items()
                     if isinstance(v, (int, float, str)) and k not in ("alasan", "status_data")][:6]
            isi = [f"**{judul.replace('_', ' ')}**", "", "| " + " | ".join(k.replace("_", " ") for k in kolom) + " |",
                   "|" + "---|" * len(kolom)]
            for baris in nilai[:30]:
                isi.append("| " + " | ".join("-" if baris.get(k) is None else str(baris.get(k)) for k in kolom) + " |")
            bagian.append("\n".join(isi))

    telusuri(analisa, "data")
    if not bagian:
        return ("Model AI sedang tidak merespons, dan belum ada angka terhitung untuk pertanyaan ini. "
                "Coba lagi sebentar, atau tanyakan lebih spesifik (kandang dan periode).")
    return "Model AI sedang tidak merespons. Berikut angka langsung dari database, tanpa analisa:\n\n" + "\n\n".join(bagian[:3])


def jawab_model(messages: list[dict], payload: dict[str, Any], tier: str) -> tuple[str, dict, str]:
    try:
        return ask_farm_ai(messages, tier=tier, timeout=float(os.getenv("FARM_ANSWER_TIMEOUT", "25")))
    except RuntimeError as exc:  # timeout, koneksi, HTTP error dari provider
        logger.warning("Percobaan 1 gagal (tier=%s): %s", tier, exc)
    kecil, jumlah, _ = fit_payload_to_token_budget(payload, max_tokens=6000, model=os.getenv("FARM_OPENAI_MODEL"))
    ulang = [messages[0], {"role": "user", "content": (
        "Jawab singkat dan langsung berdasarkan data berikut. Jangan mengarang angka.\n\n"
        + json.dumps(kecil, ensure_ascii=False, default=str))}]
    try:
        return ask_farm_ai(ulang, tier="fast", timeout=12, effort="low")
    except RuntimeError as exc:
        logger.error("Percobaan 2 gagal (payload_tokens=%s): %s", jumlah, exc)
    return jawab_cadangan(payload.get("analisa_terhitung") or {}), {}, "cadangan-tanpa-ai"


# ---------------------------------------------------- pakan dewasa tanpa model
def jawab_pakan_dewasa(session: Session, pertanyaan: str) -> str | None:
    """Hitungan pakan ayam dewasa yang sederhana dijawab langsung. None = biarkan model yang menjawab."""
    q = pertanyaan.lower().strip()
    if (not re.search(r"\bpakan\b|\bfi\b|feed intake", q)
            or not re.match(r"(?:(?:cb|coba|tolong)\s+)?(?:berapa|hitung\w*|cek|lihat|tampil\w*|pakan|fi)\b", q)
            or re.search(r"kenapa|mengapa|analis|banding|saran|bagaimana|harian|per hari|tanggal|grafik|tren|vaksin|obat|telur|"
                         r"harga|biaya|stok|gudang|mini|kcl|kecil|anak|jenis|ingat|catat", q)):
        return None
    periode = _period_from_question(pertanyaan, date.today())
    konteks: dict[str, Any] = {"period": {"start": periode[0].isoformat(), "end": periode[1].isoformat()} if periode else {}}
    kandang = re.search(r"kandang\s+([0-9]+[a-z]?)\b", q)
    if kandang:
        konteks["selected_kandang"] = {"kandang": kandang.group(1)}
    analisa: dict[str, Any] = {}
    tambah_pakan_vaksin(session, pertanyaan, konteks, analisa, [])
    data = analisa.get("pakan_dan_vaksin_umur") or analisa.get("pakan_dan_vaksin") or {}
    baris = data.get("pakan_dewasa_per_kandang") or data.get("feed_intake_per_kandang")
    if not baris:
        return None
    judul = data.get("periode") or "menurut umur yang diminta"
    isi = [f"**Pakan ayam dewasa** ({judul})", "",
           "| Kandang | Total kg | g/ekor/hari | Standar g | Selisih |", "|---|---|---|---|---|"]
    for r in baris:
        std = r.get("standar_gram_rentang")
        selisih = r.get("selisih_vs_standar_persen")
        isi.append(f"| {r['kandang']} | {r.get('total_pakan_kg', '-')} "
                   f"| {r.get('feed_intake_gram_per_ekor_per_hari') or '-'} "
                   f"| {'–'.join(f'{v:g}' for v in std) if std else '-'} "
                   f"| {'-' if selisih is None else 'sesuai' if selisih == 0 else f'{selisih:+g}%'} |")
    return "\n".join(isi)
