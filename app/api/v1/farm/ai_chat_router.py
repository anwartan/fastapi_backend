# from datetime import date, datetime
# from typing import Any, Literal
# import inspect
# import json
# import os
# import re
# import time
# from fastapi import APIRouter, Depends, HTTPException
# from pydantic import BaseModel, Field
# from sqlmodel import Session, select

# from app.auth import get_current_user_farm
# from app.database import SessionDB1
# from app.model.farm.ai_memory import (
#     FarmAIConversation,
#     FarmAIMessage,
#     FarmAIFeedback,
#     FarmAIKnowledge,
# )
# from app.services.farm.farm_ai_service import ask_farm_ai, pick_tier_for_question
# from app.services.farm.farm_analytics import build_precomputed_analytics
# from app.services.farm.farm_metrics import tambah_pakan_vaksin
# from app.services.farm.farm_prompt import FARM_SYSTEM_PROMPT
# from app.services.farm import self_learning as belajar
# from app.services.farm.produksi_standar import hitung, ringkas, is_standard_question, jawab_standar, target_date
# from app.services.farm.farm_text_to_sql import plan_farm_query, execute_generated_farm_sql
# from app.services.farm.farm_token_utils import (
#     compact_farm_context,
#     estimate_payload_tokens,
#     estimate_text_tokens,
#     estimate_messages_tokens,
#     fit_payload_to_token_budget,
# )
# from app.services.farm.external_research import (
#     research_farm_question,
#     format_research_context,
#     needs_external_research,
# )
# from app.api.v1.farm.intelligence_router import _require_farm_ai_level
# from app.model.farm.ai_manual_scan import FarmAIManualScan
# from app.model.farm.ai_warning_state import FarmAIWarningAck
# from app.services.farm.scan_explanasion import add_ai_explanations
# from app.services.farm.learning import apply_notes, load_notes, CHAT_RULES
# from app.services.farm.global_learning import (
#     contribute_global_learning,
#     global_knowledge_for_question,
# )

# router = APIRouter()


# class ChatRequest(BaseModel):
#     message: str = Field(min_length=1, max_length=4000)
#     conversation_id: int | None = None
#     warning_id: str | None = Field(default=None, max_length=120)
#     date_from: date | None = None
#     date_to: date | None = None
#     force_continue: bool = False


# class FeedbackRequest(BaseModel):
#     message_id: int
#     rating: int = Field(ge=1, le=5)
#     is_correct: bool = True
#     correction: str | None = Field(default=None, max_length=10000)
#     comment: str | None = Field(default=None, max_length=3000)


# class ReviewRequest(BaseModel):
#     decision: Literal["approve", "reject"]
#     category: str = Field(default="operasional", max_length=100)


# class ContextPreviewRequest(BaseModel):
#     question: str = Field(min_length=1, max_length=4000)
#     days: int | None = Field(default=None, ge=1)
#     date_from: date | None = None
#     date_to: date | None = None


# def _user_key(user: dict) -> str:
#     return str(user.get("Username") or user.get("IDMember") or user.get("User") or "")


# def _farm_topic_signature(text: str) -> tuple[set[str], int | None, str | None]:
#     q = re.sub(r"\s+", " ", str(text or "").lower())
#     topics = set()
#     topic_terms = {
#         "pakan": ("pakan", "makan", "feed", "feed intake", "konsumsi"),
#         "produksi": ("telur", "produksi", "persen", "butir", "papan", "ikat"),
#         "populasi": ("populasi", "jumlah ayam", "ayam keluar", "mati", "kematian", "sakit", "jual"),
#         "vaksin": ("vaksin", "obat", "pengobatan"),
#         "harga": ("harga", "rupiah", "biaya"),
#         "kandang": ("kandang",),
#     }
#     for topic, terms in topic_terms.items():
#         if any(term in q for term in terms):
#             topics.add(topic)
#     age = None
#     match = re.search(r"(?:umur|usia|pada|saat|ketika)?\s*(\d{1,3})\s*(minggu|mgg|hari)\b", q)
#     if match:
#         age = int(match.group(1)) * (7 if match.group(2) in {"minggu", "mgg"} else 1)
#     house_match = re.search(
#         r"\bkandang\s+(?!pada\b|ini\b|itu\b|tersebut\b|ayam\b|yang\b|lain\b|semua\b|setiap\b|tiap\b|per\b)([a-z0-9-]+)",
#         q,
#     )
#     house = house_match.group(1) if house_match else None
#     return topics, age, house


# def _filter_unrelated_history(history: list[dict[str, str]], question: str) -> list[dict[str, str]]:
#     """Jangan teruskan riwayat yang jelas membahas topik/umur/kandang berbeda."""
#     if not history:
#         return history
#     current_topics, current_age, current_house = _farm_topic_signature(question)
#     latest_user = next((item.get("content", "") for item in reversed(history) if item.get("role") == "user"), "")
#     if not latest_user:
#         return history
#     previous_topics, previous_age, previous_house = _farm_topic_signature(latest_user)
#     if current_age is not None and previous_age is not None and current_age != previous_age:
#         return []
#     if current_house and previous_house and current_house != previous_house:
#         return []
#     if current_topics and previous_topics and not (current_topics & previous_topics):
#         return []
#     # Pertanyaan baru yang tidak menyebut domain Farm dan bukan bentuk follow-up
#     # tidak boleh mewarisi konteks operasional dari pesan sebelumnya.
#     q_lower = question.lower().strip()
#     short_followups = {"itu?", "bagaimana?", "kenapa?", "mengapa?", "hasilnya?", "lanjut", "lanjutkan"}
#     followup_starts = (
#         "hitungkan juga", "buat tabel", "bandingkan", "jelaskan", "lebih detail",
#         "tambahkan", "yang mana", "hasilnya", "lanjutkan",
#     )
#     is_followup = q_lower in short_followups or q_lower.startswith(followup_starts)
#     if previous_topics and not current_topics and not is_followup and len(question.split()) >= 4:
#         return []
#     return history


# def _is_admin(user: dict) -> bool:
#     return (
#         str(user.get("User") or "").strip().lower() == "admin"
#         or str(user.get("Tingkat") or "").strip().lower() in {"admin", "spv"}
#     )


# def _knowledge_for_question(session: Session, question: str, user_key: str) -> list[str]:
#     rows = session.exec(
#         select(FarmAIKnowledge)
#         .where(FarmAIKnowledge.Status == "active", FarmAIKnowledge.CreatedBy == user_key)
#         .order_by(FarmAIKnowledge.UpdatedAt.desc())
#         .limit(100)
#     ).all()
#     words = {w for w in re.findall(r"[a-zA-Z0-9_]+", question.lower()) if len(w) >= 4}
#     scored = []
#     for row in rows:
#         haystack = f"{row.Title} {row.Category or ''} {row.Content}".lower()
#         score = sum(1 for word in words if word in haystack)
#         if score:
#             scored.append((score, row))
#     scored.sort(key=lambda x: x[0], reverse=True)
#     private_items = [
#         f"[Pengetahuan pribadi] {row.Title}: {row.Content[:1000]}"
#         for _, row in scored[:2]
#     ]
#     global_items = global_knowledge_for_question(session, question, limit=3)
#     return (global_items + private_items)[:5]


# def _call_farm_ai_safe(messages: list[dict[str, Any]], tier: str):
#     """Panggil ask_farm_ai dengan aman baik menerima parameter tier maupun tidak."""
#     sig = inspect.signature(ask_farm_ai)
#     if "tier" in sig.parameters:
#         return ask_farm_ai(messages, tier=tier)
#     return ask_farm_ai(messages)


# @router.post("/context/preview")
# def preview_context(
#     request: ContextPreviewRequest,
#     session: SessionDB1,
#     current_user=Depends(get_current_user_farm),
# ):
#     """Endpoint pemeriksaan: tampilkan data DB yang akan diberikan kepada AI tanpa memanggil model."""
#     _require_farm_ai_level(current_user)
#     from app.services.farm.farm_query_engine import build_question_context

#     try:
#         return {
#             "success": True,
#             "context": build_question_context(
#                 session=session,
#                 question=request.question,
#                 days=request.days,
#                 start_date=request.date_from,
#                 end_date=request.date_to,
#             ),
#         }
#     except ValueError as exc:
#         raise HTTPException(status_code=400, detail=str(exc)) from exc
#     except Exception as exc:
#         import logging

#         logging.getLogger("farm_ai").exception("Farm AI context preview failed")
#         raise HTTPException(
#             status_code=500,
#             detail=f"Gagal menyusun konteks database Farm: {type(exc).__name__}: {str(exc)[:300]}",
#         ) from exc


# @router.post("/chat")
# def chat(
#     request: ChatRequest,
#     session: SessionDB1,
#     current_user=Depends(get_current_user_farm),
# ):
#     import logging

