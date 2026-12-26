from datetime import date, datetime
import logging
from typing import Any, Literal
import json
import re
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.auth import get_current_user_farm
from app.database import SessionDB1, engine_db
from app.services.farm import background
from app.model.farm.ai_memory import (
    FarmAIConversation,
    FarmAIMessage,
    FarmAIFeedback,
    FarmAIKnowledge,
)
from app.services.farm import self_learning as belajar
from app.api.v1.farm.intelligence_router import _require_farm_ai_level
from app.model.farm.ai_manual_scan import FarmAIManualScan
from app.model.farm.ai_warning_state import FarmAIWarningAck
from app.services.farm.scan_explanasion import add_ai_explanations
from app.services.farm.global_learning import (
    contribute_global_learning,
    global_knowledge_for_question,
)
from app.services.farm.analytical_memory import load_plan
from app.services.farm.mcp_tools import pelajaran
from app.services.farm.agent import _pelajaran_relevan

router = APIRouter()
logger = logging.getLogger('farm_ai.chat')


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: int | None = None
    warning_id: str | None = Field(default=None, max_length=120)
    date_from: date | None = None
    date_to: date | None = None
    force_continue: bool = False


class FeedbackRequest(BaseModel):
    message_id: int
    rating: int = Field(ge=1, le=5)
    is_correct: bool = True
    correction: str | None = Field(default=None, max_length=10000)
    comment: str | None = Field(default=None, max_length=3000)


class ReviewRequest(BaseModel):
    decision: Literal["approve", "reject"]
    category: str = Field(default="operasional", max_length=100)


class ContextPreviewRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    days: int | None = Field(default=None, ge=1)
    date_from: date | None = None
    date_to: date | None = None


def _user_key(user: dict) -> str:
    return str(user.get("Username") or user.get("IDMember") or user.get("User") or "")


def _is_admin(user: dict) -> bool:
    # Hanya akun Admin yang boleh menyetujui pengetahuan; SPV bukan Admin.
    return (
        str(user.get("User") or "").strip().lower() == "admin"
        or str(user.get("Tingkat") or "").strip().lower() == "admin"
    )


