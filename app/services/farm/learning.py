"""Catatan lapangan: fakta yang disampaikan pengguna di chat, dipakai lagi oleh AI."""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from sqlmodel import Session, select

from app.model.farm.ai_memory import FarmAIKnowledge

PREFIX = "lapangan:"

CHAT_RULES = """
CATATAN LAPANGAN (belajar dari pengguna):
- Catatan di bawah adalah keterangan pengguna yang pernah disimpan. Pakai saat relevan.
  Contoh: jika sudah dikonfirmasi tidak ada ayam mati pada suatu tanggal, jangan
  menyebutnya lupa input. Catatan bertanggal hanya berlaku untuk tanggal itu.
- Jika catatan bertentangan dengan data database, sebutkan keduanya.
- HANYA jika pesan terbaru pengguna menegaskan atau mengoreksi fakta lapangan (bukan
  bertanya atau menduga), tambahkan baris terakhir persis seperti ini:
  [[CATAT: nama kandang atau semua | fakta lengkap beserta tanggalnya]]
- Jika pengguna menyatakan suatu catatan salah, tambahkan: [[HAPUS: id]]
- Tanggal hari ini: {today}.

CATATAN TERSIMPAN:
{notes}
"""

_SAVE = re.compile(r"\[\[CATAT:\s*([^|\]]+)\|([^\]]+)\]\]")
_DELETE = re.compile(r"\[\[HAPUS:\s*(\d+)\s*\]\]")


def load_notes(session: Session, user_key: str, limit: int = 30) -> list[dict[str, Any]]:
    rows = session.exec(
        select(FarmAIKnowledge)
        .where(
            FarmAIKnowledge.Status == "active",
            FarmAIKnowledge.Category.startswith(PREFIX),
            FarmAIKnowledge.CreatedBy == user_key,
        )
        .order_by(FarmAIKnowledge.UpdatedAt.desc())
        .limit(limit)
    ).all()
    return [
        {"id": r.ID, "kandang": r.Category[len(PREFIX):], "catatan": r.Content, "oleh": r.CreatedBy}
        for r in rows
    ]


def apply_notes(session: Session, reply: str, user_key: str) -> str:
    """Simpan/nonaktifkan catatan dari penanda di jawaban AI. Commit dilakukan pemanggil."""
    messages = []
    for house, fact in _SAVE.findall(reply):
        house, fact = house.strip()[:80], fact.strip()[:500]
        if not fact:
            continue
        content = f"[dicatat {date.today():%d-%m-%Y}] {fact}"
        session.add(FarmAIKnowledge(
            Title=f"{house}: {fact}"[:255], Content=content,
            Category=f"{PREFIX}{house}", CreatedBy=user_key,
        ))
        messages.append(f"📝 Dicatat ({house}): {fact}")

    for note_id in _DELETE.findall(reply):
        row = session.get(FarmAIKnowledge, int(note_id))
        if (row and row.CreatedBy == user_key
                and str(row.Category or "").startswith(PREFIX)
                and row.Status == "active"):
            row.Status = "inactive"
            row.UpdatedAt = datetime.now()
            session.add(row)
            messages.append(f"🗑️ Catatan dihapus: {row.Title}")

    clean = _DELETE.sub("", _SAVE.sub("", reply)).strip()
    return "\n\n".join(part for part in (clean, "\n".join(messages)) if part)