from re import I
import select

from fastapi import APIRouter, HTTPException, BackgroundTasks,File,UploadFile, Depends
from app.auth import get_current_user
from app.database import SessionDBKafe, SessionDBKafeLogin
from sqlmodel import select,func
from app.model.kafe import belanja
from app.model.kafe.Media import Media
from app.model.kafe.Price import Price
from app.model.kafe.Pricedetail import Pricedetail
from app.model.kafe.belanja import Belanja
from app.model.kafe.bboreder import Bborder
from app.model.kafe.jnsstock import Jnsstock
from app.model.kafe.member import Member
from app.request import  belanja_item_request, resetbelanjadetail
from app.request import belanjaan_detail_item_request
from app.request.PenamabahanRequest import PenambahanRequest

from app.request.PengambilanUangRequest import PengambilanUangRequest
from app.request.create_order_belanja_db import CreateOrderBelanjaDBRequest
from app.request.create_order_request import CreateOrderRequest
from datetime import datetime 
from fastapi.responses import JSONResponse
from sqlmodel import select
from app.request.penerimaan_belanja_request import InputPenerimaanBelanjaRequest
from app.services import firebase_service
from app.services.notification_ws import broadcast
from app.services.firebase_service import FirebaseService
from app.services.cafe_file_service import CafeFileService
from app.services.media_service import MediaService
router = APIRouter()
def get_latest_id(session: SessionDBKafe):
    query = select(func.max(Bborder.IDOrder))
    latest_id= session.exec(query).first()
    return latest_id if latest_id is not None else 0
def get_by_ids(session: SessionDBKafe, id: int,):
    query = select(Belanja).where(Belanja.ID == id)
    result = session.exec(query).all()
    if not result:
        raise HTTPException(status_code=404, detail="Belanja not found")
    return result

@router.get("/")
def get(session: SessionDBKafe, current_user: dict = Depends(get_current_user)):
    
    query = select(Belanja)
    results = session.exec(query).all()
    query_total = select(func.count(Belanja.ID))
    total = session.exec(query_total).all()
    return {"data": results,
            "paging": {
                
                "total": total
            }}
@router.get("/{id}")
def get_by_id(id:int,session: SessionDBKafe,current_user: dict = Depends(get_current_user)):
    
    query = select(Belanja).where(Belanja.ID == id).where(Belanja.Checked==0)

    result = session.exec(query).all()
    
    if not result:
        return JSONResponse(content={"message": "belanja not found"}, status_code=404)
    else:
        return {"data": result}
    
@router.put("/updatepenambahanuang")
def update_penambahan_uang(
    session: SessionDBKafe,
    request:PenambahanRequest,
    current_user: Member = Depends(get_current_user),
):
    bbroder = session.exec(
        select(Bborder).where(Bborder.IDOrder == request.IDOrder)
    ).first()

    if bbroder is None:
        raise HTTPException(
            status_code=404,
            detail="Data tidak ditemukan."
        )
   
    bbroder.PenambahanUang = request.PenambahanUang

    session.add(bbroder)
    session.commit()
    session.refresh(bbroder)

    return {
        "message": "Penambahan uang berhasil diperbarui",
        "data": bbroder
    }
@router.put("/updatepengambilanuang")
def update_pengambilan_uang(
    session: SessionDBKafe,
    request: PengambilanUangRequest,
    current_user: Member = Depends(get_current_user),
):
    bbroder = session.exec(
        select(Bborder).where(Bborder.IDOrder == request.id)
    ).first()

    if bbroder is None:
        raise HTTPException(
            status_code=404,
            detail="Data tidak ditemukan."
        )
    if bbroder.PengambilanUang not in (None, 0):
        raise HTTPException(
            status_code=400,
            detail="Pengambilan uang sudah diisi dan tidak dapat diubah."
        )
    bbroder.PengambilanUang = request.PengambilanUang

    session.add(bbroder)
    session.commit()
    session.refresh(bbroder)

    return {
        "message": "Pengambilan uang berhasil diperbarui",
        "data": bbroder
    }
