from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any
from types import SimpleNamespace

from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.ayamklr import Ayamklr
from app.model.farm.ayammkn import Ayammkn
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.datakandang import Datakandang
from app.model.farm.harga import Harga
from app.model.farm.inpayammini import InpAyammini
from app.model.farm.inputhariananakayam import InpHarAnakAyam
from app.model.farm.ketayammkn import KetAyamMkn
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.perubahandataayam import PerubahanDataAyam
from app.model.farm.standart import Standart
from app.model.farm.telurpro import Telurpro

CONTEXT_DAYS = 14
MAX_ROWS = 5000

ISA_BROWN_FEED_BENCHMARK = [
    {"week": 1, "day1": 0, "day2": 7, "min_g": 9, "max_g": 11},
    {"week": 2, "day1": 8, "day2": 14, "min_g": 17, "max_g": 19},
    {"week": 3, "day1": 15, "day2": 21, "min_g": 24, "max_g": 26},
    {"week": 4, "day1": 22, "day2": 28, "min_g": 30, "max_g": 32},
    {"week": 5, "day1": 29, "day2": 35, "min_g": 36, "max_g": 38},
    {"week": 6, "day1": 36, "day2": 42, "min_g": 41, "max_g": 43},
    {"week": 7, "day1": 43, "day2": 49, "min_g": 46, "max_g": 48},
    {"week": 8, "day1": 50, "day2": 56, "min_g": 50, "max_g": 52},
    {"week": 9, "day1": 57, "day2": 63, "min_g": 53, "max_g": 55},
    {"week": 10, "day1": 64, "day2": 70, "min_g": 57, "max_g": 59},
    {"week": 11, "day1": 71, "day2": 77, "min_g": 60, "max_g": 62},
    {"week": 12, "day1": 78, "day2": 84, "min_g": 63, "max_g": 65},
    {"week": 13, "day1": 85, "day2": 91, "min_g": 66, "max_g": 68},
    {"week": 14, "day1": 92, "day2": 98, "min_g": 69, "max_g": 71},
    {"week": 15, "day1": 99, "day2": 105, "min_g": 73, "max_g": 75},
    {"week": 16, "day1": 106, "day2": 112, "min_g": 78, "max_g": 80},
    {"week": 17, "day1": 113, "day2": 119, "min_g": 84, "max_g": 86},
    {"week": 18, "day1": 120, "day2": 126, "min_g": 93, "max_g": 95},
]
ISA_BROWN_SOURCE = {
    "title": "ISA Product Guide - alternative housing, Rearing table",
    "url": "[https://www.congopoultry.com/web/content/3506?download=true&unique=092e592eb814d3dd9d08fc36ae97490b95eee69a](https://www.congopoultry.com/web/content/3506?download=true&unique=092e592eb814d3dd9d08fc36ae97490b95eee69a)",
    "source_type": "external_product_guide",
    "note": "Panduan pembanding, bukan jaminan performa. Berlaku untuk fase rearing 0-126 hari pada panduan tersebut.",
}


