"""Cek kolom dan isi jenis pakan di database asli (hanya membaca).
    python -m app.cek_jenis
"""
from sqlalchemy import column, inspect, select, table

from app.database import engine_db

POLA = ("ayammkn", "ayamminimkn", "ayamkclmkn", "inpayamini", "inpharanakayam")

with engine_db.connect() as conn:
    inspector = inspect(conn)
    for nama in inspector.get_table_names():
        if not nama.lower().replace("_", "").endswith(POLA):
            continue
        kolom = [c["name"] for c in inspector.get_columns(nama)]
        print(f"\n{nama}: {', '.join(kolom)}")
        for k in kolom:
            if k.lower() in ("jenis", "jenis2", "jns1", "makanan2"):
                t = table(nama, column(k))
                nilai = [str(r[0]) for r in conn.execute(select(t.c[k]).distinct().limit(30))]
                print(f"  {k}: {', '.join(nilai)}")
