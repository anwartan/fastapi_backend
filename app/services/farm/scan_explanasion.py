"""Penjelasan AI untuk hasil scan. Status anomali tetap ditentukan aturan, bukan AI."""
from __future__ import annotations

import json
import logging
from typing import Any

from app.services.farm.farm_ai_service import ask_farm_ai

logger = logging.getLogger("farm_ai.scan")

# Batas kandang per panggilan supaya jawaban tidak terpotong.
MAX_HOUSES = 10

SYSTEM_PROMPT = (
    "Kamu analis operasional peternakan ayam petelur. Untuk setiap kandang, "
    "jelaskan dalam Bahasa Indonesia kemungkinan kaitan antar temuan dan urutan "
    "pemeriksaan, maksimal 60 kata. Gunakan hanya fakta yang diberikan. Jangan "
    "mengubah atau mengarang angka. Jangan mendiagnosis penyakit dan jangan "
    "menyatakan sebab-akibat sebagai pasti. Jika faktor pakan sesuai standar atau "
    "datanya belum cukup, jangan menyalahkan pakan. Jika ada temuan vaksin terlambat/jatuh tempo, ingatkan verifikasi catatan vaksinasi dan nama produk sesuai sumbernya. Ikuti catatan_lapangan: "
    "jangan menyarankan hal yang sudah dikonfirmasi pengguna. Balas HANYA objek JSON: "
    'kunci = nama kandang, nilai = teks penjelasan.'
)


def add_ai_explanations(warnings: list[dict[str, Any]], notes: list[dict[str, Any]] | None = None) -> str:
    """Tambahkan penjelasan AI ke satu kartu per kandang (mengubah list di tempat).

    Return: "tidak_perlu", "berhasil", atau "gagal". Tidak pernah melempar error.
    """
    houses: dict[str, list[dict[str, Any]]] = {}
    for warning in warnings:
        house = str(warning.get("kandang") or "").strip()
        if house:
            houses.setdefault(house, []).append(warning)
    if not houses:
        return "tidak_perlu"

    selected = list(houses)[:MAX_HOUSES]
    facts = {
        house: {
            "temuan": [w.get("description") for w in houses[house]],
            "catatan_lapangan": [
                n["catatan"] for n in notes or []
                if n["kandang"].casefold() in (house.casefold(), "semua")
            ][:5],
        }
        for house in selected
    }

    try:
        reply = ask_farm_ai([
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(facts, ensure_ascii=False)},
        ], tier="fast", effort="low", timeout=30)[0]
        # Abaikan teks atau pagar kode di luar objek JSON.
        result = json.loads(reply[reply.index("{"):reply.rindex("}") + 1])
        added = 0
        for house in selected:
            explanation = result.get(house)
            if not isinstance(explanation, str) or not explanation.strip():
                continue
            # Kartu gabungan diprioritaskan, lalu produksi, lalu yang lain.
            order = ["risiko_gabungan_per_kandang", "produksi_telur_per_kandang", "kematian_per_kandang", "vaksin_terlambat", "vaksin_jatuh_tempo"]
            target = min(
                houses[house],
                key=lambda w: order.index(w["type"]) if w.get("type") in order else len(order),
            )
            target["penjelasan_ai"] = explanation.strip()[:800]
            target["analysis"] = f"{target.get('analysis', '')}\n\nAnalisis AI: {target['penjelasan_ai']}"
            added += 1
        return "berhasil" if added else "gagal"
    except Exception:
        logger.exception("Penjelasan AI untuk scan gagal; memakai teks aturan.")
        return "gagal"