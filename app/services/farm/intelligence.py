from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlmodel import Session

from app.services.farm.farm_query_engine import build_question_context


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def build_farm_snapshot(session: Session, days: int = 30) -> dict[str, Any]:
    """Bangun snapshot dashboard hanya dari 13 tabel resmi Farm AI."""
    if days < 1 or days > 365:
        raise ValueError("days harus antara 1 sampai 365.")

    end = date.today()
    start = end - timedelta(days=days - 1)
    context = build_question_context(
        session=session,
        question="Ringkasan seluruh Farm: ayam, populasi, vaksin, perubahan ayam, produksi telur, pakan, harga, standar produksi, dan kapasitas kandang",
        days=days,
    )
    data = context.get("data", {})

    bird_data = [
        {"tanggal": _iso(row.get("Tgl")), "ID": row.get("ID"), "mati": row.get("mati"), "sakit": row.get("sakit"), "jual": row.get("jual"), "ket": row.get("ket")}
        for row in data.get("ayam_keluar", [])
    ]
    egg_data = [
        {"tanggal": _iso(row.get("Tgl")), "ID": row.get("ID_ayam"), "Jmlh": row.get("Jmlh_butir"), "Persen": row.get("Persen"), "Minggu": None, "bulan": None}
        for row in data.get("produksi_telur", [])
    ]
    feed_data = []
    for row in data.get("pakan_ayammini", []):
        feed_data.append({"tanggal": _iso(row.get("Tgl")), "ID": row.get("ID"), "Kg": row.get("JmlhMkn"), "kelompok": "ayammini", "JmlhKlr": row.get("JmlhKlr"), "JmlhJual": row.get("JmlhJual")})
    for row in data.get("pakan_anak_ayam", []):
        feed_data.append({"tanggal": _iso(row.get("Tgl")), "ID": row.get("ID"), "Kg": row.get("Makanan"), "kelompok": "anak_ayam", "Mati": row.get("Mati")})
    def _kg(value: Any) -> float:
        import re
        match = re.search(r"-?\d+(?:[.,]\d+)?", str(value or ""))
        return float(match.group().replace(",", ".")) if match else 0.0

    from app.api.v1.farm.intelligence_router import analyze_farm_anomalies
    anomaly_result = analyze_farm_anomalies(session, today=end)
    return {
        "available": True,
        "period": {"start": start.isoformat(), "end": end.isoformat(), "days": days},
        "ayam_keluar": bird_data,
        "produksi_telur": egg_data,
        "pemakaian_pakan": feed_data,
        "operasional_live": context,
        "summary": {
            "total_mati_ayam_besar": sum(float(x.get("mati") or 0) for x in bird_data),
            "total_sakit_ayam_besar": sum(float(x.get("sakit") or 0) for x in bird_data),
            "total_jual_ayam_besar": sum(float(x.get("jual") or 0) for x in bird_data),
            "total_telur_butir": sum(float(x.get("Jmlh") or 0) for x in egg_data),
            "total_pakan_kg": round(sum(_kg(x.get("Kg")) for x in feed_data), 2),
        },
        "anomalies": anomaly_result.get("data", []),
        "scope_tabel": data.get("scope_tabel", []),
    }
