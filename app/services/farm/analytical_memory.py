"""Memori pola analisis Farm AI; menyimpan rencana tools, bukan hasil/angka lama."""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from sqlmodel import Session, select
from app.model.farm.ai_memory import FarmAIKnowledge

CATEGORY = "farm_analytical_plan"


def _tokens(text: str) -> set[str]:
    stop = {"yang", "dan", "atau", "untuk", "dari", "pada", "dengan", "berapa",
            "tolong", "jelaskan", "analisis", "data", "kandang", "ayam"}
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(w) >= 3 and w not in stop}


def _safe_pattern(text: str) -> str:
    value = (text or "").lower()
    value = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " tanggal ", value)
    value = re.sub(r"\bkandang\s+[a-z0-9_-]+", " kandang ", value)
    value = re.sub(r"\b\d+(?:[.,]\d+)?\b", " angka ", value)
    return re.sub(r"\s+", " ", value).strip()


def _similarity(left: str, right: str) -> float:
    a, b = _tokens(_safe_pattern(left)), _tokens(_safe_pattern(right))
    return len(a & b) / max(1, len(a | b))


def load_plan(session: Session, user_key: str, question: str) -> list[str]:
    """Ambil maksimal dua pola yang mirip; hanya sebagai petunjuk, wajib query ulang."""
    rows = session.exec(
        select(FarmAIKnowledge)
        .where(FarmAIKnowledge.Status == "active",
               FarmAIKnowledge.Category == CATEGORY,
               FarmAIKnowledge.CreatedBy == user_key)
        .order_by(FarmAIKnowledge.UpdatedAt.desc()).limit(40)
    ).all()
    ranked = []
    for row in rows:
        try:
            payload = json.loads(row.Content or "{}")
        except (TypeError, ValueError):
            continue
        score = _similarity(question, str(payload.get("question", row.Title)))
        if score >= 0.28 and payload.get("tools"):
            names = [str(x.get("name", "")) for x in payload["tools"] if x.get("name")]
            if names:
                ranked.append((score, row, names))
    ranked.sort(key=lambda x: x[0], reverse=True)
    return [
        "Pola analisis terdahulu yang relevan: " + ", ".join(names)
        + ". Ini hanya petunjuk pemilihan tools; JANGAN memakai angka/hasil lama. Baca database terkini."
        for _, _, names in ranked[:2]
    ]


def save_plan(session: Session, user_key: str, question: str,
              tool_calls: list[dict[str, Any]]) -> bool:
    """Simpan nama tools dan jenis parameter saja; tanggal/kandang/angka tidak disimpan."""
    safe_tools = []
    for call in tool_calls[:8]:
        name = str(call.get("name", ""))[:80]
        args = call.get("arguments") or {}
        if not name:
            continue
        safe_tools.append({
            "name": name,
            "argument_keys": sorted(str(k)[:60] for k in args.keys())[:20]
                    if isinstance(args, dict) else [],
        })
    if not safe_tools:
        return False
    # Jangan menulis pola duplikat untuk pengguna yang sama.
    existing = session.exec(
        select(FarmAIKnowledge).where(
            FarmAIKnowledge.Status == "active",
            FarmAIKnowledge.Category == CATEGORY,
            FarmAIKnowledge.CreatedBy == user_key,
        ).order_by(FarmAIKnowledge.UpdatedAt.desc()).limit(40)
    ).all()
    for row in existing:
        try:
            old = json.loads(row.Content or "{}")
        except (TypeError, ValueError):
            continue
        if _similarity(question, str(old.get("question", row.Title))) >= 0.82:
            old["tools"] = safe_tools
            row.Content = json.dumps(old, ensure_ascii=False)
            row.UpdatedAt = datetime.now()
            session.add(row)
            session.commit()
            return True
    row = FarmAIKnowledge(
        Title=("Pola analisis: " + " ".join(sorted(_tokens(question))))[:255],
        Content=json.dumps({"question": _safe_pattern(question)[:500], "tools": safe_tools},
                           ensure_ascii=False),
        Category=CATEGORY, CreatedBy=user_key, Status="active",
    )
    session.add(row)
    session.commit()
    return True
