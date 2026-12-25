from datetime import date, datetime
from typing import Any, Literal
import inspect
import json
import os
import re
import time
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.auth import get_current_user_farm
from app.database import SessionDB1
from app.model.farm.ai_memory import (
    FarmAIConversation,
    FarmAIMessage,
    FarmAIFeedback,
    FarmAIKnowledge,
)
from app.services.farm.farm_ai_service import ask_farm_ai, pick_tier_for_question, atur_batas_waktu, sisa_waktu
from app.services.farm.performa_muda import data_performa, jawab_performa_muda, rapikan_pertanyaan
from app.services.farm.farm_analytics import build_precomputed_analytics
from app.services.farm.farm_metrics import tambah_pakan_vaksin
from app.services.farm.farm_prompt import FARM_SYSTEM_PROMPT
from app.services.farm import self_learning as belajar
from app.services.farm.universal import jawab_universal
from app.services.farm.tahan_timeout import buang_rincian, jawab_model, jawab_pakan_dewasa
from app.services.farm.pakan_muda import jawab_pakan_muda, sudah_terhitung, tambah_pakan_muda
from app.services.farm.produksi_standar import hitung, ringkas, is_standard_question, jawab_standar, target_date
from app.services.farm.farm_text_to_sql import plan_farm_query, execute_generated_farm_sql
from app.services.farm.farm_token_utils import (
    compact_farm_context,
    estimate_payload_tokens,
    estimate_text_tokens,
    estimate_messages_tokens,
    fit_payload_to_token_budget,
)
from app.services.farm.external_research import (
    research_farm_question,
    format_research_context,
    needs_external_research,
)
from app.api.v1.farm.intelligence_router import _require_farm_ai_level
from app.model.farm.ai_manual_scan import FarmAIManualScan
from app.model.farm.ai_warning_state import FarmAIWarningAck
from app.services.farm.scan_explanasion import add_ai_explanations
from app.services.farm.learning import apply_notes, load_notes, CHAT_RULES
from app.services.farm.global_learning import (
    contribute_global_learning,
    global_knowledge_for_question,
)

router = APIRouter()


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


def _farm_topic_signature(text: str) -> tuple[set[str], int | None, str | None]:
    q = re.sub(r"\s+", " ", str(text or "").lower())
    topics = set()
    topic_terms = {
        "pakan": ("pakan", "makan", "feed", "feed intake", "konsumsi"),
        "produksi": ("telur", "produksi", "persen", "butir", "papan", "ikat"),
        "populasi": ("populasi", "jumlah ayam", "ayam keluar", "mati", "kematian", "sakit", "jual"),
        "vaksin": ("vaksin", "obat", "pengobatan"),
        "harga": ("harga", "rupiah", "biaya"),
        "kandang": ("kandang",),
    }
    for topic, terms in topic_terms.items():
        if any(term in q for term in terms):
            topics.add(topic)
    age = None
    match = re.search(r"(?:umur|usia|pada|saat|ketika)?\s*(\d{1,3})\s*(minggu|mgg|hari)\b", q)
    if match:
        age = int(match.group(1)) * (7 if match.group(2) in {"minggu", "mgg"} else 1)
    house_match = re.search(
        r"\bkandang\s+(?!pada\b|ini\b|itu\b|tersebut\b|ayam\b|yang\b|lain\b|semua\b|setiap\b|tiap\b|per\b)([a-z0-9-]+)",
        q,
    )
    house = house_match.group(1) if house_match else None
    return topics, age, house


def _filter_unrelated_history(history: list[dict[str, str]], question: str) -> list[dict[str, str]]:
    """Jangan teruskan riwayat yang jelas membahas topik/umur/kandang berbeda."""
    if not history:
        return history
    current_topics, current_age, current_house = _farm_topic_signature(question)
    latest_user = next((item.get("content", "") for item in reversed(history) if item.get("role") == "user"), "")
    if not latest_user:
        return history
    previous_topics, previous_age, previous_house = _farm_topic_signature(latest_user)
    if current_age is not None and previous_age is not None and current_age != previous_age:
        return []
    if current_house and previous_house and current_house != previous_house:
        return []
    if current_topics and previous_topics and not (current_topics & previous_topics):
        return []
    # Pertanyaan baru yang tidak menyebut domain Farm dan bukan bentuk follow-up
    # tidak boleh mewarisi konteks operasional dari pesan sebelumnya.
    q_lower = question.lower().strip()
    short_followups = {"itu?", "bagaimana?", "kenapa?", "mengapa?", "hasilnya?", "lanjut", "lanjutkan"}
    followup_starts = (
        "hitungkan juga", "buat tabel", "bandingkan", "jelaskan", "lebih detail",
        "tambahkan", "yang mana", "hasilnya", "lanjutkan",
    )
    is_followup = q_lower in short_followups or q_lower.startswith(followup_starts)
    if previous_topics and not current_topics and not is_followup and len(question.split()) >= 4:
        return []
    return history


