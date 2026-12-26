"""Bahan untuk AI: standar vaksin (teks bebas di standard_vaksin) + umur dan riwayat vaksin tiap kelompok ayam.

Aturan vaksin TIDAK diurai di kode. Tabel dibaca ulang setiap dipanggil, jadi perubahan isinya langsung berlaku.
"""
from __future__ import annotations

import re
from datetime import date

from sqlalchemy import MetaData, Table, select as sa_select
from sqlmodel import Session

from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.mskanakayam import Mskanakayam
from app.services.farm import pakan_muda as pm
from app.services.farm.farm_query_engine import _to_date


def _kunci(v) -> str:
    return re.sub(r"[^a-z0-9]", "", str(v or "").lower()).replace("kandang", "")


def _id(v) -> str:
    teks = str(v if v is not None else "").strip()
    if teks.endswith(".0"):
        teks = teks[:-2]
    return "" if teks in ("", "0") else teks


def baca_standar(session: Session) -> list[dict]:
    tabel = Table("standard_vaksin", MetaData(), autoload_with=session.connection())
    urut = list(tabel.primary_key.columns) or list(tabel.columns)[:1]
    return [{k: v for k, v in r.items() if str(v or "").strip()}
            for r in session.execute(sa_select(tabel).order_by(*urut)).mappings()]


def _kelompok(session: Session) -> list[dict]:
    """Kandang besar, kelompok mini, dan anak ayam beserta ID silsilahnya."""
    ayam = session.execute(sa_select(Ayam.__table__)).all()
    mini = {_id(m.ID): m for m in session.execute(sa_select(Ayammini.__table__)).all()}
    bibit = {_id(b.ID): b for b in session.execute(sa_select(Mskanakayam.__table__)).all()}
    hasil = []

    def tambah(nama, id_bsr, id_mini, id_kcl):
        b = bibit.get(id_kcl)
        hasil.append({"kandang": nama, "masuk": _to_date(b.TglMsk) if b else None,
                      "ID_Bsr": id_bsr, "ID_Mini": id_mini, "ID_Kcl": id_kcl})

    for a in ayam:
        nama = str(a.Kandang or "").strip()
        if nama:
            m = mini.get(_id(a.ID_Mini))
            tambah(nama, _id(a.ID), _id(a.ID_Mini), _id(m.ID_kcl) if m else "")
    for i, m in mini.items():
        if pm._flag(m.PosAyamMini):
            tambah(f"Mini {str(m.Kelas or m.Ket or i).strip().upper()}", "", i, _id(m.ID_kcl))
    for i, b in bibit.items():
        if pm._flag(b.PosAyamKcl):
            tambah(f"Kecil {str(b.Kelas or i).strip().upper()}", "", "", i)
    return hasil


def bahan_vaksin(session: Session, kandang: str = "") -> dict:
    hari_ini = date.today()
    standar = baca_standar(session)
    catatan = session.execute(sa_select(Ayamvaksin.__table__)).all()
    cari = _kunci(kandang)
    # satu kandang: riwayat lengkap; semua kandang: ringkas agar hemat token
    batas = 60 if cari else 8

    hasil, tanpa_masuk = [], []
    for k in _kelompok(session):
        if cari and cari != _kunci(k["kandang"]):
            continue
        if not k["masuk"]:
            tanpa_masuk.append(k["kandang"])
            continue
        riwayat = []
        for r in catatan:
            tgl = _to_date(r.Tgl)
            nama = str(r.Vaksin or "").strip()
            if not nama or not tgl or not k["masuk"] <= tgl <= hari_ini:
                continue
            if any(k[f] and _id(getattr(r, f)) == k[f] for f in ("ID_Bsr", "ID_Mini", "ID_Kcl")):
                riwayat.append((tgl, f"{tgl.isoformat()} (umur {(tgl - k['masuk']).days} hari): {nama}"))
        riwayat.sort()
        hasil.append({
            "kandang": k["kandang"], "tanggal_masuk": k["masuk"].isoformat(),
            "umur_hari": (hari_ini - k["masuk"]).days,
            "riwayat_vaksin": [teks for _, teks in riwayat[-batas:]],
            "riwayat_lebih_lama_tidak_ditampilkan": max(0, len(riwayat) - batas),
        })
    return {"hari_ini": hari_ini.isoformat(),
            "standar_vaksin": standar or "tabel standard_vaksin masih kosong",
            "kandang": hasil, "tanpa_tanggal_masuk": tanpa_masuk}
