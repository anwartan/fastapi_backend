"""Read-only monitoring pengingat vaksin Farm.

Jadwal dibaca langsung dari seluruh kolom tabel standard_vaksin menggunakan
SQLAlchemy Core agar tidak terduplikasi oleh ORM identity map dan agar kolom
tambahan di tabel ikut terbaca. Endpoint ini tidak mengubah tabel vaksin
maupun tabel standar.
"""
from collections import defaultdict

from fastapi import APIRouter, Depends
from sqlalchemy import MetaData, Table, select as sa_select
from sqlmodel import select

from app.auth import get_current_user_farm
from app.database import SessionDB1
from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.datakandang import Datakandang

router = APIRouter()


def _id(value):
    if value is None:
        return ""
    raw = str(value).strip()
    return raw[:-2] if raw.endswith(".0") else raw


def _date_value(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def _read_standard_vaksin(session) -> list[dict]:
    """Baca semua baris dan kolom standard_vaksin tanpa ORM identity map."""
    tabel = Table("standard_vaksin", MetaData(), autoload_with=session.connection())
    urut = list(tabel.primary_key.columns) or list(tabel.columns)[:1]
    rows = session.execute(sa_select(tabel).order_by(*urut)).mappings().all()

    standar = []
    for row in rows:
        lower_map = {k.lower(): v for k, v in row.items()}
        nomor = lower_map.get("nomor")
        vaksin = lower_map.get("vaksin")
        entry = {
            "nomor": _date_value(nomor) if nomor is not None else None,
            "vaksin": "" if vaksin is None else str(vaksin).strip(),
        }
        for key, value in row.items():
            key_lower = key.lower()
            if key_lower in ("nomor", "vaksin"):
                continue
            if value is not None and str(value).strip() != "":
                entry[key_lower] = _date_value(value)

        if entry["vaksin"] or any(k not in ("nomor", "vaksin") for k in entry):
            standar.append(entry)

    return standar


@router.get("/monitoring")
def get_vaccination_monitoring(
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    """Kirim kandang, tanggal masuk kelompok, riwayat vaksin dan standar."""
    ayam_rows = session.exec(select(Ayam)).all()
    mini_rows = session.exec(select(Ayammini)).all()
    batch_rows = session.exec(select(Mskanakayam)).all()
    master_rows = session.exec(select(Datakandang)).all()

    # Gunakan SQLAlchemy Core mappings agar baris dengan composite PK sama/NULL
    # tidak tertimpa oleh ORM identity map.
    vaccine_rows = session.execute(sa_select(Ayamvaksin.__table__)).mappings().all()
    standard_list = _read_standard_vaksin(session)

    mini_by_id = {_id(row.ID): row for row in mini_rows if _id(row.ID)}
    batch_by_id = {_id(row.ID): row for row in batch_rows if _id(row.ID)}
    bird_by_id = {_id(row.ID): row for row in ayam_rows if _id(row.ID)}

    houses_by_mini = defaultdict(set)
    houses_by_batch = defaultdict(set)
    pens = {}

    def ensure_pen(name):
        name = str(name or "").strip()
        if not name:
            return None
        key = name.casefold()
        if key not in pens:
            pens[key] = {
                "kandang": name,
                "kelompok": [],
                "riwayat_vaksin": [],
            }
        return pens[key]

    # Semua kandang dari master dan daftar ayam.
    for master in master_rows:
        ensure_pen(master.Kandang)
    for bird in ayam_rows:
        pen = ensure_pen(bird.Kandang)
        if pen is None:
            continue
        mini_id = _id(bird.ID_Mini)
        mini = mini_by_id.get(mini_id)
        batch_id = _id(mini.ID_kcl) if mini else ""
        batch = batch_by_id.get(batch_id)
        entry_date = _date_value(batch.TglMsk) if batch else None

        if mini_id:
            houses_by_mini[mini_id].add(pen["kandang"])
        if batch_id:
            houses_by_batch[batch_id].add(pen["kandang"])

        marker = (mini_id, batch_id, str(entry_date or ""))
        if not any(g["_marker"] == marker for g in pen["kelompok"]):
            pen["kelompok"].append({
                "_marker": marker,
                "tgl_masuk": entry_date,
            })

    # Map all three vaccine ID paths to a unique house.
    for vaccine in vaccine_rows:
        direct = bird_by_id.get(_id(vaccine.get("ID_Bsr")))
        candidates = set()
        if direct and direct.Kandang:
            # ID_Bsr is the direct, strongest relationship.
            candidates = {str(direct.Kandang).strip()}
        else:
            mini_id = _id(vaccine.get("ID_Mini"))
            batch_id = _id(vaccine.get("ID_Kcl"))
            if mini_id:
                candidates.update(houses_by_mini.get(mini_id, set()))
            if batch_id:
                candidates.update(houses_by_batch.get(batch_id, set()))

        if len(candidates) != 1:
            continue
        pen = ensure_pen(next(iter(candidates)))
        if pen is None:
            continue
        pen["riwayat_vaksin"].append({
            "tanggal": _date_value(vaccine.get("Tgl")) or "",
            "vaksin": vaccine.get("Vaksin") or "",
            "per_vaksin": vaccine.get("PerVaksin") or "",
        })

    result = []
    for pen in pens.values():
        # Internal dedupe marker is not part of the API response.
        groups = []
        seen = set()
        for group in pen["kelompok"]:
            marker = group.pop("_marker", None)
            if marker in seen:
                continue
            seen.add(marker)
            groups.append(group)
        pen["kelompok"] = groups
        pen["riwayat_vaksin"].sort(
            key=lambda item: str(item.get("tanggal") or ""),
            reverse=True,
        )
        result.append(pen)

    result.sort(key=lambda item: item["kandang"].casefold())
    return {
        "data": result,
        "standar_vaksin": standard_list,
    }