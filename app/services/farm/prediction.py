from __future__ import annotations
from typing import Any
from collections import defaultdict
def build_predictions(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Prediksi tren sederhana berbasis data aktual; tidak mengarang data kosong."""
    if not isinstance(snapshot,dict) or not snapshot.get("available"):
        return {"available":False,"reason":"Snapshot Farm belum tersedia."}
    def trend(rows,key):
        daily=defaultdict(float)
        for row in rows:
            d=row.get("tanggal"); v=row.get(key)
            if not d or v is None: continue
            try: daily[d]+=float(v)
            except (TypeError,ValueError): continue
        vals=[daily[k] for k in sorted(daily)]
        if len(vals)<3: return {"available":False,"reason":"Minimal tiga hari pencatatan diperlukan."}
        recent=vals[-7:]; avg=sum(recent)/len(recent)
        prior=vals[-14:-7]
        prev=sum(prior)/len(prior) if prior else None
        change=round((avg-prev)/prev*100,1) if prev not in (None,0) else None
        return {"available":True,"average_recent":round(avg,2),"change_percent":change,"direction":"naik" if change is not None and change>5 else "turun" if change is not None and change<-5 else "stabil"}
    return {"available":True,"method":"Rata-rata bergerak deskriptif; bukan jaminan hasil masa depan.",
      "produksi_telur":trend(snapshot.get("produksi_telur",[]),"Jmlh"),
      "pemakaian_pakan_kg":trend(snapshot.get("pemakaian_pakan",[]),"Kg")}
