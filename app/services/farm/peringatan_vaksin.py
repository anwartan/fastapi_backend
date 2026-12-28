"""Peringatan vaksin lanjutan: kandang yang sudah ND LS Live tetapi belum IB 120 + IB Varian.

Aturan ditetapkan di konstanta di bawah. Teks di tabel standard_vaksin hanya ditampilkan
sebagai acuan, tidak diurai, jadi mengubah tabel TIDAK mengubah hitungan.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from sqlalchemy import select as sa_select
from sqlmodel import Session

from app.model.farm.ayamvaksin import Ayamvaksin
from app.services.farm.farm_query_engine import _to_date
from app.services.farm.standar_vaksin import _id, _kelompok, _kunci, baca_standar

UMUR_ND_LS = (35, 49)   # "umur 40-an": rentang umur saat ND LS Live dicatat
JEDA_HARI = 5           # IB diberikan 5 hari setelah ND LS Live
BATAS_TERLAMBAT = 30    # lewat dari ini dianggap data lama dan tidak ditampilkan

VAKSIN_LANJUTAN = (
    ("IB 120", "PT. Medion", re.compile(r"\bib[\s\-_.]*(h[\s\-_.]*)?120\b")),
    ("IB Varian", "PT. Ceva", re.compile(r"\bib[\s\-_.]*var(ian|iant)?\b")),
)
_ND_LS = re.compile(r"\bnd[\s\-_.]*(ls\b|la[\s\-_.]*s[o0]ta)")


def _teks(r) -> str:
    return f"{r.Vaksin or ''} | {r.PerVaksin or ''}".lower()


def nilai_kelompok(kelompok: dict, catatan: list, hari_ini: date) -> dict | None:
    """Peringatan untuk satu kandang, atau None kalau tidak perlu diperingatkan."""
    masuk = kelompok["masuk"]
    if not masuk:
        return None
    milik = []
    for r in catatan:
        tgl = _to_date(r.Tgl)
        if not tgl or not masuk <= tgl <= hari_ini:
            continue
        if any(kelompok[f] and _id(getattr(r, f)) == kelompok[f]
               for f in ("ID_Bsr", "ID_Mini", "ID_Kcl")):
            milik.append((tgl, _teks(r)))

    nd_ls = [t for t, teks in milik
             if _ND_LS.search(teks) and UMUR_ND_LS[0] <= (t - masuk).days <= UMUR_ND_LS[1]]
    if not nd_ls:
        return None
    tgl_nd = max(nd_ls)
    jatuh_tempo = tgl_nd + timedelta(days=JEDA_HARI)
    sisa = (jatuh_tempo - hari_ini).days
    if sisa < -BATAS_TERLAMBAT:
        return None

    belum = [{"nama": nama, "sumber": sumber}
             for nama, sumber, pola in VAKSIN_LANJUTAN
             if not any(t >= tgl_nd and pola.search(teks) for t, teks in milik)]
    if not belum:
        return None

    flock = kelompok["ID_Kcl"] or "-"
    return {
        "id": f"vaksin-ib:{flock}:{_kunci(kelompok['kandang'])}:{tgl_nd.isoformat()}",
        "kandang": kelompok["kandang"],
        "umur_hari": (hari_ini - masuk).days,
        "tgl_nd_ls": tgl_nd.isoformat(),
        "jatuh_tempo": jatuh_tempo.isoformat(),
        "sisa_hari": sisa,
        "belum": belum,
    }


def peringatan_vaksin(session: Session, diabaikan: set[str]) -> dict:
    hari_ini = date.today()
    catatan = session.execute(sa_select(Ayamvaksin.__table__)).all()
    data = []
    for k in _kelompok(session):
        item = nilai_kelompok(k, catatan, hari_ini)
        if item and item["id"] not in diabaikan:
            data.append(item)
    data.sort(key=lambda x: (x["sisa_hari"], x["kandang"]))

    acuan = ""
    for baris in baca_standar(session):
        teks = str(baris.get("Vaksin") or "")
        if VAKSIN_LANJUTAN[0][2].search(teks.lower()):
            acuan = teks.strip()
            break
    return {"data": data, "acuan": acuan}
