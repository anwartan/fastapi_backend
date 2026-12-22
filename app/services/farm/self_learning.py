# """Self-learning Farm AI tanpa program ulang (tanpa migrasi database).

# 1. Skema otomatis : tabel/kolom baru di database Farm langsung dikenali.
# 2. Resep query    : SQL yang berhasil disimpan; pertanyaan yang sama tidak memanggil planner lagi.
# 3. Aturan pengguna: "ingat: ...", "kalau saya bilang X maksudnya Y" disimpan dan dipakai.
# Semua disimpan di farm_ai_knowledge.
# """
# from __future__ import annotations

# import hashlib
# import json
# import logging
# import os
# import re
# import time
# from datetime import datetime
# from typing import Any

# from sqlalchemy import inspect
# from sqlmodel import Session, select

# from app.model.farm.ai_memory import FarmAIKnowledge

# logger = logging.getLogger("farm_ai.learning")

# # ------------------------------------------------------------ 1. skema otomatis
# _BLOCKED_TABLE = re.compile(r"login|user|account|auth|token|session|password|secret|config|device|biometric|farm_ai|member|otp")
# _BLOCKED_COLUMN = re.compile(r"pass|pwd|token|secret|^pin$|hash|otp|email|phone|telp|^hp$|imei|device|api_?key|nik|rekening")
# _TTL = 600
# _cache: dict[str, Any] = {"at": 0.0, "tables": {}}


# def discover_tables(session: Session, known: set[str]) -> dict[str, tuple[str, list[str]]]:
#     """Tabel di database yang belum ada di daftar bawaan: {nama_kecil: (nama_asli, kolom)}."""
#     if time.time() - _cache["at"] < _TTL:
#         return _cache["tables"]
#     extra = os.getenv("FARM_SQL_BLOCKED_TABLES", "").lower().split(",")
#     blocked = {name.strip() for name in extra if name.strip()} | {"standardpro"}
#     found: dict[str, tuple[str, list[str]]] = {}
#     try:
#         inspector = inspect(session.connection())
#         for name in inspector.get_table_names():
#             low = name.lower()
#             if low in known or low in blocked or _BLOCKED_TABLE.search(low):
#                 continue
#             columns = [c["name"] for c in inspector.get_columns(name)
#                        if not _BLOCKED_COLUMN.search(c["name"].lower())]
#             if columns:
#                 found[low] = (name, columns)
#         _cache.update(at=time.time(), tables=found)
#     except Exception:
#         session.rollback()
#         logger.exception("Gagal membaca skema database Farm")
#     return found


# def schema_prompt(found: dict[str, tuple[str, list[str]]]) -> str:
#     if not found:
#         return ""
#     lines = [f"- {real}({', '.join(cols)})" for real, cols in found.values()]
#     return ("\n\nTABEL TAMBAHAN (terdeteksi otomatis, boleh dipakai; JOIN hanya pada kolom "
#             "ID/Kandang/ID_ayam/ID_mini/ID_kcl):\n" + "\n".join(lines))


# # ------------------------------------------------------------ 2. resep query
# _SYNONYMS = {"brp": "berapa", "tlr": "telur", "telor": "telur", "kdg": "kandang", "knp": "kenapa",
#              "tgl": "tanggal", "yg": "yang", "dgn": "dengan", "utk": "untuk", "jmlh": "jumlah"}
# _FILLER = {"tolong", "dong", "ya", "kah", "coba", "sih", "min", "mohon", "cek", "kan"}
# _MONTH = r"(?:jan|feb|mar|apr|mei|jun|jul|agu|sep|okt|nov|des)[a-z]*"


# def question_key(question: str, house: str | None, context: str = "") -> str | None:
#     """Pola pertanyaan. Tanggal & nama kandang diganti (jadi parameter SQL); angka lain tetap."""
#     q = question.lower()
#     q = re.sub(rf"\d{{4}}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}[-/]\d{{1,2}}[-/]\d{{4}}|\d{{1,2}}\s*{_MONTH}(?:\s*\d{{4}})?",
#                " {tanggal} ", q)
#     if house:
#         name = re.sub(r"^kandang\s+", "", house.strip().lower())
#         q = re.sub(rf"kandang\s+{re.escape(name)}(?![a-z0-9])", "kandang {kandang}", q)
#     words = [_SYNONYMS.get(w, w) for w in re.findall(r"\{[a-z]+\}|[a-z0-9]+", q)]
#     words = [w for w in words if w not in _FILLER]
#     # Terlalu pendek = biasanya pertanyaan lanjutan yang bergantung konteks; jangan dihafal.
#     if len(words) < 4:
#         return None
#     return hashlib.sha1((" ".join(words) + "|" + context).encode()).hexdigest()[:20]


