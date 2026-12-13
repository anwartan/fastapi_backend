from datetime import datetime
from typing import Literal
import json
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.auth import get_current_user_farm
from app.database import SessionDB1
from app.model.farm.ai_memory import FarmAIConversation, FarmAIMessage, FarmAIFeedback, FarmAIKnowledge
from app.services.farm.farm_ai_service import ask_farm_ai
from app.api.v1.farm.intelligence_router import get_anomalies, _require_farm_ai_level
from app.model.farm.ai_manual_scan import FarmAIManualScan
from app.model.farm.ai_warning_state import FarmAIWarningAck
from app.services.farm.intelligence import build_farm_snapshot
from app.services.farm.prediction import build_predictions

router = APIRouter()


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None
    warning_id: str | None = Field(default=None, max_length=120)


class FeedbackRequest(BaseModel):
    message_id: int
    rating: int = Field(ge=1, le=5)
    is_correct: bool = True
    correction: str | None = Field(default=None, max_length=10000)
    comment: str | None = Field(default=None, max_length=3000)


class ReviewRequest(BaseModel):
    decision: Literal["approve", "reject"]
    category: str = Field(default="operasional", max_length=100)


def _user_key(user: dict) -> str:
    return str(user.get("Username") or user.get("IDMember") or user.get("User") or "")


def _is_admin(user: dict) -> bool:
    return str(user.get("User") or "").strip().lower() == "admin" or str(user.get("Tingkat") or "").strip().lower() in {"admin", "spv"}


def _knowledge_for_question(session: Session, question: str) -> list[str]:
    rows = session.exec(select(FarmAIKnowledge).where(FarmAIKnowledge.Status == "active").order_by(FarmAIKnowledge.UpdatedAt.desc()).limit(100)).all()
    words = {w for w in re.findall(r"[a-zA-Z0-9_]+", question.lower()) if len(w) >= 4}
    scored = []
    for row in rows:
        haystack = f"{row.Title} {row.Category or ''} {row.Content}".lower()
        score = sum(1 for word in words if word in haystack)
        if score:
            scored.append((score, row))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [f"{row.Title}: {row.Content}" for _, row in scored[:5]]