#     logger = logging.getLogger("farm_ai.chat")
#     request_start = time.perf_counter()
#     logger.info("[FARM AI CHAT] Request dimulai")
#     _require_farm_ai_level(current_user)

#     user_key = _user_key(current_user)
#     if not user_key:
#         raise HTTPException(status_code=401, detail="Identitas pengguna tidak valid.")

#     if request.conversation_id:
#         conversation = session.exec(
#             select(FarmAIConversation).where(
#                 FarmAIConversation.ID == request.conversation_id,
#                 FarmAIConversation.UserKey == user_key,
#                 FarmAIConversation.IsArchived == False,
#             )
#         ).first()
#         if not conversation:
#             raise HTTPException(status_code=404, detail="Percakapan tidak ditemukan.")
#         conversation_id: int | None = int(conversation.ID)
#     else:
#         conversation = None
#         conversation_id = None

#     # Produksi sesuai standar: dihitung langsung dari database (0 token).
#     try:
#         previous = ""
#         if conversation is not None:
#             recent = session.exec(
#                 select(FarmAIMessage.Content)
#                 .where(
#                     FarmAIMessage.ConversationID == conversation.ID,
#                     FarmAIMessage.UserKey == user_key,
#                     FarmAIMessage.Role == "user",
#                 )
#                 .order_by(FarmAIMessage.ID.desc())
#                 .limit(6)
#             ).all()
#             previous = next((text for text in recent if is_standard_question(text)), "")
#         direct_reply = (
#             belajar.handle_teaching(session, request.message, user_key)
#             or jawab_standar(session, request.message, user_key, previous)
#         )
#     except Exception:
#         session.rollback()
#         logger.exception("Gagal menghitung produksi standar")
#         direct_reply = None

#     if direct_reply:
#         if conversation is None:
#             conversation = FarmAIConversation(UserKey=user_key, Title=request.message.strip()[:100])
#             session.add(conversation)
#             session.commit()
#             session.refresh(conversation)
#         conversation_id = int(conversation.ID)
#         assistant_message = None
#         for role, content in (("user", request.message.strip()), ("assistant", direct_reply)):
#             assistant_message = FarmAIMessage(
#                 ConversationID=conversation_id, UserKey=user_key, Role=role, Content=content,
#             )
#             session.add(assistant_message)
#         conversation.UpdatedAt = datetime.now()
#         session.add(conversation)
#         session.commit()
#         session.refresh(assistant_message)
#         return {
#             "conversation_id": conversation_id,
#             "message_id": assistant_message.ID,
#             "reply": direct_reply,
#             "model": "tanpa-token",
#             "usage": {},
#         }

#     try:
#         from app.services.farm.farm_query_engine import build_question_context

#         local_query_plan = plan_farm_query(request.message, allow_model=False)
#         if local_query_plan.get("use_database"):
#             farm_context = build_question_context(
#                 session=session,
#                 question=request.message,
#                 days=None,
#                 start_date=request.date_from,
#                 end_date=request.date_to,
#                 planned_domains=set(local_query_plan.get("domains") or []),
#                 query_plan=local_query_plan,
#             )
#         else:
#             farm_context = {
#                 "database_scope": "Farm / SessionDB1",
#                 "database_used": False,
#                 "selected_domains": [],
#                 "period": None,
#                 "data": {},
#                 "source_status": {},
#                 "note": "Belum ada kebutuhan data operasional Farm yang terdeteksi secara lokal.",
#             }
#         logger.info(
#             "[FARM AI CHAT] Context selesai: %.2f detik",
#             time.perf_counter() - request_start,
#         )
#     except ValueError as exc:
#         raise HTTPException(status_code=400, detail=str(exc)) from exc
#     except Exception as exc:
#         session.rollback()
#         logger.exception("Gagal membangun konteks database Farm")
#         raise HTTPException(
#             status_code=500,
#             detail=f"Gagal membaca data Farm: {type(exc).__name__}: {str(exc)[:300]}",
#         ) from exc

#     anomalies = []
#     if request.warning_id:
#         try:
#             weekly_rows = session.exec(
#                 select(FarmAIManualScan)
#                 .where(FarmAIManualScan.UserKey == user_key)
#                 .order_by(FarmAIManualScan.ScannedAt.desc())
#                 .limit(20)
#             ).all()
#             persisted = []
#             for scan in weekly_rows:
#                 try:
#                     persisted.extend(json.loads(scan.WarningsJson or "[]"))
#                 except (TypeError, ValueError):
#                     continue
#             anomalies = [
#                 item for item in persisted if str(item.get("id")) == request.warning_id
#             ][:1]
#             if not anomalies:
#                 raise HTTPException(
#                     status_code=404,
#                     detail="Warning tidak ditemukan atau sudah tidak tersedia.",
#                 )
#         except HTTPException:
#             raise
#         except Exception:
#             session.rollback()
#             logger.exception("Gagal membaca warning terkait chat")
#             raise HTTPException(status_code=500, detail="Gagal membaca detail warning.")

#     if conversation is not None:
#         history_rows = session.exec(
#             select(FarmAIMessage)
#             .where(
#                 FarmAIMessage.ConversationID == conversation.ID,
#                 FarmAIMessage.UserKey == user_key,
#             )
#             .order_by(FarmAIMessage.CreatedAt.desc())
#             .limit(6)
#         ).all()
#         history = list(reversed(history_rows))
#     else:
#         history = []

#     logger.info(
#         "[FARM AI CHAT] History selesai: %.2f detik",
#         time.perf_counter() - request_start,
#     )
#     try:
#         knowledge = _knowledge_for_question(session, request.message, user_key)
#         knowledge = knowledge[:3] if isinstance(knowledge, list) else []
#     except Exception:
#         session.rollback()
#         logger.exception("Gagal membaca pengetahuan Farm AI")
#         knowledge = []

#     history_payload = []
#     for item in history:
#         if item.Role not in ("user", "assistant") or not item.Content:
#             continue
#         history_payload.append({
#             "role": item.Role,
#             "content": str(item.Content)[:1500],
#         })

#     try:
#         notes = load_notes(session, user_key, question=request.message, limit=8)
#     except TypeError:
#         notes = load_notes(session, user_key, limit=8)
#     except Exception:
#         session.rollback()
#         logger.exception("Gagal membaca catatan lapangan")
#         notes = []

#     preflight_payload = {
#         "question": request.message.strip(),
#         "farm_context": farm_context,
#         "warnings": anomalies,
#         "knowledge": knowledge,
#         "notes": notes,
#         "history": history_payload,
#     }
#     # History hanya dibawa bila topik, umur, dan kandang masih relevan.
#     history_payload = _filter_unrelated_history(history_payload, request.message)

#     should_research_externally = needs_external_research(request.message)
#     research_reserve = 6500 if should_research_externally else 300
#     planner_reserve = 2500 if local_query_plan.get("use_database") else (
#         2500 if any(term in request.message.lower() for term in (
#             "kandang", "ayam", "ternak", "bibit", "produksi", "telur", "pakan", "populasi",
#             "kematian", "vaksin", "obat", "seumuran", "umur ayam",
#         )) else 0
#     )
#     system_estimate, token_method = estimate_text_tokens(
#         FARM_SYSTEM_PROMPT, os.getenv("FARM_OPENAI_MODEL")
#     )
#     payload_estimate, _ = estimate_payload_tokens(
#         preflight_payload, os.getenv("FARM_OPENAI_MODEL")
#     )
#     estimated_prompt_tokens = (
#         system_estimate + payload_estimate + research_reserve + planner_reserve
#     )
#     logger.info(
#         "[FARM AI TOKENS] preflight=%s method=%s research_reserve=%s",
#         estimated_prompt_tokens,
#         token_method,
#         research_reserve + planner_reserve,
#     )
#     try:
#         confirmation_threshold = max(
#             1000, int(os.getenv("FARM_CONFIRM_INPUT_TOKENS", "20000"))
#         )
#     except ValueError:
#         confirmation_threshold = 20000
#     if estimated_prompt_tokens > confirmation_threshold and not request.force_continue:
#         raise HTTPException(
#             status_code=409,
#             detail={
#                 "confirmation_required": True,
#                 "estimated_tokens": estimated_prompt_tokens,
#                 "threshold_tokens": confirmation_threshold,
#                 "conversation_id": conversation_id,
#                 "message": (
#                     "Analisis ini membutuhkan pemrosesan lebih besar dari batas konfirmasi. "
#                     "Apakah Anda ingin melanjutkan?"
#                 ),
#             },
#         )

