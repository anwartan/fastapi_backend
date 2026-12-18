from datetime import datetime
from typing import Literal
import json
import re
import time
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from app.auth import get_current_user_farm
from app.database import SessionDB1
from app.model.farm.ai_memory import FarmAIConversation, FarmAIMessage, FarmAIFeedback, FarmAIKnowledge
from app.services.farm.farm_ai_service import ask_farm_ai
from app.services.farm.external_research import research_farm_question, format_research_context
from app.api.v1.farm.intelligence_router import get_anomalies, _require_farm_ai_level
from app.model.farm.ai_manual_scan import FarmAIManualScan
from app.model.farm.ai_warning_state import FarmAIWarningAck
from app.services.farm.intelligence import build_farm_snapshot
from app.services.farm.prediction import build_predictions
from app.services.farm.scan_explanasion import add_ai_explanations
from app.services.farm.learning import CHAT_RULES, apply_notes, load_notes
from app.services.farm.global_learning import contribute_global_learning, global_knowledge_for_question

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


def _knowledge_for_question(session: Session, question: str, user_key: str) -> list[str]:
    # Knowledge lama hanya boleh dibaca pemiliknya; data legacy tanpa pemilik tidak diekspos.
    rows = session.exec(select(FarmAIKnowledge).where(
        FarmAIKnowledge.Status == "active", FarmAIKnowledge.CreatedBy == user_key
    ).order_by(FarmAIKnowledge.UpdatedAt.desc()).limit(100)).all()
    words = {w for w in re.findall(r"[a-zA-Z0-9_]+", question.lower()) if len(w) >= 4}
    scored = []
    for row in rows:
        haystack = f"{row.Title} {row.Category or ''} {row.Content}".lower()
        score = sum(1 for word in words if word in haystack)
        if score:
            scored.append((score, row))
    scored.sort(key=lambda x: x[0], reverse=True)
    private_items = [f"[Pengetahuan pribadi] {row.Title}: {row.Content[:1000]}" for _, row in scored[:2]]
    global_items = global_knowledge_for_question(session, question, limit=3)
    return (global_items + private_items)[:5]



class ContextPreviewRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    days: int = Field(default=14, ge=1, le=90)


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
    request_start = time.perf_counter()
    logger.info("[FARM AI CHAT] Request dimulai")
    _require_farm_ai_level(current_user)
    if len(request.message.strip()) > 6000:
        raise HTTPException(
            status_code=413,
            detail="Pertanyaan terlalu panjang. Silakan ringkas pertanyaan Anda.",
        )
    user_key = _user_key(current_user)
    if not user_key:
        raise HTTPException(status_code=401, detail="Identitas pengguna tidak valid.")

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
    else:
        conversation = FarmAIConversation(
            UserKey=user_key,
            Title=request.message.strip()[:100],
        )
        session.add(conversation)
        session.commit()
        session.refresh(conversation)

    conversation_id = int(conversation.ID)

    # Ambil ulang konteks langsung dari DB setiap pesan. Riwayat chat tidak dipakai
    # sebagai sumber angka operasional.
    try:
        from app.services.farm.farm_query_engine import build_question_context

        farm_context = build_question_context(
            session=session,
            question=request.message,
            days=14,
        )
        logger.info(
            "[FARM AI CHAT] Context selesai: %.2f detik",
            time.perf_counter() - request_start,
        )
        
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        session.rollback()
        logger.exception("Gagal membangun konteks database Farm")
        raise HTTPException(
            status_code=500,
            detail=f"Gagal membaca data Farm: {type(exc).__name__}: {str(exc)[:300]}",
        ) from exc

    anomalies = []
    if request.warning_id:
        try:
            weekly_rows = session.exec(
                select(FarmAIManualScan)
                .order_by(FarmAIManualScan.ScannedAt.desc())
                .limit(20)
            ).all()
            persisted = []
            for scan in weekly_rows:
                try:
                    persisted.extend(json.loads(scan.WarningsJson or "[]"))
                except (TypeError, ValueError):
                    continue
            anomalies = [
                item for item in persisted
                if str(item.get("id")) == request.warning_id
            ][:1]
            if not anomalies:
                raise HTTPException(
                    status_code=404,
                    detail="Warning tidak ditemukan atau sudah tidak tersedia.",
                )
        except HTTPException:
            raise
        except Exception:
            session.rollback()
            logger.exception("Gagal membaca warning terkait chat")
            raise HTTPException(status_code=500, detail="Gagal membaca detail warning.")

  
    history_rows = session.exec(
        select(FarmAIMessage)
        .where(
            FarmAIMessage.ConversationID == conversation.ID,
            FarmAIMessage.UserKey == user_key,
        )
        .order_by(FarmAIMessage.CreatedAt.desc())
        .limit(6)
    ).all()

    # Kembalikan ke urutan kronologis.
    history = list(reversed(history_rows))

    logger.info(
        "[FARM AI CHAT] History selesai: %.2f detik",
        time.perf_counter() - request_start,
    )
    try:
        knowledge = _knowledge_for_question(
            session,
            request.message,
            user_key,
        )
        knowledge = knowledge[:3] if isinstance(knowledge, list) else []
    except Exception:
        session.rollback()
        logger.exception("Gagal membaca pengetahuan Farm AI")
        knowledge = []
    # Salin history menjadi plain dict sebelum commit karena commit dapat expire ORM objects.
   
    history_payload = []

    for item in history:
        if item.Role not in ("user", "assistant") or not item.Content:
            continue

        history_payload.append({
            "role": item.Role,
            "content": str(item.Content)[:1500],
        })


    try:
        notes = load_notes(session, user_key)
    except Exception:
        session.rollback()
        logger.exception("Gagal membaca catatan lapangan")
        notes = []

    # Lepaskan koneksi DB sebelum melakukan pencarian eksternal dan memanggil model AI.
    try:
        session.commit()
    except Exception:
        session.rollback()
        logger.exception("Gagal menutup transaksi sebelum riset eksternal")
        raise HTTPException(status_code=503, detail="Koneksi database Farm bermasalah. Silakan coba kembali.")

    # Riset eksternal hanya dijalankan untuk pertanyaan yang membutuhkan pengetahuan
    # umum/ilmiah/veteriner. Pertanyaan operasional murni tetap mengutamakan DB Farm.
    # Riset eksternal menghabiskan waktu dan token. Jalankan hanya untuk pertanyaan
    # yang jelas meminta pengetahuan umum/ilmiah/veteriner, bukan hitung data DB.
    research_terms = (
        "penyakit", "gejala", "virus", "bakteri", "vaksin apa", "rekomendasi vaksin",
        "jurnal", "penelitian", "referensi", "standar internasional", "usda", "aviagen",
        "cara mengobati", "pengobatan", "diagnosis", "ilmiah", "literatur",
    )
    needs_external_research = any(term in request.message.lower() for term in research_terms)
    if needs_external_research:
        external_research = research_farm_question(request.message)
        research_context = format_research_context(external_research)
    else:
        external_research = {"status": "not_needed", "sources": []}
        research_context = "Tidak diperlukan untuk pertanyaan operasional ini."
    logger.info(
        "[FARM AI CHAT] Research selesai: %.2f detik",
        time.perf_counter() - request_start,
    )
    system_prompt = f"""
Kamu adalah Ternak AI Intelligence, analis operasional peternakan ayam.
Jawab dalam Bahasa Indonesia yang jelas, teliti, profesional, dan mudah dipahami.

ATURAN KERJA WAJIB:
1. Gunakan DATA DATABASE TERBARU yang disediakan di bawah sebagai sumber angka utama.
2. Konteks database ini dibuat ulang pada setiap pesan. Jika riwayat percakapan bertentangan
   dengan data database saat ini, utamakan data database saat ini.
3. Jangan mengarang angka, nama kandang, tanggal, ID, kapasitas, relasi, atau satuan.
4. Jangan menganggap data yang gagal dibaca atau tidak ditemukan sebagai angka nol.
5. Bedakan FAKTA DATABASE, PERHITUNGAN, INDIKASI, HIPOTESIS, dan REKOMENDASI.
6. Sebutkan tanggal/periode data. Untuk data populasi dari PerubahanDataAyam, WAJIB
   gunakan JmlhSkrg sebagai jumlah setelah perubahan/jumlah terkini pada catatan tersebut;
   JANGAN memakai JmlhAwal sebagai populasi terkini. JmlhAwal hanya dipakai sebagai
   pembanding sebelum perubahan. Selisih perubahan = JmlhSkrg - JmlhAwal. Pilih catatan
   terbaru yang valid dan jangan menjumlahkan riwayat tanggal yang berbeda.
7. Jangan menganggap data telur gudang sebagai data satu kandang. Ikuti catatan scope sumber.
8. Relasi TempLangsirMkn.Kandang ke Ayam.Indexing masih berupa pencocokan nilai/index,
   bukan foreign key yang dideklarasikan. Jelaskan batasan ini jika relevan.
9. Jika pengguna bertanya tentang satu kandang, fokus pada kandang yang terpilih dan jangan
   mencampur angka kandang lain. KECUALI untuk pertanyaan perbandingan (seperti mencari
   kandang yang seumuran): gunakan `data.umur_semua_kandang` dan `data.aturan_seumuran`
   untuk membandingkan semua kandang.
10. Jika nama kandang tidak cocok dengan daftar kandang, jangan menebak. Minta nama kandang
    persis atau jelaskan bahwa kandang belum ditemukan.
11. Jangan menghitung saldo telur gudang dari masuk dikurangi keluar jika komponen pembelian,
    telur pecah, retur, dan penyesuaian lainnya belum lengkap. Gunakan catatan Telursisa
    sebagai saldo tercatat dan jelaskan keterbatasannya.
12. Jika data tidak cukup, jelaskan tabel/kolom apa yang belum tersedia.
13. Gunakan histori 14 hari sebagai konteks tren, lalu bandingkan data hari ini dengan kemarin secara terpisah untuk pakan, pengobatan, vaksin, jenis makanan, produksi, kematian, dan indikator lain yang tersedia.
14. Jangan menganggap tanggal tanpa pencatatan sebagai nol atau menyimpulkan aktivitas tidak dilakukan hanya karena tidak ada catatan.
15. Pisahkan fakta database, hasil hitung, indikasi, hipotesis, dan rekomendasi. Jangan menyatakan sebab-akibat tanpa bukti.
    Jangan menyimpulkan hanya dari catatan terbaru. Kelompokkan data yang tersedia
    per bulan, bandingkan jumlah/total/rata-rata sesuai makna kolom, tunjukkan
    perubahan antarbulan dan tanggal data terakhir.

    Untuk populasi, gunakan catatan JmlhSkrg terbaru yang valid per periode/kandang;
    jangan menjumlahkan snapshot populasi.

    Jika histori kurang dari 3 bulan, sebutkan rentang aktual yang tersedia.
    Jangan membuat data atau periode yang tidak tersedia.
14. Jangan mendiagnosis penyakit. Berikan indikasi operasional dan sarankan pemeriksaan
    petugas kesehatan hewan/dokter hewan bila terkait sakit atau kematian.
15. Standar makanan hanya berasal dari tabel `standard` melalui class Python `Standart`.
    Day1-Day2 adalah rentang umur ayam dalam hari; Makan1 dan Makan2 adalah standar
    gram pakan per ekor per hari. Jangan memakai tabel `standardpro` atau kolom Pro1/Pro2
    sebagai standar makanan.
16. Data pakan ayam dewasa berasal dari `ayammkn`: cocokkan AyamMkn.ID dengan Ayam.ID.
    Jmlh adalah jumlah pakan utama dalam kg. Jika Jns1 dan Jmlh1 tersedia, baca sebagai
    jenis pakan kedua dan jumlah pakan kedua dalam kg; jangan gabungkan tanpa menjelaskan.
17. Benchmark ISA Brown adalah referensi eksternal untuk ayam yang jenisnya memang ISA Brown.
    Tampilkan terpisah dari standar internal `standard`, sebutkan rentang umur dan sumbernya.
    Jangan menerapkan benchmark ISA Brown pada strain ayam lain atau menganggapnya sebagai
    hasil aktual kandang.

FORMAT JAWABAN WAJIB (Markdown yang rapi dan mudah dibaca):
- Mulai dengan ringkasan jawaban langsung dalam 1-3 kalimat, jangan membuka dengan
  pengulangan pertanyaan pengguna.
- Sesuaikan panjang jawaban: pertanyaan sederhana maksimal 3-5 kalimat; analisis kompleks gunakan tabel dan saran tindakan.
- Jangan menampilkan semua data mentah. Pilih indikator yang benar-benar menjawab pertanyaan.
- Jika ada 2 atau lebih angka/indikator yang dibandingkan, WAJIB buat tabel Markdown.
  Gunakan header tabel yang jelas, satuan pada nama kolom, dan angka yang konsisten.
- Untuk analisis kandang, gunakan tabel ringkasan: Indikator | Nilai | Tanggal/Periode | Sumber/Status.
- Untuk tren, gunakan tabel: Periode | Nilai | Perubahan | Catatan. Jangan membuat baris tanggal yang tidak ada di sumber.
- Setelah tabel, berikan bagian **Analisis**, **Kesimpulan**, dan **Saran pemeriksaan** bila relevan.
- Bila sumber data tidak lengkap, tampilkan statusnya (mis. data belum tersedia / belum cukup), jangan mengisi dengan nol.
- Tampilkan angka beserta satuan dan tanggal. Jelaskan rumus jika menghitung persentase/rata-rata.
- Gunakan tabel sederhana, maksimal 5 kolom. Hindari tabel jika hanya ada satu fakta sederhana.
- Jangan menampilkan dump JSON mentah, kode, atau karakter Markdown yang tidak ter-render.

KONTEKS DATABASE FARM (LIVE):
{json.dumps(farm_context, ensure_ascii=False, default=str)}

WARNING YANG DIPILIH:
{json.dumps(anomalies, ensure_ascii=False, default=str)}

PENGETAHUAN YANG TELAH DISETUJUI:
{json.dumps(knowledge, ensure_ascii=False, default=str)}

{CHAT_RULES.format(today=datetime.now().strftime("%d-%m-%Y"), notes=json.dumps(notes, ensure_ascii=False))}

HASIL RISET EKSTERNAL (gunakan hanya jika relevan; sumber dan tanggal wajib dipertahankan):
{research_context}

ATURAN SUMBER EKSTERNAL:
- Bedakan sumber ilmiah peer-reviewed, lembaga resmi, manual veteriner, dan situs umum.
- Jangan menyatakan sumber sebagai jurnal peer-reviewed jika bukan jurnal.
- Cantumkan sitasi [S1], [S2], dan seterusnya pada klaim yang didukung.
- Jangan membuat judul, penulis, tanggal, DOI, hasil penelitian, atau URL yang tidak tersedia.
- Jika hasil riset tidak tersedia, katakan pencarian eksternal gagal/tidak menemukan sumber; jangan berpura-pura telah menelusuri.
- Untuk penyakit hewan, jangan mendiagnosis; jelaskan diagnosis banding dan perlunya dokter hewan/lab.
""".strip()

    messages = [{"role": "system", "content": system_prompt}]
    for item in history_payload:
        messages.append(item)
    messages.append({"role": "user", "content": request.message.strip()})

    try:
        reply, usage, model = ask_farm_ai(messages)
        logger.info(
            "[FARM AI CHAT] Provider selesai: %.2f detik",
            time.perf_counter() - request_start
        )
        if not reply or not str(reply).strip():
            raise RuntimeError("Model AI mengembalikan jawaban kosong.")
        reply_text = str(reply).strip()
        # Simpan referensi juga di isi pesan agar sumber tetap terlihat saat
        # percakapan dibuka kembali dari riwayat (bukan hanya pada respons live).
        research_sources = external_research.get("sources", [])
        if research_sources and "Referensi yang digunakan" not in reply_text:
            reference_lines = ["\n\n### Referensi yang digunakan"]
            for source in research_sources:
                source_id = str(source.get("id") or "S")
                title = str(source.get("title") or "Referensi")
                url = str(source.get("url") or "")
                journal = str(source.get("journal") or "")
                published = str(source.get("published_date") or "")
                metadata = " • ".join(value for value in (journal, published) if value)
                reference_lines.append(
                    f"- [{source_id}] {title}" + (f" ({metadata})" if metadata else "")
                    + (f"\n  {url}" if url else "")
                )
            reply_text += "\n".join(reference_lines)
    except Exception as exc:
        session.rollback()

        error_message = str(exc)

        logger.exception("Provider Farm AI gagal")

        if "Konteks Farm AI masih terlalu besar" in error_message:
            raise HTTPException(
                status_code=413,
                detail=error_message,
            ) from exc

        raise HTTPException(
            status_code=502,
            detail=(
                f"Gagal menghubungi layanan AI Farm: "
                f"{type(exc).__name__}: {error_message[:400]}"
            ),
        ) from exc

    try:
        # Ambil ulang conversation setelah transaksi baca ditutup; jangan memakai
        # objek ORM lama yang mungkin sudah expired.
        conversation = session.get(FarmAIConversation, conversation_id)
        if not conversation or conversation.UserKey != user_key or conversation.IsArchived:
            raise RuntimeError("Percakapan tidak tersedia saat menyimpan jawaban.")

        reply_text = apply_notes(session, reply_text, user_key)

        user_message = FarmAIMessage(
            ConversationID=conversation_id,
            UserKey=user_key,
            Role="user",
            Content=request.message.strip(),
        )
        assistant_message = FarmAIMessage(
            ConversationID=conversation_id,
            UserKey=user_key,
            Role="assistant",
            Content=reply_text,
            Model=str(model)[:100] if model else None,
            PromptTokens=int((usage or {}).get("prompt_tokens") or 0),
            CompletionTokens=int((usage or {}).get("completion_tokens") or 0),
        )
        session.add(user_message)
        session.add(assistant_message)
        conversation.UpdatedAt = datetime.now()
        session.add(conversation)
        session.commit()
        session.refresh(assistant_message)
        logger.info(
            "[FARM AI CHAT] Total selesai: %.2f detik",
            time.perf_counter() - request_start,
        )
    except Exception as exc:
        session.rollback()
        logger.exception("Gagal menyimpan percakapan Farm AI")
        raise HTTPException(
            status_code=500,
            detail=f"Jawaban AI berhasil dibuat tetapi gagal disimpan: {type(exc).__name__}",
        ) from exc

    source_status = farm_context.get("source_status", {})
    return {
        "conversation_id": conversation_id,
        "message_id": assistant_message.ID,
        "reply": reply_text,
        "model": model,
        "usage": usage or {},
        "context_generated_at": farm_context.get("generated_at"),
        "selected_kandang": farm_context.get("selected_kandang"),
        "sources_checked": source_status,
        "external_research": external_research.get("sources", []),
        "research_status": external_research.get("status", "not_needed"),
        "learning_status": (
            "Fakta lapangan yang Anda tegaskan dicatat otomatis. Koreksi lewat "
            "feedback tetap menunggu persetujuan admin."
        ),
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
        existing.Status = "auto_processed"
        existing.ReviewedBy = None
        session.add(existing)
        feedback_row = existing
    else:
        feedback_row = FarmAIFeedback(
            MessageID=request.message_id, UserKey=user_key, Rating=request.rating,
            IsCorrect=request.is_correct, Correction=request.correction,
            Comment=request.comment, Status="auto_processed",
        )
        session.add(feedback_row)
    session.flush()
    global_result = {"status": "not_eligible"}
    # Only explicit corrections to an incorrect answer can contribute. The global
    # service rejects personal/operational details and requires 2 distinct accounts.
    if not request.is_correct and request.correction and request.correction.strip():
        global_result = contribute_global_learning(
            session, user_key=user_key, correction=request.correction, category="operasional"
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
    """Pemindaian manual; hasil normal, anomali, dan status data semuanya disimpan."""
    _require_farm_ai_level(current_user)
    from datetime import date, datetime, timedelta
    from app.api.v1.farm.intelligence_router import analyze_farm_anomalies
    import json

    result = analyze_farm_anomalies(session)
    # Kartu Flutter hanya menerima temuan yang benar-benar terikat ke kandang.
    warnings = [
        item for item in (result.get("data", []) or [])
        if isinstance(item, dict) and str(item.get("kandang") or "").strip()
    ]
    analysis_meta = result.get("meta", {})
    period_days = 14
    period_start = date.today() - timedelta(days=period_days - 1)
    now = datetime.now()
    user_key = _user_key(current_user)

    # ID unik per hasil scan agar acknowledgement scan lama tidak menyembunyikan hasil baru.
    for warning in warnings:
        warning["id"] = f"{warning.get('id')}-{now.strftime('%Y%m%d%H%M%S')}"

    # AI hanya menjelaskan; dipanggil sekali per scan dan hasilnya ikut disimpan.
    try:
        notes = load_notes(session, user_key)
    except Exception:
        session.rollback()
        notes = []
    ai_status = add_ai_explanations(warnings, notes)

    # Simpan juga hasil normal / data belum cukup agar histori scan lengkap.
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
        select(FarmAIWarningAck).where(
            FarmAIWarningAck.UserKey == user_key
        )
    ).all()
    acknowledged = {str(item.WarningID) for item in ack_rows}

    # Hanya warning kandang yang benar-benar abnormal pada scan terakhir.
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
    user_key = _user_key(current_user)

    rows = session.exec(
        select(FarmAIManualScan)
        .where(FarmAIManualScan.UserKey == user_key)
        .order_by(FarmAIManualScan.ScannedAt.desc())
        .limit(100)
    ).all()    
    found = False
    for scan in rows:
        try: items = json.loads(scan.WarningsJson or "[]")
        except (TypeError, ValueError): items = []
        if any(str(x.get("id")) == warning_id for x in items): found = True; break
    if not found: raise HTTPException(404, "Warning tidak ditemukan.")
    existing = session.exec(select(FarmAIWarningAck).where(FarmAIWarningAck.WarningID == warning_id, FarmAIWarningAck.UserKey == user_key)).first()
    if not existing:
        session.add(FarmAIWarningAck(WarningID=warning_id, UserKey=user_key)); session.commit()
    return {"success": True, "message": "Warning disembunyikan untuk akun ini."}