from datetime import datetime

from fastapi import APIRouter, Depends
from sqlmodel import select
import json
from app.auth import get_current_user, verifikasi_api_key
from app.database import SessionDBKafe
from app.model.kafe.MesinLog import MesinLog
from app.request import mesin_log_request


router = APIRouter()
@router.post("/senddata")
def sendata(session: SessionDBKafe,request: mesin_log_request.MesinLogRequest, auth = Depends(verifikasi_api_key)):

    query = MesinLog(Tgl= datetime.now(),Content=request.model_dump_json())
    session.add(query)
    session.commit()
    return {"message": "Data sent successfully"}


@router.get("/getdata")
def getdata(session: SessionDBKafe,current_user: dict = Depends(get_current_user)):
    query = select(MesinLog)
    result = session.exec(query).all()
    data = []
    for item in result:
        data.append({
            "ID": item.ID,
            "Tgl": item.Tgl,
            "Content": json.loads(item.Content) if item.Content else None
        })
    return {"data": data}