@router.post("/create")
def create(
    session: SessionDBKafe,
    order: CreateOrderRequest,
    bgTask: BackgroundTasks,
    current_user: Member = Depends(get_current_user),
):
   

    new_id = get_latest_id(session) + 1
    date = datetime.strptime(order.tgl, "%Y-%m-%d")

    new_order = Bborder(
        IDOrder=new_id,
        Tgl=date,
        Total=0,
        Aktif=True,
        Inputer=current_user.ID,
        Category=order.category,
        Checked=False,
        ID_Check=0,
        Ket=order.ket,
        PengambilanUang=0,
        PenambahanUang=0
    )
    session.add(new_order)

    for item in order.items:
        jenis_db = session.exec(
            select(Jnsstock).where(Jnsstock.Jenis == item.jenis_stock)
        ).first()

        if not jenis_db:
            raise HTTPException(
                status_code=400,
                detail=f"Jenis stock '{item.jenis_stock}' tidak ditemukan"
            )

        order_belanja = Belanja(
            ID=new_id,
            Jenis=item.jenis_stock,
            JmlhOrder=item.qty,
            JmlhPenerima=0,
            ID_Penerima=0,
            Jmlh=0,
            ID_Belanja=0,
            Price=0,
            Unit=jenis_db.Unit,
            Divisi=current_user.Divisi,
            Checked=False,
            ket="",
            ID_UserBelanja=0
        )
        session.add(order_belanja)

    session.commit()
    session.refresh(new_order)

    # token1  = "cW0fJxjrSyWCh0GfyR7bSS:APA91bFee7OaT9QHGJFDNOGh5elQ1N5yjt66krKTgUEWmvHGJ0ECp913gHidoSRpbs1Feu2ej4_sYM4aViYf5pUCPND3E5XMxN_i4wS_WR49M7uNA6AILiI";
     # token3="cPuLbXpaT8OXj6BTU79y70:APA91bGZKSCm-kEGzZXZ4ddDTUgEZR-gsSHEbYDImi2Ot838evPwWElRTNGRdBGShP_7Ea2_Z3T_q5rytK1OchtINDfcTtMgtcyZIT0hGScTKuEMrhcYSdY";
    # FirebaseService.send_notification(token1, "New Order Created", "A new order has been created.") ## delay
    # FirebaseService.send_notification(token2, "New Order Created", "A new order has been created.") ## delay
   
    message = f"{current_user.Nama} membuat order baru."
    bgTask.add_task(on_create_belanja_order, message, new_order)
    return{
        "data":new_order 
    }
def on_create_belanja_order(message: str, new_order: Bborder):
    FirebaseService.send_to_topic("order_belanja_notification", "Order Belanja Baru", message, {
        "type":"order_belanja",
        "id": str(new_order.IDOrder),
    })
