"""Cek data pakan di database asli. Jalankan di dalam container:  python -m app.cek_pakan"""
from sqlmodel import Session, select

from app.database import engine_db
from app.model.farm.ayam import Ayam
from app.services.farm.pakan_dewasa import _query, diagnosa_pakan

with Session(engine_db) as session:
    for kunci, nilai in diagnosa_pakan(session).items():
        print(f"{kunci}: {nilai}")
    ids_ayam = {str(r.ID) for r in session.execute(select(Ayam.__table__)).all()}
    rows = _query(session, None)
    cocok = sum(1 for r in rows if str(r.ID).strip() in ids_ayam)
    print(f"baris yang ID-nya cocok dengan ayam.ID: {cocok} dari {len(rows)}")