def _json_value(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _row_dict(row: Any, fields: tuple[str, ...] | list[str]) -> dict[str, Any]:
    return {field: _json_value(getattr(row, field, None)) for field in fields}


def _safe_query(session: Session, label: str, statement: Any) -> tuple[list[Any], dict[str, Any]]:
    for attempt in range(2):
        try:
            rows = [SimpleNamespace(**dict(row)) for row in session.execute(statement).mappings().all()]
            return rows, {"status": "ok", "rows": len(rows), "attempts": attempt + 1}
        except OperationalError as exc:
            session.rollback()
            orig = getattr(exc, "orig", None)
            code = orig.args[0] if getattr(orig, "args", None) else None
            if attempt == 0 and (getattr(exc, "connection_invalidated", False) or code in {2006, 2013, 2055, 1927}):
                continue
            return [], {"status": "error", "rows": 0, "source": label, "error_type": type(exc).__name__, "message": str(exc)[:300]}
        except Exception as exc:
            session.rollback()
            return [], {"status": "error", "rows": 0, "source": label, "error_type": type(exc).__name__, "message": str(exc)[:300]}
    return [], {"status": "error", "rows": 0, "source": label}


def _normal(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _is_comparison_question(question: str) -> bool:
    q = _normal(question)
    return any(k in q for k in (
        "bandingkan", "perbandingan", "seumuran", "vs", "versus",
        "sama umur", "dibanding", "beda kandang", "semua kandang",
    ))


def _to_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    if raw.isdigit() and len(raw) == 8:
        try:
            return datetime.strptime(raw, "%Y%m%d").date()
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw[:19], fmt).date()
        except ValueError:
            pass
    return None


def _in_period(value: Any, start: date, end: date) -> bool:
    parsed = _to_date(value)
    return parsed is not None and start <= parsed <= end


def _limit_per_house(rows: list[dict[str, Any]], per_house: int = 3) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    result: list[dict[str, Any]] = []
    for row in rows:
        k = _normal(row.get("Kandang") or row.get("ID_ayam") or row.get("ID") or "")
        c = counts.get(k, 0)
        if c < per_house:
            result.append(row)
            counts[k] = c + 1
    return result


def _house_directory(session: Session) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ayam, st_ayam = _safe_query(session, "ayam", select(Ayam.__table__).order_by(Ayam.Indexing.asc()).limit(5000))
    capacities, st_capacity = _safe_query(session, "datakandang", select(Datakandang.__table__).limit(2000))
    cap = {_normal(x.Kandang): x.kapasitas for x in capacities if x.Kandang}
    houses: dict[str, dict[str, Any]] = {}
    for row in ayam:
        name = str(row.Kandang or "").strip()
        if not name:
            continue
        key = _normal(name)
        houses.setdefault(key, {
            "kandang": name,
            "indexing": row.Indexing,
            "jenis_ayam": row.Jenisayam,
            "kapasitas": cap.get(key),
        })
    return sorted(houses.values(), key=lambda x: (x["indexing"] if isinstance(x["indexing"], int) else 10**9, _normal(x["kandang"]))), {"ayam": st_ayam, "datakandang": st_capacity}


def _find_house(question: str, houses: list[dict[str, Any]]) -> dict[str, Any] | None:
    q = _normal(question)
    matches = []
    for item in houses:
        name = _normal(item["kandang"])
        aliases = [name, name.removeprefix("kandang ")]
        if any(a and re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", q) for a in aliases):
            matches.append(item)
    return max(matches, key=lambda x: len(_normal(x["kandang"]))) if matches else None


def _latest_by_id(rows: list[Any], id_field: str, date_field: str) -> dict[str, Any]:
    latest: dict[str, tuple[date, Any]] = {}
    for row in rows:
        key = getattr(row, id_field, None)
        dt = _to_date(getattr(row, date_field, None))
        if key is None or dt is None:
            continue
        old = latest.get(str(key))
        if old is None or dt > old[0]:
            latest[str(key)] = (dt, row)
    return {k: row for k, (_, row) in latest.items()}


def _build_today_vs_yesterday_summary(
    data: dict[str, list[Any]],
    today: date,
) -> dict[str, Any]:
    """Ringkas perbandingan Hari Ini vs Kemarin untuk semua kategori (aman untuk int & NULL)."""
    yesterday = today - timedelta(days=1)

    def _by_day(rows: list[Any], date_field: str, value_fn) -> dict[date, list[Any]]:
        out: dict[date, list[Any]] = {}
        for r in rows:
            dt = _to_date(getattr(r, date_field, None))
            if dt in (today, yesterday):
                out.setdefault(dt, []).append(value_fn(r))
        return out

    klr = _by_day(
        data.get("ayamklr", []),
        "Tgl",
        lambda r: {
            "mati": float(getattr(r, "mati", 0) or 0),
            "sakit": float(getattr(r, "sakit", 0) or 0),
            "jual": float(getattr(r, "jual", 0) or 0),
        },
    )
    telur = _by_day(
        data.get("telurpro", []),
        "Tgl",
        lambda r: float(getattr(r, "Jmlh", 0) or 0),
    )
    pakan = _by_day(
        data.get("ayammkn", []),
        "Tgl",
        lambda r: float(getattr(r, "Jmlh", 0) or 0) + float(getattr(r, "Jmlh1", 0) or 0),
    )
    # Jenis di KetAyamMkn bertipe int (termasuk 0), jangan pakai `or ""`
    jenis_pakan = _by_day(
        data.get("ketayammkn", []),
        "Tgl",
        lambda r: str(getattr(r, "Jenis")).strip() if getattr(r, "Jenis", None) is not None else "",
    )
    vaksin = _by_day(
        data.get("ayamvaksin", []),
        "Tgl",
        lambda r: {
            "vaksin": str(getattr(r, "Vaksin", "") or "").strip(),
            "obat": str(getattr(r, "Obat", "") or "").strip(),
            "ket": str(getattr(r, "KetUmum", "") or "").strip(),
        },
    )

    all_vaksin_14d = [
        {
            "tanggal": _to_date(getattr(r, "Tgl", None)).isoformat(),
            "vaksin": str(getattr(r, "Vaksin", "") or "").strip(),
            "obat": str(getattr(r, "Obat", "") or "").strip(),
            "ket": str(getattr(r, "KetUmum", "") or "").strip(),
        }
        for r in data.get("ayamvaksin", [])
        if _to_date(getattr(r, "Tgl", None)) is not None
        and (
            str(getattr(r, "Vaksin", "") or "").strip()
            or str(getattr(r, "Obat", "") or "").strip()
            or str(getattr(r, "KetUmum", "") or "").strip()
        )
    ]
    all_vaksin_14d.sort(key=lambda x: x["tanggal"], reverse=True)

    def _sum_num(day_key: date, bucket: dict[date, list[float]]) -> float | None:
        return round(sum(bucket[day_key]), 2) if day_key in bucket else None

    return {
        "tanggal_hari_ini": today.isoformat(),
        "tanggal_kemarin": yesterday.isoformat(),
        "kematian_sakit_jual": {
            "hari_ini": {
                "mati": sum(x["mati"] for x in klr.get(today, [])) if today in klr else None,
                "sakit": sum(x["sakit"] for x in klr.get(today, [])) if today in klr else None,
                "jual": sum(x["jual"] for x in klr.get(today, [])) if today in klr else None,
            },
            "kemarin": {
                "mati": sum(x["mati"] for x in klr.get(yesterday, [])) if yesterday in klr else None,
                "sakit": sum(x["sakit"] for x in klr.get(yesterday, [])) if yesterday in klr else None,
                "jual": sum(x["jual"] for x in klr.get(yesterday, [])) if yesterday in klr else None,
            },
        },
        "produksi_telur_butir": {
            "hari_ini": _sum_num(today, telur),
            "kemarin": _sum_num(yesterday, telur),
        },
        "pakan_ayam_dewasa_kg": {
            "hari_ini": _sum_num(today, pakan),
            "kemarin": _sum_num(yesterday, pakan),
        },
        "jenis_pakan": {
            "hari_ini": sorted({x for x in jenis_pakan.get(today, []) if x != ""}) if today in jenis_pakan else None,
            "kemarin": sorted({x for x in jenis_pakan.get(yesterday, []) if x != ""}) if yesterday in jenis_pakan else None,
        },
        "vaksin_dan_obat": {
            "hari_ini": vaksin.get(today, None),
            "kemarin": vaksin.get(yesterday, None),
            "terakhir_dalam_14_hari": all_vaksin_14d[0] if all_vaksin_14d else None,
        },
        "catatan": "Nilai null berarti TIDAK ADA CATATAN pada tanggal tersebut (jangan dianggap 0).",
    }


def _build_14day_trend_summary(
    data: dict[str, list[Any]],
    start: date,
    end: date,
) -> list[dict[str, Any]]:
    """Ringkasan harian 14 hari penuh agar AI tidak salah baca rentang tanggal."""
    daily: dict[date, dict[str, float]] = defaultdict(
        lambda: {"telur_butir": 0.0, "mati": 0.0, "sakit": 0.0, "pakan_kg": 0.0}
    )
    for r in data.get("telurpro", []):
        dt = _to_date(getattr(r, "Tgl", None))
        if dt and start <= dt <= end:
            daily[dt]["telur_butir"] += float(getattr(r, "Jmlh", 0) or 0)
    for r in data.get("ayamklr", []):
        dt = _to_date(getattr(r, "Tgl", None))
        if dt and start <= dt <= end:
            daily[dt]["mati"] += float(getattr(r, "mati", 0) or 0)
            daily[dt]["sakit"] += float(getattr(r, "sakit", 0) or 0)
    for r in data.get("ayammkn", []):
        dt = _to_date(getattr(r, "Tgl", None))
        if dt and start <= dt <= end:
            daily[dt]["pakan_kg"] += float(getattr(r, "Jmlh", 0) or 0) + float(getattr(r, "Jmlh1", 0) or 0)

    out = []
    for dt in sorted(daily.keys()):
        d = daily[dt]
        out.append({
            "tanggal": dt.isoformat(),
            "telur_butir": round(d["telur_butir"], 2),
            "mati": int(d["mati"]),
            "sakit": int(d["sakit"]),
            "pakan_kg": round(d["pakan_kg"], 2),
        })
    return out


def _build_dataset(
    session: Session,
    start: date,
    end: date,
    domains: set[str],
) -> tuple[dict[str, list[Any]], dict[str, Any]]:
    data: dict[str, list[Any]] = {
        name: [] for name in (
            "ayam", "ayammini", "mskanakayam",
            "ayamklr", "ayamvaksin", "telurpro",
            "perubahandataayam", "inpayamini",
            "inpharanakayam", "ketayammkn", "ayammkn",
            "standard", "harga", "datakandang",
        )
    }
    status: dict[str, Any] = {}

    specs = [
        ("ayam", select(Ayam.__table__).limit(1000)),
        ("ayammini", select(Ayammini.__table__).limit(1000)),
        ("mskanakayam", select(Mskanakayam.__table__).limit(1000)),
    ]

    if "ayam" in domains:
        specs += [
            ("ayamklr", select(Ayamklr.__table__).order_by(Ayamklr.Tgl.desc()).limit(1000)),
            ("ayamvaksin", select(Ayamvaksin.__table__).order_by(Ayamvaksin.Tgl.desc()).limit(1000)),
            ("perubahandataayam", select(PerubahanDataAyam.__table__).order_by(PerubahanDataAyam.Tgl.desc()).limit(1000)),
        ]

    if "telur" in domains:
        specs += [
            ("telurpro", select(Telurpro.__table__).order_by(Telurpro.Tgl.desc()).limit(1000)),
        ]

    if "pakan" in domains:
        specs += [
            ("inpayamini", select(InpAyammini.__table__).order_by(InpAyammini.Tgl.desc()).limit(1000)),
            ("inpharanakayam", select(InpHarAnakAyam.__table__).order_by(InpHarAnakAyam.Tgl.desc()).limit(1000)),
            ("ketayammkn", select(KetAyamMkn.__table__).order_by(KetAyamMkn.Tgl.desc()).limit(1000)),
            ("ayammkn", select(Ayammkn.__table__).order_by(Ayammkn.Tgl.desc()).limit(1000)),
        ]

    if "referensi" in domains:
        specs += [
            ("harga", select(Harga.__table__).order_by(Harga.Tgl.desc()).limit(200)),
            ("datakandang", select(Datakandang.__table__).limit(200)),
        ]

    if "pakan" in domains or "referensi" in domains:
        specs += [
            ("standard", select(Standart.__table__).order_by(Standart.Day1.asc()).limit(200)),
        ]

    for name, statement in specs:
        rows, state = _safe_query(session, name, statement)
        if state.get("status") == "ok":
            if name in {
                "ayamklr", "ayamvaksin", "telurpro",
                "inpayamini", "inpharanakayam",
                "ketayammkn", "ayammkn",
            }:
                rows = [row for row in rows if _in_period(row.Tgl, start, end)]

        data[name] = rows
        state["rows_in_period"] = len(rows)
        status[name] = state

    return data, status


def _compose_context(
    data: dict[str, list[Any]],
    houses: list[dict[str, Any]],
    selected: dict[str, Any] | None,
    start: date,
    end: date,
    *,
    is_comparison: bool = False,
) -> dict[str, Any]:
    ayam_by_id = {int(x.ID): x for x in data["ayam"] if x.ID is not None}
    mini_by_id = {int(x.ID): x for x in data["ayammini"] if x.ID is not None}
    batch_by_id = {int(x.ID): x for x in data["mskanakayam"] if x.ID is not None}

    # Jika pertanyaan adalah perbandingan (mis. "bandingkan kandang 9c dengan kandang seumurannya"),
    # jangan kunci data hanya ke satu kandang!
    house_key = _normal(selected["kandang"]) if (selected and not is_comparison) else None
    selected_ayam = [x for x in data["ayam"] if not house_key or _normal(x.Kandang) == house_key]
    ayam_ids = {int(x.ID) for x in selected_ayam if x.ID is not None}
    mini_ids = {int(x.ID_Mini) for x in selected_ayam if x.ID_Mini is not None}
    mini_rows = [x for x in data["ayammini"] if int(x.ID or -1) in mini_ids]
    batch_ids = {int(x.ID_kcl) for x in mini_rows if x.ID_kcl is not None}
    batch_rows = [x for x in data["mskanakayam"] if int(x.ID or -1) in batch_ids]

    def in_scope_ayam(row: Any) -> bool:
        return getattr(row, "ID", None) in ayam_ids

    bird_exit = [x for x in data["ayamklr"] if in_scope_ayam(x)]
    changes = [x for x in data["perubahandataayam"] if in_scope_ayam(x)]
    eggs = [x for x in data["telurpro"] if in_scope_ayam(x)]
    vaccines = [x for x in data["ayamvaksin"] if (
        x.ID_Bsr in ayam_ids or x.ID_Mini in mini_ids or x.ID_Kcl in batch_ids
    )]
    feed_mini = [x for x in data["inpayamini"] if x.ID in mini_ids]
    feed_chick = [x for x in data["inpharanakayam"] if x.ID in batch_ids]
    food_notes = [x for x in data["ketayammkn"] if x.ID_ayam in ayam_ids]
    adult_feed = [x for x in data["ayammkn"] if str(x.ID).strip() in {str(v) for v in ayam_ids}]

    latest_change = _latest_by_id(changes, "ID", "Tgl")
    population = 0.0
    population_date = None
    total_exit_after_change = 0.0

    for ayam_id_str, change_row in latest_change.items():
        base_pop = float(change_row.JmlhSkrg or 0)
        change_dt = _to_date(change_row.Tgl)

        exits_after = 0.0
        for ext in bird_exit:
            if str(getattr(ext, "ID", "")) != ayam_id_str:
                continue
            ext_dt = _to_date(getattr(ext, "Tgl", None))
            if ext_dt and change_dt and change_dt < ext_dt <= end:
                exits_after += (
                    float(getattr(ext, "mati", 0) or 0)
                    + float(getattr(ext, "sakit", 0) or 0)
                    + float(getattr(ext, "jual", 0) or 0)
                )

        population += max(0.0, base_pop - exits_after)
        total_exit_after_change += exits_after
        if change_dt and (population_date is None or change_dt > population_date):
            population_date = change_dt

    food_standard_rows = sorted(
        data["standard"],
        key=lambda x: (int(x.Day1 or 0), int(x.Day2 or 0)),
    )

    egg_rows = []
    for egg in eggs:
        ayam = ayam_by_id.get(int(egg.ID))
        mini = mini_by_id.get(int(ayam.ID_Mini)) if ayam and ayam.ID_Mini is not None else None
        batch = batch_by_id.get(int(mini.ID_kcl)) if mini and mini.ID_kcl is not None else None
        masuk = _to_date(batch.TglMsk) if batch else None
        egg_date = _to_date(egg.Tgl)
        age_days = (egg_date - masuk).days if egg_date and masuk else None
        butir = float(egg.Jmlh or 0)
        egg_rows.append({
            "ID_ayam": egg.ID,
            "Kandang": ayam.Kandang if ayam else None,
            "Indexing": ayam.Indexing if ayam else None,
            "Tgl": _json_value(egg.Tgl),
            "Jmlh_butir": butir,
            "Jmlh_papan": round(butir / 30, 3),
            "Jmlh_ikat": round(butir / 300, 3),
            "Persen": egg.Persen,
            "umur_ayam_hari": age_days,
        })

    adult_feed_rows = []
    for row in adult_feed:
        ayam = ayam_by_id.get(int(row.ID)) if str(row.ID).isdigit() else None
        mini = mini_by_id.get(int(ayam.ID_Mini)) if ayam and ayam.ID_Mini is not None else None
        batch = batch_by_id.get(int(mini.ID_kcl)) if mini and mini.ID_kcl is not None else None
        feed_date = _to_date(row.Tgl)
        masuk = _to_date(batch.TglMsk) if batch else None
        age_days = (feed_date - masuk).days if feed_date and masuk else None
        standard = next((
            item for item in food_standard_rows
            if age_days is not None and item.Day1 is not None and item.Day2 is not None
            and int(item.Day1) <= age_days <= int(item.Day2)
        ), None)
        breed = str(ayam.Jenisayam or "").casefold() if ayam else ""
        isa_reference = next((
            item for item in ISA_BROWN_FEED_BENCHMARK
            if age_days is not None and item["day1"] <= age_days <= item["day2"]
        ), None) if "isa brown" in breed else None
        adult_feed_rows.append({
            "ID_ayam": row.ID,
            "Kandang": ayam.Kandang if ayam else None,
            "Indexing": ayam.Indexing if ayam else None,
            "Tgl": _json_value(row.Tgl),
            "umur_ayam_hari": age_days,
            "Jmlh_pakan_utama_kg": row.Jmlh,
            "Jns1_pakan_kedua": row.Jns1,
            "Jmlh1_pakan_kedua_kg": row.Jmlh1,
            "standar_makan1_gram_per_ekor_hari": standard.Makan1 if standard else None,
            "standar_makan2_gram_per_ekor_hari": standard.Makan2 if standard else None,
            "rentang_standar_hari": (
                {"day1": standard.Day1, "day2": standard.Day2} if standard else None
            ),
            "isa_brown_benchmark_gram_per_ekor_hari": (
                {"minimum": isa_reference["min_g"], "maksimum": isa_reference["max_g"],
                 "minggu": isa_reference["week"]} if isa_reference else None
            ),
        })

    house_ages = []
    for ayam in data["ayam"]:
        mini = mini_by_id.get(int(ayam.ID_Mini)) if ayam.ID_Mini is not None else None
        batch = batch_by_id.get(int(mini.ID_kcl)) if mini and mini.ID_kcl is not None else None
        entry = _to_date(batch.TglMsk) if batch else None
        house_ages.append({
            "kandang": ayam.Kandang,
            "id_ayam": ayam.ID,
            "id_mini": ayam.ID_Mini,
            "id_kcl": mini.ID_kcl if mini else None,
            "tgl_masuk": entry.isoformat() if entry else None,
            "umur_hari": (end - entry).days if entry else None,
            "umur_minggu": (end - entry).days // 7 if entry else None,
        })

    return {
        "umur_semua_kandang": house_ages,
        "aturan_seumuran": (
            "Gunakan umur_semua_kandang (dihitung dari relasi Ayam.ID_Mini -> Ayammini.ID_kcl -> Mskanakayam.TglMsk). "
            "Seumuran = selisih umur_hari paling banyak 7 hari."
        ),
        "periode": {"mulai": start.isoformat(), "sampai": end.isoformat()},
        "kandang_terpilih": selected,
        "mode_perbandingan": is_comparison,
        "daftar_kandang": houses,
        "populasi_terkini": {
            "jumlah_ekor": population if latest_change else None,
            "pengurang_ayamklr_setelah_perubahan": total_exit_after_change if latest_change else None,
            "tanggal_data_terbaru": population_date.isoformat() if population_date else None,
            "metode": (
                "JmlhSkrg terbaru dari PerubahanDataAyam per Ayam.ID dikurangi total "
                "Ayamklr (mati + sakit + jual) yang tanggalnya setelah tanggal perubahan tersebut."
            ),
        },
        "data_ayam": [_row_dict(x, ("ID", "ID_Mini", "Kandang", "Indexing", "Jenisayam")) for x in selected_ayam],
        "data_ayammini": [_row_dict(x, ("ID", "ID_kcl", "Tgl", "Jenis", "Jmlh", "Ket", "JenisAyam", "Kelas", "PosAyamMini")) for x in mini_rows],
        "data_masukanakayam": [_row_dict(x, ("ID", "TglMsk", "Jmlh", "Bonus", "Jenis", "Ket", "Bibit", "PosAyamKcl", "Kelas", "PosAyamMini", "PosAyamBsr", "JenisAyam")) for x in batch_rows],
        "ayam_keluar": [_row_dict(x, ("ID", "Tgl", "Bulan", "mati", "sakit", "jual", "ket")) for x in bird_exit],
        "perubahan_data_ayam": [_row_dict(x, ("ID", "Tgl", "Bulan", "JmlhAwal", "JmlhSkrg", "Ket", "Bulan1")) for x in changes],
        "produksi_telur": egg_rows,
        "vaksin": [_row_dict(x, ("ID_Kcl", "ID_Mini", "ID_Bsr", "Tgl", "Vaksin", "Obat", "BiayaVaksin", "BiayaObat", "PerVaksin", "KetUmum", "PerObat")) for x in vaccines],
        "pakan_ayammini": [_row_dict(x, ("ID", "Tgl", "JmlhMkn", "JmlhKlr", "Ket", "JmlhJual", "Makanan2", "Jmlh2")) for x in feed_mini],
        "pakan_anak_ayam": [_row_dict(x, ("ID", "Tgl", "Mati", "Jenis2", "Ket", "Makanan", "Jmlh2")) for x in feed_chick],
        "catatan_jenis_pakan": [_row_dict(x, ("ID_ayam", "Tgl", "Jenis")) for x in food_notes],
        "pakan_ayam_dewasa": adult_feed_rows,
        "standar_makanan": [_row_dict(x, ("Day1", "Day2", "Makan1", "Makan2")) for x in food_standard_rows],
        "benchmark_eksternal_isa_brown": ISA_BROWN_FEED_BENCHMARK,
        "sumber_benchmark_isa_brown": ISA_BROWN_SOURCE,
        "harga": [_row_dict(x, ("Tgl", "Harga", "Ket", "Jenis")) for x in data["harga"]],
        "data_kandang": [_row_dict(x, ("ID", "Kandang", "kapasitas")) for x in data["datakandang"]],
        "konversi_telur": {
            "30_butir": "1 papan",
            "300_butir": "1 ikat",
            "10_papan": "1 ikat",
        },
        "catatan_relasi": [
            "Ayammini.ID_kcl = Mskanakayam.ID; Ayam.ID_Mini = Ayammini.ID.",
            "Telurpro.ID = Ayam.ID; Telurpro.Jmlh dalam butir dan Telurpro.Persen adalah persen database.",
            "Ayamvaksin.ID_Kcl = Mskanakayam.ID; Ayamvaksin.ID_Mini = Ayammini.ID; Ayamvaksin.ID_Bsr = Ayam.ID.",
            "Ayamklr.ID = Ayam.ID; mati, sakit, jual dibaca terpisah.",
            "AyamMkn.ID = Ayam.ID; Jmlh kg adalah pakan utama; Jns1 dan Jmlh1 kg adalah pakan kedua bila terisi.",
            "Standart.Day1-Day2 adalah rentang umur hari; Makan1 dan Makan2 adalah standar makanan gram/ekor/hari.",
            "KetAyamMkn.ID_ayam = Ayam.ID; Tgl tanggal makan dan Jenis (int) kode jenis pakan.",
        ],
        "scope_tabel": [
            "Telurpro", "Ayamvaksin", "Ayamklr", "Ayam", "Ayammini",
            "InpAyamini", "InpHarAnakAyam", "Mskanakayam", "Standart",
            "AyamMkn", "KetAyamMkn", "Harga", "Datakandang", "PerubahanDataAyam",
        ],
    }


def build_question_context(session: Session, question: str, days: int = CONTEXT_DAYS) -> dict[str, Any]:
    if not question or not question.strip():
        raise ValueError("Pertanyaan tidak boleh kosong.")
    if days < 1 or days > 90:
        raise ValueError("Analisis historis Farm AI dibatasi maksimal 90 hari (3 bulan); periode default adalah 14 hari.")
    today = date.today()
    start = today - timedelta(days=days - 1)
    houses, directory_status = _house_directory(session)
    selected = _find_house(question, houses)
    is_comparison = _is_comparison_question(question)

    # Selalu ambil semua domain agar pakan, vaksin, obat, telur, dan kematian tidak pernah terlewat
    domains = {"ayam", "telur", "pakan", "referensi"}

    data, statuses = _build_dataset(
        session=session,
        start=start,
        end=today,
        domains=domains,
    )

    composed = _compose_context(
        data,
        houses,
        selected,
        start,
        today,
        is_comparison=is_comparison,
    )

    # Batasi panjang list agar tetap aman di bawah token limit provider
    default_limit = 30
    per_house_limit = 7 if is_comparison else 3
    for key, value in list(composed.items()):
        if isinstance(value, list) and key != "benchmark_eksternal_isa_brown":
            if key == "umur_semua_kandang":
                composed[key] = value[:300]
            elif key in {"produksi_telur", "pakan_ayam_dewasa"}:
                composed[key] = _limit_per_house(value, per_house=per_house_limit)
            else:
                composed[key] = value[:default_limit]

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "database_scope": "Farm / SessionDB1",
        "question": question.strip(),
        "period": {"start": start.isoformat(), "end": today.isoformat(), "days": days},
        "selected_domains": sorted(domains),
        "selected_kandang": selected,
        "mode_perbandingan": is_comparison,
        "perbandingan_hari_ini_vs_kemarin": _build_today_vs_yesterday_summary(data, today),
        "ringkasan_tren_14_hari": _build_14day_trend_summary(data, start, today),
        "data": composed,
        "source_status": {"directory": directory_status, **statuses},
        "analysis_guidance": {
            "fourteen_day_context": days == 14,
            "instruction": (
                "Gunakan `ringkasan_tren_14_hari` sebagai konteks tren 2 minggu penuh, lalu bandingkan "
                "Hari Ini vs Kemarin dari `perbandingan_hari_ini_vs_kemarin` untuk semua kategori "
                "(produksi, kematian, sakit, pakan, jenis pakan, vaksin, dan obat). "
                "Jika `mode_perbandingan` true, bandingkan performa kandang target dengan kandang seumurannya "
                "dari `data.produksi_telur`, `data.pakan_ayam_dewasa`, dan `data.ayam_keluar`."
            ),
        },
    }