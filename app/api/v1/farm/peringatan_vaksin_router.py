from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import select

from app.auth import get_current_user_farm
from app.database import SessionDB1, engine_db
from app.model.farm.ai_warning_state import FarmAIWarningAck
from app.services.farm.peringatan_vaksin import peringatan_vaksin

router = APIRouter()


def _user_key(user) -> str:
    ambil = user.get if isinstance(user, dict) else lambda k: getattr(user, k, None)
    return str(ambil("Username") or ambil("IDMember") or ambil("User") or "")


class AbaikanVaksin(BaseModel):
    id: str


@router.get("/daftar")
def get_peringatan_vaksin(
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    FarmAIWarningAck.__table__.create(engine_db, checkfirst=True)
    baris = session.exec(
        select(FarmAIWarningAck).where(FarmAIWarningAck.UserKey == _user_key(current_user))
    ).all()
    return peringatan_vaksin(session, {b.WarningID for b in baris})


@router.post("/abaikan")
def abaikan_peringatan_vaksin(
    body: AbaikanVaksin,
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    if not body.id.startswith("vaksin-ib:") or len(body.id) > 160:
        raise HTTPException(400, "ID peringatan tidak valid.")
    FarmAIWarningAck.__table__.create(engine_db, checkfirst=True)
    user_key = _user_key(current_user)
    ada = session.exec(
        select(FarmAIWarningAck).where(
            FarmAIWarningAck.WarningID == body.id,
            FarmAIWarningAck.UserKey == user_key,
        )
    ).first()
    if not ada:
        session.add(FarmAIWarningAck(WarningID=body.id, UserKey=user_key))
        session.commit()
    return {"success": True}
