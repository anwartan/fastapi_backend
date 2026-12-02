
from datetime import date
from fastapi import APIRouter, Depends
from sqlalchemy import func
from app.auth import get_current_user, get_current_user_farm
from app.database import SessionDB1, get_session
from app.model.farm.TempPickupTelur import TempPickUpTelur
from app.model.farm.ayam import Ayam
from app.request import create_pickuptelur_request
from app.request.create_pickuptelur_request import Createpickuptelurrequest
from sqlmodel import Session, select

from app.request.pickuptelur_request import Pickuptelurrequest


router = APIRouter()
def get_latest_id(session: SessionDB1):
    query = select(func.max(TempPickUpTelur.id))
    latest_id= session.exec(query).first()
    return latest_id if latest_id is not None else 0
@router.get("/option")
def getOption(session:SessionDB1):
    getkandang_qury= select(Ayam.Kandang, Ayam.Jenisayam).order_by(Ayam.Indexing)
    data_kandang = session.exec(getkandang_qury).all()
    
    mapped_data_kandang = []
    for item in data_kandang:
        mapped_data_kandang.append({
            "kandang": item.Kandang,
            "jenis_ayam": item.Jenisayam
        })
    return {
        "data": mapped_data_kandang
    }
from datetime import date
from fastapi import Depends
from sqlmodel import select


@router.post("/make")
def create(
    request: create_pickuptelur_request.Createpickuptelurrequest,
    session: SessionDB1,
    current_user=Depends(get_current_user_farm)
):
    now = date.today().strftime("%Y-%m-%d")

    latest_dist = session.exec(
        select(TempPickUpTelur.Dist)
        .where(TempPickUpTelur.Tgl == now)
        .order_by(TempPickUpTelur.Dist.desc())
    ).first()

    dist = (latest_dist or 0) + 1
    latest_id = get_latest_id(session)
    created_data = []

    for index, item in enumerate(request.data):
        new_id = latest_id + index + 1

        pickuptelur = TempPickUpTelur(
                id=new_id,
                Tgl=now,
                Dist=dist,
                Kandang=item.kandang,
                Ikat=item.ikat,
                Ppn=item.papan,
                Butir=item.butir,
                Tipe=item.tipe,
                Jenisayam=item.jenis_ayam,
                Input=current_user["IDMember"],
            )

        session.add(pickuptelur)
        created_data.append(pickuptelur)

    session.commit()



    return {
        "message": "pick up telur created successfully",
        "tanggal": now,
        "dist": dist,
        "jumlah_data": len(created_data)
    }



@router.get("/next-dist")
def get_next_dist(
    session: Session = Depends(get_session),
    current_user=Depends(get_current_user_farm)
):
    today = date.today().strftime("%Y-%m-%d")

    latest_dist = session.exec(
        select(TempPickUpTelur.Dist)
        .where(TempPickUpTelur.Tgl == today)
        .order_by(TempPickUpTelur.Dist.desc())
    ).first()

    next_dist = (latest_dist or 0) + 1

    return {
        "latest_dist": latest_dist or 0,
        "next_dist": next_dist,
    }