@router.post("/chat")
def chat(request: ChatRequest, session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    if not user_key:
        raise HTTPException(401, "Identitas pengguna tidak valid.")

    if request.conversation_id:
        conversation = session.exec(select(FarmAIConversation).where(
            FarmAIConversation.ID == request.conversation_id,
            FarmAIConversation.UserKey == user_key,
        )).first()
        if not conversation:
            raise HTTPException(404, "Percakapan tidak ditemukan.")
    else:
        conversation = FarmAIConversation(UserKey=user_key, Title=request.message[:100])
        session.add(conversation)
        session.commit()
        session.refresh(conversation)

    # Rebuild current anomaly data on the server; never trust client-supplied farm figures.
    # If a source table is temporarily unavailable, chat may continue with an
    # explicit empty anomaly context rather than failing the whole conversation.
    try:
        anomaly_payload = get_anomalies(session=session, current_user=current_user)
        anomalies = anomaly_payload.get("data", [])
    except Exception:
        session.rollback()
        anomalies = []

    if request.warning_id:
        # Warning diambil dari hasil scan manual yang tersimpan agar konteks tetap ada
        # walaupun data live berubah setelah tombol Scan Sekarang ditekan.
        weekly_rows = session.exec(
            select(FarmAIManualScan)
            .order_by(FarmAIManualScan.ScannedAt.desc())
            .limit(12)
        ).all()
        persisted = []
        for scan in weekly_rows:
            try:
                persisted.extend(json.loads(scan.WarningsJson or "[]"))
            except (TypeError, ValueError):
                continue
        matched = [x for x in persisted if str(x.get("id")) == request.warning_id]
        if matched:
            anomalies = matched[:1]
        else:
            anomalies = [x for x in anomalies if str(x.get("id")) == request.warning_id]
        if not anomalies:
            raise HTTPException(404, "Warning tidak ditemukan atau sudah tidak tersedia.")

    history = session.exec(select(FarmAIMessage).where(
        FarmAIMessage.ConversationID == conversation.ID,
        FarmAIMessage.UserKey == user_key,
    ).order_by(FarmAIMessage.CreatedAt.asc())).all()

    # Muat ringkasan data Farm. Jika salah satu model/tabel belum cocok,
    # percakapan tetap berjalan dan AI diberi tahu bahwa konteks tidak tersedia.
    try:
        farm_snapshot = build_farm_snapshot(session, days=30)
        predictions = build_predictions(farm_snapshot)
    except Exception as snapshot_error:
        session.rollback()
        farm_snapshot = {
            "available": False,
            "reason": "Ringkasan data belum dapat dibaca dari database Farm.",
            "error_type": type(snapshot_error).__name__,
        }
        predictions = {"available": False, "reason": "Snapshot Farm belum tersedia."}

    knowledge = _knowledge_for_question(session, request.message)
    system_prompt = f"""Kamu adalah Ternak AI Intelligence, asisten analisis operasional peternakan ayam.
Gunakan bahasa Indonesia yang jelas, profesional, dan mudah dipahami.

ATURAN WAJIB:
- Utamakan data yang diberikan server dan pengetahuan terverifikasi.
- Jangan mengarang angka, kandang, penyebab, gejala, atau hubungan antar tabel.
- Bedakan FAKTA DATA, INDIKASI, HIPOTESIS, dan REKOMENDASI.
- Jika data tidak cukup, jelaskan data apa yang kurang.
- Jangan menyatakan diagnosis penyakit hewan. Untuk kematian/sakit berlanjut, sarankan pemeriksaan petugas kesehatan hewan/dokter hewan.
- Periksa tanggal, satuan, rentang pembanding, dan kemungkinan pencatatan ganda sebelum menyimpulkan.
- Berikan ringkasan, temuan berbukti, kemungkinan penyebab (sebagai hipotesis), langkah pemeriksaan, dan data tambahan yang diperlukan.
- Jika angka tidak tersedia, jangan menganggapnya nol.

RINGKASAN DATA AKTUAL FARM DARI SERVER:
{json.dumps({"snapshot": farm_snapshot, "predictions": predictions}, ensure_ascii=False, default=str)}

DATA ANOMALI TERKINI DARI SERVER:
{json.dumps(anomalies, ensure_ascii=False, default=str)}

PENGETAHUAN YANG SUDAH DISETUJUI ADMIN:
{json.dumps(knowledge, ensure_ascii=False)}
"""
    messages = [{"role": "system", "content": system_prompt}]
    for item in history[-12:]:
        if item.Role in ("user", "assistant"):
            messages.append({"role": item.Role, "content": item.Content})
    messages.append({"role": "user", "content": request.message})

    try:
        reply, usage, model = ask_farm_ai(messages)
    except Exception as exc:
        session.rollback()
        raise HTTPException(502, f"Gagal menghubungi layanan AI: {str(exc)[:500]}")

    user_message = FarmAIMessage(ConversationID=conversation.ID, UserKey=user_key, Role="user", Content=request.message)
    session.add(user_message)
    assistant_message = FarmAIMessage(
        ConversationID=conversation.ID, UserKey=user_key, Role="assistant", Content=reply,
        Model=model, PromptTokens=int(usage.get("prompt_tokens") or 0),
        CompletionTokens=int(usage.get("completion_tokens") or 0),
    )
    session.add(assistant_message)
    conversation.UpdatedAt = datetime.now()
    session.add(conversation)
    session.commit()
    session.refresh(assistant_message)
    return {
        "conversation_id": conversation.ID,
        "message_id": assistant_message.ID,
        "reply": reply,
        "model": model,
        "usage": usage,
        "learning_status": "Percakapan disimpan. Pengetahuan hanya bertambah setelah feedback ditinjau dan disetujui admin.",
    }


@router.get("/conversations")
def conversations(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    rows = session.exec(select(FarmAIConversation).where(FarmAIConversation.UserKey == user_key, FarmAIConversation.IsArchived == False).order_by(FarmAIConversation.UpdatedAt.desc()).limit(100)).all()
    return {"total": len(rows), "data": rows}


@router.get("/conversations/{conversation_id}/messages")
def conversation_messages(conversation_id: int, session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    conversation = session.exec(select(FarmAIConversation).where(FarmAIConversation.ID == conversation_id, FarmAIConversation.UserKey == user_key)).first()
    if not conversation:
        raise HTTPException(404, "Percakapan tidak ditemukan.")
    rows = session.exec(select(FarmAIMessage).where(FarmAIMessage.ConversationID == conversation_id, FarmAIMessage.UserKey == user_key).order_by(FarmAIMessage.CreatedAt.asc())).all()
    return {"conversation_id": conversation_id, "data": rows}


@router.post("/feedback")
def feedback(request: FeedbackRequest, session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    message = session.exec(select(FarmAIMessage).where(FarmAIMessage.ID == request.message_id, FarmAIMessage.UserKey == user_key, FarmAIMessage.Role == "assistant")).first()
    if not message:
        raise HTTPException(404, "Jawaban AI tidak ditemukan.")
    existing = session.exec(select(FarmAIFeedback).where(FarmAIFeedback.MessageID == request.message_id, FarmAIFeedback.UserKey == user_key)).first()
    if existing:
        existing.Rating = request.rating
        existing.IsCorrect = request.is_correct
        existing.Correction = request.correction
        existing.Comment = request.comment
        existing.Status = "pending"
        existing.ReviewedBy = None
        session.add(existing)
    else:
        session.add(FarmAIFeedback(MessageID=request.message_id, UserKey=user_key, Rating=request.rating, IsCorrect=request.is_correct, Correction=request.correction, Comment=request.comment))
    session.commit()
    return {"message": "Review berhasil disimpan dan menunggu pemeriksaan admin.", "status": "pending"}


@router.get("/feedback/pending")
def pending_feedback(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    if not _is_admin(current_user) and str(current_user.get("Tingkat")) != "1":
        raise HTTPException(403, "Hanya admin yang dapat melihat review.")
    rows = session.exec(select(FarmAIFeedback).where(FarmAIFeedback.Status == "pending").order_by(FarmAIFeedback.CreatedAt.desc()).limit(200)).all()
    result = []
    for row in rows:
        message = session.get(FarmAIMessage, row.MessageID)
        result.append({"feedback": row, "answer": message.Content if message else None})
    return {"total": len(result), "data": result}


@router.post("/feedback/{feedback_id}/review")
def review_feedback(feedback_id: int, request: ReviewRequest, session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    if not _is_admin(current_user) and str(current_user.get("Tingkat")) != "1":
        raise HTTPException(403, "Hanya admin yang dapat menyetujui pengetahuan AI.")
    row = session.get(FarmAIFeedback, feedback_id)
    if not row:
        raise HTTPException(404, "Review tidak ditemukan.")
    if row.Status != "pending":
        raise HTTPException(409, "Review sudah diproses.")
    row.Status = "approved" if request.decision == "approve" else "rejected"
    row.ReviewedBy = _user_key(current_user)
    session.add(row)
    if request.decision == "approve" and row.Correction and row.Correction.strip():
        source = session.get(FarmAIMessage, row.MessageID)
        session.add(FarmAIKnowledge(
            SourceFeedbackID=row.ID,
            Title=f"Koreksi terverifikasi: {(source.Content[:90] if source else 'Analisis AI')}",
            Content=row.Correction.strip(), Category=request.category,
            CreatedBy=_user_key(current_user),
        ))
    session.commit()
    return {"message": "Review diproses.", "status": row.Status}


@router.post("/warnings/scan")
def scan_farm_now(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    """Pemindaian hanya berjalan saat Tingkat 1/2 menekan tombol Scan Sekarang."""
    _require_farm_ai_level(current_user)
    from datetime import date, datetime, timedelta
    from app.api.v1.farm.intelligence_router import analyze_farm_anomalies
    import json
    result = analyze_farm_anomalies(session)
    warnings = result.get("data", [])
    if not warnings:
        return {"success": True, "status": "normal", "data": [],
                "meta": {"total_anomali": 0, "message": "Tidak ditemukan kejanggalan pada data yang diperiksa."}}
    now = datetime.now()
    user_key = _user_key(current_user)
    # ID unik per hasil scan agar acknowledgement scan lama tidak menyembunyikan hasil scan baru.
    for warning in warnings:
        warning["id"] = f"{warning.get('id')}-{now.strftime('%Y%m%d%H%M%S')}"
    row = FarmAIManualScan(
        UserKey=user_key, ScannedAt=now, WarningCount=len(warnings),
        WarningsJson=json.dumps(warnings, ensure_ascii=False, default=str),
        PeriodStart=(date.today()-timedelta(days=30)).isoformat(),
        PeriodEnd=date.today().isoformat(),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return {"success": True, "status": "anomali", "scan_id": row.ID,
            "data": warnings, "meta": {"total_anomali": len(warnings),
            "message": "Ditemukan kejanggalan yang perlu diperiksa."}}


@router.get("/warnings/latest")
def latest_warnings(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    rows = session.exec(select(FarmAIManualScan).order_by(FarmAIManualScan.ScannedAt.desc()).limit(20)).all()
    ack_rows = session.exec(select(FarmAIWarningAck).where(FarmAIWarningAck.UserKey == user_key)).all()
    acknowledged = {x.WarningID for x in ack_rows}
    data = []
    for row in rows:
        try: items = json.loads(row.WarningsJson or "[]")
        except (TypeError, ValueError): items = []
        data.extend(x for x in items if str(x.get("id")) not in acknowledged)
    return {"data": data, "meta": {"total_anomali": len(data),
            "message": "Belum ada kejanggalan yang tersimpan." if not data else "Ada kejanggalan yang perlu diperiksa."}}


@router.get("/warnings/history")
def warning_history(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    rows = session.exec(select(FarmAIManualScan).order_by(FarmAIManualScan.ScannedAt.desc()).limit(100)).all()
    data = []
    for row in rows:
        try: warnings = json.loads(row.WarningsJson or "[]")
        except (TypeError, ValueError): warnings = []
        data.append({"scan_id": row.ID, "scanned_at": row.ScannedAt.isoformat(),
                     "period_start": row.PeriodStart, "period_end": row.PeriodEnd,
                     "warning_count": row.WarningCount, "warnings": warnings})
    return {"total": len(data), "data": data}


@router.post("/warnings/{warning_id}/acknowledge")
def acknowledge_warning(warning_id: str, session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    scans = session.exec(select(FarmAIManualScan).order_by(FarmAIManualScan.ScannedAt.desc()).limit(100)).all()
    found = False
    for scan in scans:
        try: items = json.loads(scan.WarningsJson or "[]")
        except (TypeError, ValueError): items = []
        if any(str(x.get("id")) == warning_id for x in items): found = True; break
    if not found: raise HTTPException(404, "Warning tidak ditemukan.")
    existing = session.exec(select(FarmAIWarningAck).where(FarmAIWarningAck.WarningID == warning_id, FarmAIWarningAck.UserKey == user_key)).first()
    if not existing:
        session.add(FarmAIWarningAck(WarningID=warning_id, UserKey=user_key)); session.commit()
    return {"success": True, "message": "Warning disembunyikan untuk akun ini."}
