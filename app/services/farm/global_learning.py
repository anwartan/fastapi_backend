"""Global learning for Farm AI. Only repeated, generic, sanitized feedback is shared."""
from __future__ import annotations
import hashlib
import re
from datetime import datetime
from sqlmodel import Session, select
from sqlalchemy.exc import IntegrityError
from app.model.farm.ai_memory import FarmAIGlobalKnowledge, FarmAIGlobalContributor

MIN_GLOBAL_ACCOUNTS = 2

_PERSONAL_MARKERS = (
    " saya ", " aku ", " kami ", " kita ", " akun ", " username ",
    " milik ", " punya saya ", " tanggal ", " id ayam ", " id kandang ",
)

def _normalize_generic_correction(value: str) -> str | None:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) < 35 or len(text) > 1200:
        return None
    low = f" {text.lower()} "
    # Avoid exporting operational facts, identifiable context, dates, counts or records.
    if re.search(r"\d", text) or any(marker in low for marker in _PERSONAL_MARKERS):
        return None
    if re.search(r"https?://|@|\b(?:username|userkey|idmember)\b", low):
        return None
    # Corrections must read like reusable general guidance, not a report about one farm.
    if not re.search(r"\b(sebaiknya|harus|perlu|gunakan|pastikan|lakukan|hindari|periksa|catat|berikan|sediakan|bandingkan|jangan)\b", low):
        return None
    return text

def contribute_global_learning(session: Session, *, user_key: str, correction: str | None, category: str = "operasional") -> dict:
    """Record one account's contribution; activate only after 2 distinct accounts agree."""
    clean = _normalize_generic_correction(correction or "")
    if not clean or not user_key:
        return {"status": "not_eligible", "reason": "Koreksi tidak cukup umum atau berisi detail privat."}
    normalized = clean.casefold()
    fingerprint = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    contributor_hash = hashlib.sha256(str(user_key).encode("utf-8")).hexdigest()

    existing = session.exec(select(FarmAIGlobalContributor).where(
        FarmAIGlobalContributor.Fingerprint == fingerprint,
        FarmAIGlobalContributor.ContributorHash == contributor_hash,
    )).first()
    if not existing:
        # Constraint unik mencegah satu akun dihitung dua kali. Nested transaction
        # membuat dua request serentak tidak merusak transaksi feedback/pelajaran.
        try:
            with session.begin_nested():
                session.add(FarmAIGlobalContributor(
                    Fingerprint=fingerprint, ContributorHash=contributor_hash
                ))
                session.flush()
        except IntegrityError:
            # Akun yang sama mungkin mengirim koreksi bersamaan dari dua perangkat.
            pass

    contributors = session.exec(select(FarmAIGlobalContributor).where(
        FarmAIGlobalContributor.Fingerprint == fingerprint
    )).all()
    count = len({row.ContributorHash for row in contributors})
    knowledge = session.exec(select(FarmAIGlobalKnowledge).where(
        FarmAIGlobalKnowledge.Fingerprint == fingerprint
    )).first()
    if not knowledge:
        knowledge = FarmAIGlobalKnowledge(
            Fingerprint=fingerprint, Title="Panduan umum peternakan",
            Content=clean, Category=(category or "operasional")[:100],
            ContributorCount=count, Status="active" if count >= MIN_GLOBAL_ACCOUNTS else "candidate",
        )
        session.add(knowledge)
    else:
        knowledge.ContributorCount = count
        knowledge.Status = "active" if count >= MIN_GLOBAL_ACCOUNTS else "candidate"
        knowledge.UpdatedAt = datetime.now()
        session.add(knowledge)
    session.flush()
    return {"status": knowledge.Status, "contributor_count": count, "required_accounts": MIN_GLOBAL_ACCOUNTS}

def global_knowledge_for_question(session: Session, question: str, limit: int = 3) -> list[str]:
    rows = session.exec(select(FarmAIGlobalKnowledge).where(
        FarmAIGlobalKnowledge.Status == "active",
        FarmAIGlobalKnowledge.ContributorCount >= MIN_GLOBAL_ACCOUNTS,
    ).order_by(FarmAIGlobalKnowledge.UpdatedAt.desc()).limit(100)).all()
    words = {w for w in re.findall(r"[a-zA-Z0-9_]+", question.lower()) if len(w) >= 4}
    scored = []
    for row in rows:
        haystack = f"{row.Title} {row.Category or ''} {row.Content}".lower()
        score = sum(1 for word in words if word in haystack)
        if score:
            scored.append((score, row))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [f"[Pengetahuan global, {row.ContributorCount} akun] {row.Title}: {row.Content[:1000]}" for _, row in scored[:limit]]
