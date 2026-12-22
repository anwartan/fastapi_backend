"""Satu pintu untuk membaca pakan ayam dewasa (tabel ayammkn).

ayammkn.Tgl bertipe INT, jadi tanggalnya diterjemahkan di Python. Format yang dikenali:
  20260514            -> YYYYMMDD
  14 + Bulan 202605   -> hari + bulan (Bulan boleh YYYYMM atau YYYYMMDD)
  260514              -> YYMMDD
  46156               -> nomor seri tanggal (Excel/VB, hari sejak 30-12-1899)
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Iterable

from sqlmodel import Session, select

from app.model.farm.ayammkn import Ayammkn


def _angka(value: Any) -> float:
    try:
        return float(str(value or 0).strip().replace(",", "."))
    except ValueError:
        return 0.0


def _tanggal(teks: str, fmt: str) -> date | None:
    try:
        return datetime.strptime(teks, fmt).date()
    except ValueError:
        return None


def tanggal_pakan(tgl: Any, bulan: Any = None) -> date | None:
    if isinstance(tgl, datetime):
        return tgl.date()
    if isinstance(tgl, date):
        return tgl
    raw = str(tgl if tgl is not None else "").strip()
    if not raw.isdigit():
        return _tanggal(raw[:10], "%Y-%m-%d")
    if len(raw) == 8:
        return _tanggal(raw, "%Y%m%d")
    if len(raw) == 6:
        return _tanggal(raw, "%y%m%d")
    angka = int(raw)
    if 1 <= angka <= 31:
        b = str(bulan if bulan is not None else "").strip().replace("-", "")
        if len(b) >= 6 and b[:6].isdigit():
            return _tanggal(f"{b[:6]}{angka:02d}", "%Y%m%d")
        return None
    if 30000 <= angka <= 80000:
        return date(1899, 12, 30) + timedelta(days=angka)
    return None


def _query(session: Session, ayam_ids: Iterable[Any] | None) -> list[Any]:
    stmt = select(Ayammkn.__table__)
    if ayam_ids is not None:
        stmt = stmt.where(Ayammkn.ID.in_([str(i) for i in ayam_ids]))
    return list(session.execute(stmt).all())


def baca_pakan_dewasa(
    session: Session, start: date, end: date, ayam_ids: Iterable[Any] | None = None,
) -> list[SimpleNamespace]:
    """Baris pakan dalam periode, Tgl sudah berupa date dan jumlah dalam kg (float)."""
    hasil = []
    for r in _query(session, ayam_ids):
        hari = tanggal_pakan(r.Tgl, r.Bulan)
        ayam_id = int(_angka(r.ID))
        if hari and ayam_id and start <= hari <= end:
            hasil.append(SimpleNamespace(
                ID=ayam_id,
                ID_RAW=str(r.ID).strip() if r.ID is not None else None,
                Tgl=hari,
                Bulan=r.Bulan,
                Jmlh=_angka(r.Jmlh),
                Jns1=r.Jns1,
                Jmlh1=_angka(r.Jmlh1),
            ))
    hasil.sort(key=lambda x: x.Tgl, reverse=True)
    return hasil


def diagnosa_pakan(session: Session) -> dict[str, Any]:
    """Dipakai saat tidak ada pakan yang terbaca, supaya penyebabnya terlihat."""
    rows = _query(session, None)
    tanggal = [tanggal_pakan(r.Tgl, r.Bulan) for r in rows]
    terbaca = [t for t in tanggal if t]
    return {
        "jumlah_baris_ayammkn": len(rows),
        "baris_dengan_tanggal_terbaca": len(terbaca),
        "tanggal_paling_awal": min(terbaca).isoformat() if terbaca else None,
        "tanggal_paling_akhir": max(terbaca).isoformat() if terbaca else None,
        "contoh_mentah": [
            {"ID": r.ID, "Tgl": r.Tgl, "Bulan": r.Bulan, "Jmlh": r.Jmlh, "Jmlh1": r.Jmlh1}
            for r in rows[-5:]
        ],
    }
