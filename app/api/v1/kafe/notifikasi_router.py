
from fastapi import (
    APIRouter,
    Depends,
    WebSocket,
    WebSocketDisconnect,
)
from sqlmodel import select
from sqlalchemy import func, case, or_

from app.auth import get_current_user
from app.database import SessionDBKafe, SessionDBKafeLogin
from app.model.kafe.member import Member
from app.request.notifikasiRequest import NotifikasiRequuest

from app.model.kafe.bboreder import Bborder
from app.model.kafe.belanja import Belanja
from app.model.kafe.orderstock import Orderstock

from app.services.notification_ws import (
    connect,
    disconnect,
)

router = APIRouter()


# ============================================================
# UPDATE TOKEN NOTIFIKASI
# ============================================================

@router.post("/")
def notification(
    session: SessionDBKafeLogin,
    req: NotifikasiRequuest,
    current_user: Member = Depends(get_current_user),
):
    current_user.TokenNotifikasi = req.token_notifikasi

    session.add(current_user)
    session.commit()
    session.refresh(current_user)

    return {"message": "Berhasil update"}


# ============================================================
# WEBSOCKET REALTIME
# ============================================================

@router.websocket("/ws")
async def notification_ws(websocket: WebSocket):
    await connect(websocket)

    try:
        while True:
            await websocket.receive_text()

    except WebSocketDisconnect:
        await disconnect(websocket)

    except Exception:
        await disconnect(websocket)


# ============================================================
# HELPER
# ============================================================

def _is_zero_or_none(value):
    try:
        return value is None or float(value) == 0
    except (TypeError, ValueError):
        return True


def _date_to_string(value):
    if value is None:
        return None

    if hasattr(value, "isoformat"):
        return value.isoformat()

    return str(value)


def _is_checked(header):
    return bool(getattr(header, "Checked", False))


# ============================================================
# NOTIFIKASI PENERIMAAN
# ============================================================

def _pending_orders_query(parent_model, parent_order_id, received_qty, receiver_id, divisi_user, is_admin):
    received_flag = case(
        (
            or_(
                func.coalesce(received_qty, 0) != 0,
                func.coalesce(receiver_id, 0) != 0,
            ),
            1,
        ),
        else_=0,
    )

    aggregate = (
        select(
            parent_order_id.label("id_order"),
            func.max(parent_model.Divisi).label("divisi"),
            func.count(parent_order_id).label("total_items"),
            func.sum(received_flag).label("received_items"),
        )
    )

    if not is_admin:
        aggregate = aggregate.where(parent_model.Divisi == divisi_user)

    aggregate = (
        aggregate
        .group_by(parent_order_id)
        .having(func.sum(received_flag) == 0)
        .subquery()
    )

    return (
        select(
            Bborder,
            aggregate.c.divisi,
            aggregate.c.total_items,
        )
        .join(aggregate, aggregate.c.id_order == Bborder.IDOrder)
        .where(Bborder.Checked == 0)
        .order_by(Bborder.Tgl.desc(), Bborder.IDOrder.desc())
    )


@router.get("/penerimaan")
def get_notifikasi_penerimaan(
    session: SessionDBKafe,
    current_user: Member = Depends(get_current_user),
):
    divisi_user = str(current_user.Divisi or "").strip()
    is_admin = (
        divisi_user.lower() == "admin"
        or str(current_user.Status or "").strip().lower() == "spv"
    )

    # Hanya ambil order yang belum menerima satu item pun.
    # Agregasi dikerjakan di database agar tidak memuat seluruh detail ke Python.
    belanja_rows = session.exec(
        _pending_orders_query(
            Belanja,
            Belanja.ID,
            Belanja.JmlhPenerima,
            Belanja.ID_Penerima,
            divisi_user,
            is_admin,
        )
    ).all()

    stock_rows = session.exec(
        _pending_orders_query(
            Orderstock,
            Orderstock.IDOrder,
            Orderstock.JmlhInp,
            Orderstock.ID_Penerimaan,
            divisi_user,
            is_admin,
        )
    ).all()

    result = []

    for item, divisi, total_items in belanja_rows:
        result.append({
            "type": "order_belanja",
            "IDOrder": item.IDOrder,
            "Tgl": _date_to_string(item.Tgl),
            "Divisi": divisi,
            "Ket": item.Ket,
            "PendingItems": int(total_items or 0),
            "TotalItems": int(total_items or 0),
        })

    for item, divisi, total_items in stock_rows:
        result.append({
            "type": "order_stock",
            "IDOrder": item.IDOrder,
            "Tgl": _date_to_string(item.Tgl),
            "Divisi": divisi,
            "Ket": item.Ket,
            "PendingItems": int(total_items or 0),
            "TotalItems": int(total_items or 0),
        })

    result.sort(
        key=lambda x: (
            x["Tgl"] or "",
            x["IDOrder"] or 0,
        ),
        reverse=True,
    )

    return {"data": result, "total": len(result)}
