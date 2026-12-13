from __future__ import annotations
from typing import Any
def detect_anomalies(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Mengambil hasil deteksi dari snapshot yang dibuat server, bukan input klien."""
    rows=snapshot.get("anomalies",[]) if isinstance(snapshot,dict) else []
    return [x for x in rows if isinstance(x,dict)]
