"""Read-only endpoint for Farm vaccination reminders.

All schedule text is read from standard_vaksin; no schedule is hard-coded here.
"""
from collections import defaultdict
from fastapi import APIRouter, Depends
from sqlmodel import select

from app.auth import get_current_user_farm
from app.database import SessionDB1
from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.datakandang import Datakandang
from app.model.farm.Standard_Vaksin import standard_vaksin

router = APIRouter()


def _value(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


@router.get("/monitoring")
def get_vaccination_monitoring(
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    """Return master pens, their flock entry dates, vaccine history and standards."""
    masters = session.exec(select(Datakandang)).all()

    # Ayam -> Ayammini -> Mskanakayam is the existing Farm ID relationship.
    cohort_stmt = (
        select(Ayam, Ayammini, Mskanakayam)
        .select_from(Ayam)
        .join(Ayammini, Ayam.ID_Mini == Ayammini.ID, isouter=True)
        .join(Mskanakayam, Ayammini.ID_kcl == Mskanakayam.ID, isouter=True)
    )
    cohort_rows = session.exec(cohort_stmt).all()

    # The old vaccination screen already associates large-flock records by ID_Bsr.
    history_stmt = (
        select(Ayamvaksin, Ayam)
        .select_from(Ayamvaksin)
        .join(Ayam, Ayam.ID == Ayamvaksin.ID_Bsr, isouter=True)
    )
    history_rows = session.exec(history_stmt).all()

    pens = {}
    for master in masters:
        name = (master.Kandang or "").strip()
        if name:
            pens[name.casefold()] = {
                "kandang": name,
                "kapasitas": master.kapasitas,
                "kelompok": [],
                "riwayat_vaksin": [],
            }

    for ayam, mini, masuk in cohort_rows:
        name = (ayam.Kandang or "").strip()
        if not name:
            continue
        key = name.casefold()
        pen = pens.setdefault(key, {
            "kandang": name, "kapasitas": None,
            "kelompok": [], "riwayat_vaksin": [],
        })
        entry_date = masuk.TglMsk if masuk else None
        # Preserve cohort identity; never fabricate a date when relation is absent.
        cohort_id = masuk.ID if masuk else None
        marker = (cohort_id, _value(entry_date), ayam.Jenisayam)
        if not any((g.get("id_masuk"), g.get("tgl_masuk"), g.get("jenis_ayam")) == marker
                   for g in pen["kelompok"]):
            pen["kelompok"].append({
                "id_ayam": ayam.ID,
                "id_mini": ayam.ID_Mini,
                "id_masuk": cohort_id,
                "tgl_masuk": _value(entry_date),
                "jenis_ayam": ayam.Jenisayam,
            })

    for vaksin, ayam in history_rows:
        name = (ayam.Kandang or "").strip() if ayam else ""
        if not name:
            continue
        key = name.casefold()
        pen = pens.setdefault(key, {
            "kandang": name, "kapasitas": None,
            "kelompok": [], "riwayat_vaksin": [],
        })
        pen["riwayat_vaksin"].append({
            "id_kcl": vaksin.ID_Kcl,
            "id_mini": vaksin.ID_Mini,
            "id_besar": vaksin.ID_Bsr,
            "tanggal": vaksin.Tgl,
            "vaksin": vaksin.Vaksin or "",
            "per_vaksin": vaksin.PerVaksin or "",
            "obat": vaksin.Obat or "",
            "per_obat": vaksin.PerObat or "",
            "keterangan": vaksin.KetUmum or "",
        })

    standards = session.exec(select(standard_vaksin).order_by(standard_vaksin.Nomor)).all()
    result = list(pens.values())
    result.sort(key=lambda p: p["kandang"].casefold())
    for pen in result:
        pen["riwayat_vaksin"].sort(key=lambda r: r.get("tanggal") or "", reverse=True)
    return {
        "data": result,
        "standar_vaksin": [
            {"nomor": item.Nomor, "vaksin": item.Vaksin or ""}
            for item in standards
        ],
    }