#     query_plan = local_query_plan
#     question_lower = request.message.lower()
#     farm_operational_hint = any(term in question_lower for term in (
#         "kandang", "ayam", "ternak", "bibit", "produksi", "telur", "pakan", "populasi",
#         "kematian", "vaksin", "obat", "seumuran", "umur ayam",
#         "naik", "turun", "banding", "tren", "rata-rata", "anjlok", "menurun", "meningkat",
#         "stok", "gudang", "data", "jumlah", "total",
#     )) or bool(re.search(r"\b\d{1,3}[a-z]\b", question_lower))
#     if not query_plan.get("use_database") and farm_operational_hint:
#         session.commit()  # lepas koneksi DB selama menunggu model AI
#         query_plan = plan_farm_query(request.message, allow_model=True)
#         if query_plan.get("use_database") and query_plan.get("domains"):
#             try:
#                 farm_context = build_question_context(
#                     session=session,
#                     question=request.message,
#                     days=None,
#                     start_date=request.date_from,
#                     end_date=request.date_to,
#                     planned_domains=set(query_plan["domains"]),
#                     query_plan=query_plan,
#                 )
#             except Exception:
#                 session.rollback()
#                 logger.exception("Text-to-SQL query plan gagal dikompilasi; memakai konteks aman awal")
#                 query_plan = local_query_plan
#         elif not query_plan.get("use_database"):
#             farm_context = {
#                 "database_scope": "Farm / SessionDB1",
#                 "database_used": False,
#                 "selected_domains": [],
#                 "period": None,
#                 "data": {},
#                 "source_status": {},
#                 "note": "Pertanyaan tidak membutuhkan data operasional database Farm.",
#             }

#     post_plan_payload = {
#         "question": request.message.strip(),
#         "farm_context": farm_context,
#         "warnings": anomalies,
#         "knowledge": knowledge,
#         "notes": notes,
#         "history": history_payload,
#     }
#     post_plan_data_tokens, _ = estimate_payload_tokens(
#         post_plan_payload, os.getenv("FARM_OPENAI_MODEL")
#     )
#     post_plan_estimate = (
#         system_estimate
#         + post_plan_data_tokens
#         + research_reserve
#         + (planner_reserve if query_plan.get("use_database") and not farm_context.get("perbandingan_umur_sama") else 0)
#     )
#     if post_plan_estimate > confirmation_threshold and not request.force_continue:
#         raise HTTPException(
#             status_code=409,
#             detail={
#                 "confirmation_required": True,
#                 "estimated_tokens": post_plan_estimate,
#                 "threshold_tokens": confirmation_threshold,
#                 "conversation_id": conversation_id,
#                 "message": (
#                     "Rencana analisis membutuhkan konteks tambahan. Apakah Anda ingin melanjutkan?"
#                 ),
#             },
#         )

#     planner_usage_summary: dict[str, Any] = {}
#     age_only_context = bool(farm_context.get("perbandingan_umur_sama"))
#     if age_only_context:
#         # Sudah dihitung pasti oleh Python; lewati panggilan model text-to-SQL (hemat kredit).
#         farm_context["text_to_sql"] = {"status": "skipped", "note": "Dihitung langsung (perbandingan umur-sama)."}
#     if query_plan.get("use_database") and farm_context.get("period") and not age_only_context:
#         try:
#             session.commit()
#             generated_sql_result = execute_generated_farm_sql(
#                 session=session,
#                 question=request.message,
#                 period=farm_context["period"],
#                 selected_house=farm_context.get("selected_kandang"),
#                 user_key=user_key,
#             )
#             generated_sql_result.pop("sql", None)
#             planner_usage = generated_sql_result.pop("planner_usage", {}) or {}
#             planner_usage_summary = dict(planner_usage)
#             logger.info(
#                 "[FARM AI TEXT-TO-SQL] status=%s rows=%s model=%s cached_tokens=%s",
#                 generated_sql_result.get("status"),
#                 generated_sql_result.get("row_count"),
#                 generated_sql_result.get("model"),
#                 planner_usage.get("farm_cached_tokens", 0),
#             )
#             farm_context["text_to_sql"] = generated_sql_result
#         except Exception as exc:
#             session.rollback()
#             farm_context["text_to_sql"] = {
#                 "status": "unavailable",
#                 "reason": type(exc).__name__,
#                 "note": "Query generatif tidak dijalankan. Gunakan hanya konteks SQLAlchemy terstruktur yang berhasil dibaca; jangan mengarang data.",
#             }
#             logger.exception("[FARM AI TEXT-TO-SQL] Query generatif gagal divalidasi/dijalankan")

#     try:
#         session.commit()
#     except Exception:
#         session.rollback()
#         logger.exception("Gagal menutup transaksi sebelum riset eksternal")
#         raise HTTPException(
#             status_code=503,
#             detail="Koneksi database Farm bermasalah. Silakan coba kembali.",
#         )

#     if should_research_externally:
#         external_research = research_farm_question(request.message)
#         research_context = format_research_context(external_research)
#     else:
#         external_research = {"status": "not_needed", "sources": []}
#         research_context = "Tidak diperlukan untuk pertanyaan operasional ini."

#     logger.info(
#         "[FARM AI CHAT] Research selesai: %.2f detik",
#         time.perf_counter() - request_start,
#     )

#     # Hitung metrik pasti di Python SEBELUM dikirim ke LLM
#     analisa_terhitung = build_precomputed_analytics(farm_context)
#     tambah_pakan_vaksin(session, request.message, farm_context, analisa_terhitung, history_payload)
#     # Standar produksi (datapebanding) selalu ikut untuk pertanyaan telur/produksi.
#     if re.search(r"telur|telor|butir|produksi|standar|standart|pembanding", question_lower):
#         try:
#             standar = hitung(session, target_date(request.message, date.today()), user_key)
#             analisa_terhitung["standar_produksi_per_kandang"] = ringkas(standar)
#         except Exception:
#             session.rollback()
#             logger.exception("Gagal menambahkan standar produksi")
#     # Sudah dibawa di analisa_terhitung; jangan kirim dua kali ke model.
#     farm_context.pop("analisa_perbandingan_kandang", None)
#     farm_context.pop("perbandingan_umur_sama", None)

#     farm_context = compact_farm_context(farm_context)
#     today_str = datetime.now().strftime("%d-%m-%Y")
#     dynamic_payload = {
#         "pertanyaan": request.message.strip(),
#         "analisa_terhitung": analisa_terhitung,
#         "rencana_query": query_plan,
#         "periode_analisis": farm_context.get("period"),
#         "konteks_database_farm": farm_context,
#         "warning_dipilih": anomalies,
#         "pengetahuan_disetujui": knowledge,
#         "aturan_dari_pengguna": belajar.load_rules(session, user_key),
#         "catatan_pembelajaran": {
#             "tanggal_hari_ini": today_str,
#             "aturan": CHAT_RULES.format(today=today_str, notes="lihat daftar catatan"),
#             "catatan": notes,
#         },
#         "riset_eksternal": {
#             "status": external_research.get("status", "not_needed"),
#             "konteks": research_context,
#         },
#     }
#     dynamic_user_prompt = (
#         "Jawab pertanyaan pengguna berdasarkan data dan referensi yang tersedia. "
#         "Utamakan angka dari `analisa_terhitung` (pakan dan vaksin/obat per periode ada di `pakan_dan_vaksin`; pada umur tertentu, mis. 30 minggu, ada di `pakan_dan_vaksin_umur`). Jika angka yang diminta belum ada, HITUNG sendiri dari data yang tersedia dan tunjukkan rumusnya; jangan menolak. "
#         "Pilih format yang paling membantu; jangan tampilkan data mentah.\n\n"
#         + json.dumps(dynamic_payload, ensure_ascii=False, default=str)
#     )
#     messages = [{"role": "system", "content": FARM_SYSTEM_PROMPT}]
#     for item in history_payload:
#         messages.append(item)
#     messages.append({"role": "user", "content": dynamic_user_prompt})

#     estimated_prompt_tokens, token_method = estimate_messages_tokens(
#         messages, os.getenv("FARM_OPENAI_MODEL")
#     )
#     try:
#         hard_input_tokens = max(
#             1000, int(os.getenv("FARM_HARD_INPUT_TOKENS", "100000"))
#         )
#     except ValueError:
#         hard_input_tokens = 100000

