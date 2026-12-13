from __future__ import annotations
import json
from app.services.farm.intelligence import build_farm_snapshot
from app.services.farm.anomaly import detect_anomalies
from app.services.farm.prediction import build_predictions
from app.services.farm.farm_ai_service import ask_farm_ai as _provider_ask

async def ask_farm_ai(session, question: str, days: int = 180):
    if not question or not question.strip():
        raise ValueError("Pertanyaan tidak boleh kosong.")
    snapshot = build_farm_snapshot(session, days=days)
    anomalies = detect_anomalies(snapshot)
    predictions = build_predictions(snapshot)
    system = (
        "Kamu Ternak AI Intelligence, asisten operasional peternakan. Jawab dalam bahasa Indonesia. "
        "Gunakan hanya data server. Jangan mengarang angka atau relasi tabel. Bedakan fakta, indikasi, hipotesis, dan rekomendasi. "
        "Jangan memberi diagnosis penyakit; arahkan ke petugas kesehatan hewan bila perlu. Jika data kurang, katakan dengan jelas.\n\n"
        + json.dumps({"snapshot": snapshot, "anomalies": anomalies, "predictions": predictions}, ensure_ascii=False, default=str)
    )
    reply, usage, model = _provider_ask([
        {"role": "system", "content": system},
        {"role": "user", "content": question.strip()},
    ])
    return {"reply": reply, "provider": "farm_openai", "model": model, "usage": usage, "snapshot": snapshot, "anomalies": anomalies, "predictions": predictions}
