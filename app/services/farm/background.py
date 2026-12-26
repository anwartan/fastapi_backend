"""Antrean background Farm AI: status disimpan di tabel farm_ai_job, dikerjakan oleh thread pool."""
from __future__ import annotations

import json
import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Callable

from sqlmodel import Session, select

from app.database import engine_db
from app.model.farm.ai_job import FarmAIJob

logger = logging.getLogger("farm_ai.job")
BATAS_DETIK = float(os.getenv("FARM_BACKGROUND_TIMEOUT", "240"))
MAKS_AKTIF_PER_USER = 3
_pool = ThreadPoolExecutor(max_workers=int(os.getenv("FARM_BACKGROUND_WORKERS", "2")),
                           thread_name_prefix="farm-ai")
_tabel_siap = False


def _siapkan_tabel() -> None:
    global _tabel_siap
    if not _tabel_siap:
        FarmAIJob.__table__.create(engine_db, checkfirst=True)
        _tabel_siap = True


def _ubah(job_id: str, **isi) -> None:
    with Session(engine_db) as s:
        job = s.get(FarmAIJob, job_id)
        if job:
            for k, v in isi.items():
                setattr(job, k, v)
            job.UpdatedAt = datetime.now()
            s.add(job)
            s.commit()


def _kedaluwarsa(s: Session, job: FarmAIJob) -> FarmAIJob:
    """Job yang hilang karena server restart jangan menggantung selamanya."""
    batas = {"proses": timedelta(seconds=BATAS_DETIK + 180), "antre": timedelta(minutes=30)}.get(job.Status)
    if batas and datetime.now() - job.UpdatedAt > batas:
        job.Status, job.Error, job.UpdatedAt = "gagal", "Proses terputus (server restart). Kirim ulang.", datetime.now()
        s.add(job)
        s.commit()
        s.refresh(job)
    return job


def _jalankan(job_id: str, kerja: Callable[[float], dict]) -> None:
    try:
        _ubah(job_id, Status="proses")
        hasil = kerja(BATAS_DETIK)
        _ubah(job_id, Status="selesai", ResultJson=json.dumps(hasil, ensure_ascii=False, default=str))
    except Exception as exc:
        logger.exception("Job %s gagal", job_id)
        try:
            _ubah(job_id, Status="gagal", Error=f"{type(exc).__name__}: {str(exc)[:400]}")
        except Exception:
            logger.exception("Status job %s tidak bisa disimpan", job_id)


def kirim(user_key: str, pertanyaan: str, kerja: Callable[[float], dict]) -> str | None:
    """Kembalikan id job, atau None bila pengguna masih punya terlalu banyak job aktif."""
    _siapkan_tabel()
    with Session(engine_db) as s:
        aktif = [j for j in s.exec(select(FarmAIJob).where(
            FarmAIJob.UserKey == user_key, FarmAIJob.Status.in_(["antre", "proses"]))).all()
            if _kedaluwarsa(s, j).Status in ("antre", "proses")]
        if len(aktif) >= MAKS_AKTIF_PER_USER:
            return None
        job_id = str(uuid.uuid4())
        s.add(FarmAIJob(ID=job_id, UserKey=user_key, Question=pertanyaan))
        s.commit()
    _pool.submit(_jalankan, job_id, kerja)
    return job_id


def _bentuk(job: FarmAIJob) -> dict:
    return {"job_id": job.ID, "status": job.Status, "pertanyaan": job.Question,
            "hasil": json.loads(job.ResultJson) if job.ResultJson else None,
            "error": job.Error, "dibuat": job.CreatedAt.isoformat()}


def ambil(job_id: str, user_key: str) -> dict | None:
    _siapkan_tabel()
    with Session(engine_db) as s:
        job = s.get(FarmAIJob, job_id)
        if not job or job.UserKey != user_key:
            return None
        return _bentuk(_kedaluwarsa(s, job))


def daftar(user_key: str) -> list[dict]:
    _siapkan_tabel()
    with Session(engine_db) as s:
        rows = s.exec(select(FarmAIJob).where(FarmAIJob.UserKey == user_key)
                      .order_by(FarmAIJob.CreatedAt.desc()).limit(10)).all()
        return [_bentuk(_kedaluwarsa(s, j)) for j in rows]