#     if estimated_prompt_tokens > hard_input_tokens:
#         history_payload = history_payload[-2:]
#         dynamic_payload, fitted_payload_tokens, compaction_steps = fit_payload_to_token_budget(
#             dynamic_payload,
#             max_tokens=max(500, hard_input_tokens - system_estimate - 1200),
#             model=os.getenv("FARM_OPENAI_MODEL"),
#         )
#         if compaction_steps:
#             dynamic_payload["keterangan_pemadatan_konteks"] = (
#                 "Sebagian detail baris, catatan, atau referensi diringkas untuk batas teknis model. "
#                 "Ringkasan agregat SQL dan periode analisis dipertahankan. Jangan menganggap detail "
#                 "yang tidak disertakan sebagai nol atau tidak pernah terjadi."
#             )
#         dynamic_user_prompt = (
#             "Jawab pertanyaan pengguna berdasarkan data dan referensi yang tersedia. "
#             "WAJIB gunakan angka pasti dari `analisa_terhitung` tanpa menghitung ulang dari baris mentah. "
#             "Pilih format yang paling membantu; jangan tampilkan data mentah.\n\n"
#             + json.dumps(dynamic_payload, ensure_ascii=False, default=str)
#         )
#         messages = [{"role": "system", "content": FARM_SYSTEM_PROMPT}]
#         messages.extend(history_payload)
#         messages.append({"role": "user", "content": dynamic_user_prompt})
#         estimated_prompt_tokens, token_method = estimate_messages_tokens(
#             messages, os.getenv("FARM_OPENAI_MODEL")
#         )
#         logger.info(
#             "[FARM AI TOKENS] compaction_steps=%s payload_tokens=%s",
#             compaction_steps,
#             fitted_payload_tokens,
#         )

#     if estimated_prompt_tokens > hard_input_tokens:
#         raise HTTPException(
#             status_code=413,
#             detail=(
#                 "Konteks analisis masih melebihi batas teknis model setelah diringkas. "
#                 "Periode tidak dibatasi; pecah analisis menjadi kandang atau metrik yang lebih spesifik."
#             ),
#         )

#     logger.info(
#         "[FARM AI TOKENS] final_input=%s method=%s hard_limit=%s",
#         estimated_prompt_tokens,
#         token_method,
#         hard_input_tokens,
#     )

#     # Query pakan di atas membuka transaksi lagi. Lepas koneksinya sebelum menunggu AI,
#     # supaya server MySQL tidak memutusnya ("MySQL server has gone away").
#     session.commit()

#     try:
#         model_tier = pick_tier_for_question(
#             question=request.message,
#             has_warning=bool(anomalies),
#             has_research=should_research_externally,
#         )
#         reply, usage, model = _call_farm_ai_safe(messages, tier=model_tier)
#         logger.info(
#             "[FARM AI CHAT] Provider selesai: %.2f detik (tier=%s)",
#             time.perf_counter() - request_start,
#             model_tier,
#         )
#         if not reply or not str(reply).strip():
#             raise RuntimeError("Model AI mengembalikan jawaban kosong.")
#         reply_text = str(reply).strip()
#         final_usage = dict(usage or {})
#         planner_prompt_tokens = int(
#             planner_usage_summary.get("prompt_tokens")
#             or planner_usage_summary.get("input_tokens")
#             or 0
#         )
#         planner_completion_tokens = int(
#             planner_usage_summary.get("completion_tokens")
#             or planner_usage_summary.get("output_tokens")
#             or 0
#         )
#         final_prompt_tokens = int(
#             final_usage.get("prompt_tokens") or final_usage.get("input_tokens") or 0
#         )
#         final_completion_tokens = int(
#             final_usage.get("completion_tokens")
#             or final_usage.get("output_tokens")
#             or 0
#         )
#         final_cached_tokens = int(final_usage.get("farm_cached_tokens") or 0)
#         planner_cached_tokens = int(planner_usage_summary.get("farm_cached_tokens") or 0)
#         total_prompt = final_prompt_tokens + planner_prompt_tokens
#         total_cached = final_cached_tokens + planner_cached_tokens
#         usage = dict(final_usage)
#         usage.update({
#             "farm_planner_prompt_tokens": planner_prompt_tokens,
#             "farm_planner_completion_tokens": planner_completion_tokens,
#             "farm_total_prompt_tokens": total_prompt,
#             "farm_total_completion_tokens": final_completion_tokens + planner_completion_tokens,
#             "farm_total_cached_tokens": total_cached,
#             "farm_total_cache_hit_rate_percent": round(
#                 (total_cached / total_prompt) * 100, 2
#             ) if total_prompt else 0.0,
#         })
#         research_sources = external_research.get("sources", [])
#         if research_sources and "Referensi yang digunakan" not in reply_text:
#             reference_lines = ["\n\n### Referensi yang digunakan"]
#             for source in research_sources:
#                 source_id = str(source.get("id") or "S")
#                 title = str(source.get("title") or "Referensi")
#                 url = str(source.get("url") or "")
#                 journal = str(source.get("journal") or "")
#                 published = str(source.get("published_date") or "")
#                 metadata = " • ".join(value for value in (journal, published) if value)
#                 reference_lines.append(
#                     f"- [{source_id}] {title}"
#                     + (f" ({metadata})" if metadata else "")
#                     + (f"\n  {url}" if url else "")
#                 )
#             reply_text += "\n".join(reference_lines)
#     except Exception as exc:
#         session.rollback()
#         error_message = str(exc)
#         logger.exception("Provider Farm AI gagal")

#         if "Konteks Farm AI" in error_message and (
#             "besar" in error_message or "melampaui" in error_message
#         ):
#             raise HTTPException(status_code=413, detail=error_message) from exc

#         raise HTTPException(
#             status_code=502,
#             detail=f"Gagal menghubungi layanan AI Farm: {type(exc).__name__}: {error_message[:400]}",
#         ) from exc

#     try:
#         if conversation_id is None:
#             conversation = FarmAIConversation(
#                 UserKey=user_key,
#                 Title=request.message.strip()[:100],
#             )
#             session.add(conversation)
#             session.commit()
#             session.refresh(conversation)
#             conversation_id = int(conversation.ID)
#         else:
#             conversation = session.get(FarmAIConversation, conversation_id)

#         if not conversation or conversation.UserKey != user_key or conversation.IsArchived:
#             raise RuntimeError("Percakapan tidak tersedia saat menyimpan jawaban.")

#         reply_text = apply_notes(session, reply_text, user_key)

#         user_message = FarmAIMessage(
#             ConversationID=conversation_id,
#             UserKey=user_key,
#             Role="user",
#             Content=request.message.strip(),
#         )
#         assistant_message = FarmAIMessage(
#             ConversationID=conversation_id,
#             UserKey=user_key,
#             Role="assistant",
#             Content=reply_text,
#             Model=str(model)[:100] if model else None,
#             PromptTokens=int(
#                 (usage or {}).get("farm_total_prompt_tokens")
#                 or (usage or {}).get("prompt_tokens")
#                 or 0
#             ),
#             CompletionTokens=int(
#                 (usage or {}).get("farm_total_completion_tokens")
#                 or (usage or {}).get("completion_tokens")
#                 or 0
#             ),
#         )
#         session.add(user_message)
#         session.add(assistant_message)
#         conversation.UpdatedAt = datetime.now()
#         session.add(conversation)
#         session.commit()
#         session.refresh(assistant_message)
#         logger.info(
#             "[FARM AI CHAT] Total selesai: %.2f detik",
#             time.perf_counter() - request_start,
#         )
#     except Exception as exc:
#         session.rollback()
#         logger.exception("Gagal menyimpan percakapan Farm AI")
#         raise HTTPException(
#             status_code=500,
#             detail=f"Jawaban AI berhasil dibuat tetapi gagal disimpan: {type(exc).__name__}",
#         ) from exc

#     source_status = farm_context.get("source_status", {})
#     return {
#         "conversation_id": conversation_id,
#         "message_id": assistant_message.ID,
#         "reply": reply_text,
#         "model": model,
#         "usage": usage or {},
#         "text_to_sql_usage": planner_usage_summary,
#         "estimated_prompt_tokens": estimated_prompt_tokens,
#         "query_plan": query_plan,
#         "context_generated_at": farm_context.get("generated_at"),
#         "analysis_period": farm_context.get("period"),
#         "selected_kandang": farm_context.get("selected_kandang"),
#         "perbandingan_hari_ini_vs_kemarin": farm_context.get("perbandingan_hari_ini_vs_kemarin"),
#         "ringkasan_tren_14_hari": farm_context.get("ringkasan_tren_14_hari"),
#         "sources_checked": source_status,
#         "external_research": external_research.get("sources", []),
#         "research_status": external_research.get("status", "not_needed"),
#         "learning_status": (
#             "Fakta lapangan yang Anda tegaskan dicatat otomatis (anti-duplikat). "
#             "Koreksi lewat feedback diproses ke pengetahuan global."
#         ),
#     }


# @router.delete("/conversations")
# def delete_all_conversations(
#     session: SessionDB1,
#     current_user=Depends(get_current_user_farm),
# ):
#     _require_farm_ai_level(current_user)
#     user_key = _user_key(current_user)
#     if not user_key:
#         raise HTTPException(status_code=401, detail="Identitas pengguna tidak valid.")

