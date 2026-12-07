from unittest import result

from fastapi import APIRouter, Depends
from sqlmodel import select

from app.auth import get_current_user_farm
from app.database import SessionDB1

from app.model.farm.ayam import Ayam
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.mskanakayam import Mskanakayam


router = APIRouter()


@router.get("/vaksin/{date}/{kandang}")
def getvaksin(
    session: SessionDB1,
    date: str,
    kandang: str,
    current_user=Depends(get_current_user_farm)
):
    vaksin_umur = (
        select(
            Ayam.Kandang,
            Ayamvaksin.Vaksin,
            Ayamvaksin.PerVaksin,
            Ayamvaksin.Obat,
            Ayamvaksin.PerObat,
            Ayamvaksin.KetUmum,
            Mskanakayam.TglMsk
        )
        .select_from(Ayamvaksin)
        .join(
            Ayam,
            Ayam.ID == Ayamvaksin.ID_Bsr,
            isouter=True
        )
        .join(
            Mskanakayam,
            Mskanakayam.ID == Ayamvaksin.ID_Kcl,
            isouter=True
        )
        .where((Ayamvaksin.Tgl == date) & (Ayam.Kandang == kandang))
    )
    result = session.exec(vaksin_umur).all()

    return {
        "data": [
            {
                "Kandang": row.Kandang,
                "Vaksin": row.Vaksin,
                "PerVaksin":row.PerVaksin,
                "Obat": row.Obat,
                "PerObat": row.PerObat,
                "KetUmum": row.KetUmum,
                "TglMsk": row.TglMsk
            }
            for row in result
        ]
    }
@router.get("/kandangmini/vaksin")
def get_vaksin_kandang_mini(
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    stmt = (
        select(Ayamvaksin, Mskanakayam)
        .join(Mskanakayam, Ayamvaksin.ID_Mini == Mskanakayam.ID)
        .where(Ayamvaksin.ID_Mini.is_not(None))
        .where(Mskanakayam.PosAyamMini == True)  # noqa: E712
        .where(Mskanakayam.Kelas.is_not(None))
        .order_by(Mskanakayam.Kelas, Ayamvaksin.Tgl.desc())
    )
    rows = session.exec(stmt).all()

    return {
        "data": [
            {
                "Kandang": f"Mini {m.Kelas.strip().upper()}",
                "tglmsk": m.TglMsk or "",   # tanggal ayam masuk (untuk umur ayam)
                "tgl": v.Tgl or "",         # tanggal vaksin
                "vaksin": v.Vaksin or "",
                "pervaksin": v.PerVaksin or "",
                "obat": v.Obat or "",
                "perobat": v.PerObat or "",
                "ketumum": v.KetUmum or "",
            }
            for v, m in rows
            if m.Kelas and m.Kelas.strip()
        ]
    }