def _is_admin(user: dict) -> bool:
    return (
        str(user.get("User") or "").strip().lower() == "admin"
        or str(user.get("Tingkat") or "").strip().lower() in {"admin", "spv"}
    )


def _knowledge_for_question(session: Session, question: str, user_key: str) -> list[str]:
    rows = session.exec(
        select(FarmAIKnowledge)
        .where(FarmAIKnowledge.Status == "active", FarmAIKnowledge.CreatedBy == user_key)
        .order_by(FarmAIKnowledge.UpdatedAt.desc())
        .limit(100)
    ).all()
    words = {w for w in re.findall(r"[a-zA-Z0-9_]+", question.lower()) if len(w) >= 4}
    scored = []
    for row in rows:
        haystack = f"{row.Title} {row.Category or ''} {row.Content}".lower()
        score = sum(1 for word in words if word in haystack)
        if score:
            scored.append((score, row))
    scored.sort(key=lambda x: x[0], reverse=True)
    private_items = [
        f"[Pengetahuan pribadi] {row.Title}: {row.Content[:1000]}"
        for _, row in scored[:2]
    ]
    global_items = global_knowledge_for_question(session, question, limit=3)
    return (global_items + private_items)[:5]


def _call_farm_ai_safe(messages: list[dict[str, Any]], tier: str):
    """Panggil ask_farm_ai dengan aman baik menerima parameter tier maupun tidak."""
    sig = inspect.signature(ask_farm_ai)
    if "tier" in sig.parameters:
        return ask_farm_ai(messages, tier=tier)
    return ask_farm_ai(messages)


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


@router.post("/chat")
def chat(
    request: ChatRequest,
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    import logging

    logger = logging.getLogger("farm_ai.chat")
    _require_farm_ai_level(current_user)
    user_key = _user_key(current_user)
    if not user_key:
        raise HTTPException(status_code=401, detail="Identitas pengguna tidak valid.")
    pesan = request.message.strip()

    conversation = None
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

    try:
        from app.services.farm.agent import jawab

        reply, usage, model = jawab(pesan, riwayat, user_key, warning, (request.date_from, request.date_to))
    except Exception as exc:
        logger.exception("Farm AI gagal")
        raise HTTPException(status_code=502, detail=f"Farm AI gagal: {type(exc).__name__}: {str(exc)[:300]}") from exc

    if conversation is None:
        conversation = FarmAIConversation(UserKey=user_key, Title=pesan[:100])
        session.add(conversation)
        session.commit()
        session.refresh(conversation)
    else:
        conversation = session.get(FarmAIConversation, request.conversation_id)
    conversation_id = int(conversation.ID)
    session.add(FarmAIMessage(ConversationID=conversation_id, UserKey=user_key, Role="user", Content=pesan))
    jawaban = FarmAIMessage(
        ConversationID=conversation_id, UserKey=user_key, Role="assistant", Content=reply,
        Model=model[:100], PromptTokens=usage["prompt_tokens"], CompletionTokens=usage["completion_tokens"],
    )
    session.add(jawaban)
    conversation.UpdatedAt = datetime.now()
    session.add(conversation)
    session.commit()
    session.refresh(jawaban)
    return {
        "conversation_id": conversation_id,
        "message_id": jawaban.ID,
        "reply": reply,
        "model": model,
        "usage": usage,
    }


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
        global_result = contribute_global_learning(
            session,
            user_key=user_key,
            correction=request.correction,
            category="operasional",
        )
    session.commit()
    return {
        "message": "Feedback diproses otomatis. Pengetahuan global aktif setelah didukung minimal 2 akun berbeda dan lolos validasi.",
        "status": "auto_processed",
        "global_learning": global_result,
    }


@router.get("/feedback/pending")
def pending_feedback(session: SessionDB1, current_user=Depends(get_current_user_farm)):
    _require_farm_ai_level(current_user)
    if not _is_admin(current_user) and str(current_user.get("Tingkat")) != "1":
        raise HTTPException(403, "Hanya admin yang dapat melihat review.")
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