#     rows = session.exec(
#         select(FarmAIConversation).where(
#             FarmAIConversation.UserKey == user_key,
#             FarmAIConversation.IsArchived == False,
#         )
#     ).all()
#     for row in rows:
#         row.IsArchived = True
#         session.add(row)
#     session.commit()
#     return {
#         "success": True,
#         "deleted": len(rows),
#         "message": "Semua riwayat percakapan berhasil dihapus.",
#     }


# @router.delete("/conversations/{conversation_id}")
# def delete_conversation(
#     conversation_id: int,
#     session: SessionDB1,
#     current_user=Depends(get_current_user_farm),
# ):
#     _require_farm_ai_level(current_user)
#     user_key = _user_key(current_user)
#     if not user_key:
#         raise HTTPException(status_code=401, detail="Identitas pengguna tidak valid.")

#     conversation = session.exec(
#         select(FarmAIConversation).where(
#             FarmAIConversation.ID == conversation_id,
#             FarmAIConversation.UserKey == user_key,
#             FarmAIConversation.IsArchived == False,
#         )
#     ).first()
#     if not conversation:
#         raise HTTPException(status_code=404, detail="Percakapan tidak ditemukan.")

#     conversation.IsArchived = True
#     session.add(conversation)
#     session.commit()
#     return {
#         "success": True,
#         "conversation_id": conversation_id,
#         "message": "Percakapan berhasil dihapus.",
#     }


# @router.get("/conversations")
# def conversations(session: SessionDB1, current_user=Depends(get_current_user_farm)):
#     _require_farm_ai_level(current_user)
#     user_key = _user_key(current_user)
#     rows = session.exec(
#         select(FarmAIConversation)
#         .where(
#             FarmAIConversation.UserKey == user_key,
#             FarmAIConversation.IsArchived == False,
#         )
#         .order_by(FarmAIConversation.UpdatedAt.desc())
#         .limit(100)
#     ).all()
#     return {"total": len(rows), "data": rows}


# @router.get("/conversations/{conversation_id}/messages")
# def conversation_messages(
#     conversation_id: int,
#     session: SessionDB1,
#     current_user=Depends(get_current_user_farm),
# ):
#     _require_farm_ai_level(current_user)
#     user_key = _user_key(current_user)
#     conversation = session.exec(
#         select(FarmAIConversation).where(
#             FarmAIConversation.ID == conversation_id,
#             FarmAIConversation.UserKey == user_key,
#         )
#     ).first()
#     if not conversation:
#         raise HTTPException(404, "Percakapan tidak ditemukan.")
#     rows = session.exec(
#         select(FarmAIMessage)
#         .where(
#             FarmAIMessage.ConversationID == conversation_id,
#             FarmAIMessage.UserKey == user_key,
#         )
#         .order_by(FarmAIMessage.CreatedAt.asc())
#     ).all()
#     return {"conversation_id": conversation_id, "data": rows}


# @router.post("/feedback")
# def feedback(
#     request: FeedbackRequest,
#     session: SessionDB1,
#     current_user=Depends(get_current_user_farm),
# ):
#     _require_farm_ai_level(current_user)
#     user_key = _user_key(current_user)
#     message = session.exec(
#         select(FarmAIMessage).where(
#             FarmAIMessage.ID == request.message_id,
#             FarmAIMessage.UserKey == user_key,
#             FarmAIMessage.Role == "assistant",
#         )
#     ).first()
#     if not message:
#         raise HTTPException(404, "Jawaban AI tidak ditemukan.")
#     existing = session.exec(
#         select(FarmAIFeedback).where(
#             FarmAIFeedback.MessageID == request.message_id,
#             FarmAIFeedback.UserKey == user_key,
#         )
#     ).first()
#     if existing:
#         existing.Rating = request.rating
#         existing.IsCorrect = request.is_correct
#         existing.Correction = request.correction
#         existing.Comment = request.comment
#         existing.Status = "auto_processed"
#         existing.ReviewedBy = None
#         session.add(existing)
#     else:
#         feedback_row = FarmAIFeedback(
#             MessageID=request.message_id,
#             UserKey=user_key,
#             Rating=request.rating,
#             IsCorrect=request.is_correct,
#             Correction=request.correction,
#             Comment=request.comment,
#             Status="auto_processed",
#         )
#         session.add(feedback_row)
#     session.flush()
#     # Jawaban salah -> resep query untuk pertanyaan itu dibuang agar dipelajari ulang.
#     if not request.is_correct or request.rating <= 2:
#         asked = session.exec(
#             select(FarmAIMessage.Content).where(
#                 FarmAIMessage.ConversationID == message.ConversationID,
#                 FarmAIMessage.Role == "user",
#                 FarmAIMessage.ID < message.ID,
#             ).order_by(FarmAIMessage.ID.desc()).limit(1)
#         ).first()
#         if asked:
#             from app.services.farm.farm_query_engine import _find_house, _house_directory

#             house = _find_house(asked, _house_directory(session)[0])
#             rules = " ".join(belajar.load_rules(session, user_key))
#             belajar.forget_recipe(session, belajar.question_key(asked, (house or {}).get("kandang"), rules))
#     global_result = {"status": "not_eligible"}
#     if not request.is_correct and request.correction and request.correction.strip():
#         global_result = contribute_global_learning(
#             session,
#             user_key=user_key,
#             correction=request.correction,
#             category="operasional",
#         )
#     session.commit()
#     return {
#         "message": "Feedback diproses otomatis. Pengetahuan global aktif setelah didukung minimal 2 akun berbeda dan lolos validasi.",
#         "status": "auto_processed",
#         "global_learning": global_result,
#     }


# @router.get("/feedback/pending")
# def pending_feedback(session: SessionDB1, current_user=Depends(get_current_user_farm)):
#     _require_farm_ai_level(current_user)
#     if not _is_admin(current_user) and str(current_user.get("Tingkat")) != "1":
#         raise HTTPException(403, "Hanya admin yang dapat melihat review.")
#     rows = session.exec(
#         select(FarmAIFeedback)
#         .where(FarmAIFeedback.Status == "pending")
#         .order_by(FarmAIFeedback.CreatedAt.desc())
#         .limit(200)
#     ).all()
#     result = []
#     for row in rows:
#         message = session.get(FarmAIMessage, row.MessageID)
#         result.append({"feedback": row, "answer": message.Content if message else None})
#     return {"total": len(result), "data": result}


# @router.post("/feedback/{feedback_id}/review")
# def review_feedback(
#     feedback_id: int,
#     request: ReviewRequest,
#     session: SessionDB1,
#     current_user=Depends(get_current_user_farm),
# ):
#     _require_farm_ai_level(current_user)
#     if not _is_admin(current_user) and str(current_user.get("Tingkat")) != "1":
#         raise HTTPException(403, "Hanya admin yang dapat menyetujui pengetahuan AI.")
#     row = session.get(FarmAIFeedback, feedback_id)
#     if not row:
#         raise HTTPException(404, "Review tidak ditemukan.")
#     if row.Status != "pending":
#         raise HTTPException(409, "Review sudah diproses.")
#     row.Status = "approved" if request.decision == "approve" else "rejected"
#     row.ReviewedBy = _user_key(current_user)
#     session.add(row)
#     if request.decision == "approve" and row.Correction and row.Correction.strip():
#         source = session.get(FarmAIMessage, row.MessageID)
#         session.add(FarmAIKnowledge(
#             SourceFeedbackID=row.ID,
#             Title=f"Koreksi terverifikasi: {(source.Content[:90] if source else 'Analisis AI')}",
#             Content=row.Correction.strip(),
#             Category=request.category,
#             CreatedBy=_user_key(current_user),
#         ))
#     session.commit()
#     return {"message": "Review diproses.", "status": row.Status}


# @router.post("/warnings/scan")
# def scan_farm_now(session: SessionDB1, current_user=Depends(get_current_user_farm)):
#     """Pemindaian manual (hanya jalan saat tombol scan dipencet)."""
#     _require_farm_ai_level(current_user)
#     from datetime import date, timedelta
#     from app.api.v1.farm.intelligence_router import analyze_farm_anomalies

#     result = analyze_farm_anomalies(session)
#     warnings = [
#         item for item in (result.get("data", []) or [])
#         if isinstance(item, dict) and str(item.get("kandang") or "").strip()
#     ]
#     analysis_meta = result.get("meta", {})
#     period_days = 30
#     period_start = date.today() - timedelta(days=period_days - 1)
#     now = datetime.now()
#     user_key = _user_key(current_user)

#     for warning in warnings:
#         warning["id"] = f"{warning.get('id')}-{now.strftime('%Y%m%d%H%M%S')}"

#     try:
#         notes = load_notes(session, user_key, limit=8)
#     except Exception:
#         session.rollback()
#         notes = []
#     session.commit()  # lepas koneksi DB selama menunggu model AI
#     ai_status = analysis_meta.get("ai_scan_status") or add_ai_explanations(warnings, notes)