# def _recipe_rows(session: Session, key: str):
#     return session.exec(select(FarmAIKnowledge).where(
#         FarmAIKnowledge.Category == f"resep:{key}", FarmAIKnowledge.Status == "active")).all()


# def find_recipe(session: Session, key: str | None) -> str | None:
#     if not key:
#         return None
#     for row in _recipe_rows(session, key):
#         try:
#             return json.loads(row.Content)["sql"]
#         except (ValueError, KeyError, TypeError):
#             continue
#     return None


# def save_recipe(session: Session, key: str | None, question: str, sql: str, user_key: str) -> None:
#     if not key or _recipe_rows(session, key):
#         return
#     session.add(FarmAIKnowledge(
#         Title=question.strip()[:255], Content=json.dumps({"sql": sql}),
#         Category=f"resep:{key}", CreatedBy=user_key))
#     session.commit()


# def forget_recipe(session: Session, key: str | None) -> None:
#     if not key:
#         return
#     for row in _recipe_rows(session, key):
#         row.Status = "inactive"
#         row.UpdatedAt = datetime.now()
#         session.add(row)
#     session.commit()


# # ------------------------------------------------------------ 3. aturan pengguna
# _TEACH = re.compile(
#     r"^\s*(?:ingat(?:\s+ya)?\s*[:,]|catat\s+aturan\s*[:,]?|mulai\s+sekarang\b|"
#     r"(?=(?:kalau|kalo|jika|bila)\s+(?:saya|aku)\s+(?:bilang|tanya|sebut)\b))\s*(.+)$", re.I | re.S)


# def _rules(session: Session, user_key: str):
#     return session.exec(select(FarmAIKnowledge).where(
#         FarmAIKnowledge.Category == "aturan", FarmAIKnowledge.Status == "active",
#         FarmAIKnowledge.CreatedBy == user_key).order_by(FarmAIKnowledge.ID.desc()).limit(10)).all()


# def load_rules(session: Session, user_key: str) -> list[str]:
#     return [row.Content for row in _rules(session, user_key)]


# BANTUAN = """Contoh yang bisa Anda tanyakan:
# - `produksi sesuai standar tanggal 20 Desember`
# - `kandang mana produksinya di bawah standar hari ini`
# - `bandingkan produksi semua kandang`
# - `feed intake kandang di umur 30 minggu`

# Mengajari saya:
# - `ingat: <aturan atau istilah Anda>`
# - `daftar aturan` / `lupakan aturan <nomor>`
# - `populasi kandang 11 = 1000` (bila data populasi kosong)

# Jawaban salah? Tekan dislike agar saya pelajari ulang."""


