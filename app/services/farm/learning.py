"""Catatan lapangan: fakta yang disampaikan pengguna di chat, dipakai lagi oleh AI secara hemat & akurat."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from sqlmodel import Session, select

from app.model.farm.ai_memory import FarmAIKnowledge

PREFIX = "lapangan:"

CHAT_RULES = """
ATURAN CATATAN LAPANGAN (belajar dari pengguna):
- Gunakan catatan tersimpan hanya jika relevan dengan pertanyaan atau kandang yang dibahas.
- Jika catatan bertentangan dengan data database, sebutkan keduanya secara objektif.
- HANYA jika pesan terbaru pengguna menegaskan atau mengoreksi fakta lapangan (bukan bertanya/menduga), tambahkan baris terakhir persis seperti ini:
  [[CATAT: nama kandang atau semua | fakta lengkap beserta tanggalnya]]
- Jika pengguna menyatakan suatu catatan salah/tidak berlaku lagi, tambahkan:
  [[HAPUS: id]]
- Tanggal hari ini: {today}.
"""

_SAVE = re.compile(r"\[\[CATAT:\s*([^|\]]+)\|([^\]]+)\]\]")
_DELETE = re.compile(r"\[\[HAPUS:\s*(\d+)\s*\]\]")
_STOPWORDS = {
    "yang", "untuk", "dengan", "dari", "pada", "adalah", "atau", "juga",
    "tidak", "bisa", "akan", "sudah", "belum", "hari", "kandang", "ayam",
    "telur", "pakan", "berapa", "bagaimana", "tolong", "cek", "data",
}


def _tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-zA-Z0-9]+", (text or "").lower())
    return {w for w in words if len(w) >= 2 and w not in _STOPWORDS}


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def load_notes(
    session: Session,
    user_key: str,
    question: str = "",
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Ambil catatan lapangan paling relevan dengan pertanyaan untuk menghemat token."""
    rows = session.exec(
        select(FarmAIKnowledge)
        .where(
            FarmAIKnowledge.Status == "active",
            FarmAIKnowledge.Category.startswith(PREFIX),
            FarmAIKnowledge.CreatedBy == user_key,
        )
        .order_by(FarmAIKnowledge.UpdatedAt.desc())
        .limit(60)
    ).all()

    if not rows:
        return []

    if not question.strip():
        selected = rows[:limit]
    else:
        q_tokens = _tokenize(question)
        scored = []
        for idx, r in enumerate(rows):
            house = r.Category[len(PREFIX):].lower()
            hay_tokens = _tokenize(f"{house} {r.Title} {r.Content}")
            overlap = len(q_tokens & hay_tokens)
            recency_bonus = 0.5 if idx < 3 else 0.0
            score = overlap + recency_bonus
            if overlap > 0 or house == "semua":
                scored.append((score, r))

        scored.sort(key=lambda item: item[0], reverse=True)
        selected = [r for _, r in scored[:limit]]

        if not selected:
            selected = rows[:2]

    return [
        {"id": r.ID, "kandang": r.Category[len(PREFIX):], "catatan": r.Content}
        for r in selected
    ]


def apply_notes(session: Session, reply: str, user_key: str) -> str:
    """Simpan (dengan deduplikasi) atau nonaktifkan catatan dari penanda di jawaban AI."""
    messages = []

    existing_rows = session.exec(
        select(FarmAIKnowledge).where(
            FarmAIKnowledge.Status == "active",
            FarmAIKnowledge.Category.startswith(PREFIX),
            FarmAIKnowledge.CreatedBy == user_key,
        )
    ).all()

    for house, fact in _SAVE.findall(reply):
        house, fact = house.strip()[:80], fact.strip()[:500]
        if not fact:
            continue

        norm_fact = _normalize_text(fact)
        is_duplicate = False
        for row in existing_rows:
            if (
                row.Category == f"{PREFIX}{house}"
                and norm_fact in _normalize_text(row.Content)
            ):
                row.UpdatedAt = datetime.now()
                session.add(row)
                is_duplicate = True
                break

        if not is_duplicate:
            content = f"[dicatat {date.today():%d-%m-%Y}] {fact}"
            new_row = FarmAIKnowledge(
                Title=f"{house}: {fact}"[:255],
                Content=content,
                Category=f"{PREFIX}{house}",
                CreatedBy=user_key,
            )
            session.add(new_row)
            existing_rows.append(new_row)
            messages.append(f"📝 Dicatat ({house}): {fact}")

    for note_id in _DELETE.findall(reply):
        row = session.get(FarmAIKnowledge, int(note_id))
        if (
            row
            and row.CreatedBy == user_key
            and str(row.Category or "").startswith(PREFIX)
            and row.Status == "active"
        ):
            row.Status = "inactive"
            row.UpdatedAt = datetime.now()
            session.add(row)
            messages.append(f"🗑️ Catatan dihapus: {row.Title}")

    clean = _DELETE.sub("", _SAVE.sub("", reply)).strip()
    return "\n\n".join(part for part in (clean, "\n".join(messages)) if part)