#     row = FarmAIManualScan(
#         UserKey=user_key,
#         ScannedAt=now,
#         WarningCount=len(warnings),
#         WarningsJson=json.dumps(warnings, ensure_ascii=False, default=str),
#         PeriodStart=period_start.isoformat(),
#         PeriodEnd=date.today().isoformat(),
#     )
#     session.add(row)
#     session.commit()
#     session.refresh(row)

#     house_meta = (analysis_meta.get("kategori") or {}).get("analisis_per_kandang") or {}
#     if house_meta.get("status") == "error":
#         status = "data_error"
#         message = "Scan tersimpan, tetapi query analisis per kandang gagal. Periksa detail meta; data tidak dianggap normal atau nol."
#     elif warnings:
#         status = "anomali"
#         message = "Ditemukan kejanggalan yang perlu diperiksa."
#     elif int(house_meta.get("jumlah_kandang_data_pembanding_cukup", 0) or 0) == 0:
#         status = "data_belum_cukup"
#         message = "Belum cukup histori bertanggal untuk membandingkan kematian dan produksi per kandang. Hasil ini tidak berarti semua kandang normal."
#     else:
#         status = "normal"
#         message = "Tidak ditemukan anomali pada kandang yang memiliki data pembanding cukup. Periksa kandang berstatus data belum cukup secara terpisah."

#     return {
#         "success": True,
#         "status": status,
#         "scan_id": row.ID,
#         "data": warnings,
#         "meta": {
#             **analysis_meta,
#             "total_anomali": len(warnings),
#             "message": message,
#             "penjelasan_ai": ai_status,
#             "periode_mulai": period_start.isoformat(),
#             "periode_sampai": date.today().isoformat(),
#         },
#     }


# @router.get("/warnings/latest")
# def latest_warnings(session: SessionDB1, current_user=Depends(get_current_user_farm)):
#     """Ambil warning dari scan TERBARU akun ini saja; jangan gabungkan scan lama."""
#     _require_farm_ai_level(current_user)
#     user_key = _user_key(current_user)

#     latest_scan = session.exec(
#         select(FarmAIManualScan)
#         .where(FarmAIManualScan.UserKey == user_key)
#         .order_by(FarmAIManualScan.ScannedAt.desc())
#         .limit(1)
#     ).first()

#     if latest_scan is None:
#         return {
#             "data": [],
#             "meta": {
#                 "total_anomali": 0,
#                 "message": "Belum ada hasil scan.",
#             },
#         }

#     try:
#         items = json.loads(latest_scan.WarningsJson or "[]")
#     except (TypeError, ValueError):
#         items = []

#     ack_rows = session.exec(
#         select(FarmAIWarningAck).where(FarmAIWarningAck.UserKey == user_key)
#     ).all()
#     acknowledged = {str(item.WarningID) for item in ack_rows}

#     data = [
#         item for item in items
#         if isinstance(item, dict)
#         and str(item.get("kandang") or "").strip()
#         and str(item.get("id") or "") not in acknowledged
#     ]

#     return {
#         "data": data,
#         "meta": {
#             "scan_id": latest_scan.ID,
#             "scanned_at": latest_scan.ScannedAt.isoformat(),
#             "total_anomali": len(data),
#             "message": (
#                 "Tidak ditemukan kandang yang janggal pada scan terbaru."
#                 if not data
#                 else f"Ditemukan {len(data)} temuan pada kandang yang perlu diperiksa."
#             ),
#         },
#     }


# @router.get("/warnings/history")
# def warning_history(session: SessionDB1, current_user=Depends(get_current_user_farm)):
#     _require_farm_ai_level(current_user)
#     user_key = _user_key(current_user)

#     rows = session.exec(
#         select(FarmAIManualScan)
#         .where(FarmAIManualScan.UserKey == user_key)
#         .order_by(FarmAIManualScan.ScannedAt.desc())
#         .limit(100)
#     ).all()
#     data = []
#     for row in rows:
#         try:
#             warnings = json.loads(row.WarningsJson or "[]")
#         except (TypeError, ValueError):
#             warnings = []
#         data.append({
#             "scan_id": row.ID,
#             "scanned_at": row.ScannedAt.isoformat(),
#             "period_start": row.PeriodStart,
#             "period_end": row.PeriodEnd,
#             "warning_count": row.WarningCount,
#             "warnings": warnings,
#         })
#     return {"total": len(data), "data": data}


# @router.post("/warnings/{warning_id}/acknowledge")
# def acknowledge_warning(
#     warning_id: str,
#     session: SessionDB1,
#     current_user=Depends(get_current_user_farm),
# ):
#     _require_farm_ai_level(current_user)
#     user_key = _user_key(current_user)

