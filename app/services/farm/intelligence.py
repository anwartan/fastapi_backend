from __future__ import annotations
from datetime import date, datetime, timedelta
from typing import Any
from sqlmodel import Session, select
from app.model.farm.ayamklr import Ayamklr
from app.model.farm.telurpro import Telurpro
from app.model.farm.TempLangsirMkn import TempLangsirMkn

def _date(v):
    if v is None: return None
    if isinstance(v, datetime): return v.date()
    if isinstance(v, date): return v
    raw=str(v).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try: return datetime.strptime(raw[:19],fmt).date()
        except ValueError: pass
    return None

def _records(rows, date_field, fields):
    out=[]
    for r in rows:
        item={"tanggal": (_date(getattr(r,date_field,None)).isoformat() if _date(getattr(r,date_field,None)) else None)}
        for f in fields: item[f]=getattr(r,f,None)
        out.append(item)
    return out

def build_farm_snapshot(session: Session, days: int=30) -> dict[str, Any]:
    if days < 1 or days > 365: raise ValueError("days harus antara 1 sampai 365")
    end=date.today(); start=end-timedelta(days=days-1); start_iso=start.isoformat()
    bird=session.exec(select(Ayamklr).where(Ayamklr.Tgl >= start).order_by(Ayamklr.Tgl)).all()
    eggs=session.exec(select(Telurpro).where(Telurpro.Tgl >= start_iso).order_by(Telurpro.Tgl)).all()
    feed=session.exec(select(TempLangsirMkn).where(TempLangsirMkn.Tgl >= start_iso).order_by(TempLangsirMkn.Tgl)).all()
    result={"available":True,"period":{"start":start_iso,"end":end.isoformat(),"days":days},
      "ayam_keluar":_records(bird,"Tgl",["mati","sakit","jual","Jenisayam"]),
      "produksi_telur":_records(eggs,"Tgl",["Jmlh","Persen","Minggu","bulan"]),
      "pemakaian_pakan":_records(feed,"Tgl",["Dist","Kandang","JenisMkn","Goni","Kg"])}
    result["summary"]={"total_mati":sum(int(x.get("mati") or 0) for x in result["ayam_keluar"]),
      "total_sakit":sum(int(x.get("sakit") or 0) for x in result["ayam_keluar"]),
      "total_jual":sum(int(x.get("jual") or 0) for x in result["ayam_keluar"]),
      "total_telur":sum(int(x.get("Jmlh") or 0) for x in result["produksi_telur"]),
      "total_pakan_kg":round(sum(float(x.get("Kg") or 0) for x in result["pemakaian_pakan"]),2)}
    # Gunakan satu mesin deteksi yang sama untuk API dan pemindaian mingguan.
    from app.api.v1.farm.intelligence_router import analyze_farm_anomalies
    result["anomalies"] = analyze_farm_anomalies(session, today=end).get("data",[])
    return result