# def handle_teaching(session: Session, message: str, user_key: str) -> str | None:
#     """Perintah belajar dijawab langsung (0 token). None bila bukan perintah belajar."""
#     text = message.strip()
#     if re.fullmatch(r"(?i)(?:bantuan|help|kamu bisa apa\??)", text):
#         return BANTUAN
#     if re.fullmatch(r"(?i)daftar aturan", text):
#         rows = _rules(session, user_key)
#         if not rows:
#             return "Belum ada aturan tersimpan. Ajari saya dengan: `ingat: ...`"
#         return "\n".join(f"- #{r.ID}: {r.Content}" for r in rows) + "\n\nHapus dengan: `lupakan aturan <nomor>`"
#     m = re.fullmatch(r"(?i)(?:lupakan|hapus) aturan\s*#?(\d+)", text)
#     if m:
#         row = session.get(FarmAIKnowledge, int(m.group(1)))
#         if not row or row.CreatedBy != user_key or row.Category != "aturan":
#             return "Aturan dengan nomor itu tidak ditemukan."
#         row.Status = "inactive"
#         session.add(row)
#         session.commit()
#         return f"Aturan #{m.group(1)} dihapus."
#     m = _TEACH.match(text)
#     if not m or text.endswith("?"):
#         return None
#     rule = m.group(1).strip()[:300]
#     row = FarmAIKnowledge(Title=rule[:255], Content=rule, Category="aturan", CreatedBy=user_key)
#     session.add(row)
#     session.commit()
#     session.refresh(row)
#     return f"Sudah saya pelajari (aturan #{row.ID}): {rule}"
"""Self-learning Farm AI tanpa program ulang (tanpa migrasi database).

1. Skema otomatis : tabel/kolom baru di database Farm langsung dikenali.
2. Resep query    : SQL yang berhasil disimpan; pertanyaan yang sama tidak memanggil planner lagi.
3. Aturan pengguna: "ingat: ...", "kalau saya bilang X maksudnya Y" disimpan dan dipakai.
Semua disimpan di farm_ai_knowledge.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime
from typing import Any

from sqlalchemy import inspect
from sqlmodel import Session, select

from app.model.farm.ai_memory import FarmAIKnowledge

logger = logging.getLogger("farm_ai.learning")

# ------------------------------------------------------------ 1. skema otomatis
_BLOCKED_TABLE = re.compile(r"login|user|account|auth|token|session|password|secret|config|device|biometric|farm_ai|member|otp")
_BLOCKED_COLUMN = re.compile(r"pass|pwd|token|secret|^pin$|hash|otp|email|phone|telp|^hp$|imei|device|api_?key|nik|rekening")
_TTL = 600
_cache: dict[str, Any] = {"at": 0.0, "tables": {}}


def discover_tables(session: Session, known: set[str]) -> dict[str, tuple[str, list[str]]]:
    """Tabel di database yang belum ada di daftar bawaan: {nama_kecil: (nama_asli, kolom)}."""
    if time.time() - _cache["at"] < _TTL:
        return _cache["tables"]
    extra = os.getenv("FARM_SQL_BLOCKED_TABLES", "").lower().split(",")
    blocked = {name.strip() for name in extra if name.strip()} | {"standardpro"}
    found: dict[str, tuple[str, list[str]]] = {}
    try:
        inspector = inspect(session.connection())
        for name in inspector.get_table_names():
            low = name.lower()
            if low in known or low in blocked or _BLOCKED_TABLE.search(low):
                continue
            columns = [c["name"] for c in inspector.get_columns(name)
                       if not _BLOCKED_COLUMN.search(c["name"].lower())]
            if columns:
                found[low] = (name, columns)
        _cache.update(at=time.time(), tables=found)
    except Exception:
        session.rollback()
        logger.exception("Gagal membaca skema database Farm")
    return found


def relevant_tables(found: dict[str, tuple[str, list[str]]], text: str) -> dict[str, tuple[str, list[str]]]:
    """Hanya tabel yang namanya cocok dengan pertanyaan/aturan, agar hemat token."""
    words = {w for w in re.findall(r"[a-z]{4,}", text.lower())} - {"kandang", "ayam", "berapa", "tanggal"}
    if words & {"stok", "gudang", "sisa"}:
        words |= {"sisa", "telurmsk", "telurklr", "stok"}
    return {k: v for k, v in found.items()
            if not k.startswith("temp") and any(w in k for w in words)}


def schema_prompt(found: dict[str, tuple[str, list[str]]]) -> str:
    if not found:
        return ""
    lines = [f"- {real}({', '.join(cols)})" for real, cols in found.values()]
    return ("\n\nTABEL TAMBAHAN (terdeteksi otomatis, boleh dipakai; JOIN hanya pada kolom "
            "ID/Kandang/ID_ayam/ID_mini/ID_kcl):\n" + "\n".join(lines))


# ------------------------------------------------------------ 2. resep query
_SYNONYMS = {"brp": "berapa", "tlr": "telur", "telor": "telur", "kdg": "kandang", "knp": "kenapa",
             "tgl": "tanggal", "yg": "yang", "dgn": "dengan", "utk": "untuk", "jmlh": "jumlah"}
_FILLER = {"tolong", "dong", "ya", "kah", "coba", "sih", "min", "mohon", "cek", "kan"}
_MONTH = r"(?:jan|feb|mar|apr|mei|jun|jul|agu|sep|okt|nov|des)[a-z]*"


def question_key(question: str, house: str | None, context: str = "") -> str | None:
    """Pola pertanyaan. Tanggal & nama kandang diganti (jadi parameter SQL); angka lain tetap."""
    q = question.lower()
    q = re.sub(rf"\d{{4}}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}[-/]\d{{1,2}}[-/]\d{{4}}|\d{{1,2}}\s*{_MONTH}(?:\s*\d{{4}})?",
               " {tanggal} ", q)
    if house:
        name = re.sub(r"^kandang\s+", "", house.strip().lower())
        q = re.sub(rf"kandang\s+{re.escape(name)}(?![a-z0-9])", "kandang {kandang}", q)
    words = [_SYNONYMS.get(w, w) for w in re.findall(r"\{[a-z]+\}|[a-z0-9]+", q)]
    words = [w for w in words if w not in _FILLER]
    # Terlalu pendek = biasanya pertanyaan lanjutan yang bergantung konteks; jangan dihafal.
    if len(words) < 4:
        return None
    return hashlib.sha1((" ".join(words) + "|" + context).encode()).hexdigest()[:20]


def _recipe_rows(session: Session, key: str):
    return session.exec(select(FarmAIKnowledge).where(
        FarmAIKnowledge.Category == f"resep:{key}", FarmAIKnowledge.Status == "active")).all()


def find_recipe(session: Session, key: str | None) -> str | None:
    if not key:
        return None
    for row in _recipe_rows(session, key):
        try:
            return json.loads(row.Content)["sql"]
        except (ValueError, KeyError, TypeError):
            continue
    return None


def save_recipe(session: Session, key: str | None, question: str, sql: str, user_key: str) -> None:
    if not key or _recipe_rows(session, key):
        return
    session.add(FarmAIKnowledge(
        Title=question.strip()[:255], Content=json.dumps({"sql": sql}),
        Category=f"resep:{key}", CreatedBy=user_key))
    session.commit()


def forget_recipe(session: Session, key: str | None) -> None:
    if not key:
        return
    for row in _recipe_rows(session, key):
        row.Status = "inactive"
        row.UpdatedAt = datetime.now()
        session.add(row)
    session.commit()


# ------------------------------------------------------------ 3. aturan pengguna
_TEACH = re.compile(
    r"^\s*(?:ingat(?:\s+ya)?\s*[:,]|catat\s+aturan\s*[:,]?|mulai\s+sekarang\b|"
    r"(?=(?:kalau|kalo|jika|bila)\s+(?:saya|aku)\s+(?:bilang|tanya|sebut)\b))\s*(.+)$", re.I | re.S)


def _rules(session: Session, user_key: str):
    return session.exec(select(FarmAIKnowledge).where(
        FarmAIKnowledge.Category == "aturan", FarmAIKnowledge.Status == "active",
        FarmAIKnowledge.CreatedBy == user_key).order_by(FarmAIKnowledge.ID.desc()).limit(10)).all()


def load_rules(session: Session, user_key: str) -> list[str]:
    return [row.Content for row in _rules(session, user_key)]


BANTUAN = """Contoh yang bisa Anda tanyakan:
- `produksi sesuai standar tanggal 20 Desember`
- `kandang mana produksinya di bawah standar hari ini`
- `bandingkan produksi semua kandang`
- `feed intake kandang di umur 30 minggu`

