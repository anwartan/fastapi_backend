"""Cek pakan di database asli.
    python -m app.cek_pakan        -> ringkasan tabel ayammkn
    python -m app.cek_pakan 30     -> alasan per kandang pada umur 30 minggu
"""
import sys
from datetime import date

from sqlmodel import Session

from app.database import engine_db
from app.services.farm.farm_metrics import hitung_pakan_vaksin_umur
from app.services.farm.pakan_dewasa import _query, diagnosa_pakan

with Session(engine_db) as session:
    for kunci, nilai in diagnosa_pakan(session).items():
        print(f"{kunci}: {nilai}")
    if len(sys.argv) > 1:
        hasil = hitung_pakan_vaksin_umur(session, int(sys.argv[1]) * 7, date.today())
        id_kandang = set()
        for k in hasil["feed_intake_per_kandang"]:
            id_kandang.update(str(i) for i in k["id_ayam"])
            print(f"kandang {k['kandang']} | ID {k['id_ayam']} | {k['jendela_tanggal']} | "
                  f"FI {k['feed_intake_gram_per_ekor_per_hari']} | pakan {k['pakan_tercatat_dari']} "
                  f"s.d. {k['pakan_tercatat_sampai']} | {k['alasan']}")
        lain = sorted({str(r.ID) for r in _query(session, None)} - id_kandang)
        print("ID di ayammkn yang tidak cocok dengan kandang di atas:", lain[:60])
