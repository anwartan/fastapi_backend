from __future__ import annotations

import traceback
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import get_current_user_farm
from app.database import SessionDB1

from app.services.farm.intelligence import build_farm_snapshot
from app.services.farm.anomaly import detect_anomalies
from app.services.farm.prediction import build_predictions
from app.services.farm.ask_service import ask_farm_ai
from app.api.v1.farm.intelligence_router import _require_farm_ai_level


router = APIRouter()


class AskRequest(BaseModel):
    question: str = Field(
        min_length=1,
        max_length=5000,
    )
    days: int = Field(
        default=30,
        ge=1,
        le=365,
    )


@router.get("/dashboard")
def dashboard(
    session: SessionDB1,
    days: int = 30,
    current_user: Any = Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    try:
        if days < 1 or days > 365:
            raise HTTPException(
                status_code=400,
                detail="days harus antara 1 sampai 365",
            )

        snapshot = build_farm_snapshot(
            session=session,
            days=days,
        )

        anomalies = detect_anomalies(snapshot)
        predictions = build_predictions(snapshot)

        return {
            "success": True,
            "snapshot": snapshot,
            "anomalies": anomalies,
            "predictions": predictions,
        }

    except HTTPException:
        raise

    except Exception as exc:
        print("\n========== FARM AI DASHBOARD ERROR ==========")
        traceback.print_exc()
        print("ERROR:", repr(exc))
        print("==============================================\n")

        raise HTTPException(
            status_code=500,
            detail="Gagal mengambil dashboard Farm AI.",
        ) from exc


@router.post("/ask")
async def ask(
    payload: AskRequest,
    session: SessionDB1,
    current_user: Any = Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    try:
        result = await ask_farm_ai(
            session=session,
            question=payload.question,
            days=payload.days,
        )

        return result

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except Exception as exc:
        print("\n========== FARM AI ASK ERROR ==========")
        traceback.print_exc()
        print("ERROR TYPE:", type(exc).__name__)
        print("ERROR DETAIL:", repr(exc))
        print("=======================================\n")

        raise HTTPException(
            status_code=500,
            detail=f"Farm AI error: {type(exc).__name__}: {exc}",
        ) from exc