Mengajari saya:
- `ingat: <aturan atau istilah Anda>`
- `daftar aturan` / `lupakan aturan <nomor>`
- `populasi kandang 11 = 1000` (bila data populasi kosong)

Jawaban salah? Tekan dislike agar saya pelajari ulang."""


def handle_teaching(session: Session, message: str, user_key: str) -> str | None:
    """Perintah belajar dijawab langsung (0 token). None bila bukan perintah belajar."""
    text = message.strip()
    if re.fullmatch(r"(?i)(?:bantuan|help|kamu bisa apa\??)", text):
        return BANTUAN
    if re.fullmatch(r"(?i)daftar aturan", text):
        rows = _rules(session, user_key)
        if not rows:
            return "Belum ada aturan tersimpan. Ajari saya dengan: `ingat: ...`"
        return "\n".join(f"- #{r.ID}: {r.Content}" for r in rows) + "\n\nHapus dengan: `lupakan aturan <nomor>`"
    m = re.fullmatch(r"(?i)(?:lupakan|hapus) aturan\s*#?(\d+)", text)
    if m:
        row = session.get(FarmAIKnowledge, int(m.group(1)))
        if not row or row.CreatedBy != user_key or row.Category != "aturan":
            return "Aturan dengan nomor itu tidak ditemukan."
        row.Status = "inactive"
        session.add(row)
        session.commit()
        return f"Aturan #{m.group(1)} dihapus."
    m = _TEACH.match(text)
    if not m or text.endswith("?"):
        return None
    rule = m.group(1).strip()[:300]
    row = FarmAIKnowledge(Title=rule[:255], Content=rule, Category="aturan", CreatedBy=user_key)
    session.add(row)
    session.commit()
    session.refresh(row)
    return f"Sudah saya pelajari (aturan #{row.ID}): {rule}"