@router.post("/context/preview")
def preview_context(
    request: ContextPreviewRequest,
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    """Endpoint pemeriksaan: tampilkan data DB yang akan diberikan kepada AI tanpa memanggil model."""
    _require_farm_ai_level(current_user)
    from app.services.farm.farm_query_engine import build_question_context

    try:
        return {
            "success": True,
            "context": build_question_context(
                session=session,
                question=request.question,
                days=request.days,
                start_date=request.date_from,
                end_date=request.date_to,
            ),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        import logging

        logging.getLogger("farm_ai").exception("Farm AI context preview failed")
        raise HTTPException(
            status_code=500,
            detail=f"Gagal menyusun konteks database Farm: {type(exc).__name__}: {str(exc)[:300]}",
        ) from exc


def _siapkan_chat(request: ChatRequest, session: Session, current_user: dict) -> tuple:
    """Validasi akses, riwayat, dan warning sebelum model dipanggil."""
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    if not user_key:
        raise HTTPException(status_code=401, detail="Identitas pengguna tidak valid.")
    pesan = request.message.strip()

    riwayat: list[dict[str, Any]] = []
    if request.conversation_id:
        conversation = session.exec(
            select(FarmAIConversation).where(
                FarmAIConversation.ID == request.conversation_id,
                FarmAIConversation.UserKey == user_key,
                FarmAIConversation.IsArchived == False,
            )
        ).first()
        if not conversation:
            raise HTTPException(status_code=404, detail="Percakapan tidak ditemukan.")
        rows = session.exec(
            select(FarmAIMessage)
            .where(FarmAIMessage.ConversationID == conversation.ID, FarmAIMessage.UserKey == user_key)
            .order_by(FarmAIMessage.ID.desc())
            .limit(8)
        ).all()
        riwayat = [{"role": r.Role, "content": str(r.Content)[:2000]}
                   for r in reversed(rows) if r.Role in ("user", "assistant")]

    warning = None
    if request.warning_id:
        scans = session.exec(
            select(FarmAIManualScan)
            .where(FarmAIManualScan.UserKey == user_key)
            .order_by(FarmAIManualScan.ScannedAt.desc())
            .limit(20)
        ).all()
        for scan in scans:
            try:
                items = json.loads(scan.WarningsJson or "[]")
            except (TypeError, ValueError):
                continue
            warning = next((i for i in items if str(i.get("id")) == request.warning_id), None)
            if warning:
                break
        if not warning:
            raise HTTPException(status_code=404, detail="Warning tidak ditemukan atau sudah tidak tersedia.")
    session.commit()  # lepas koneksi DB selama menunggu model
    return user_key, pesan, riwayat, warning


def _simpan_chat(session: Session, conversation_id: int | None, user_key: str, pesan: str,
                 reply: str, usage: dict, model: str) -> dict:
    if conversation_id is None:
        conversation = FarmAIConversation(UserKey=user_key, Title=pesan[:100])
        session.add(conversation)
        session.commit()
        session.refresh(conversation)
    else:
        conversation = session.get(FarmAIConversation, conversation_id)
    cid = int(conversation.ID)
    session.add(FarmAIMessage(ConversationID=cid, UserKey=user_key, Role="user", Content=pesan))
    jawaban = FarmAIMessage(
        ConversationID=cid, UserKey=user_key, Role="assistant", Content=reply,
        Model=model[:100], PromptTokens=usage["prompt_tokens"], CompletionTokens=usage["completion_tokens"],
    )
    session.add(jawaban)
    conversation.UpdatedAt = datetime.now()
    session.add(conversation)
    session.commit()
    session.refresh(jawaban)
    return {"conversation_id": cid, "message_id": jawaban.ID, "reply": reply, "model": model, "usage": usage}


@router.post("/chat")
def chat(request: ChatRequest, session: SessionDB1, current_user=Depends(get_current_user_farm)):
    user_key, pesan, riwayat, warning = _siapkan_chat(request, session, current_user)
    try:
        from app.services.farm.agent import jawab

        reply, usage, model = jawab(pesan, riwayat, user_key, warning, (request.date_from, request.date_to))
    except Exception as exc:
        logger.exception("Farm AI gagal")
        raise HTTPException(status_code=502, detail=f"Farm AI gagal: {type(exc).__name__}: {str(exc)[:300]}") from exc
    return _simpan_chat(session, request.conversation_id, user_key, pesan, reply, usage, model)


@router.post("/chat/background", status_code=202)
def chat_background(request: ChatRequest, session: SessionDB1, current_user=Depends(get_current_user_farm)):
    """Langsung mengembalikan job_id; jawaban diambil lewat GET /chat/jobs/{job_id}."""
    user_key, pesan, riwayat, warning = _siapkan_chat(request, session, current_user)
    conversation_id, rentang = request.conversation_id, (request.date_from, request.date_to)

    def kerja(batas_detik: float) -> dict:
        from app.services.farm.agent import jawab

        reply, usage, model = jawab(pesan, riwayat, user_key, warning, rentang, batas_detik)
        with Session(engine_db) as s:
            return _simpan_chat(s, conversation_id, user_key, pesan, reply, usage, model)

    job_id = background.kirim(user_key, pesan, kerja)
    if not job_id:
        raise HTTPException(429, "Masih ada pertanyaan yang diproses. Tunggu salah satu selesai.")
    return {"job_id": job_id, "status": "antre"}


@router.get("/chat/jobs")
def chat_jobs(current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    return {"data": background.daftar(_user_key(current_user))}


@router.get("/chat/jobs/{job_id}")
def chat_job(job_id: str, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    job = background.ambil(job_id, _user_key(current_user))
    if not job:
        raise HTTPException(404, "Proses tidak ditemukan.")
    return job


@router.delete("/conversations")
def delete_all_conversations(
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    if not user_key:
        raise HTTPException(status_code=401, detail="Identitas pengguna tidak valid.")

    rows = session.exec(
        select(FarmAIConversation).where(
            FarmAIConversation.UserKey == user_key,
            FarmAIConversation.IsArchived == False,
        )
    ).all()
    for row in rows:
        row.IsArchived = True
        session.add(row)
    session.commit()
    return {
        "success": True,
        "deleted": len(rows),
        "message": "Semua riwayat percakapan berhasil dihapus.",
    }


@router.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: int,
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    if not user_key:
        raise HTTPException(status_code=401, detail="Identitas pengguna tidak valid.")

    conversation = session.exec(
        select(FarmAIConversation).where(
            FarmAIConversation.ID == conversation_id,
            FarmAIConversation.UserKey == user_key,
            FarmAIConversation.IsArchived == False,
        )
    ).first()
    if not conversation:
        raise HTTPException(status_code=404, detail="Percakapan tidak ditemukan.")

    conversation.IsArchived = True
    session.add(conversation)
    session.commit()
    return {
        "success": True,
        "conversation_id": conversation_id,
        "message": "Percakapan berhasil dihapus.",
    }


@router.get("/conversations")
def conversations(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    rows = session.exec(
        select(FarmAIConversation)
        .where(
            FarmAIConversation.UserKey == user_key,
            FarmAIConversation.IsArchived == False,
        )
        .order_by(FarmAIConversation.UpdatedAt.desc())
        .limit(100)
    ).all()
    return {"total": len(rows), "data": rows}


@router.get("/conversations/{conversation_id}/messages")
def conversation_messages(
    conversation_id: int,
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    conversation = session.exec(
        select(FarmAIConversation).where(
            FarmAIConversation.ID == conversation_id,
            FarmAIConversation.UserKey == user_key,
        )
    ).first()
    if not conversation:
        raise HTTPException(404, "Percakapan tidak ditemukan.")
    rows = session.exec(
        select(FarmAIMessage)
        .where(
            FarmAIMessage.ConversationID == conversation_id,
            FarmAIMessage.UserKey == user_key,
        )
        .order_by(FarmAIMessage.CreatedAt.asc())
    ).all()
    return {"conversation_id": conversation_id, "data": rows}


@router.post("/feedback")
def feedback(
    request: FeedbackRequest,
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    message = session.exec(
        select(FarmAIMessage).where(
            FarmAIMessage.ID == request.message_id,
            FarmAIMessage.UserKey == user_key,
            FarmAIMessage.Role == "assistant",
        )
    ).first()
    if not message:
        raise HTTPException(404, "Jawaban AI tidak ditemukan.")
    existing = session.exec(
        select(FarmAIFeedback).where(
            FarmAIFeedback.MessageID == request.message_id,
            FarmAIFeedback.UserKey == user_key,
        )
    ).first()
    if existing:
        existing.Rating = request.rating
        existing.IsCorrect = request.is_correct
        existing.Correction = request.correction
        existing.Comment = request.comment
        existing.Status = "auto_processed"
        existing.ReviewedBy = None
        session.add(existing)
    else:
        feedback_row = FarmAIFeedback(
            MessageID=request.message_id,
            UserKey=user_key,
            Rating=request.rating,
            IsCorrect=request.is_correct,
            Correction=request.correction,
            Comment=request.comment,
            Status="auto_processed",
        )
        session.add(feedback_row)
    session.flush()
    # Jawaban salah -> resep query untuk pertanyaan itu dibuang agar dipelajari ulang.
    if not request.is_correct or request.rating <= 2:
        asked = session.exec(
            select(FarmAIMessage.Content).where(
                FarmAIMessage.ConversationID == message.ConversationID,
                FarmAIMessage.Role == "user",
                FarmAIMessage.ID < message.ID,
            ).order_by(FarmAIMessage.ID.desc()).limit(1)
        ).first()
        if asked:
            from app.services.farm.farm_query_engine import _find_house, _house_directory

            house = _find_house(asked, _house_directory(session)[0])
            rules = " ".join(belajar.load_rules(session, user_key))
            belajar.forget_recipe(session, belajar.question_key(asked, (house or {}).get("kandang"), rules))
    if not request.is_correct and request.correction and request.correction.strip():
        from app.services.farm.mcp_tools import tambah_pelajaran

        tambah_pelajaran(session, user_key, request.correction)
        session.commit()
    global_result = {"status": "not_eligible"}
    if not request.is_correct and request.correction and request.correction.strip():
        try:
            with session.begin_nested():
                global_result = contribute_global_learning(
                    session,
                    user_key=user_key,
                    correction=request.correction,
                    category="operasional",
                )
        except Exception:
            logger.exception("Global learning gagal; feedback pribadi tetap dipertahankan.")
            global_result = {"status": "unavailable", "reason": "Tabel global learning belum siap atau database bermasalah."}
    session.commit()
    return {
        "message": "Feedback diproses otomatis. Pengetahuan global aktif setelah didukung minimal 2 akun berbeda dan lolos validasi.",
        "status": "auto_processed",
        "global_learning": global_result,
    }


@router.get("/feedback/pending")
def pending_feedback(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    if not _is_admin(current_user):
        raise HTTPException(403, "Hanya Admin yang dapat melihat review.")
    rows = session.exec(
        select(FarmAIFeedback)
        .where(FarmAIFeedback.Status == "pending")
        .order_by(FarmAIFeedback.CreatedAt.desc())
        .limit(200)
    ).all()
    result = []
    for row in rows:
        message = session.get(FarmAIMessage, row.MessageID)
        result.append({"feedback": row, "answer": message.Content if message else None})
    return {"total": len(result), "data": result}


@router.post("/feedback/{feedback_id}/review")
def review_feedback(
    feedback_id: int,
    request: ReviewRequest,
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    if not _is_admin(current_user):
        raise HTTPException(403, "Hanya Admin yang dapat menyetujui pengetahuan AI.")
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
            Content=row.Correction.strip(),
            Category=request.category,
            CreatedBy=_user_key(current_user),
        ))
    session.commit()
    return {"message": "Review diproses.", "status": row.Status}


@router.post("/warnings/scan")
def scan_farm_now(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    """Pemindaian manual (hanya jalan saat tombol scan dipencet)."""
    _require_farm_ai_level(current_user)
    from datetime import date, timedelta
    from app.api.v1.farm.intelligence_router import analyze_farm_anomalies

    result = analyze_farm_anomalies(session)
    warnings = [
        item for item in (result.get("data", []) or [])
        if isinstance(item, dict) and str(item.get("kandang") or "").strip()
    ]
    analysis_meta = result.get("meta", {})
    period_days = 30
    period_start = date.today() - timedelta(days=period_days - 1)
    now = datetime.now()
    user_key = _user_key(current_user)

    for warning in warnings:
        warning["id"] = f"{warning.get('id')}-{now.strftime('%Y%m%d%H%M%S')}"

    try:
        notes = load_notes(session, user_key, limit=8)
    except Exception:
        session.rollback()
        notes = []
    session.commit()  # lepas koneksi DB selama menunggu model AI
    ai_status = analysis_meta.get("ai_scan_status") or add_ai_explanations(warnings, notes)

    row = FarmAIManualScan(
        UserKey=user_key,
        ScannedAt=now,
        WarningCount=len(warnings),
        WarningsJson=json.dumps(warnings, ensure_ascii=False, default=str),
        PeriodStart=period_start.isoformat(),
        PeriodEnd=date.today().isoformat(),
    )
    session.add(row)
    session.commit()
    session.refresh(row)

    house_meta = (analysis_meta.get("kategori") or {}).get("analisis_per_kandang") or {}
    if house_meta.get("status") == "error":
        status = "data_error"
        message = "Scan tersimpan, tetapi query analisis per kandang gagal. Periksa detail meta; data tidak dianggap normal atau nol."
    elif warnings:
        status = "anomali"
        message = "Ditemukan kejanggalan yang perlu diperiksa."
    elif int(house_meta.get("jumlah_kandang_data_pembanding_cukup", 0) or 0) == 0:
        status = "data_belum_cukup"
        message = "Belum cukup histori bertanggal untuk membandingkan kematian dan produksi per kandang. Hasil ini tidak berarti semua kandang normal."
    else:
        status = "normal"
        message = "Tidak ditemukan anomali pada kandang yang memiliki data pembanding cukup. Periksa kandang berstatus data belum cukup secara terpisah."

    return {
        "success": True,
        "status": status,
        "scan_id": row.ID,
        "data": warnings,
        "meta": {
            **analysis_meta,
            "total_anomali": len(warnings),
            "message": message,
            "penjelasan_ai": ai_status,
            "periode_mulai": period_start.isoformat(),
            "periode_sampai": date.today().isoformat(),
        },
    }


@router.get("/warnings/latest")
def latest_warnings(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    """Ambil warning dari scan TERBARU akun ini saja; jangan gabungkan scan lama."""
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)

    latest_scan = session.exec(
        select(FarmAIManualScan)
        .where(FarmAIManualScan.UserKey == user_key)
        .order_by(FarmAIManualScan.ScannedAt.desc())
        .limit(1)
    ).first()

    if latest_scan is None:
        return {
            "data": [],
            "meta": {
                "total_anomali": 0,
                "message": "Belum ada hasil scan.",
            },
        }

    try:
        items = json.loads(latest_scan.WarningsJson or "[]")
    except (TypeError, ValueError):
        items = []

    ack_rows = session.exec(
        select(FarmAIWarningAck).where(FarmAIWarningAck.UserKey == user_key)
    ).all()
    acknowledged = {str(item.WarningID) for item in ack_rows}

    data = [
        item for item in items
        if isinstance(item, dict)
        and str(item.get("kandang") or "").strip()
        and str(item.get("id") or "") not in acknowledged
    ]

    return {
        "data": data,
        "meta": {
            "scan_id": latest_scan.ID,
            "scanned_at": latest_scan.ScannedAt.isoformat(),
            "total_anomali": len(data),
            "message": (
                "Tidak ditemukan kandang yang janggal pada scan terbaru."
                if not data
                else f"Ditemukan {len(data)} temuan pada kandang yang perlu diperiksa."
            ),
        },
    }


@router.get("/warnings/history")
def warning_history(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)

    rows = session.exec(
        select(FarmAIManualScan)
        .where(FarmAIManualScan.UserKey == user_key)
        .order_by(FarmAIManualScan.ScannedAt.desc())
        .limit(100)
    ).all()
    data = []
    for row in rows:
        try:
            warnings = json.loads(row.WarningsJson or "[]")
        except (TypeError, ValueError):
            warnings = []
        data.append({
            "scan_id": row.ID,
            "scanned_at": row.ScannedAt.isoformat(),
            "period_start": row.PeriodStart,
            "period_end": row.PeriodEnd,
            "warning_count": row.WarningCount,
            "warnings": warnings,
        })
    return {"total": len(data), "data": data}


@router.post("/warnings/{warning_id}/acknowledge")
def acknowledge_warning(
    warning_id: str,
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)

    rows = session.exec(
        select(FarmAIManualScan)
        .where(FarmAIManualScan.UserKey == user_key)
        .order_by(FarmAIManualScan.ScannedAt.desc())
        .limit(100)
    ).all()
    found = False
    for scan in rows:
        try:
            items = json.loads(scan.WarningsJson or "[]")
        except (TypeError, ValueError):
            items = []
        if any(str(x.get("id")) == warning_id for x in items):
            found = True
            break
    if not found:
        raise HTTPException(404, "Warning tidak ditemukan.")
    existing = session.exec(
        select(FarmAIWarningAck).where(
            FarmAIWarningAck.WarningID == warning_id,
            FarmAIWarningAck.UserKey == user_key,
        )
    ).first()
    if not existing:
        session.add(FarmAIWarningAck(WarningID=warning_id, UserKey=user_key))
        session.commit()
    return {"success": True, "message": "Warning disembunyikan untuk akun ini."}


@router.get("/learning/verify")
def verify_learning(
    question: str,
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    """Periksa apakah koreksi akun ini benar-benar ditemukan kembali untuk pertanyaan baru."""
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    if not question.strip():
        raise HTTPException(422, "Pertanyaan uji tidak boleh kosong.")

    private_rows = pelajaran(session, user_key)
    selected = _pelajaran_relevan(question, private_rows, limit=8)
    selected_ids = []
    for item in selected:
        match = re.search(r"\[Pelajaran pribadi #(\d+)\]", item)
        if match:
            selected_ids.append(int(match.group(1)))

    try:
        global_items = global_knowledge_for_question(session, question, limit=5)
    except Exception:
        logger.exception("Gagal membaca global learning pada endpoint verifikasi.")
        global_items = []

    try:
        analytical_items = load_plan(session, user_key, question)
    except Exception:
        logger.exception("Gagal membaca analytical memory pada endpoint verifikasi.")
        analytical_items = []

    return {
        "question": question,
        "private_learning": {
            "stored_count": len(private_rows),
            "retrieved_count": len(selected_ids),
            "retrieved_ids": selected_ids,
            "retrieved": selected,
        },
        "global_learning": {
            "retrieved_count": len(global_items),
            "retrieved": global_items,
        },
        "analytical_memory": {
            "retrieved_count": len(analytical_items),
            "retrieved": analytical_items,
        },
        "note": "Endpoint ini menguji retrieval konteks, bukan menjamin model selalu mengikuti koreksi. Uji jawaban chat setelah retrieval.",
    }