#     rows = session.exec(
#         select(FarmAIManualScan)
#         .where(FarmAIManualScan.UserKey == user_key)
#         .order_by(FarmAIManualScan.ScannedAt.desc())
#         .limit(100)
#     ).all()
#     found = False
#     for scan in rows:
#         try:
#             items = json.loads(scan.WarningsJson or "[]")
#         except (TypeError, ValueError):
#             items = []
#         if any(str(x.get("id")) == warning_id for x in items):
#             found = True
#             break
#     if not found:
#         raise HTTPException(404, "Warning tidak ditemukan.")
#     existing = session.exec(
#         select(FarmAIWarningAck).where(
#             FarmAIWarningAck.WarningID == warning_id,
#             FarmAIWarningAck.UserKey == user_key,
#         )
#     ).first()
#     if not existing:
#         session.add(FarmAIWarningAck(WarningID=warning_id, UserKey=user_key))
#         session.commit()
#     return {"success": True, "message": "Warning disembunyikan untuk akun ini."}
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
from app.services.farm.farm_ai_service import ask_farm_ai, pick_tier_for_question
from app.services.farm.farm_analytics import build_precomputed_analytics
from app.services.farm.farm_metrics import tambah_pakan_vaksin
from app.services.farm.farm_prompt import FARM_SYSTEM_PROMPT
from app.services.farm import self_learning as belajar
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
    request_start = time.perf_counter()
    logger.info("[FARM AI CHAT] Request dimulai")
    _require_farm_ai_level(current_user)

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
        conversation_id: int | None = int(conversation.ID)
    else:
        conversation = None
        conversation_id = None

    # Produksi sesuai standar: dihitung langsung dari database (0 token).
    try:
        previous = ""
        if conversation is not None:
            recent = session.exec(
                select(FarmAIMessage.Content)
                .where(
                    FarmAIMessage.ConversationID == conversation.ID,
                    FarmAIMessage.UserKey == user_key,
                    FarmAIMessage.Role == "user",
                )
                .order_by(FarmAIMessage.ID.desc())
                .limit(6)
            ).all()
            previous = next((text for text in recent if is_standard_question(text)), "")
        direct_reply = (
            belajar.handle_teaching(session, request.message, user_key)
            or jawab_standar(session, request.message, user_key, previous)
        )
    except Exception:
        session.rollback()
        logger.exception("Gagal menghitung produksi standar")
        direct_reply = None

    if direct_reply:
        if conversation is None:
            conversation = FarmAIConversation(UserKey=user_key, Title=request.message.strip()[:100])
            session.add(conversation)
            session.commit()
            session.refresh(conversation)
        conversation_id = int(conversation.ID)
        assistant_message = None
        for role, content in (("user", request.message.strip()), ("assistant", direct_reply)):
            assistant_message = FarmAIMessage(
                ConversationID=conversation_id, UserKey=user_key, Role=role, Content=content,
            )
            session.add(assistant_message)
        conversation.UpdatedAt = datetime.now()
        session.add(conversation)
        session.commit()
        session.refresh(assistant_message)
        return {
            "conversation_id": conversation_id,
            "message_id": assistant_message.ID,
            "reply": direct_reply,
            "model": "tanpa-token",
            "usage": {},
        }

    try:
        from app.services.farm.farm_query_engine import build_question_context

        local_query_plan = plan_farm_query(request.message, allow_model=False)
        if local_query_plan.get("use_database"):
            farm_context = build_question_context(
                session=session,
                question=request.message,
                days=None,
                start_date=request.date_from,
                end_date=request.date_to,
                planned_domains=set(local_query_plan.get("domains") or []),
                query_plan=local_query_plan,
            )
        else:
            farm_context = {
                "database_scope": "Farm / SessionDB1",
                "database_used": False,
                "selected_domains": [],
                "period": None,
                "data": {},
                "source_status": {},
                "note": "Belum ada kebutuhan data operasional Farm yang terdeteksi secara lokal.",
            }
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
                .where(FarmAIManualScan.UserKey == user_key)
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
                item for item in persisted if str(item.get("id")) == request.warning_id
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

    if conversation is not None:
        history_rows = session.exec(
            select(FarmAIMessage)
            .where(
                FarmAIMessage.ConversationID == conversation.ID,
                FarmAIMessage.UserKey == user_key,
            )
            .order_by(FarmAIMessage.CreatedAt.desc())
            .limit(6)
        ).all()
        history = list(reversed(history_rows))
    else:
        history = []

    logger.info(
        "[FARM AI CHAT] History selesai: %.2f detik",
        time.perf_counter() - request_start,
    )
    try:
        knowledge = _knowledge_for_question(session, request.message, user_key)
        knowledge = knowledge[:3] if isinstance(knowledge, list) else []
    except Exception:
        session.rollback()
        logger.exception("Gagal membaca pengetahuan Farm AI")
        knowledge = []

    history_payload = []
    for item in history:
        if item.Role not in ("user", "assistant") or not item.Content:
            continue
        history_payload.append({
            "role": item.Role,
            "content": str(item.Content)[:1500],
        })

    try:
        notes = load_notes(session, user_key, question=request.message, limit=8)
    except TypeError:
        notes = load_notes(session, user_key, limit=8)
    except Exception:
        session.rollback()
        logger.exception("Gagal membaca catatan lapangan")
        notes = []

    preflight_payload = {
        "question": request.message.strip(),
        "farm_context": farm_context,
        "warnings": anomalies,
        "knowledge": knowledge,
        "notes": notes,
        "history": history_payload,
    }
    # History hanya dibawa bila topik, umur, dan kandang masih relevan.
    history_payload = _filter_unrelated_history(history_payload, request.message)

    should_research_externally = needs_external_research(request.message)
    research_reserve = 6500 if should_research_externally else 300
    planner_reserve = 2500 if local_query_plan.get("use_database") else (
        2500 if any(term in request.message.lower() for term in (
            "kandang", "ayam", "ternak", "bibit", "produksi", "telur", "pakan", "populasi",
            "kematian", "vaksin", "obat", "seumuran", "umur ayam",
        )) else 0
    )
    system_estimate, token_method = estimate_text_tokens(
        FARM_SYSTEM_PROMPT, os.getenv("FARM_OPENAI_MODEL")
    )
    payload_estimate, _ = estimate_payload_tokens(
        preflight_payload, os.getenv("FARM_OPENAI_MODEL")
    )
    estimated_prompt_tokens = (
        system_estimate + payload_estimate + research_reserve + planner_reserve
    )
    logger.info(
        "[FARM AI TOKENS] preflight=%s method=%s research_reserve=%s",
        estimated_prompt_tokens,
        token_method,
        research_reserve + planner_reserve,
    )
    try:
        confirmation_threshold = max(
            1000, int(os.getenv("FARM_CONFIRM_INPUT_TOKENS", "20000"))
        )
    except ValueError:
        confirmation_threshold = 20000
    if estimated_prompt_tokens > confirmation_threshold and not request.force_continue:
        raise HTTPException(
            status_code=409,
            detail={
                "confirmation_required": True,
                "estimated_tokens": estimated_prompt_tokens,
                "threshold_tokens": confirmation_threshold,
                "conversation_id": conversation_id,
                "message": (
                    "Analisis ini membutuhkan pemrosesan lebih besar dari batas konfirmasi. "
                    "Apakah Anda ingin melanjutkan?"
                ),
            },
        )

    query_plan = local_query_plan
    question_lower = request.message.lower()
    farm_operational_hint = any(term in question_lower for term in (
        "kandang", "ayam", "ternak", "bibit", "produksi", "telur", "pakan", "populasi",
        "kematian", "vaksin", "obat", "seumuran", "umur ayam",
        "naik", "turun", "banding", "tren", "rata-rata", "anjlok", "menurun", "meningkat",
        "stok", "gudang",
    )) or bool(re.search(r"\b\d{1,3}[a-z]\b", question_lower))
    if not query_plan.get("use_database") and farm_operational_hint:
        session.commit()  # lepas koneksi DB selama menunggu model AI
        query_plan = plan_farm_query(request.message, allow_model=True)
        if query_plan.get("use_database") and query_plan.get("domains"):
            try:
                farm_context = build_question_context(
                    session=session,
                    question=request.message,
                    days=None,
                    start_date=request.date_from,
                    end_date=request.date_to,
                    planned_domains=set(query_plan["domains"]),
                    query_plan=query_plan,
                )
            except Exception:
                session.rollback()
                logger.exception("Text-to-SQL query plan gagal dikompilasi; memakai konteks aman awal")
                query_plan = local_query_plan
        elif not query_plan.get("use_database"):
            farm_context = {
                "database_scope": "Farm / SessionDB1",
                "database_used": False,
                "selected_domains": [],
                "period": None,
                "data": {},
                "source_status": {},
                "note": "Pertanyaan tidak membutuhkan data operasional database Farm.",
            }

    post_plan_payload = {
        "question": request.message.strip(),
        "farm_context": farm_context,
        "warnings": anomalies,
        "knowledge": knowledge,
        "notes": notes,
        "history": history_payload,
    }
    post_plan_data_tokens, _ = estimate_payload_tokens(
        post_plan_payload, os.getenv("FARM_OPENAI_MODEL")
    )
    post_plan_estimate = (
        system_estimate
        + post_plan_data_tokens
        + research_reserve
        + (planner_reserve if query_plan.get("use_database") and not farm_context.get("perbandingan_umur_sama") else 0)
    )
    if post_plan_estimate > confirmation_threshold and not request.force_continue:
        raise HTTPException(
            status_code=409,
            detail={
                "confirmation_required": True,
                "estimated_tokens": post_plan_estimate,
                "threshold_tokens": confirmation_threshold,
                "conversation_id": conversation_id,
                "message": (
                    "Rencana analisis membutuhkan konteks tambahan. Apakah Anda ingin melanjutkan?"
                ),
            },
        )

    planner_usage_summary: dict[str, Any] = {}
    age_only_context = bool(farm_context.get("perbandingan_umur_sama"))
    if age_only_context:
        # Sudah dihitung pasti oleh Python; lewati panggilan model text-to-SQL (hemat kredit).
        farm_context["text_to_sql"] = {"status": "skipped", "note": "Dihitung langsung (perbandingan umur-sama)."}
    if query_plan.get("use_database") and farm_context.get("period") and not age_only_context:
        try:
            session.commit()
            generated_sql_result = execute_generated_farm_sql(
                session=session,
                question=request.message,
                period=farm_context["period"],
                selected_house=farm_context.get("selected_kandang"),
                user_key=user_key,
            )
            generated_sql_result.pop("sql", None)
            planner_usage = generated_sql_result.pop("planner_usage", {}) or {}
            planner_usage_summary = dict(planner_usage)
            logger.info(
                "[FARM AI TEXT-TO-SQL] status=%s rows=%s model=%s cached_tokens=%s",
                generated_sql_result.get("status"),
                generated_sql_result.get("row_count"),
                generated_sql_result.get("model"),
                planner_usage.get("farm_cached_tokens", 0),
            )
            farm_context["text_to_sql"] = generated_sql_result
        except Exception as exc:
            session.rollback()
            farm_context["text_to_sql"] = {
                "status": "unavailable",
                "reason": type(exc).__name__,
                "note": "Query generatif tidak dijalankan. Gunakan hanya konteks SQLAlchemy terstruktur yang berhasil dibaca; jangan mengarang data.",
            }
            logger.exception("[FARM AI TEXT-TO-SQL] Query generatif gagal divalidasi/dijalankan")

    try:
        session.commit()
    except Exception:
        session.rollback()
        logger.exception("Gagal menutup transaksi sebelum riset eksternal")
        raise HTTPException(
            status_code=503,
            detail="Koneksi database Farm bermasalah. Silakan coba kembali.",
        )

    if should_research_externally:
        external_research = research_farm_question(request.message)
        research_context = format_research_context(external_research)
    else:
        external_research = {"status": "not_needed", "sources": []}
        research_context = "Tidak diperlukan untuk pertanyaan operasional ini."

    logger.info(
        "[FARM AI CHAT] Research selesai: %.2f detik",
        time.perf_counter() - request_start,
    )

    # Hitung metrik pasti di Python SEBELUM dikirim ke LLM
    analisa_terhitung = build_precomputed_analytics(farm_context)
    tambah_pakan_vaksin(session, request.message, farm_context, analisa_terhitung, history_payload)
    # Standar produksi (datapebanding) selalu ikut untuk pertanyaan telur/produksi.
    if re.search(r"standar|standart|pembanding", question_lower) and re.search(r"telur|telor|butir|produksi", question_lower):
        try:
            standar = hitung(session, target_date(request.message, date.today()), user_key)
            analisa_terhitung["standar_produksi_per_kandang"] = ringkas(standar)
        except Exception:
            session.rollback()
            logger.exception("Gagal menambahkan standar produksi")
    # Sudah dibawa di analisa_terhitung; jangan kirim dua kali ke model.
    farm_context.pop("analisa_perbandingan_kandang", None)
    farm_context.pop("perbandingan_umur_sama", None)

    farm_context = compact_farm_context(farm_context)
    today_str = datetime.now().strftime("%d-%m-%Y")
    dynamic_payload = {
        "pertanyaan": request.message.strip(),
        "analisa_terhitung": analisa_terhitung,
        "rencana_query": query_plan,
        "periode_analisis": farm_context.get("period"),
        "konteks_database_farm": farm_context,
        "warning_dipilih": anomalies,
        "pengetahuan_disetujui": knowledge,
        "aturan_dari_pengguna": belajar.load_rules(session, user_key),
        "catatan_pembelajaran": {
            "tanggal_hari_ini": today_str,
            "aturan": CHAT_RULES.format(today=today_str, notes="lihat daftar catatan"),
            "catatan": notes,
        },
        "riset_eksternal": {
            "status": external_research.get("status", "not_needed"),
            "konteks": research_context,
        },
    }
    dynamic_user_prompt = (
        "Jawab pertanyaan pengguna berdasarkan data dan referensi yang tersedia. "
        "Utamakan angka dari `analisa_terhitung` (pakan dan vaksin/obat per periode ada di `pakan_dan_vaksin`; pada umur tertentu, mis. 30 minggu, ada di `pakan_dan_vaksin_umur`). Jika angka yang diminta belum ada, HITUNG sendiri dari data yang tersedia dan tunjukkan rumusnya; jangan menolak. "
        "Pilih format yang paling membantu; jangan tampilkan data mentah.\n\n"
        + json.dumps(dynamic_payload, ensure_ascii=False, default=str)
    )
    messages = [{"role": "system", "content": FARM_SYSTEM_PROMPT}]
    for item in history_payload:
        messages.append(item)
    messages.append({"role": "user", "content": dynamic_user_prompt})

    estimated_prompt_tokens, token_method = estimate_messages_tokens(
        messages, os.getenv("FARM_OPENAI_MODEL")
    )
    try:
        hard_input_tokens = max(
            1000, int(os.getenv("FARM_HARD_INPUT_TOKENS", "100000"))
        )
    except ValueError:
        hard_input_tokens = 100000

    if estimated_prompt_tokens > hard_input_tokens:
        history_payload = history_payload[-2:]
        dynamic_payload, fitted_payload_tokens, compaction_steps = fit_payload_to_token_budget(
            dynamic_payload,
            max_tokens=max(500, hard_input_tokens - system_estimate - 1200),
            model=os.getenv("FARM_OPENAI_MODEL"),
        )
        if compaction_steps:
            dynamic_payload["keterangan_pemadatan_konteks"] = (
                "Sebagian detail baris, catatan, atau referensi diringkas untuk batas teknis model. "
                "Ringkasan agregat SQL dan periode analisis dipertahankan. Jangan menganggap detail "
                "yang tidak disertakan sebagai nol atau tidak pernah terjadi."
            )
        dynamic_user_prompt = (
            "Jawab pertanyaan pengguna berdasarkan data dan referensi yang tersedia. "
            "WAJIB gunakan angka pasti dari `analisa_terhitung` tanpa menghitung ulang dari baris mentah. "
            "Pilih format yang paling membantu; jangan tampilkan data mentah.\n\n"
            + json.dumps(dynamic_payload, ensure_ascii=False, default=str)
        )
        messages = [{"role": "system", "content": FARM_SYSTEM_PROMPT}]
        messages.extend(history_payload)
        messages.append({"role": "user", "content": dynamic_user_prompt})
        estimated_prompt_tokens, token_method = estimate_messages_tokens(
            messages, os.getenv("FARM_OPENAI_MODEL")
        )
        logger.info(
            "[FARM AI TOKENS] compaction_steps=%s payload_tokens=%s",
            compaction_steps,
            fitted_payload_tokens,
        )

    if estimated_prompt_tokens > hard_input_tokens:
        raise HTTPException(
            status_code=413,
            detail=(
                "Konteks analisis masih melebihi batas teknis model setelah diringkas. "
                "Periode tidak dibatasi; pecah analisis menjadi kandang atau metrik yang lebih spesifik."
            ),
        )

    logger.info(
        "[FARM AI TOKENS] final_input=%s method=%s hard_limit=%s",
        estimated_prompt_tokens,
        token_method,
        hard_input_tokens,
    )

    # Query pakan di atas membuka transaksi lagi. Lepas koneksinya sebelum menunggu AI,
    # supaya server MySQL tidak memutusnya ("MySQL server has gone away").
    session.commit()

    try:
        model_tier = pick_tier_for_question(
            question=request.message,
            has_warning=bool(anomalies),
            has_research=should_research_externally,
        )
        reply, usage, model = _call_farm_ai_safe(messages, tier=model_tier)
        logger.info(
            "[FARM AI CHAT] Provider selesai: %.2f detik (tier=%s)",
            time.perf_counter() - request_start,
            model_tier,
        )
        if not reply or not str(reply).strip():
            raise RuntimeError("Model AI mengembalikan jawaban kosong.")
        reply_text = str(reply).strip()
        final_usage = dict(usage or {})
        planner_prompt_tokens = int(
            planner_usage_summary.get("prompt_tokens")
            or planner_usage_summary.get("input_tokens")
            or 0
        )
        planner_completion_tokens = int(
            planner_usage_summary.get("completion_tokens")
            or planner_usage_summary.get("output_tokens")
            or 0
        )
        final_prompt_tokens = int(
            final_usage.get("prompt_tokens") or final_usage.get("input_tokens") or 0
        )
        final_completion_tokens = int(
            final_usage.get("completion_tokens")
            or final_usage.get("output_tokens")
            or 0
        )
        final_cached_tokens = int(final_usage.get("farm_cached_tokens") or 0)
        planner_cached_tokens = int(planner_usage_summary.get("farm_cached_tokens") or 0)
        total_prompt = final_prompt_tokens + planner_prompt_tokens
        total_cached = final_cached_tokens + planner_cached_tokens
        usage = dict(final_usage)
        usage.update({
            "farm_planner_prompt_tokens": planner_prompt_tokens,
            "farm_planner_completion_tokens": planner_completion_tokens,
            "farm_total_prompt_tokens": total_prompt,
            "farm_total_completion_tokens": final_completion_tokens + planner_completion_tokens,
            "farm_total_cached_tokens": total_cached,
            "farm_total_cache_hit_rate_percent": round(
                (total_cached / total_prompt) * 100, 2
            ) if total_prompt else 0.0,
        })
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
                    f"- [{source_id}] {title}"
                    + (f" ({metadata})" if metadata else "")
                    + (f"\n  {url}" if url else "")
                )
            reply_text += "\n".join(reference_lines)
    except Exception as exc:
        session.rollback()
        error_message = str(exc)
        logger.exception("Provider Farm AI gagal")

        if "Konteks Farm AI" in error_message and (
            "besar" in error_message or "melampaui" in error_message
        ):
            raise HTTPException(status_code=413, detail=error_message) from exc

        raise HTTPException(
            status_code=502,
            detail=f"Gagal menghubungi layanan AI Farm: {type(exc).__name__}: {error_message[:400]}",
        ) from exc

    try:
        if conversation_id is None:
            conversation = FarmAIConversation(
                UserKey=user_key,
                Title=request.message.strip()[:100],
            )
            session.add(conversation)
            session.commit()
            session.refresh(conversation)
            conversation_id = int(conversation.ID)
        else:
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
            PromptTokens=int(
                (usage or {}).get("farm_total_prompt_tokens")
                or (usage or {}).get("prompt_tokens")
                or 0
            ),
            CompletionTokens=int(
                (usage or {}).get("farm_total_completion_tokens")
                or (usage or {}).get("completion_tokens")
                or 0
            ),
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
        "text_to_sql_usage": planner_usage_summary,
        "estimated_prompt_tokens": estimated_prompt_tokens,
        "query_plan": query_plan,
        "context_generated_at": farm_context.get("generated_at"),
        "analysis_period": farm_context.get("period"),
        "selected_kandang": farm_context.get("selected_kandang"),
        "perbandingan_hari_ini_vs_kemarin": farm_context.get("perbandingan_hari_ini_vs_kemarin"),
        "ringkasan_tren_14_hari": farm_context.get("ringkasan_tren_14_hari"),
        "sources_checked": source_status,
        "external_research": external_research.get("sources", []),
        "research_status": external_research.get("status", "not_needed"),
        "learning_status": (
            "Fakta lapangan yang Anda tegaskan dicatat otomatis (anti-duplikat). "
            "Koreksi lewat feedback diproses ke pengetahuan global."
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