@router.post("/create/db")
def createOrderBelanjaDB(
    session: SessionDBKafe,
    order: CreateOrderBelanjaDBRequest,
    current_user: Member = Depends(get_current_user),
):
    if not order.items:
        raise HTTPException(status_code=400, detail="Item tidak boleh kosong")
    # Validasi item duplikat
    seen_items = set()

    for item in order.items:
        key = (
            item.jenis_stock,
            float(item.harga),
            float(item.qty),
            (item.ket or "").strip().lower(),
        )

        if key in seen_items:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Item '{item.jenis_stock}' duplikat. "
                    "Harga, qty, dan keterangan tidak boleh semuanya sama."
                ),
            )

        seen_items.add(key)
    try:
        date = datetime.strptime(order.tgl, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Format tgl harus YYYY-MM-DD")

    new_id = get_latest_id(session) + 1

    new_order = Bborder(
        IDOrder=new_id,
        Tgl=date,
        Total=order.total,
        Aktif=True,
        Inputer=current_user.ID,
        Category="DB",
        Checked=True,
        ID_Check=0,
        Ket=order.ket,
        PengambilanUang=0,
        PenambahanUang=0,
    )
    session.add(new_order)

    try:
        for item in order.items:
            jenis_db = session.exec(
                select(Jnsstock).where(Jnsstock.Jenis == item.jenis_stock)
            ).first()

            if not jenis_db:
                raise HTTPException(
                    status_code=400,
                    detail=f"Jenis stock '{item.jenis_stock}' tidak ditemukan",
                )

            session.add(
                Belanja(
                    ID=new_id,
                    Jenis=item.jenis_stock,
                    JmlhOrder=item.qty,
                    JmlhPenerima=0,
                    ID_Penerima=0,
                    Jmlh=0,
                    ID_Belanja=0,
                    Price=item.harga,
                    Unit=jenis_db.Unit,
                    Divisi=item.divisi,
                    Checked=True,
                    ket=item.ket,
                    ID_UserBelanja=0,
                )
            )

            # ── Pricelist: harga terbaru per jenis ──
            price = session.exec(
                select(Price).where(Price.Jenis == item.jenis_stock)
            ).first()

            changed = False
            if price:
                if float(price.Price or 0) != float(item.harga):
                    price.Price = item.harga
                    session.add(price)
                    changed = True
            else:
                price = Price()
                price.Jenis = item.jenis_stock
                price.Price = item.harga
                session.add(price)
                changed = True
            if changed:
                detail = Pricedetail()
                detail.Tgl = date
                detail.Jenis = item.jenis_stock
                detail.Jmlh = item.harga
                detail.Inputer = current_user.ID
                session.add(detail)

        session.commit()
    except HTTPException:
        session.rollback()
        raise
    except Exception as e:
        session.rollback()
        raise HTTPException(status_code=500, detail=f"Gagal menyimpan order: {e}")

    session.refresh(new_order)
    return {"data": new_order}


# Pakai query param (bukan path param) supaya tidak bentrok urutan route.
@router.get("/price")
def getLastPrice(
    session: SessionDBKafe,
    jenis: str,
    current_user: Member = Depends(get_current_user),
):
    price = session.exec(select(Price).where(Price.Jenis == jenis)).first()
    return {"jenis": jenis, "price": float(price.Price) if price and price.Price else 0}

@router.put("/")
def update_belanja(
     request: belanja_item_request.BelanjaItemRequest, session: SessionDBKafe,current_user: dict = Depends(get_current_user)
):

    # cari data
    data = session.exec(
        select(Belanja)        
        .join(Bborder, Belanja.ID == Bborder.IDOrder) 
        .where(Belanja.ID == request.id, Belanja.Jenis == request.jenis_stock)  
        .where(Belanja.JmlhPenerima == 0)
        .where(Bborder.Inputer == current_user.ID)
    ).first()
    print(data)

    # cek ada atau tidak
    if data is None:
        raise HTTPException(
            status_code=404,
            detail="Data tidak ditemukan"
        )

    # update field
    data.Jmlh = request.qty

    # simpan
    session.add(data)
    session.commit()
    session.refresh(data)

    return {
        "message": "Berhasil update",
        "data": data
    }

@router.get("/{id}/jenis")
def get_by_jenis(id: int,  session: SessionDBKafe):
    query = select(Belanja).where(Belanja.ID == id).where(Belanja.JmlhPenerima == 0)
    results = session.exec(query).all()
    result_mapped = []
    for result in results:
        result_mapped.append(result.Jenis)
    query_jenis = select(Jnsstock).where(Jnsstock.Jenis.in_(result_mapped))
    result_jenis = session.exec(query_jenis).all()
    return {"data": result_jenis}


def get_media_service(session: SessionDBKafe) -> MediaService:
    return MediaService(session=session)

from fastapi import Depends, HTTPException, UploadFile, File

@router.put("/penerimaan/")
async def penerimaan_belanja(
    session: SessionDBKafe,
    penerimaan: InputPenerimaanBelanjaRequest = Depends(
        InputPenerimaanBelanjaRequest.as_form
    ),
    current_user: Member = Depends(get_current_user),
    files: list[UploadFile] = File(...),
    mediaService: MediaService = Depends(get_media_service) 
):
   
    input_Belanja = (
        session.query(Belanja)
        .filter(
            Belanja.ID == penerimaan.id,
            Belanja.Jenis == penerimaan.Jenis
        )
        .first()
    )

    if input_Belanja is None:
        return {
            "message": "Data tidak ditemukan"
        }
    if input_Belanja.JmlhPenerima != 0 or input_Belanja.ID_Penerima != 0:
        return {
            "message": "Data sudah terisi"
        }
    
    input_Belanja.JmlhPenerima = penerimaan.JmlhPenerima
    input_Belanja.ID_Penerima=current_user.ID

    # optional
    
    if(len(files) > 1):
        return{
            "message":"tidak boleh lebih dari 1"
        }
    uploaded_files = await CafeFileService.massUpload(files)


    # simpan perubahan
    session.commit()
    session.refresh(input_Belanja)
    print(f"Input Orderstock ID after commit: {input_Belanja.ID_Belanja}")

    mediaService.createMany(uploaded_files,Belanja.subject_type(), input_Belanja.ID_Belanja)
    await broadcast({"event": "reception_updated"})

    return {
        "message": "Data berhasil diupdate",
        "data": 
            input_Belanja
        }
@router.put("/reset-penerimaan-item/{id}")
def reset_penerimaan_item(
    id: int,
    session: SessionDBKafe,
    current_user: Member = Depends(get_current_user)
):
    belanja = session.exec(
        select(Belanja).where(Belanja.ID_Belanja == id)
    ).first()

    if belanja is None:
        raise HTTPException(
            status_code=404,
            detail="Data tidak ditemukan."
        )

    medias = session.exec(
        select(Media).where(
            Media.SubjectId == id,
            Media.SubjectType == Belanja.subject_type()
        )
    ).all()

    for media in medias:
        session.delete(media)

    belanja.JmlhPenerima = 0
    belanja.ID_Penerima = 0

    session.add(belanja)

    session.commit()
    session.refresh(belanja)

    return {
        "message": "Item penerimaan berhasil direset"
    }
@router.delete("/{id}/{jenis}")
def delete(
    id: int,
    jenis: str,
    session: SessionDBKafe,
    current_user: Member = Depends(get_current_user)
):
    query = (
        select(Belanja)
        .join(Bborder, Belanja.ID == Bborder.IDOrder) 
        .where(Belanja.ID == id)
        .where(Belanja.Jenis == jenis)
        .where(Belanja.JmlhPenerima == 0)
        .where(Bborder.Inputer == current_user.ID)
    )

    result = session.exec(query).first()

    if not result:
        raise HTTPException(
            status_code=403,
            detail="Hanya pembuat order yang dapat menghapus data."
        )

    session.delete(result)
    session.commit()

    return {"message": "Belanja deleted successfully"}

@router.put("/belanjaandetail/")
def belanjaandetail(
    request: belanjaan_detail_item_request.BelanjaanDetailItemRequest,
    session: SessionDBKafe,
    current_user: Member = Depends(get_current_user)
):

    # Cari data Belanja
    data = session.exec(
        select(Belanja).where(
            Belanja.ID == request.id,
            Belanja.Jenis == request.jenis
        )
    ).first()

    if data is None:
        raise HTTPException(
            status_code=404,
            detail="Data tidak ditemukan"
        )
    data.Price = request.harga
    data.Jmlh = request.qty
    data.ket = request.ket
    data.ID_UserBelanja = current_user.ID

    
    session.add(data)
    priceDetail = Pricedetail()
    priceDetail.Tgl=request.tgl
    priceDetail.Jenis= request.jenis
    priceDetail.Jmlh=request.harga
    priceDetail.Inputer=current_user.ID
    session.add(priceDetail)
    price = session.exec(
        select(Price).where(Price.Jenis == request.jenis)
    ).first()

    if price:
        price.Price = request.harga
    else:
        price = Price()
        price.Jenis = request.jenis
        price.Price = request.harga
        session.add(price)
    session.commit()
    session.refresh(data)
    

    return {
        "message": "Berhasil update",
        "data": data,
    }
@router.put("/resetbelanjaandetail")
def reset_belanjaandetail(
    request: resetbelanjadetail.ResetBelanjaDetailRequest, session: SessionDBKafe,current_user: dict = Depends(get_current_user)
):

    # cari data
    data = session.exec(
        select(Belanja).where(Belanja.ID == request.id, Belanja.Jenis == request.jenis)
    ).first()
    print(data)

    # cek ada atau tidak
    if data is None:
        raise HTTPException(
            status_code=404,
            detail="Data tidak ditemukan"
        )

    data.Price = 0
    data.Jmlh = 0
    data.ket = ""

    session.add(data)
    session.commit()
    session.refresh(data)

    return {
        "message": "Berhasil reset",
        "data": data
    }


@router.get("/belanjaandetail/{id}")
def get_belanjaandetail_by_id(id: int,  session: SessionDBKafe,current_user: dict = Depends(get_current_user)):
    query = select(Belanja).where(Belanja.ID == id, Belanja.Jmlh != 0, Belanja.Price != 0)
    result = session.exec(query).all()
    if not result:
        return JSONResponse(content={"message": "belanja not found"}, status_code=404)
    else:
        return {"data": result}
@router.get("/penerimaan/{id}")
def get_penerimaan_by_id(id: int,  session: SessionDBKafe,current_user: dict = Depends(get_current_user)):
    query = select(Belanja).where(Belanja.ID == id, Belanja.JmlhPenerima != 0)
    result = session.exec(query).all()
    if not result:
        return JSONResponse(content={"message": "belanja not found"}, status_code=404)
    else:
        return {"data": result}
@router.get("/{id}/jenis/byjumlah")
def get_by_jenis_jumlah(id: int,  session: SessionDBKafe,current_user: dict = Depends(get_current_user)):
    query = select(Belanja).where(Belanja.ID == id).where(Belanja.Jmlh == 0).where(Belanja.Jmlh==0.0)
    results = session.exec(query).all()
    result_mapped = []
    for result in results:
        result_mapped.append(result.Jenis)
    query_jenis = select(Jnsstock).where(Jnsstock.Jenis.in_(result_mapped))
    result_jenis = session.exec(query_jenis).all()
    return {"data": result_jenis}
