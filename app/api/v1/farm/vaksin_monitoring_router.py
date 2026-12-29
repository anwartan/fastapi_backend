"""Read-only monitoring pengingat vaksin Farm.

Jadwal dibaca langsung dari seluruh kolom tabel standard_vaksin dan dievaluasi
menggunakan parser aturan deterministik di ``app.services.farm.standar_vaksin``.
Riwayat vaksin fase kecil (ID_Kcl) dan mini (ID_Mini) tetap diwariskan ke
kandang besar turunannya, dan kelompok Mini/Kecil yang masih aktif ikut dipantau.
"""
from fastapi import APIRouter, Depends, Query

from app.auth import get_current_user_farm
from app.database import SessionDB1
from app.services.farm.standar_vaksin import (
    MAX_OVERDUE_DAYS,
    UPCOMING_DAYS,
    evaluasi_vaksin_kandang,
)

router = APIRouter()


def _date_value(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def _normalize_standar(rows: list[dict]) -> list[dict]:
    standar = []
    for row in rows:
        lower_map = {k.lower(): v for k, v in row.items()}
        nomor = lower_map.get("nomor")
        vaksin = lower_map.get("vaksin")
        entry = {
            "nomor": _date_value(nomor) if nomor is not None else None,
            "vaksin": "" if vaksin is None else str(vaksin).strip(),
        }
        for key, value in row.items():
            key_lower = key.lower()
            if key_lower in ("nomor", "vaksin"):
                continue
            if value is not None and str(value).strip() != "":
                entry[key_lower] = _date_value(value)

        if entry["vaksin"] or any(k not in ("nomor", "vaksin") for k in entry):
            standar.append(entry)
    return standar


@router.get("/monitoring")
def get_vaccination_monitoring(
    session: SessionDB1,
    max_overdue_days: int = Query(default=MAX_OVERDUE_DAYS, ge=1, le=90),
    upcoming_days: int = Query(default=UPCOMING_DAYS, ge=1, le=60),
    current_user=Depends(get_current_user_farm),
):
    """Kirim kandang, tanggal masuk, riwayat vaksin, standar, aturan terbaca, dan pengingat aktif."""
    evaluasi = evaluasi_vaksin_kandang(
        session,
        max_overdue_days=max_overdue_days,
        upcoming_days=upcoming_days,
    )
    return {
        "data": evaluasi["kandang_data"],
        "standar_vaksin": _normalize_standar(evaluasi["standar_rows"]),
        "aturan_terbaca": evaluasi["aturan"],
        "pengingat": evaluasi["pengingat"],
        "meta": {
            "max_overdue_days": evaluasi["max_overdue_days"],
            "upcoming_days": evaluasi["upcoming_days"],
            "jumlah_aturan_terbaca": len(evaluasi["aturan"]),
            "jumlah_pengingat_aktif": len(evaluasi["pengingat"]),
            "jumlah_terlewat_lama_disaring": evaluasi["terlewat_lama_count"],
        },
    }