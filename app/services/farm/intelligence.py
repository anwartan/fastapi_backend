from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlmodel import Session, select

from app.model.farm.ayamklr import Ayamklr
from app.model.farm.telurpro import Telurpro
from app.model.farm.TempLangsirMkn import TempLangsirMkn
from app.services.farm.farm_query_engine import build_question_context


def _date(value: Any):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw[:19], fmt).date()
        except ValueError:
            continue
    return None


def _records(rows, date_field, fields):
    output = []
    for row in rows:
        parsed = _date(getattr(row, date_field, None))
        item = {"tanggal": parsed.isoformat() if parsed else None}
        for field in fields:
            item[field] = getattr(row, field, None)
        output.append(item)
    return output


def build_farm_snapshot(session: Session, days: int = 30) -> dict[str, Any]:
    """Snapshot dashboard dengan data historis lama dan konteks operasional live."""
    if days < 1 or days > 365:
        raise ValueError("days harus antara 1 sampai 365.")

    end = date.today()
    start = end - timedelta(days=days - 1)
    start_iso = start.isoformat()

    bird_rows = session.exec(
        select(Ayamklr)
        .where(Ayamklr.Tgl >= start)
        .order_by(Ayamklr.Tgl)
        .limit(2000)
    ).all()
    egg_rows = session.exec(
        select(Telurpro)
        .where(Telurpro.Tgl >= start_iso)
        .order_by(Telurpro.Tgl)
        .limit(5000)
    ).all()
    feed_rows = session.exec(
        select(TempLangsirMkn)
        .where(TempLangsirMkn.Tgl >= start_iso)
        .order_by(TempLangsirMkn.Tgl)
        .limit(5000)
    ).all()

    bird_data = _records(bird_rows, "Tgl", ["ID", "mati", "sakit", "jual", "ket"])
    egg_data = _records(egg_rows, "Tgl", ["ID", "Jmlh", "Persen", "Minggu", "bulan"])
    feed_data = _records(feed_rows, "Tgl", ["Dist", "Kandang", "JenisMkn", "Goni", "Kg"])

    # Ambil struktur kandang, kapasitas, relasi mini/anak ayam, vaksin,
    # jumlah ayam terkini, langsir, dan pickup telur setiap kali snapshot dibuat.
    live_context = build_question_context(
        session=session,
        question=(
            "Ringkasan seluruh Farm: kandang, populasi ayam, ayam mini, anak ayam masuk, "
            "ayam keluar, vaksin, perubahan ayam, produksi telur, telur gudang, dan langsir pakan"
        ),
        days=days,
    )

    result = {
        "available": True,
        "period": {
            "start": start_iso,
            "end": end.isoformat(),
            "days": days,
        },
        "ayam_keluar": bird_data,
        "produksi_telur": egg_data,
        "pemakaian_pakan": feed_data,
        "operasional_live": live_context,
        "summary": {
            "total_mati": sum(int(row.get("mati") or 0) for row in bird_data),
            "total_sakit": sum(int(row.get("sakit") or 0) for row in bird_data),
            "total_jual": sum(int(row.get("jual") or 0) for row in bird_data),
            "total_telur": sum(int(row.get("Jmlh") or 0) for row in egg_data),
            "total_pakan_kg": round(
                sum(float(row.get("Kg") or 0) for row in feed_data), 2
            ),
        },
    }

    # Satu mesin deteksi dipakai API dashboard dan pemindaian manual.
    from app.api.v1.farm.intelligence_router import analyze_farm_anomalies
    result["anomalies"] = analyze_farm_anomalies(
        session,
        today=end,
    ).get("data", [])

    return result
