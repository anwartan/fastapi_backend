from __future__ import annotations

import re
import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any
from types import SimpleNamespace

from sqlalchemy.exc import OperationalError
from sqlalchemy import String, Float, and_, case, cast, func, or_, union_all
from sqlmodel import Session, select

from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.ayamklr import Ayamklr
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.datakandang import Datakandang
from app.model.farm.harga import Harga
from app.model.farm.inpayammini import InpAyammini
from app.model.farm.inputhariananakayam import InpHarAnakAyam
from app.model.farm.ketayammkn import KetAyamMkn
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.perubahandataayam import PerubahanDataAyam
from app.model.farm.standartpro import StandartPro
from app.model.farm.telurpro import Telurpro

CONTEXT_DAYS = 14
MAX_ROWS = 50000
LONG_RANGE_DAYS = 45
DETAIL_DAYS_FOR_LONG_RANGE = 14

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
            truncated = len(rows) > MAX_ROWS
            if truncated:
                rows = rows[:MAX_ROWS]
            return rows, {"status": "truncated" if truncated else "ok", "rows": len(rows), "truncated": truncated, "attempts": attempt + 1}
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


def _select_query_domains(question: str) -> set[str]:
    """Local low-cost query planner; select only operational domains needed."""
    q = _normal(question)
    domains: set[str] = set()
    if any(term in q for term in ("telur", "produksi", "butir", "papan", "ikat", "persen produksi")):
        domains.add("telur")
    if any(term in q for term in ("pakan", "makan", "konsumsi", "feed", "gram per ekor")):
        domains.add("pakan")
    if any(term in q for term in ("mati", "kematian", "sakit", "jual", "populasi", "jumlah ayam", "ayam keluar", "vaksin", "obat", "pengobatan", "umur", "anak ayam")):
        domains.add("ayam")
    if any(term in q for term in ("harga", "biaya", "kapasitas", "standar", "benchmark", "referensi")):
        domains.add("referensi")
    if any(term in q for term in ("seumuran", "sama umur", "bandingkan kandang", "perbandingan kandang")):
        domains.update({"ayam", "telur", "pakan"})
    if any(term in q for term in ("kenapa", "mengapa", "penyebab", "faktor")) and "telur" in domains:
        domains.update({"ayam", "pakan"})

    broad = any(term in q for term in (
        "analisis lengkap", "kondisi kandang", "performa kandang",
        "secara keseluruhan", "semua data", "analisis keseluruhan",
    )) or ("analisis kandang" in q and not domains)
    if broad:
        domains.update({"ayam", "telur", "pakan"})

    # Unclassified free-form questions use a broad safe fallback. The LLM planner
    # may narrow this after the user's cost confirmation.
    return domains or {"ayam", "telur", "pakan", "referensi"}

def _sql_date_at_or_before(column: Any, end: date) -> Any:
    text_column = cast(column, String)
    return or_(
        text_column <= end.isoformat() + " 23:59:59",
        and_(
            text_column.op("REGEXP")(r"^[0-9]{8}$"),
            text_column <= end.strftime("%Y%m%d"),
        ),
    )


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


def _resolve_analysis_period(
    question: str,
    days: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> tuple[date, date]:
    """Resolve explicit dates first, then natural-language duration, then 14-day default."""
    today = date.today()
    if start_date and end_date:
        if start_date > end_date:
            raise ValueError("Tanggal mulai tidak boleh melewati tanggal akhir.")
        if end_date > today:
            raise ValueError("Tanggal akhir tidak boleh melebihi hari ini.")
        return start_date, end_date
    if start_date and not end_date:
        if start_date > today:
            raise ValueError("Tanggal mulai tidak boleh melebihi hari ini.")
        return start_date, today
    if end_date and not start_date:
        if end_date > today:
            raise ValueError("Tanggal akhir tidak boleh melebihi hari ini.")
        return end_date, end_date

    q = _normal(question)
    # Explicit date range: YYYY-MM-DD / DD-MM-YYYY / DD/MM/YYYY.
    date_tokens = re.findall(r"(?<!\d)(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4})(?!\d)", q)
    parsed_dates = [_to_date(token) for token in date_tokens]
    parsed_dates = [value for value in parsed_dates if value is not None]
    if len(parsed_dates) >= 2:
        first, last = parsed_dates[0], parsed_dates[1]
        return (first, last) if first <= last else (last, first)
    if len(parsed_dates) == 1:
        return parsed_dates[0], parsed_dates[0]

    # Indonesian named dates, e.g. "1 Januari 2026 sampai 19 Desember 2026".
    month_names = {
        "januari": 1, "jan": 1, "februari": 2, "feb": 2, "maret": 3, "mar": 3,
        "april": 4, "apr": 4, "mei": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7,
        "agustus": 8, "agu": 8, "ags": 8, "september": 9, "sep": 9,
        "oktober": 10, "okt": 10, "november": 11, "nov": 11,
        "desember": 12, "des": 12,
    }
    named_dates = []
    month_pattern = "|".join(sorted(month_names, key=len, reverse=True))
    for match_named in re.finditer(rf"(?<!\d)(\d{{1,2}})\s+({month_pattern})\s+(\d{{4}})(?!\d)", q):
        try:
            named_dates.append(date(int(match_named.group(3)), month_names[match_named.group(2)], int(match_named.group(1))))
        except ValueError:
            continue
    if len(named_dates) >= 2:
        return (named_dates[0], named_dates[1]) if named_dates[0] <= named_dates[1] else (named_dates[1], named_dates[0])
    if len(named_dates) == 1:
        return named_dates[0], named_dates[0]

    # Relative historical ranges. Months/years use calendar-safe arithmetic.
    # Do not interpret "umur ayam 2 minggu" as a requested historical period.
    match = re.search(r"(\d+)\s*(hari|minggu|bulan|tahun)", q)
    has_period_intent = any(word in q for word in (
        "terakhir", "sebelumnya", "kemarin", "historis", "selama", "analisis",
        "riwayat", "periode", "dalam", "sejak", "bandingkan",
    )) or (match and match.group(2) in {"bulan", "tahun"} and "umur" not in q)
    if match and has_period_intent:
        amount = max(1, int(match.group(1)))
        unit = match.group(2)
        if unit == "hari":
            start = today - timedelta(days=amount - 1)
        elif unit == "minggu":
            start = today - timedelta(days=(amount * 7) - 1)
        else:
            months = amount if unit == "bulan" else amount * 12
            target_month_index = (today.year * 12 + today.month - 1) - months
            target_year, target_month_zero = divmod(target_month_index, 12)
            target_month = target_month_zero + 1
            target_day = min(today.day, calendar.monthrange(target_year, target_month)[1])
            start = date(target_year, target_month, target_day)
        return start, today

    selected_days = max(1, int(days or CONTEXT_DAYS))
    return today - timedelta(days=selected_days), today


def _sql_date_filter(column: Any, start: date, end: date) -> Any:
    """Filter mixed legacy date columns (DATE, DATETIME, ISO text, YYYYMMDD integer)."""
    text_column = cast(column, String)
    iso_start = start.isoformat()
    iso_end = end.isoformat() + " 23:59:59"
    compact_start = int(start.strftime("%Y%m%d"))
    compact_end = int(end.strftime("%Y%m%d"))
    return or_(
        text_column.between(iso_start, iso_end),
        text_column.between(str(compact_start), str(compact_end)),
    )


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
    selected: dict[str, Any] | None = None,
    include_all_houses: bool = False,
) -> dict[str, Any]:
    """Ringkas perbandingan Hari Ini vs Kemarin untuk semua kategori (aman untuk int & NULL)."""
    yesterday = today - timedelta(days=1)
    ayam_by_id = {str(row.ID): row for row in data.get("ayam", []) if getattr(row, "ID", None) is not None}
    selected_name = _normal(selected.get("kandang")) if selected and not include_all_houses else None
    scoped_ids = {key for key, row in ayam_by_id.items() if not selected_name or _normal(getattr(row, "Kandang", "")) == selected_name}

    def _scoped(rows: list[Any], id_field: str = "ID") -> list[Any]:
        if selected_name is None: return rows
        return [row for row in rows if str(getattr(row, id_field, "")) in scoped_ids]

    def _by_day(rows: list[Any], date_field: str, value_fn) -> dict[date, list[Any]]:
        out: dict[date, list[Any]] = {}
        for r in rows:
            dt = _to_date(getattr(r, date_field, None))
            if dt in (today, yesterday):
                out.setdefault(dt, []).append(value_fn(r))
        return out

    klr = _by_day(
        _scoped(data.get("ayamklr", [])),
        "Tgl",
        lambda r: {
            "mati": float(getattr(r, "mati", 0) or 0),
            "sakit": float(getattr(r, "sakit", 0) or 0),
            "jual": float(getattr(r, "jual", 0) or 0),
        },
    )
    telur = _by_day(
        _scoped(data.get("telurpro", [])),
        "Tgl",
        lambda r: float(getattr(r, "Jmlh", 0) or 0),
    )
    pakan_rows = []
    for source_name, amount_fields, id_field in (
        ("inpayamini", ("JmlhMkn", "Jmlh2"), "ID"),
        ("inpharanakayam", ("Makanan", "Jmlh2"), "ID"),
    ):
        for row in data.get(source_name, []):
            amount = sum(float(getattr(row, field, 0) or 0) for field in amount_fields)
            pakan_rows.append((row, amount, source_name))
    pakan: dict[date, list[float]] = {}
    for row, amount, _source in pakan_rows:
        dt = _to_date(getattr(row, "Tgl", None))
        if dt in (today, yesterday):
            pakan.setdefault(dt, []).append(amount)
    # Jenis di KetAyamMkn bertipe int (termasuk 0), jangan pakai `or ""`
    jenis_pakan = _by_day(
        _scoped(data.get("ketayammkn", []), "ID_ayam"),
        "Tgl",
        lambda r: str(getattr(r, "Jenis")).strip() if getattr(r, "Jenis", None) is not None else "",
    )
    vaccine_rows = data.get("ayamvaksin", [])
    if selected_name is not None:
        mini_ids = {str(row.ID_Mini) for row in data.get("ayam", []) if str(row.ID) in scoped_ids and getattr(row, "ID_Mini", None) is not None}
        mini_lookup = {str(row.ID): str(row.ID_kcl) for row in data.get("ayammini", []) if getattr(row, "ID", None) is not None}
        batch_ids = {mini_lookup[mid] for mid in mini_ids if mid in mini_lookup}
        vaccine_rows = [row for row in vaccine_rows if str(getattr(row, "ID_Bsr", "")) in scoped_ids or str(getattr(row, "ID_Mini", "")) in mini_ids or str(getattr(row, "ID_Kcl", "")) in batch_ids]
    vaksin = _by_day(
        vaccine_rows,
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
        for r in vaccine_rows
        if _to_date(getattr(r, "Tgl", None)) is not None
        and _to_date(getattr(r, "Tgl", None)) >= today - timedelta(days=13)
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
        "pakan_tercatat_kg": {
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
) -> dict[str, Any]:
    """14 hari penuh sebelum tanggal akhir; rata-rata hanya dari hari yang tercatat."""
    daily: dict[date, dict[str, float]] = defaultdict(
        lambda: {"telur_butir": 0.0, "mati": 0.0, "sakit": 0.0, "pakan_kg": 0.0}
    )
    egg_days: set[date] = set()
    exit_days: set[date] = set()
    feed_days: set[date] = set()
    for r in data.get("telurpro", []):
        dt = _to_date(getattr(r, "Tgl", None))
        if dt and start <= dt <= end:
            daily[dt]["telur_butir"] += float(getattr(r, "Jmlh", 0) or 0)
            egg_days.add(dt)
    for r in data.get("ayamklr", []):
        dt = _to_date(getattr(r, "Tgl", None))
        if dt and start <= dt <= end:
            daily[dt]["mati"] += float(getattr(r, "mati", 0) or 0)
            daily[dt]["sakit"] += float(getattr(r, "sakit", 0) or 0)
            exit_days.add(dt)
    for source_name, amount_fields in (
        ("inpayamini", ("JmlhMkn", "Jmlh2")),
        ("inpharanakayam", ("Makanan", "Jmlh2")),
    ):
        for row in data.get(source_name, []):
            dt = _to_date(getattr(row, "Tgl", None))
            if dt and start <= dt <= end:
                daily[dt]["pakan_kg"] += sum(float(getattr(row, field, 0) or 0) for field in amount_fields)
                feed_days.add(dt)

    out = [{
        "tanggal": dt.isoformat(),
        "telur_butir": round(values["telur_butir"], 2),
        "mati": int(values["mati"]),
        "sakit": int(values["sakit"]),
        "pakan_kg": round(values["pakan_kg"], 2),
    } for dt, values in sorted(daily.items())]

    def average(field: str, recorded_days: set[date]) -> float | None:
        if not recorded_days:
            return None
        total = sum(daily[dt][field] for dt in recorded_days)
        return round(total / len(recorded_days), 2)

    return {
        "periode_tren_sebelum_tanggal_akhir": {"mulai": start.isoformat(), "sampai": end.isoformat()},
        "jumlah_hari_kalender": max(0, (end - start).days + 1),
        "jumlah_hari_dengan_catatan": {
            "produksi": len(egg_days), "kematian_sakit": len(exit_days), "pakan_tercatat": len(feed_days),
        },
        "rata_rata_per_hari_tercatat": {
            "produksi_telur_butir": average("telur_butir", egg_days),
            "kematian_ekor": average("mati", exit_days),
            "ayam_sakit_ekor": average("sakit", exit_days),
            "pakan_tercatat_kg": average("pakan_kg", feed_days),
        },
        "total_periode": {
            "produksi_telur_butir": round(sum(daily[d]["telur_butir"] for d in egg_days), 2),
            "kematian_ekor": int(sum(daily[d]["mati"] for d in exit_days)),
            "ayam_sakit_ekor": int(sum(daily[d]["sakit"] for d in exit_days)),
            "pakan_tercatat_kg": round(sum(daily[d]["pakan_kg"] for d in feed_days), 2),
        },
        "data_harian_tercatat": out,
        "catatan": "Rata-rata dihitung dari hari yang memiliki catatan; hari tanpa catatan tidak dianggap nol.",
    }


def _build_dataset(
    session: Session,
    start: date,
    end: date,
    domains: set[str],
    selected_kandang: str | None = None,
    detail_start: date | None = None,
) -> tuple[dict[str, list[Any]], dict[str, Any]]:
    data: dict[str, list[Any]] = {
        name: [] for name in (
            "ayam", "ayammini", "mskanakayam",
            "ayamklr", "ayamvaksin", "telurpro",
            "perubahandataayam", "inpayamini", "inpayamini_history",
            "inpharanakayam", "inpharanakayam_history", "ketayammkn",
            "standardpro", "harga", "datakandang",
        )
    }
    status: dict[str, Any] = {}
    # Untuk histori panjang, baris detail hanya diambil untuk 14 hari terakhir.
    # Ringkasan seluruh periode dihitung langsung oleh SQL teragregasi.
    query_start = detail_start or start

    # Keep the full ID-to-house directory for cross-path ambiguity checks.
    # Selected-house scoping is applied to the actual metric queries below and
    # again in _compose_context; truncating this directory would mis-map vaccines.
    ayam_base_query = select(Ayam.__table__)
    house_ayam_ids = select(Ayam.ID)
    house_mini_ids = select(Ayam.ID_Mini).where(Ayam.ID_Mini.is_not(None))
    house_batch_ids = (
        select(Ayammini.ID_kcl)
        .join(Ayam, Ayam.ID_Mini == Ayammini.ID)
        .where(Ayammini.ID_kcl.is_not(None))
    )
    if selected_kandang:
        house_ayam_ids = house_ayam_ids.where(Ayam.Kandang == selected_kandang)
        house_mini_ids = house_mini_ids.where(Ayam.Kandang == selected_kandang)
        house_batch_ids = house_batch_ids.where(Ayam.Kandang == selected_kandang)
    # Keep full mini/batch directories for validating all three vaccine ID paths.
    mini_base_query = select(Ayammini.__table__)
    batch_base_query = select(Mskanakayam.__table__)
    specs = [
        ("ayam", ayam_base_query.limit(MAX_ROWS + 1)),
        ("ayammini", mini_base_query.limit(MAX_ROWS + 1)),
        ("mskanakayam", batch_base_query.limit(MAX_ROWS + 1)),
    ]

    if "ayam" in domains:
        exit_query = select(Ayamklr.__table__).where(_sql_date_filter(Ayamklr.Tgl, query_start, end))
        vaccine_query = select(Ayamvaksin.__table__).where(_sql_date_filter(Ayamvaksin.Tgl, query_start, end))
        population_query = select(PerubahanDataAyam.__table__).where(_sql_date_at_or_before(PerubahanDataAyam.Tgl, end))
        if selected_kandang:
            exit_query = exit_query.where(Ayamklr.ID.in_(house_ayam_ids))
            vaccine_query = vaccine_query.where(or_(
                Ayamvaksin.ID_Bsr.in_(house_ayam_ids),
                Ayamvaksin.ID_Mini.in_(house_mini_ids),
                Ayamvaksin.ID_Kcl.in_(house_batch_ids),
            ))
            population_query = population_query.where(PerubahanDataAyam.ID.in_(house_ayam_ids))
        specs += [
            ("ayamklr", exit_query.order_by(Ayamklr.Tgl.desc()).limit(MAX_ROWS + 1)),
            ("ayamvaksin", vaccine_query.order_by(Ayamvaksin.Tgl.desc()).limit(MAX_ROWS + 1)),
            ("perubahandataayam", population_query.order_by(PerubahanDataAyam.Tgl.desc()).limit(MAX_ROWS + 1)),
        ]

    if "telur" in domains:
        egg_query = select(Telurpro.__table__).where(_sql_date_filter(Telurpro.Tgl, query_start, end))
        if selected_kandang:
            egg_query = egg_query.where(Telurpro.ID.in_(house_ayam_ids))
        specs += [("telurpro", egg_query.order_by(Telurpro.Tgl.desc()).limit(MAX_ROWS + 1))]

    if "pakan" in domains:
        mini_feed_query = select(InpAyammini.__table__).where(_sql_date_filter(InpAyammini.Tgl, query_start, end))
        chick_feed_query = select(InpHarAnakAyam.__table__).where(_sql_date_filter(InpHarAnakAyam.Tgl, query_start, end))
        note_query = select(KetAyamMkn.__table__).where(_sql_date_filter(KetAyamMkn.Tgl, query_start, end))
        if selected_kandang:
            mini_feed_query = mini_feed_query.where(InpAyammini.ID.in_(house_mini_ids))
            chick_feed_query = chick_feed_query.where(InpHarAnakAyam.ID.in_(house_batch_ids))
            note_query = note_query.where(KetAyamMkn.ID_ayam.in_(house_ayam_ids))
        chick_feed_history_query = select(InpHarAnakAyam.__table__).where(
            _sql_date_at_or_before(InpHarAnakAyam.Tgl, end)
        )
        mini_feed_history_query = select(InpAyammini.__table__).where(
            _sql_date_at_or_before(InpAyammini.Tgl, end)
        )
        if selected_kandang:
            chick_feed_history_query = chick_feed_history_query.where(
                InpHarAnakAyam.ID.in_(house_batch_ids)
            )
            mini_feed_history_query = mini_feed_history_query.where(
                InpAyammini.ID.in_(house_mini_ids)
            )
        specs += [
            ("inpayamini", mini_feed_query.order_by(InpAyammini.Tgl.desc()).limit(MAX_ROWS + 1)),
            ("inpayamini_history", mini_feed_history_query.order_by(InpAyammini.Tgl.asc()).limit(MAX_ROWS + 1)),
            ("inpharanakayam", chick_feed_query.order_by(InpHarAnakAyam.Tgl.desc()).limit(MAX_ROWS + 1)),
            # Mortality/sales history is needed to calculate flock population on each feed date.
            ("inpharanakayam_history", chick_feed_history_query.order_by(InpHarAnakAyam.Tgl.asc()).limit(MAX_ROWS + 1)),
            ("ketayammkn", note_query.order_by(KetAyamMkn.Tgl.desc()).limit(MAX_ROWS + 1)),
        ]

    if "referensi" in domains:
        specs += [
            ("harga", select(Harga.__table__).order_by(Harga.Tgl.desc()).limit(200)),
            ("datakandang", select(Datakandang.__table__).limit(200)),
        ]

    if "pakan" in domains or "referensi" in domains:
        specs += [
            ("standardpro", select(StandartPro.__table__).order_by(StandartPro.Day1.asc()).limit(200)),
        ]

    for name, statement in specs:
        rows, state = _safe_query(session, name, statement)
        if state.get("status") == "ok":
            if name in {
                "ayamklr", "ayamvaksin", "telurpro",
                "inpayamini", "inpharanakayam",
                "ketayammkn",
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
    house_by_mini: dict[str, set[str]] = defaultdict(set)
    for ayam_row in data.get("ayam", []):
        if getattr(ayam_row, "ID_Mini", None) is not None and getattr(ayam_row, "Kandang", None):
            house_by_mini[str(ayam_row.ID_Mini)].add(str(ayam_row.Kandang).strip())
    mini_by_batch: dict[str, set[str]] = defaultdict(set)
    for mini_row in data.get("ayammini", []):
        if getattr(mini_row, "ID", None) is not None and getattr(mini_row, "ID_kcl", None) is not None:
            mini_by_batch[str(mini_row.ID_kcl)].add(str(mini_row.ID))

    def vaccine_candidate_houses(row: Any) -> set[str]:
        candidates: set[str] = set()
        direct = ayam_by_id.get(int(row.ID_Bsr)) if getattr(row, "ID_Bsr", None) is not None else None
        if direct and getattr(direct, "Kandang", None):
            candidates.add(str(direct.Kandang).strip())
        if getattr(row, "ID_Mini", None) is not None:
            candidates.update(house_by_mini.get(str(row.ID_Mini), set()))
        if getattr(row, "ID_Kcl", None) is not None:
            for mini_id in mini_by_batch.get(str(row.ID_Kcl), set()):
                candidates.update(house_by_mini.get(mini_id, set()))
        return {value for value in candidates if value}

    vaccine_rows_with_house = []
    for vaccine_row in data.get("ayamvaksin", []):
        candidate_houses = vaccine_candidate_houses(vaccine_row)
        if len(candidate_houses) != 1:
            continue
        mapped_house = next(iter(candidate_houses))
        if house_key and _normal(mapped_house) != house_key:
            continue
        vaccine_rows_with_house.append((vaccine_row, mapped_house))
    vaccines = [row for row, _house in vaccine_rows_with_house]
    vaccine_context_rows = [
        {**_row_dict(row, ("ID_Kcl", "ID_Mini", "ID_Bsr", "Tgl", "Vaksin", "Obat", "BiayaVaksin", "BiayaObat", "PerVaksin", "KetUmum", "PerObat")),
         "Kandang_terpetakan": house}
        for row, house in vaccine_rows_with_house
    ]
    feed_mini = [x for x in data["inpayamini"] if x.ID in mini_ids]
    feed_chick = [x for x in data["inpharanakayam"] if x.ID in batch_ids]
    food_notes = [x for x in data["ketayammkn"] if x.ID_ayam in ayam_ids]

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
        data["standardpro"],
        key=lambda x: (int(x.Day1 or 0), int(x.Day2 or 0)),
    )

    # Deterministic comparison: actual feed kg/day vs StandartPro.Pro1 gram/bird/day.
    # Population = intake count + bonus - recorded mortality through that feed date.
    chick_feed_history = [row for row in data.get("inpharanakayam_history", []) if getattr(row, "ID", None) is not None]
    deaths_by_batch: dict[str, list[tuple[date, float]]] = defaultdict(list)
    for row in chick_feed_history:
        row_date = _to_date(getattr(row, "Tgl", None))
        if row_date:
            try:
                deaths = float(getattr(row, "Mati", 0) or 0)
            except (TypeError, ValueError):
                deaths = 0.0
            deaths_by_batch[str(row.ID)].append((row_date, deaths))
    for values in deaths_by_batch.values():
        values.sort(key=lambda item: item[0])

    mini_losses: dict[str, list[tuple[date, float]]] = defaultdict(list)
    for row in data.get("inpayamini_history", []):
        row_date = _to_date(getattr(row, "Tgl", None))
        if row_date:
            try:
                losses = float(getattr(row, "JmlhKlr", 0) or 0) + float(getattr(row, "JmlhJual", 0) or 0)
            except (TypeError, ValueError):
                losses = 0.0
            mini_losses[str(row.ID)].append((row_date, losses))
    for values in mini_losses.values():
        values.sort(key=lambda item: item[0])

    feed_standard_comparisons = []
    for feed_row in feed_chick:
        batch_id = str(getattr(feed_row, "ID", ""))
        batch = batch_by_id.get(int(batch_id)) if batch_id.isdigit() else None
        feed_date = _to_date(getattr(feed_row, "Tgl", None))
        intake_date = _to_date(getattr(batch, "TglMsk", None)) if batch else None
        if not batch or not feed_date or not intake_date or feed_date < intake_date:
            continue
        age_day = (feed_date - intake_date).days + 1  # tanggal masuk = hari ke-1
        standard = next((row for row in food_standard_rows
            if row.Day1 is not None and row.Day2 is not None
            and int(row.Day1) <= age_day <= int(row.Day2)
            and row.Pro1 is not None and float(row.Pro1) > 0), None)
        if standard is None:
            continue
        try:
            actual_kg = float(getattr(feed_row, "Makanan", None))
            initial_count = float(batch.Jmlh or 0) + float(batch.Bonus or 0)
            cumulative_deaths = sum(death for death_date, death in deaths_by_batch.get(batch_id, []) if death_date <= feed_date)
        except (TypeError, ValueError):
            continue
        population = max(0.0, initial_count - cumulative_deaths)
        if actual_kg < 0 or population <= 0:
            continue
        standard_g = float(standard.Pro1)
        actual_g_per_bird = actual_kg * 1_000_000.0 / population
        expected_kg = standard_g * population / 1_000_000.0
        deviation_pct = ((actual_g_per_bird - standard_g) / standard_g) * 100.0
        feed_standard_comparisons.append({
            "fase": "anak ayam", "id_kcl": batch.ID, "tanggal": feed_date.isoformat(), "umur_hari": age_day,
            "jumlah_ayam_dihitung": round(population, 2),
            "pakan_aktual_kg": round(actual_kg, 4),
            "pakan_aktual_gram_per_ekor": round(actual_g_per_bird, 2),
            "standar_pro1_gram_per_ekor": round(standard_g, 2),
            "standar_pakan_total_kg": round(expected_kg, 4),
            "selisih_pakan_kg": round(actual_kg - expected_kg, 4),
            "selisih_persen": round(deviation_pct, 2),
            "status": "di atas standar" if deviation_pct > 0 else ("di bawah standar" if deviation_pct < 0 else "sesuai standar"),
            "sumber_standar": "StandartPro.Pro1; Day1-Day2; Pro2 tidak digunakan",
        })

    # Mini-stage feed is linked by InpAyamini.ID -> Ayammini.ID -> Mskanakayam.ID.
    for feed_row in feed_mini:
        mini_id = str(getattr(feed_row, "ID", ""))
        mini = mini_by_id.get(int(mini_id)) if mini_id.isdigit() else None
        batch = batch_by_id.get(int(mini.ID_kcl)) if mini and mini.ID_kcl is not None else None
        feed_date = _to_date(getattr(feed_row, "Tgl", None))
        intake_date = _to_date(getattr(batch, "TglMsk", None)) if batch else None
        if not batch or not feed_date or not intake_date or feed_date < intake_date:
            continue
        age_day = (feed_date - intake_date).days + 1
        standard = next((row for row in food_standard_rows
            if row.Day1 is not None and row.Day2 is not None
            and int(row.Day1) <= age_day <= int(row.Day2)
            and row.Pro1 is not None and float(row.Pro1) > 0), None)
        if standard is None:
            continue
        try:
            actual_kg = float(getattr(feed_row, "JmlhMkn", None))
            initial_count = float(batch.Jmlh or 0) + float(batch.Bonus or 0)
            chick_deaths = sum(death for death_date, death in deaths_by_batch.get(str(batch.ID), []) if death_date <= feed_date)
            mini_exit = sum(loss for loss_date, loss in mini_losses.get(mini_id, []) if loss_date <= feed_date)
        except (TypeError, ValueError):
            continue
        population = max(0.0, initial_count - chick_deaths - mini_exit)
        if actual_kg < 0 or population <= 0:
            continue
        standard_g = float(standard.Pro1)
        actual_g_per_bird = actual_kg * 1_000_000.0 / population
        expected_kg = standard_g * population / 1_000_000.0
        deviation_pct = ((actual_g_per_bird - standard_g) / standard_g) * 100.0
        feed_standard_comparisons.append({
            "fase": "ayam mini", "id_mini": mini.ID, "id_kcl": batch.ID,
            "tanggal": feed_date.isoformat(), "umur_hari": age_day,
            "jumlah_ayam_dihitung": round(population, 2),
            "pakan_aktual_kg": round(actual_kg, 4),
            "pakan_aktual_gram_per_ekor": round(actual_g_per_bird, 2),
            "standar_pro1_gram_per_ekor": round(standard_g, 2),
            "standar_pakan_total_kg": round(expected_kg, 4),
            "selisih_pakan_kg": round(actual_kg - expected_kg, 4),
            "selisih_persen": round(deviation_pct, 2),
            "status": "di atas standar" if deviation_pct > 0 else ("di bawah standar" if deviation_pct < 0 else "sesuai standar"),
            "sumber_standar": "StandartPro.Pro1; Day1-Day2; Pro2 tidak digunakan",
        })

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

    # Tidak ada tabel konsumsi pakan ayam dewasa pada allowlist Farm; jangan mengarang angkanya.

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
        "vaksin": vaccine_context_rows,
        "pakan_ayammini": [_row_dict(x, ("ID", "Tgl", "JmlhMkn", "JmlhKlr", "Ket", "JmlhJual", "Makanan2", "Jmlh2")) for x in feed_mini],
        "pakan_anak_ayam": [_row_dict(x, ("ID", "Tgl", "Mati", "Jenis2", "Ket", "Makanan", "Jmlh2")) for x in feed_chick],
        "perbandingan_standar_pakan": feed_standard_comparisons,
        "catatan_jenis_pakan": [_row_dict(x, ("ID_ayam", "Tgl", "Jenis")) for x in food_notes],
        "standar_pakan_internal": [_row_dict(x, ("Day1", "Day2", "Pro1")) for x in food_standard_rows],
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
            "Ayamvaksin.ID_Kcl = Mskanakayam.ID; Ayamvaksin.ID_Mini = Ayammini.ID; Ayamvaksin.ID_Bsr = Ayam.ID. Catatan hanya dipetakan jika gabungan tiga jalur ID menunjuk tepat satu kandang.",
            "Ayamklr.ID = Ayam.ID; mati, sakit, jual dibaca terpisah.",
            "Pakan yang tersedia berasal dari InpAyamini dan InpHarAnakAyam dalam kg; KetAyamMkn adalah catatan jenis pakan.",
            "StandartPro.Day1-Day2 adalah rentang umur hari; Pro1 adalah standar pakan gram/ekor/hari. Pro2 tidak digunakan.",
            "KetAyamMkn.ID_ayam = Ayam.ID; Tgl tanggal makan dan Jenis (int) kode jenis pakan.",
        ],
        "scope_tabel": [
            "Telurpro", "Ayamvaksin", "Ayamklr", "Ayam", "Ayammini",
            "InpAyamini", "InpHarAnakAyam", "Mskanakayam", "StandartPro",
            "KetAyamMkn", "Harga", "Datakandang", "PerubahanDataAyam",
        ],
    }


def _build_period_summary(data: dict[str, list[Any]], selected: dict[str, Any] | None, start: date, end: date) -> dict[str, Any]:
    ayam_by_id = {str(row.ID): row for row in data.get("ayam", []) if getattr(row, "ID", None) is not None}
    selected_name = _normal(selected.get("kandang")) if selected else None
    selected_ids = {key for key, row in ayam_by_id.items() if not selected_name or _normal(getattr(row, "Kandang", "")) == selected_name}
    selected_mini_ids = {str(row.ID_Mini) for key, row in ayam_by_id.items() if key in selected_ids and getattr(row, "ID_Mini", None) is not None}
    mini_to_batch = {str(row.ID): str(row.ID_kcl) for row in data.get("ayammini", []) if getattr(row, "ID", None) is not None and getattr(row, "ID_kcl", None) is not None}
    selected_batch_ids = {mini_to_batch[value] for value in selected_mini_ids if value in mini_to_batch}
    monthly: dict[str, dict[str, float]] = {}

    def bucket(value: Any) -> dict[str, float] | None:
        dt = _to_date(value)
        if not dt or not (start <= dt <= end):
            return None
        key = dt.strftime("%Y-%m")
        return monthly.setdefault(key, {
            "produksi_telur_butir": 0.0, "catatan_produksi": 0.0,
            "mati_ekor": 0.0, "sakit_ekor": 0.0, "jual_ekor": 0.0,
            "pakan_ayammini_utama_kg": 0.0, "pakan_ayammini_kedua_kg": 0.0,
            "pakan_anak_ayam_kg": 0.0, "catatan_vaksin": 0.0, "catatan_obat": 0.0,
        })

    for row in data.get("telurpro", []):
        if str(getattr(row, "ID", "")) not in selected_ids: continue
        item = bucket(getattr(row, "Tgl", None))
        if item is not None:
            item["produksi_telur_butir"] += float(getattr(row, "Jmlh", 0) or 0)
            item["catatan_produksi"] += 1
    for row in data.get("ayamklr", []):
        if str(getattr(row, "ID", "")) not in selected_ids: continue
        item = bucket(getattr(row, "Tgl", None))
        if item is not None:
            for field in ("mati", "sakit", "jual"):
                item[f"{field}_ekor"] += float(getattr(row, field, 0) or 0)
    for row in data.get("inpayamini", []):
        if str(getattr(row, "ID", "")) not in selected_mini_ids: continue
        item = bucket(getattr(row, "Tgl", None))
        if item is not None:
            item["pakan_ayammini_utama_kg"] += float(getattr(row, "JmlhMkn", 0) or 0)
            item["pakan_ayammini_kedua_kg"] += float(getattr(row, "Jmlh2", 0) or 0)
    for row in data.get("inpharanakayam", []):
        if str(getattr(row, "ID", "")) not in selected_batch_ids: continue
        item = bucket(getattr(row, "Tgl", None))
        if item is not None:
            item["pakan_anak_ayam_kg"] += float(getattr(row, "Makanan", 0) or 0)
    per_house_vaccine: dict[tuple[str, str], dict[str, Any]] = {}
    unmapped_vaccine_records = 0
    house_by_mini: dict[str, set[str]] = defaultdict(set)
    mini_by_batch: dict[str, set[str]] = defaultdict(set)
    for ayam in data.get("ayam", []):
        if ayam.ID_Mini is not None and ayam.Kandang:
            house_by_mini[str(ayam.ID_Mini)].add(str(ayam.Kandang).strip())
    for mini in data.get("ayammini", []):
        if mini.ID is not None and mini.ID_kcl is not None:
            mini_by_batch[str(mini.ID_kcl)].add(str(mini.ID))

    def candidate_houses_for_vaccine(row: Any) -> set[str]:
        candidates: set[str] = set()
        direct = ayam_by_id.get(str(row.ID_Bsr)) if getattr(row, "ID_Bsr", None) is not None else None
        if direct and getattr(direct, "Kandang", None):
            candidates.add(str(direct.Kandang).strip())
        if getattr(row, "ID_Mini", None) is not None:
            candidates.update(house_by_mini.get(str(row.ID_Mini), set()))
        if getattr(row, "ID_Kcl", None) is not None:
            for mini_id in mini_by_batch.get(str(row.ID_Kcl), set()):
                candidates.update(house_by_mini.get(mini_id, set()))
        return {value for value in candidates if value}

    for row in data.get("ayamvaksin", []):
        has_vaccine = bool(str(getattr(row, "Vaksin", "") or "").strip())
        has_medicine = bool(str(getattr(row, "Obat", "") or "").strip())
        if not (has_vaccine or has_medicine):
            continue
        # Global period totals count each source row once.
        if not (
            str(getattr(row, "ID_Bsr", "")) in selected_ids
            or str(getattr(row, "ID_Mini", "")) in selected_mini_ids
            or str(getattr(row, "ID_Kcl", "")) in selected_batch_ids
        ):
            continue
        candidate_houses = candidate_houses_for_vaccine(row)
        # Farm-wide totals count each source row once. A selected-house total only
        # accepts records whose three ID paths resolve uniquely to that house.
        if selected_name is None or {_normal(value) for value in candidate_houses} == {selected_name}:
            item = bucket(getattr(row, "Tgl", None))
            if item is not None:
                if str(getattr(row, "Vaksin", "") or "").strip(): item["catatan_vaksin"] += 1
                if str(getattr(row, "Obat", "") or "").strip(): item["catatan_obat"] += 1

        dt = _to_date(getattr(row, "Tgl", None))
        if len(candidate_houses) != 1 or dt is None:
            unmapped_vaccine_records += 1
            continue
        house = next(iter(candidate_houses))
        key = (dt.strftime("%Y-%m"), house.casefold())
        target = per_house_vaccine.setdefault(key, {
            "bulan": key[0], "kandang": house,
            "jumlah_catatan_vaksin": 0, "jumlah_catatan_obat": 0,
        })
        if str(getattr(row, "Vaksin", "") or "").strip():
            target["jumlah_catatan_vaksin"] += 1
        if str(getattr(row, "Obat", "") or "").strip():
            target["jumlah_catatan_obat"] += 1

    return {
        "granularitas": "bulanan",
        "periode": {"mulai": start.isoformat(), "sampai": end.isoformat()},
        "kandang": selected.get("kandang") if selected else "semua kandang",
        "data": [{"bulan": key, **{k: round(v, 3) for k, v in values.items()}} for key, values in sorted(monthly.items())],
        "vaksin_obat_per_kandang": [per_house_vaccine[key] for key in sorted(per_house_vaccine)],
        "catatan_vaksin_obat_tidak_terpetakan": unmapped_vaccine_records,
        "aturan_pemetaan_vaksin_obat": "Satu catatan dihitung satu kali; tiga jalur ID_Bsr, ID_Mini, ID_Kcl harus menunjuk ke satu kandang unik. Data ambigu tidak dibagikan ke kandang mana pun.",
    }



def _sql_month_expression(column: Any) -> Any:
    """Normalize DATE/DATETIME/ISO text/yyyymmdd values to YYYY-MM in MariaDB."""
    raw = cast(column, String)
    normalized = case(
        (raw.op("REGEXP")(r"^[0-9]{8}$"), func.str_to_date(raw, "%Y%m%d")),
        else_=func.str_to_date(func.left(raw, 10), "%Y-%m-%d"),
    )
    return func.date_format(normalized, "%Y-%m")


def _build_monthly_sql_summary(
    session: Session,
    start: date,
    end: date,
    selected_kandang: str | None = None,
    domains: set[str] | None = None,
    group_by_kandang: bool = False,
) -> dict[str, Any]:
    """Aggregate long-range operational facts inside MariaDB, not in model context."""
    selected_domains = set(domains or {"ayam", "telur", "pakan"})
    month_rows: dict[str, dict[str, Any]] = {}
    status: dict[str, Any] = {}
    ayam_ids = select(Ayam.ID)
    if selected_kandang:
        ayam_ids = ayam_ids.where(Ayam.Kandang == selected_kandang)

    def run(label: str, statement: Any, fields: tuple[str, ...]) -> None:
        rows, state = _safe_query(session, label, statement)
        status[label] = state
        if state.get("status") != "ok":
            return
        for row in rows:
            month = str(getattr(row, "bulan", "") or "")
            if not month:
                continue
            item = month_rows.setdefault(month, {"bulan": month})
            for field in fields:
                value = getattr(row, field, None)
                if value is None:
                    continue
                try:
                    item[field] = round(float(item.get(field, 0) or 0) + float(value), 3)
                except (TypeError, ValueError):
                    continue

    if "telur" in selected_domains:
        egg = select(
            _sql_month_expression(Telurpro.Tgl).label("bulan"),
            func.sum(cast(Telurpro.Jmlh, Float)).label("telur_butir"),
            func.avg(cast(Telurpro.Persen, Float)).label("persen_rata_rata"),
            func.count(Telurpro.ID).label("catatan_produksi"),
        ).where(_sql_date_filter(Telurpro.Tgl, start, end))
        if selected_kandang:
            egg = egg.where(Telurpro.ID.in_(ayam_ids))
        egg = egg.group_by(_sql_month_expression(Telurpro.Tgl)).order_by(_sql_month_expression(Telurpro.Tgl))
        run("monthly_telur", egg, ("telur_butir", "persen_rata_rata", "catatan_produksi"))

    if "ayam" in selected_domains:
        if not selected_kandang:
            vaccine_total = select(
                _sql_month_expression(Ayamvaksin.Tgl).label("bulan"),
                func.sum(case((and_(Ayamvaksin.Vaksin.is_not(None), func.length(func.trim(Ayamvaksin.Vaksin)) > 0), 1), else_=0)).label("jumlah_catatan_vaksin"),
                func.sum(case((and_(Ayamvaksin.Obat.is_not(None), func.length(func.trim(Ayamvaksin.Obat)) > 0), 1), else_=0)).label("jumlah_catatan_obat"),
                func.count(Ayamvaksin.Tgl).label("jumlah_catatan_vaksin_obat"),
            ).where(_sql_date_filter(Ayamvaksin.Tgl, start, end))
            vaccine_total = vaccine_total.group_by(_sql_month_expression(Ayamvaksin.Tgl)).order_by(_sql_month_expression(Ayamvaksin.Tgl))
            run("monthly_vaksin_obat_total_farm", vaccine_total, ("jumlah_catatan_vaksin", "jumlah_catatan_obat", "jumlah_catatan_vaksin_obat"))

        exits = select(
            _sql_month_expression(Ayamklr.Tgl).label("bulan"),
            func.sum(cast(Ayamklr.mati, Float)).label("mati_ekor"),
            func.sum(cast(Ayamklr.sakit, Float)).label("sakit_ekor"),
            func.sum(cast(Ayamklr.jual, Float)).label("jual_ekor"),
            func.count(Ayamklr.ID).label("catatan_keluar"),
        ).where(_sql_date_filter(Ayamklr.Tgl, start, end))
        if selected_kandang:
            exits = exits.where(Ayamklr.ID.in_(ayam_ids))
        exits = exits.group_by(_sql_month_expression(Ayamklr.Tgl)).order_by(_sql_month_expression(Ayamklr.Tgl))
        run("monthly_ayam_keluar", exits, ("mati_ekor", "sakit_ekor", "jual_ekor", "catatan_keluar"))

        mini_ids = select(Ayammini.ID)
        batch_ids = select(Mskanakayam.ID).join(Ayammini, Ayammini.ID_kcl == Mskanakayam.ID)
        if selected_kandang:
            mini_ids = mini_ids.join(Ayam, Ayam.ID_Mini == Ayammini.ID).where(Ayam.Kandang == selected_kandang)
            batch_ids = batch_ids.join(Ayam, Ayam.ID_Mini == Ayammini.ID).where(Ayam.Kandang == selected_kandang)
        vaccine = select(
            _sql_month_expression(Ayamvaksin.Tgl).label("bulan"),
            func.sum(case((and_(Ayamvaksin.Vaksin.is_not(None), Ayamvaksin.Vaksin != ""), 1), else_=0)).label("jumlah_catatan_vaksin"),
            func.sum(case((and_(Ayamvaksin.Obat.is_not(None), Ayamvaksin.Obat != ""), 1), else_=0)).label("jumlah_catatan_obat"),
            func.count(Ayamvaksin.Tgl).label("catatan_vaksin_obat"),
        ).where(_sql_date_filter(Ayamvaksin.Tgl, start, end))
        if selected_kandang:
            vaccine = vaccine.where(or_(
                Ayamvaksin.ID_Bsr.in_(ayam_ids),
                Ayamvaksin.ID_Mini.in_(mini_ids),
                Ayamvaksin.ID_Kcl.in_(batch_ids),
            ))
        vaccine = vaccine.group_by(_sql_month_expression(Ayamvaksin.Tgl)).order_by(_sql_month_expression(Ayamvaksin.Tgl))
        run("monthly_vaksin_obat", vaccine, ("jumlah_catatan_vaksin", "jumlah_catatan_obat", "catatan_vaksin_obat"))

    if "pakan" in selected_domains:
        mini_ids = select(Ayammini.ID)
        batch_ids = select(Mskanakayam.ID).join(Ayammini, Ayammini.ID_kcl == Mskanakayam.ID)
        if selected_kandang:
            mini_ids = mini_ids.join(Ayam, Ayam.ID_Mini == Ayammini.ID).where(Ayam.Kandang == selected_kandang)
            batch_ids = batch_ids.join(Ayam, Ayam.ID_Mini == Ayammini.ID).where(Ayam.Kandang == selected_kandang)
        mini_feed = select(
            _sql_month_expression(InpAyammini.Tgl).label("bulan"),
            func.sum(cast(InpAyammini.JmlhMkn, Float)).label("pakan_ayammini_kg"),
            func.sum(cast(InpAyammini.Jmlh2, Float)).label("pakan_ayammini_kedua_kg"),
            func.count(InpAyammini.ID).label("catatan_pakan_ayammini"),
        ).where(_sql_date_filter(InpAyammini.Tgl, start, end))
        if selected_kandang:
            mini_feed = mini_feed.where(InpAyammini.ID.in_(mini_ids))
        mini_feed = mini_feed.group_by(_sql_month_expression(InpAyammini.Tgl)).order_by(_sql_month_expression(InpAyammini.Tgl))
        run("monthly_pakan_ayammini", mini_feed, ("pakan_ayammini_kg", "pakan_ayammini_kedua_kg", "catatan_pakan_ayammini"))

        chick_feed = select(
            _sql_month_expression(InpHarAnakAyam.Tgl).label("bulan"),
            func.sum(cast(InpHarAnakAyam.Makanan, Float)).label("pakan_anak_ayam_kg"),
            func.sum(cast(InpHarAnakAyam.Mati, Float)).label("mati_anak_ayam_ekor"),
            func.count(InpHarAnakAyam.ID).label("catatan_anak_ayam"),
        ).where(_sql_date_filter(InpHarAnakAyam.Tgl, start, end))
        if selected_kandang:
            chick_feed = chick_feed.where(InpHarAnakAyam.ID.in_(batch_ids))
        chick_feed = chick_feed.group_by(_sql_month_expression(InpHarAnakAyam.Tgl)).order_by(_sql_month_expression(InpHarAnakAyam.Tgl))
        run("monthly_pakan_anak_ayam", chick_feed, ("pakan_anak_ayam_kg", "mati_anak_ayam_ekor", "catatan_anak_ayam"))

    per_house_rows: dict[tuple[str, str], dict[str, Any]] = {}
    per_house_status: dict[str, Any] = {}
    if group_by_kandang:
        def run_per_house(label: str, statement: Any, fields: tuple[str, ...]) -> None:
            rows, state = _safe_query(session, label, statement)
            per_house_status[label] = state
            if state.get("status") != "ok":
                return
            for row in rows:
                month = str(getattr(row, "bulan", "") or "")
                house = str(getattr(row, "kandang", "") or "").strip()
                if not month or not house:
                    continue
                item = per_house_rows.setdefault((month, house.casefold()), {"bulan": month, "kandang": house})
                for field in fields:
                    value = getattr(row, field, None)
                    if value is None:
                        continue
                    try:
                        item[field] = round(float(item.get(field, 0) or 0) + float(value), 3)
                    except (TypeError, ValueError):
                        pass

        if "telur" in selected_domains:
            per_house_egg = select(
                _sql_month_expression(Telurpro.Tgl).label("bulan"),
                Ayam.Kandang.label("kandang"),
                func.sum(cast(Telurpro.Jmlh, Float)).label("telur_butir"),
                func.avg(cast(Telurpro.Persen, Float)).label("persen_rata_rata"),
            ).select_from(Telurpro.__table__.join(Ayam.__table__, Telurpro.ID == Ayam.ID))
            per_house_egg = per_house_egg.where(_sql_date_filter(Telurpro.Tgl, start, end))
            if selected_kandang:
                per_house_egg = per_house_egg.where(Ayam.Kandang == selected_kandang)
            per_house_egg = per_house_egg.group_by(_sql_month_expression(Telurpro.Tgl), Ayam.Kandang)
            run_per_house("monthly_house_telur", per_house_egg, ("telur_butir", "persen_rata_rata"))

        if "ayam" in selected_domains:
            per_house_exit = select(
                _sql_month_expression(Ayamklr.Tgl).label("bulan"),
                Ayam.Kandang.label("kandang"),
                func.sum(cast(Ayamklr.mati, Float)).label("mati_ekor"),
                func.sum(cast(Ayamklr.sakit, Float)).label("sakit_ekor"),
                func.sum(cast(Ayamklr.jual, Float)).label("jual_ekor"),
            ).select_from(Ayamklr.__table__.join(Ayam.__table__, Ayamklr.ID == Ayam.ID))
            per_house_exit = per_house_exit.where(_sql_date_filter(Ayamklr.Tgl, start, end))
            if selected_kandang:
                per_house_exit = per_house_exit.where(Ayam.Kandang == selected_kandang)
            per_house_exit = per_house_exit.group_by(_sql_month_expression(Ayamklr.Tgl), Ayam.Kandang)
            run_per_house("monthly_house_ayam_keluar", per_house_exit, ("mati_ekor", "sakit_ekor", "jual_ekor"))

        if "pakan" in selected_domains:
            # Pakan ayam mini dikelompokkan melalui Ayam.ID_Mini -> Ayammini.ID.
            mini_house_map = (
                select(
                    Ayam.ID_Mini.label("id_mini"),
                    func.min(Ayam.Kandang).label("kandang"),
                )
                .where(Ayam.ID_Mini.is_not(None), Ayam.Kandang.is_not(None))
                .group_by(Ayam.ID_Mini)
                .having(func.count(func.distinct(Ayam.Kandang)) == 1)
                .subquery()
            )
            per_house_mini_feed = select(
                _sql_month_expression(InpAyammini.Tgl).label("bulan"),
                mini_house_map.c.kandang.label("kandang"),
                func.sum(cast(InpAyammini.JmlhMkn, Float)).label("pakan_ayammini_kg"),
                func.sum(cast(InpAyammini.Jmlh2, Float)).label("pakan_ayammini_kedua_kg"),
            ).select_from(
                InpAyammini.__table__
                .join(Ayammini.__table__, cast(InpAyammini.ID, String) == cast(Ayammini.ID, String))
                .join(mini_house_map, cast(Ayammini.ID, String) == cast(mini_house_map.c.id_mini, String))
            )
            per_house_mini_feed = per_house_mini_feed.where(_sql_date_filter(InpAyammini.Tgl, start, end))
            if selected_kandang:
                per_house_mini_feed = per_house_mini_feed.where(mini_house_map.c.kandang == selected_kandang)
            per_house_mini_feed = per_house_mini_feed.group_by(_sql_month_expression(InpAyammini.Tgl), mini_house_map.c.kandang)
            run_per_house("monthly_house_pakan_ayammini", per_house_mini_feed, ("pakan_ayammini_kg", "pakan_ayammini_kedua_kg"))

            # Pakan anak ayam: InpHarAnakAyam.ID -> Mskanakayam.ID <- Ayammini.ID_kcl.
            batch_house_map = (
                select(
                    Ayammini.ID_kcl.label("id_kcl"),
                    func.min(Ayam.Kandang).label("kandang"),
                )
                .select_from(Ayammini.__table__.join(
                    Ayam.__table__, cast(Ayam.ID_Mini, String) == cast(Ayammini.ID, String)
                ))
                .where(Ayammini.ID_kcl.is_not(None), Ayam.Kandang.is_not(None))
                .group_by(Ayammini.ID_kcl)
                .having(func.count(func.distinct(Ayam.Kandang)) == 1)
                .subquery()
            )
            per_house_chick_feed = select(
                _sql_month_expression(InpHarAnakAyam.Tgl).label("bulan"),
                batch_house_map.c.kandang.label("kandang"),
                func.sum(cast(InpHarAnakAyam.Makanan, Float)).label("pakan_anak_ayam_kg"),
                func.sum(cast(InpHarAnakAyam.Mati, Float)).label("mati_anak_ayam_ekor"),
            ).select_from(
                InpHarAnakAyam.__table__
                .join(Mskanakayam.__table__, cast(InpHarAnakAyam.ID, String) == cast(Mskanakayam.ID, String))
                .join(batch_house_map, cast(Mskanakayam.ID, String) == cast(batch_house_map.c.id_kcl, String))
            )
            per_house_chick_feed = per_house_chick_feed.where(_sql_date_filter(InpHarAnakAyam.Tgl, start, end))
            if selected_kandang:
                per_house_chick_feed = per_house_chick_feed.where(batch_house_map.c.kandang == selected_kandang)
            per_house_chick_feed = per_house_chick_feed.group_by(_sql_month_expression(InpHarAnakAyam.Tgl), batch_house_map.c.kandang)
            run_per_house("monthly_house_pakan_anak_ayam", per_house_chick_feed, ("pakan_anak_ayam_kg", "mati_anak_ayam_ekor"))

        if "ayam" in selected_domains:
            # Map each vaccine row through all three supported ID paths. A row is
            # assigned only when every valid path resolves to exactly one kandang.
            vaccine_key_columns = (
                Ayamvaksin.ID_Kcl.label("id_kcl"),
                Ayamvaksin.ID_Mini.label("id_mini"),
                Ayamvaksin.ID_Bsr.label("id_bsr"),
                Ayamvaksin.Tgl.label("tgl"),
            )
            vaccine_candidates = union_all(
                select(*vaccine_key_columns, Ayam.Kandang.label("kandang"))
                .select_from(Ayamvaksin.__table__.join(
                    Ayam.__table__, cast(Ayamvaksin.ID_Bsr, String) == cast(Ayam.ID, String)
                ))
                .where(Ayamvaksin.ID_Bsr.is_not(None), Ayam.Kandang.is_not(None)),
                select(*vaccine_key_columns, Ayam.Kandang.label("kandang"))
                .select_from(
                    Ayamvaksin.__table__
                    .join(Ayammini.__table__, cast(Ayamvaksin.ID_Mini, String) == cast(Ayammini.ID, String))
                    .join(Ayam.__table__, cast(Ayam.ID_Mini, String) == cast(Ayammini.ID, String))
                )
                .where(Ayamvaksin.ID_Mini.is_not(None), Ayam.Kandang.is_not(None)),
                select(*vaccine_key_columns, Ayam.Kandang.label("kandang"))
                .select_from(
                    Ayamvaksin.__table__
                    .join(Mskanakayam.__table__, cast(Ayamvaksin.ID_Kcl, String) == cast(Mskanakayam.ID, String))
                    .join(Ayammini.__table__, cast(Ayammini.ID_kcl, String) == cast(Mskanakayam.ID, String))
                    .join(Ayam.__table__, cast(Ayam.ID_Mini, String) == cast(Ayammini.ID, String))
                )
                .where(Ayamvaksin.ID_Kcl.is_not(None), Ayam.Kandang.is_not(None)),
            ).subquery()
            vaccine_house_map = (
                select(
                    vaccine_candidates.c.id_kcl,
                    vaccine_candidates.c.id_mini,
                    vaccine_candidates.c.id_bsr,
                    vaccine_candidates.c.tgl,
                    func.min(vaccine_candidates.c.kandang).label("kandang"),
                )
                .group_by(
                    vaccine_candidates.c.id_kcl,
                    vaccine_candidates.c.id_mini,
                    vaccine_candidates.c.id_bsr,
                    vaccine_candidates.c.tgl,
                )
                .having(func.count(func.distinct(vaccine_candidates.c.kandang)) == 1)
                .subquery()
            )
            vaccine_join = Ayamvaksin.__table__.join(
                vaccine_house_map,
                and_(
                    Ayamvaksin.ID_Kcl.is_not_distinct_from(vaccine_house_map.c.id_kcl),
                    Ayamvaksin.ID_Mini.is_not_distinct_from(vaccine_house_map.c.id_mini),
                    Ayamvaksin.ID_Bsr.is_not_distinct_from(vaccine_house_map.c.id_bsr),
                    Ayamvaksin.Tgl == vaccine_house_map.c.tgl,
                ),
            )
            per_house_vaccine = select(
                _sql_month_expression(Ayamvaksin.Tgl).label("bulan"),
                vaccine_house_map.c.kandang.label("kandang"),
                func.sum(case((and_(Ayamvaksin.Vaksin.is_not(None), Ayamvaksin.Vaksin != ""), 1), else_=0)).label("jumlah_catatan_vaksin"),
                func.sum(case((and_(Ayamvaksin.Obat.is_not(None), Ayamvaksin.Obat != ""), 1), else_=0)).label("jumlah_catatan_obat"),
            ).select_from(vaccine_join)
            per_house_vaccine = per_house_vaccine.where(_sql_date_filter(Ayamvaksin.Tgl, start, end))
            if selected_kandang:
                per_house_vaccine = per_house_vaccine.where(vaccine_house_map.c.kandang == selected_kandang)
            per_house_vaccine = per_house_vaccine.group_by(
                _sql_month_expression(Ayamvaksin.Tgl), vaccine_house_map.c.kandang
            )
            run_per_house("monthly_house_vaksin_obat", per_house_vaccine, ("jumlah_catatan_vaksin", "jumlah_catatan_obat"))

    return {
        "granularitas": "bulanan_sql",
        "periode": {"mulai": start.isoformat(), "sampai": end.isoformat()},
        "kandang": selected_kandang or "semua kandang",
        "domains": sorted(selected_domains),
        "data": [month_rows[key] for key in sorted(month_rows)],
        "per_kandang": [per_house_rows[key] for key in sorted(per_house_rows)] if group_by_kandang else [],
        "source_status": {**status, **per_house_status},
        "catatan": "Agregasi dihitung di MariaDB. Sumber gagal tidak dianggap nol; hanya domain yang diperlukan yang ditanyakan.",
    }

def build_question_context(
    session: Session,
    question: str,
    days: int | None = CONTEXT_DAYS,
    start_date: date | None = None,
    end_date: date | None = None,
    planned_domains: set[str] | None = None,
    query_plan: dict[str, Any] | None = None,
    preserve_detail: bool = False,
) -> dict[str, Any]:
    if not question or not question.strip():
        raise ValueError("Pertanyaan tidak boleh kosong.")
    start, end = _resolve_analysis_period(question, days, start_date, end_date)
    period_days = (end - start).days + 1
    houses, directory_status = _house_directory(session)
    selected = _find_house(question, houses)
    is_comparison = _is_comparison_question(question)

    domains = set(planned_domains or _select_query_domains(question))
    allowed_domains = {"ayam", "telur", "pakan", "referensi"}
    domains = domains.intersection(allowed_domains)
    if not domains:
        domains = _select_query_domains(question)

    long_range = period_days > LONG_RANGE_DAYS
    detail_start = max(start, end - timedelta(days=DETAIL_DAYS_FOR_LONG_RANGE - 1)) if long_range else start
    data, statuses = _build_dataset(
        session=session,
        start=start,
        end=end,
        domains=domains,
        selected_kandang=(selected.get("kandang") if selected and not is_comparison else None),
        detail_start=detail_start,
    )

    composed = _compose_context(
        data, houses, selected, detail_start, end, is_comparison=is_comparison,
    )

    # Chat hanya membutuhkan cuplikan ringkas. Scan membutuhkan seluruh baris
    # dalam periode pemantauan agar tidak kehilangan kandang/ayam/tanggal.
    # Jangan menerapkan limit presentasi Chat ketika preserve_detail=True.
    if not preserve_detail:
        default_limit = 30
        per_house_limit = 7 if is_comparison else 3
        for key, value in list(composed.items()):
            if isinstance(value, list) and key != "benchmark_eksternal_isa_brown":
                if key == "umur_semua_kandang":
                    composed[key] = value[:300]
                elif key in {"produksi_telur"}:
                    composed[key] = _limit_per_house(value, per_house=per_house_limit)
                else:
                    composed[key] = value[:default_limit]

    if long_range:
        historical_summary = _build_monthly_sql_summary(
            session=session,
            start=start,
            end=end,
            selected_kandang=(selected.get("kandang") if selected and not is_comparison else None),
            domains=domains,
            group_by_kandang=is_comparison or selected is not None or any(term in _normal(question) for term in ("semua kandang", "seluruh kandang", "per kandang")),
        )
    else:
        historical_summary = _build_period_summary(
            data, None if is_comparison else selected, start, end,
        )

    trend_start = max(start, end - timedelta(days=14))
    trend_end = end - timedelta(days=1)
    trend_summary = _build_14day_trend_summary(data, trend_start, trend_end) if trend_start <= trend_end else {
        "catatan": "Tidak tersedia 14 hari penuh sebelum tanggal akhir dalam periode yang dipilih."
    }

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "database_scope": "Farm / SessionDB1",
        "question": question.strip(),
        "period": {"start": start.isoformat(), "end": end.isoformat(), "days": period_days},
        "selected_domains": sorted(domains),
        "query_plan": {
            "strategy": "farm_domain_context_with_generative_sql_extension",
            "planner": (query_plan or {}).get("planner", "local_intent_fallback"),
            "metrics": (query_plan or {}).get("metrics", []),
            "granularity": (query_plan or {}).get("granularity", "daily" if not long_range else "monthly"),
            "date_filter": {"start": start.isoformat(), "end": end.isoformat()},
            "house_filter": selected.get("kandang") if selected and not is_comparison else None,
            "domains": sorted(domains),
            "historical_aggregation": "mariadb_monthly_aggregate" if long_range else "daily_detail",
            "detail_period": {"start": detail_start.isoformat(), "end": end.isoformat()},
        },
        "selected_kandang": selected,
        "mode_perbandingan": is_comparison,
        "perbandingan_hari_ini_vs_kemarin": _build_today_vs_yesterday_summary(data, end, selected, is_comparison),
        "ringkasan_tren_14_hari": trend_summary,
        "ringkasan_periode_historis": historical_summary,
        "data": composed,
        "source_status": {"directory": directory_status, **statuses},
        "historical_aggregate_status": historical_summary.get("source_status", {}) if long_range else {},
        "data_quality_warnings": [
            f"Sumber {name} gagal dibaca; metrik terkait tidak boleh dianggap nol."
            for name, state in statuses.items() if state.get("status") == "error"
        ] + [
            f"Agregasi historis {name} gagal; angka domain tersebut tidak tersedia."
            for name, state in (historical_summary.get("source_status", {}) if long_range else {}).items()
            if state.get("status") == "error"
        ] + [
            f"Sumber {name} mencapai batas {MAX_ROWS:,} baris; detail sumber dipotong. Ringkasan historis SQL tetap disediakan bila query agregasi berhasil."
            for name, state in statuses.items() if state.get("truncated")
        ],
        "analysis_guidance": {
            "fourteen_day_context": bool(trend_summary.get("rata_rata_per_hari_tercatat")),
            "historical_period_is_unbounded": True,
            "instruction": (
                "Gunakan ringkasan_periode_historis untuk rentang panjang. Detail harian hanya berasal dari detail_period. "
                "Hari tanpa catatan bukan nol. Bandingkan tanggal akhir dengan hari sebelumnya menggunakan tanggal aktual. "
                "Pisahkan fakta database, perhitungan, indikasi, hipotesis, dan rekomendasi."
            ),
        },from __future__ import annotations

import re
import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any
from types import SimpleNamespace

from sqlalchemy.exc import OperationalError
from sqlalchemy import String, Float, and_, case, cast, func, or_, union_all
from sqlmodel import Session, select

from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.ayamklr import Ayamklr
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.datakandang import Datakandang
from app.model.farm.harga import Harga
from app.model.farm.inpayammini import InpAyammini
from app.model.farm.inputhariananakayam import InpHarAnakAyam
from app.model.farm.ketayammkn import KetAyamMkn
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.perubahandataayam import PerubahanDataAyam
from app.model.farm.standartpro import StandartPro
from app.model.farm.telurpro import Telurpro

CONTEXT_DAYS = 14
MAX_ROWS = 50000
LONG_RANGE_DAYS = 45
DETAIL_DAYS_FOR_LONG_RANGE = 14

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
            truncated = len(rows) > MAX_ROWS
            if truncated:
                rows = rows[:MAX_ROWS]
            return rows, {"status": "truncated" if truncated else "ok", "rows": len(rows), "truncated": truncated, "attempts": attempt + 1}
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
        "tiap kandang", "setiap kandang", "per kandang", "seluruh kandang",
        "masing-masing kandang",
    ))


def _select_query_domains(question: str) -> set[str]:
    """Local low-cost query planner; select only operational domains needed."""
    q = _normal(question)
    domains: set[str] = set()
    if any(term in q for term in ("telur", "produksi", "butir", "papan", "ikat", "persen produksi")):
        domains.add("telur")
    if any(term in q for term in ("pakan", "makan", "konsumsi", "feed", "gram per ekor")):
        domains.add("pakan")
    if any(term in q for term in ("mati", "kematian", "sakit", "jual", "populasi", "jumlah ayam", "ayam keluar", "vaksin", "obat", "pengobatan", "umur", "anak ayam")):
        domains.add("ayam")
    if any(term in q for term in ("harga", "biaya", "kapasitas", "standar", "benchmark", "referensi")):
        domains.add("referensi")
    if any(term in q for term in ("seumuran", "sama umur", "bandingkan kandang", "perbandingan kandang")):
        domains.update({"ayam", "telur", "pakan"})
    if any(term in q for term in ("kenapa", "mengapa", "penyebab", "faktor")) and "telur" in domains:
        domains.update({"ayam", "pakan"})

    broad = any(term in q for term in (
        "analisis lengkap", "kondisi kandang", "performa kandang",
        "secara keseluruhan", "semua data", "analisis keseluruhan",
    )) or ("analisis kandang" in q and not domains)
    if broad:
        domains.update({"ayam", "telur", "pakan"})

    # Unclassified free-form questions use a broad safe fallback. The LLM planner
    # may narrow this after the user's cost confirmation.
    return domains or {"ayam", "telur", "pakan", "referensi"}

def _sql_date_at_or_before(column: Any, end: date) -> Any:
    text_column = cast(column, String)
    return or_(
        text_column <= end.isoformat() + " 23:59:59",
        and_(
            text_column.op("REGEXP")(r"^[0-9]{8}$"),
            text_column <= end.strftime("%Y%m%d"),
        ),
    )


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


def _resolve_analysis_period(
    question: str,
    days: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> tuple[date, date]:
    """Resolve explicit dates first, then natural-language duration, then 14-day default."""
    today = date.today()
    if start_date and end_date:
        if start_date > end_date:
            raise ValueError("Tanggal mulai tidak boleh melewati tanggal akhir.")
        if end_date > today:
            raise ValueError("Tanggal akhir tidak boleh melebihi hari ini.")
        return start_date, end_date
    if start_date and not end_date:
        if start_date > today:
            raise ValueError("Tanggal mulai tidak boleh melebihi hari ini.")
        return start_date, today
    if end_date and not start_date:
        if end_date > today:
            raise ValueError("Tanggal akhir tidak boleh melebihi hari ini.")
        return end_date, end_date

    q = _normal(question)
    # Explicit date range: YYYY-MM-DD / DD-MM-YYYY / DD/MM/YYYY.
    date_tokens = re.findall(r"(?<!\d)(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4})(?!\d)", q)
    parsed_dates = [_to_date(token) for token in date_tokens]
    parsed_dates = [value for value in parsed_dates if value is not None]
    if len(parsed_dates) >= 2:
        first, last = parsed_dates[0], parsed_dates[1]
        return (first, last) if first <= last else (last, first)
    if len(parsed_dates) == 1:
        return parsed_dates[0], parsed_dates[0]

    # Indonesian named dates, e.g. "1 Januari 2026 sampai 19 Desember 2026".
    month_names = {
        "januari": 1, "jan": 1, "februari": 2, "feb": 2, "maret": 3, "mar": 3,
        "april": 4, "apr": 4, "mei": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7,
        "agustus": 8, "agu": 8, "ags": 8, "september": 9, "sep": 9,
        "oktober": 10, "okt": 10, "november": 11, "nov": 11,
        "desember": 12, "des": 12,
    }
    named_dates = []
    month_pattern = "|".join(sorted(month_names, key=len, reverse=True))
    for match_named in re.finditer(rf"(?<!\d)(\d{{1,2}})\s+({month_pattern})\s+(\d{{4}})(?!\d)", q):
        try:
            named_dates.append(date(int(match_named.group(3)), month_names[match_named.group(2)], int(match_named.group(1))))
        except ValueError:
            continue
    if len(named_dates) >= 2:
        return (named_dates[0], named_dates[1]) if named_dates[0] <= named_dates[1] else (named_dates[1], named_dates[0])
    if len(named_dates) == 1:
        return named_dates[0], named_dates[0]

    # Relative historical ranges. Months/years use calendar-safe arithmetic.
    # Do not interpret "umur ayam 2 minggu" as a requested historical period.
    match = re.search(r"(\d+)\s*(hari|minggu|bulan|tahun)", q)
    has_period_intent = any(word in q for word in (
        "terakhir", "sebelumnya", "kemarin", "historis", "selama", "analisis",
        "riwayat", "periode", "dalam", "sejak", "bandingkan",
    )) or (match and match.group(2) in {"bulan", "tahun"} and "umur" not in q)
    if match and has_period_intent:
        amount = max(1, int(match.group(1)))
        unit = match.group(2)
        if unit == "hari":
            start = today - timedelta(days=amount - 1)
        elif unit == "minggu":
            start = today - timedelta(days=(amount * 7) - 1)
        else:
            months = amount if unit == "bulan" else amount * 12
            target_month_index = (today.year * 12 + today.month - 1) - months
            target_year, target_month_zero = divmod(target_month_index, 12)
            target_month = target_month_zero + 1
            target_day = min(today.day, calendar.monthrange(target_year, target_month)[1])
            start = date(target_year, target_month, target_day)
        return start, today

    selected_days = max(1, int(days or CONTEXT_DAYS))
    return today - timedelta(days=selected_days), today


def _sql_date_filter(column: Any, start: date, end: date) -> Any:
    """Filter mixed legacy date columns (DATE, DATETIME, ISO text, YYYYMMDD integer)."""
    text_column = cast(column, String)
    iso_start = start.isoformat()
    iso_end = end.isoformat() + " 23:59:59"
    compact_start = int(start.strftime("%Y%m%d"))
    compact_end = int(end.strftime("%Y%m%d"))
    return or_(
        text_column.between(iso_start, iso_end),
        text_column.between(str(compact_start), str(compact_end)),
    )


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
    selected: dict[str, Any] | None = None,
    include_all_houses: bool = False,
) -> dict[str, Any]:
    """Ringkas perbandingan Hari Ini vs Kemarin untuk semua kategori (aman untuk int & NULL)."""
    yesterday = today - timedelta(days=1)
    ayam_by_id = {str(row.ID): row for row in data.get("ayam", []) if getattr(row, "ID", None) is not None}
    selected_name = _normal(selected.get("kandang")) if selected and not include_all_houses else None
    scoped_ids = {key for key, row in ayam_by_id.items() if not selected_name or _normal(getattr(row, "Kandang", "")) == selected_name}

    def _scoped(rows: list[Any], id_field: str = "ID") -> list[Any]:
        if selected_name is None: return rows
        return [row for row in rows if str(getattr(row, id_field, "")) in scoped_ids]

    def _by_day(rows: list[Any], date_field: str, value_fn) -> dict[date, list[Any]]:
        out: dict[date, list[Any]] = {}
        for r in rows:
            dt = _to_date(getattr(r, date_field, None))
            if dt in (today, yesterday):
                out.setdefault(dt, []).append(value_fn(r))
        return out

    klr = _by_day(
        _scoped(data.get("ayamklr", [])),
        "Tgl",
        lambda r: {
            "mati": float(getattr(r, "mati", 0) or 0),
            "sakit": float(getattr(r, "sakit", 0) or 0),
            "jual": float(getattr(r, "jual", 0) or 0),
        },
    )
    telur = _by_day(
        _scoped(data.get("telurpro", [])),
        "Tgl",
        lambda r: float(getattr(r, "Jmlh", 0) or 0),
    )
    pakan_rows = []
    for source_name, amount_fields, id_field in (
        ("inpayamini", ("JmlhMkn", "Jmlh2"), "ID"),
        ("inpharanakayam", ("Makanan", "Jmlh2"), "ID"),
    ):
        for row in data.get(source_name, []):
            amount = sum(float(getattr(row, field, 0) or 0) for field in amount_fields)
            pakan_rows.append((row, amount, source_name))
    pakan: dict[date, list[float]] = {}
    for row, amount, _source in pakan_rows:
        dt = _to_date(getattr(row, "Tgl", None))
        if dt in (today, yesterday):
            pakan.setdefault(dt, []).append(amount)
    # Jenis di KetAyamMkn bertipe int (termasuk 0), jangan pakai `or ""`
    jenis_pakan = _by_day(
        _scoped(data.get("ketayammkn", []), "ID_ayam"),
        "Tgl",
        lambda r: str(getattr(r, "Jenis")).strip() if getattr(r, "Jenis", None) is not None else "",
    )
    vaccine_rows = data.get("ayamvaksin", [])
    if selected_name is not None:
        mini_ids = {str(row.ID_Mini) for row in data.get("ayam", []) if str(row.ID) in scoped_ids and getattr(row, "ID_Mini", None) is not None}
        mini_lookup = {str(row.ID): str(row.ID_kcl) for row in data.get("ayammini", []) if getattr(row, "ID", None) is not None}
        batch_ids = {mini_lookup[mid] for mid in mini_ids if mid in mini_lookup}
        vaccine_rows = [row for row in vaccine_rows if str(getattr(row, "ID_Bsr", "")) in scoped_ids or str(getattr(row, "ID_Mini", "")) in mini_ids or str(getattr(row, "ID_Kcl", "")) in batch_ids]
    vaksin = _by_day(
        vaccine_rows,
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
        for r in vaccine_rows
        if _to_date(getattr(r, "Tgl", None)) is not None
        and _to_date(getattr(r, "Tgl", None)) >= today - timedelta(days=13)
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
        "pakan_tercatat_kg": {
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
) -> dict[str, Any]:
    """14 hari penuh sebelum tanggal akhir; rata-rata hanya dari hari yang tercatat."""
    daily: dict[date, dict[str, float]] = defaultdict(
        lambda: {"telur_butir": 0.0, "mati": 0.0, "sakit": 0.0, "pakan_kg": 0.0}
    )
    egg_days: set[date] = set()
    exit_days: set[date] = set()
    feed_days: set[date] = set()
    for r in data.get("telurpro", []):
        dt = _to_date(getattr(r, "Tgl", None))
        if dt and start <= dt <= end:
            daily[dt]["telur_butir"] += float(getattr(r, "Jmlh", 0) or 0)
            egg_days.add(dt)
    for r in data.get("ayamklr", []):
        dt = _to_date(getattr(r, "Tgl", None))
        if dt and start <= dt <= end:
            daily[dt]["mati"] += float(getattr(r, "mati", 0) or 0)
            daily[dt]["sakit"] += float(getattr(r, "sakit", 0) or 0)
            exit_days.add(dt)
    for source_name, amount_fields in (
        ("inpayamini", ("JmlhMkn", "Jmlh2")),
        ("inpharanakayam", ("Makanan", "Jmlh2")),
    ):
        for row in data.get(source_name, []):
            dt = _to_date(getattr(row, "Tgl", None))
            if dt and start <= dt <= end:
                daily[dt]["pakan_kg"] += sum(float(getattr(row, field, 0) or 0) for field in amount_fields)
                feed_days.add(dt)

    out = [{
        "tanggal": dt.isoformat(),
        "telur_butir": round(values["telur_butir"], 2),
        "mati": int(values["mati"]),
        "sakit": int(values["sakit"]),
        "pakan_kg": round(values["pakan_kg"], 2),
    } for dt, values in sorted(daily.items())]

    def average(field: str, recorded_days: set[date]) -> float | None:
        if not recorded_days:
            return None
        total = sum(daily[dt][field] for dt in recorded_days)
        return round(total / len(recorded_days), 2)

    return {
        "periode_tren_sebelum_tanggal_akhir": {"mulai": start.isoformat(), "sampai": end.isoformat()},
        "jumlah_hari_kalender": max(0, (end - start).days + 1),
        "jumlah_hari_dengan_catatan": {
            "produksi": len(egg_days), "kematian_sakit": len(exit_days), "pakan_tercatat": len(feed_days),
        },
        "rata_rata_per_hari_tercatat": {
            "produksi_telur_butir": average("telur_butir", egg_days),
            "kematian_ekor": average("mati", exit_days),
            "ayam_sakit_ekor": average("sakit", exit_days),
            "pakan_tercatat_kg": average("pakan_kg", feed_days),
        },
        "total_periode": {
            "produksi_telur_butir": round(sum(daily[d]["telur_butir"] for d in egg_days), 2),
            "kematian_ekor": int(sum(daily[d]["mati"] for d in exit_days)),
            "ayam_sakit_ekor": int(sum(daily[d]["sakit"] for d in exit_days)),
            "pakan_tercatat_kg": round(sum(daily[d]["pakan_kg"] for d in feed_days), 2),
        },
        "data_harian_tercatat": out,
        "catatan": "Rata-rata dihitung dari hari yang memiliki catatan; hari tanpa catatan tidak dianggap nol.",
    }


def _build_dataset(
    session: Session,
    start: date,
    end: date,
    domains: set[str],
    selected_kandang: str | None = None,
    detail_start: date | None = None,
) -> tuple[dict[str, list[Any]], dict[str, Any]]:
    data: dict[str, list[Any]] = {
        name: [] for name in (
            "ayam", "ayammini", "mskanakayam",
            "ayamklr", "ayamvaksin", "telurpro",
            "perubahandataayam", "inpayamini", "inpayamini_history",
            "inpharanakayam", "inpharanakayam_history", "ketayammkn",
            "standardpro", "harga", "datakandang",
        )
    }
    status: dict[str, Any] = {}
    # Untuk histori panjang, baris detail hanya diambil untuk 14 hari terakhir.
    # Ringkasan seluruh periode dihitung langsung oleh SQL teragregasi.
    query_start = detail_start or start

    # Keep the full ID-to-house directory for cross-path ambiguity checks.
    # Selected-house scoping is applied to the actual metric queries below and
    # again in _compose_context; truncating this directory would mis-map vaccines.
    ayam_base_query = select(Ayam.__table__)
    house_ayam_ids = select(Ayam.ID)
    house_mini_ids = select(Ayam.ID_Mini).where(Ayam.ID_Mini.is_not(None))
    house_batch_ids = (
        select(Ayammini.ID_kcl)
        .join(Ayam, Ayam.ID_Mini == Ayammini.ID)
        .where(Ayammini.ID_kcl.is_not(None))
    )
    if selected_kandang:
        house_ayam_ids = house_ayam_ids.where(Ayam.Kandang == selected_kandang)
        house_mini_ids = house_mini_ids.where(Ayam.Kandang == selected_kandang)
        house_batch_ids = house_batch_ids.where(Ayam.Kandang == selected_kandang)
    # Keep full mini/batch directories for validating all three vaccine ID paths.
    mini_base_query = select(Ayammini.__table__)
    batch_base_query = select(Mskanakayam.__table__)
    specs = [
        ("ayam", ayam_base_query.limit(MAX_ROWS + 1)),
        ("ayammini", mini_base_query.limit(MAX_ROWS + 1)),
        ("mskanakayam", batch_base_query.limit(MAX_ROWS + 1)),
    ]

    if "ayam" in domains:
        exit_query = select(Ayamklr.__table__).where(_sql_date_filter(Ayamklr.Tgl, query_start, end))
        vaccine_query = select(Ayamvaksin.__table__).where(_sql_date_filter(Ayamvaksin.Tgl, query_start, end))
        population_query = select(PerubahanDataAyam.__table__).where(_sql_date_at_or_before(PerubahanDataAyam.Tgl, end))
        if selected_kandang:
            exit_query = exit_query.where(Ayamklr.ID.in_(house_ayam_ids))
            vaccine_query = vaccine_query.where(or_(
                Ayamvaksin.ID_Bsr.in_(house_ayam_ids),
                Ayamvaksin.ID_Mini.in_(house_mini_ids),
                Ayamvaksin.ID_Kcl.in_(house_batch_ids),
            ))
            population_query = population_query.where(PerubahanDataAyam.ID.in_(house_ayam_ids))
        specs += [
            ("ayamklr", exit_query.order_by(Ayamklr.Tgl.desc()).limit(MAX_ROWS + 1)),
            ("ayamvaksin", vaccine_query.order_by(Ayamvaksin.Tgl.desc()).limit(MAX_ROWS + 1)),
            ("perubahandataayam", population_query.order_by(PerubahanDataAyam.Tgl.desc()).limit(MAX_ROWS + 1)),
        ]

    if "telur" in domains:
        egg_query = select(Telurpro.__table__).where(_sql_date_filter(Telurpro.Tgl, query_start, end))
        if selected_kandang:
            egg_query = egg_query.where(Telurpro.ID.in_(house_ayam_ids))
        specs += [("telurpro", egg_query.order_by(Telurpro.Tgl.desc()).limit(MAX_ROWS + 1))]

    if "pakan" in domains:
        mini_feed_query = select(InpAyammini.__table__).where(_sql_date_filter(InpAyammini.Tgl, query_start, end))
        chick_feed_query = select(InpHarAnakAyam.__table__).where(_sql_date_filter(InpHarAnakAyam.Tgl, query_start, end))
        note_query = select(KetAyamMkn.__table__).where(_sql_date_filter(KetAyamMkn.Tgl, query_start, end))
        if selected_kandang:
            mini_feed_query = mini_feed_query.where(InpAyammini.ID.in_(house_mini_ids))
            chick_feed_query = chick_feed_query.where(InpHarAnakAyam.ID.in_(house_batch_ids))
            note_query = note_query.where(KetAyamMkn.ID_ayam.in_(house_ayam_ids))
        chick_feed_history_query = select(InpHarAnakAyam.__table__).where(
            _sql_date_at_or_before(InpHarAnakAyam.Tgl, end)
        )
        mini_feed_history_query = select(InpAyammini.__table__).where(
            _sql_date_at_or_before(InpAyammini.Tgl, end)
        )
        if selected_kandang:
            chick_feed_history_query = chick_feed_history_query.where(
                InpHarAnakAyam.ID.in_(house_batch_ids)
            )
            mini_feed_history_query = mini_feed_history_query.where(
                InpAyammini.ID.in_(house_mini_ids)
            )
        specs += [
            ("inpayamini", mini_feed_query.order_by(InpAyammini.Tgl.desc()).limit(MAX_ROWS + 1)),
            ("inpayamini_history", mini_feed_history_query.order_by(InpAyammini.Tgl.asc()).limit(MAX_ROWS + 1)),
            ("inpharanakayam", chick_feed_query.order_by(InpHarAnakAyam.Tgl.desc()).limit(MAX_ROWS + 1)),
            # Mortality/sales history is needed to calculate flock population on each feed date.
            ("inpharanakayam_history", chick_feed_history_query.order_by(InpHarAnakAyam.Tgl.asc()).limit(MAX_ROWS + 1)),
            ("ketayammkn", note_query.order_by(KetAyamMkn.Tgl.desc()).limit(MAX_ROWS + 1)),
        ]

    if "referensi" in domains:
        specs += [
            ("harga", select(Harga.__table__).order_by(Harga.Tgl.desc()).limit(200)),
            ("datakandang", select(Datakandang.__table__).limit(200)),
        ]

    if "pakan" in domains or "referensi" in domains:
        specs += [
            ("standardpro", select(StandartPro.__table__).order_by(StandartPro.Day1.asc()).limit(200)),
        ]

    for name, statement in specs:
        rows, state = _safe_query(session, name, statement)
        if state.get("status") == "ok":
            if name in {
                "ayamklr", "ayamvaksin", "telurpro",
                "inpayamini", "inpharanakayam",
                "ketayammkn",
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
    house_by_mini: dict[str, set[str]] = defaultdict(set)
    for ayam_row in data.get("ayam", []):
        if getattr(ayam_row, "ID_Mini", None) is not None and getattr(ayam_row, "Kandang", None):
            house_by_mini[str(ayam_row.ID_Mini)].add(str(ayam_row.Kandang).strip())
    mini_by_batch: dict[str, set[str]] = defaultdict(set)
    for mini_row in data.get("ayammini", []):
        if getattr(mini_row, "ID", None) is not None and getattr(mini_row, "ID_kcl", None) is not None:
            mini_by_batch[str(mini_row.ID_kcl)].add(str(mini_row.ID))

    def vaccine_candidate_houses(row: Any) -> set[str]:
        candidates: set[str] = set()
        direct = ayam_by_id.get(int(row.ID_Bsr)) if getattr(row, "ID_Bsr", None) is not None else None
        if direct and getattr(direct, "Kandang", None):
            candidates.add(str(direct.Kandang).strip())
        if getattr(row, "ID_Mini", None) is not None:
            candidates.update(house_by_mini.get(str(row.ID_Mini), set()))
        if getattr(row, "ID_Kcl", None) is not None:
            for mini_id in mini_by_batch.get(str(row.ID_Kcl), set()):
                candidates.update(house_by_mini.get(mini_id, set()))
        return {value for value in candidates if value}

    vaccine_rows_with_house = []
    for vaccine_row in data.get("ayamvaksin", []):
        candidate_houses = vaccine_candidate_houses(vaccine_row)
        if len(candidate_houses) != 1:
            continue
        mapped_house = next(iter(candidate_houses))
        if house_key and _normal(mapped_house) != house_key:
            continue
        vaccine_rows_with_house.append((vaccine_row, mapped_house))
    vaccines = [row for row, _house in vaccine_rows_with_house]
    vaccine_context_rows = [
        {**_row_dict(row, ("ID_Kcl", "ID_Mini", "ID_Bsr", "Tgl", "Vaksin", "Obat", "BiayaVaksin", "BiayaObat", "PerVaksin", "KetUmum", "PerObat")),
         "Kandang_terpetakan": house}
        for row, house in vaccine_rows_with_house
    ]
    feed_mini = [x for x in data["inpayamini"] if x.ID in mini_ids]
    feed_chick = [x for x in data["inpharanakayam"] if x.ID in batch_ids]
    food_notes = [x for x in data["ketayammkn"] if x.ID_ayam in ayam_ids]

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
        data["standardpro"],
        key=lambda x: (int(x.Day1 or 0), int(x.Day2 or 0)),
    )

    # Deterministic comparison: actual feed kg/day vs StandartPro.Pro1 gram/bird/day.
    # Population = intake count + bonus - recorded mortality through that feed date.
    chick_feed_history = [row for row in data.get("inpharanakayam_history", []) if getattr(row, "ID", None) is not None]
    deaths_by_batch: dict[str, list[tuple[date, float]]] = defaultdict(list)
    for row in chick_feed_history:
        row_date = _to_date(getattr(row, "Tgl", None))
        if row_date:
            try:
                deaths = float(getattr(row, "Mati", 0) or 0)
            except (TypeError, ValueError):
                deaths = 0.0
            deaths_by_batch[str(row.ID)].append((row_date, deaths))
    for values in deaths_by_batch.values():
        values.sort(key=lambda item: item[0])

    mini_losses: dict[str, list[tuple[date, float]]] = defaultdict(list)
    for row in data.get("inpayamini_history", []):
        row_date = _to_date(getattr(row, "Tgl", None))
        if row_date:
            try:
                losses = float(getattr(row, "JmlhKlr", 0) or 0) + float(getattr(row, "JmlhJual", 0) or 0)
            except (TypeError, ValueError):
                losses = 0.0
            mini_losses[str(row.ID)].append((row_date, losses))
    for values in mini_losses.values():
        values.sort(key=lambda item: item[0])

    feed_standard_comparisons = []
    for feed_row in feed_chick:
        batch_id = str(getattr(feed_row, "ID", ""))
        batch = batch_by_id.get(int(batch_id)) if batch_id.isdigit() else None
        feed_date = _to_date(getattr(feed_row, "Tgl", None))
        intake_date = _to_date(getattr(batch, "TglMsk", None)) if batch else None
        if not batch or not feed_date or not intake_date or feed_date < intake_date:
            continue
        age_day = (feed_date - intake_date).days + 1  # tanggal masuk = hari ke-1
        standard = next((row for row in food_standard_rows
            if row.Day1 is not None and row.Day2 is not None
            and int(row.Day1) <= age_day <= int(row.Day2)
            and row.Pro1 is not None and float(row.Pro1) > 0), None)
        if standard is None:
            continue
        try:
            actual_kg = float(getattr(feed_row, "Makanan", None))
            initial_count = float(batch.Jmlh or 0) + float(batch.Bonus or 0)
            cumulative_deaths = sum(death for death_date, death in deaths_by_batch.get(batch_id, []) if death_date <= feed_date)
        except (TypeError, ValueError):
            continue
        population = max(0.0, initial_count - cumulative_deaths)
        if actual_kg < 0 or population <= 0:
            continue
        standard_g = float(standard.Pro1)
        actual_g_per_bird = actual_kg * 1_000_000.0 / population
        expected_kg = standard_g * population / 1_000_000.0
        deviation_pct = ((actual_g_per_bird - standard_g) / standard_g) * 100.0
        feed_standard_comparisons.append({
            "fase": "anak ayam", "id_kcl": batch.ID, "tanggal": feed_date.isoformat(), "umur_hari": age_day,
            "jumlah_ayam_dihitung": round(population, 2),
            "pakan_aktual_kg": round(actual_kg, 4),
            "pakan_aktual_gram_per_ekor": round(actual_g_per_bird, 2),
            "standar_pro1_gram_per_ekor": round(standard_g, 2),
            "standar_pakan_total_kg": round(expected_kg, 4),
            "selisih_pakan_kg": round(actual_kg - expected_kg, 4),
            "selisih_persen": round(deviation_pct, 2),
            "status": "di atas standar" if deviation_pct > 0 else ("di bawah standar" if deviation_pct < 0 else "sesuai standar"),
            "sumber_standar": "StandartPro.Pro1; Day1-Day2; Pro2 tidak digunakan",
        })

    # Mini-stage feed is linked by InpAyamini.ID -> Ayammini.ID -> Mskanakayam.ID.
    for feed_row in feed_mini:
        mini_id = str(getattr(feed_row, "ID", ""))
        mini = mini_by_id.get(int(mini_id)) if mini_id.isdigit() else None
        batch = batch_by_id.get(int(mini.ID_kcl)) if mini and mini.ID_kcl is not None else None
        feed_date = _to_date(getattr(feed_row, "Tgl", None))
        intake_date = _to_date(getattr(batch, "TglMsk", None)) if batch else None
        if not batch or not feed_date or not intake_date or feed_date < intake_date:
            continue
        age_day = (feed_date - intake_date).days + 1
        standard = next((row for row in food_standard_rows
            if row.Day1 is not None and row.Day2 is not None
            and int(row.Day1) <= age_day <= int(row.Day2)
            and row.Pro1 is not None and float(row.Pro1) > 0), None)
        if standard is None:
            continue
        try:
            actual_kg = float(getattr(feed_row, "JmlhMkn", None))
            initial_count = float(batch.Jmlh or 0) + float(batch.Bonus or 0)
            chick_deaths = sum(death for death_date, death in deaths_by_batch.get(str(batch.ID), []) if death_date <= feed_date)
            mini_exit = sum(loss for loss_date, loss in mini_losses.get(mini_id, []) if loss_date <= feed_date)
        except (TypeError, ValueError):
            continue
        population = max(0.0, initial_count - chick_deaths - mini_exit)
        if actual_kg < 0 or population <= 0:
            continue
        standard_g = float(standard.Pro1)
        actual_g_per_bird = actual_kg * 1_000_000.0 / population
        expected_kg = standard_g * population / 1_000_000.0
        deviation_pct = ((actual_g_per_bird - standard_g) / standard_g) * 100.0
        feed_standard_comparisons.append({
            "fase": "ayam mini", "id_mini": mini.ID, "id_kcl": batch.ID,
            "tanggal": feed_date.isoformat(), "umur_hari": age_day,
            "jumlah_ayam_dihitung": round(population, 2),
            "pakan_aktual_kg": round(actual_kg, 4),
            "pakan_aktual_gram_per_ekor": round(actual_g_per_bird, 2),
            "standar_pro1_gram_per_ekor": round(standard_g, 2),
            "standar_pakan_total_kg": round(expected_kg, 4),
            "selisih_pakan_kg": round(actual_kg - expected_kg, 4),
            "selisih_persen": round(deviation_pct, 2),
            "status": "di atas standar" if deviation_pct > 0 else ("di bawah standar" if deviation_pct < 0 else "sesuai standar"),
            "sumber_standar": "StandartPro.Pro1; Day1-Day2; Pro2 tidak digunakan",
        })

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

    # Tidak ada tabel konsumsi pakan ayam dewasa pada allowlist Farm; jangan mengarang angkanya.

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
        "vaksin": vaccine_context_rows,
        "pakan_ayammini": [_row_dict(x, ("ID", "Tgl", "JmlhMkn", "JmlhKlr", "Ket", "JmlhJual", "Makanan2", "Jmlh2")) for x in feed_mini],
        "pakan_anak_ayam": [_row_dict(x, ("ID", "Tgl", "Mati", "Jenis2", "Ket", "Makanan", "Jmlh2")) for x in feed_chick],
        "perbandingan_standar_pakan": feed_standard_comparisons,
        "catatan_jenis_pakan": [_row_dict(x, ("ID_ayam", "Tgl", "Jenis")) for x in food_notes],
        "standar_pakan_internal": [_row_dict(x, ("Day1", "Day2", "Pro1")) for x in food_standard_rows],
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
            "Ayamvaksin.ID_Kcl = Mskanakayam.ID; Ayamvaksin.ID_Mini = Ayammini.ID; Ayamvaksin.ID_Bsr = Ayam.ID. Catatan hanya dipetakan jika gabungan tiga jalur ID menunjuk tepat satu kandang.",
            "Ayamklr.ID = Ayam.ID; mati, sakit, jual dibaca terpisah.",
            "Pakan yang tersedia berasal dari InpAyamini dan InpHarAnakAyam dalam kg; KetAyamMkn adalah catatan jenis pakan.",
            "StandartPro.Day1-Day2 adalah rentang umur hari; Pro1 adalah standar pakan gram/ekor/hari. Pro2 tidak digunakan.",
            "KetAyamMkn.ID_ayam = Ayam.ID; Tgl tanggal makan dan Jenis (int) kode jenis pakan.",
        ],
        "scope_tabel": [
            "Telurpro", "Ayamvaksin", "Ayamklr", "Ayam", "Ayammini",
            "InpAyamini", "InpHarAnakAyam", "Mskanakayam", "StandartPro",
            "KetAyamMkn", "Harga", "Datakandang", "PerubahanDataAyam",
        ],
    }


def _build_period_summary(data: dict[str, list[Any]], selected: dict[str, Any] | None, start: date, end: date) -> dict[str, Any]:
    ayam_by_id = {str(row.ID): row for row in data.get("ayam", []) if getattr(row, "ID", None) is not None}
    selected_name = _normal(selected.get("kandang")) if selected else None
    selected_ids = {key for key, row in ayam_by_id.items() if not selected_name or _normal(getattr(row, "Kandang", "")) == selected_name}
    selected_mini_ids = {str(row.ID_Mini) for key, row in ayam_by_id.items() if key in selected_ids and getattr(row, "ID_Mini", None) is not None}
    mini_to_batch = {str(row.ID): str(row.ID_kcl) for row in data.get("ayammini", []) if getattr(row, "ID", None) is not None and getattr(row, "ID_kcl", None) is not None}
    selected_batch_ids = {mini_to_batch[value] for value in selected_mini_ids if value in mini_to_batch}
    monthly: dict[str, dict[str, float]] = {}

    def bucket(value: Any) -> dict[str, float] | None:
        dt = _to_date(value)
        if not dt or not (start <= dt <= end):
            return None
        key = dt.strftime("%Y-%m")
        return monthly.setdefault(key, {
            "produksi_telur_butir": 0.0, "catatan_produksi": 0.0,
            "mati_ekor": 0.0, "sakit_ekor": 0.0, "jual_ekor": 0.0,
            "pakan_ayammini_utama_kg": 0.0, "pakan_ayammini_kedua_kg": 0.0,
            "pakan_anak_ayam_kg": 0.0, "catatan_vaksin": 0.0, "catatan_obat": 0.0,
        })

    for row in data.get("telurpro", []):
        if str(getattr(row, "ID", "")) not in selected_ids: continue
        item = bucket(getattr(row, "Tgl", None))
        if item is not None:
            item["produksi_telur_butir"] += float(getattr(row, "Jmlh", 0) or 0)
            item["catatan_produksi"] += 1
    for row in data.get("ayamklr", []):
        if str(getattr(row, "ID", "")) not in selected_ids: continue
        item = bucket(getattr(row, "Tgl", None))
        if item is not None:
            for field in ("mati", "sakit", "jual"):
                item[f"{field}_ekor"] += float(getattr(row, field, 0) or 0)
    for row in data.get("inpayamini", []):
        if str(getattr(row, "ID", "")) not in selected_mini_ids: continue
        item = bucket(getattr(row, "Tgl", None))
        if item is not None:
            item["pakan_ayammini_utama_kg"] += float(getattr(row, "JmlhMkn", 0) or 0)
            item["pakan_ayammini_kedua_kg"] += float(getattr(row, "Jmlh2", 0) or 0)
    for row in data.get("inpharanakayam", []):
        if str(getattr(row, "ID", "")) not in selected_batch_ids: continue
        item = bucket(getattr(row, "Tgl", None))
        if item is not None:
            item["pakan_anak_ayam_kg"] += float(getattr(row, "Makanan", 0) or 0)
    per_house_vaccine: dict[tuple[str, str], dict[str, Any]] = {}
    unmapped_vaccine_records = 0
    house_by_mini: dict[str, set[str]] = defaultdict(set)
    mini_by_batch: dict[str, set[str]] = defaultdict(set)
    for ayam in data.get("ayam", []):
        if ayam.ID_Mini is not None and ayam.Kandang:
            house_by_mini[str(ayam.ID_Mini)].add(str(ayam.Kandang).strip())
    for mini in data.get("ayammini", []):
        if mini.ID is not None and mini.ID_kcl is not None:
            mini_by_batch[str(mini.ID_kcl)].add(str(mini.ID))

    def candidate_houses_for_vaccine(row: Any) -> set[str]:
        candidates: set[str] = set()
        direct = ayam_by_id.get(str(row.ID_Bsr)) if getattr(row, "ID_Bsr", None) is not None else None
        if direct and getattr(direct, "Kandang", None):
            candidates.add(str(direct.Kandang).strip())
        if getattr(row, "ID_Mini", None) is not None:
            candidates.update(house_by_mini.get(str(row.ID_Mini), set()))
        if getattr(row, "ID_Kcl", None) is not None:
            for mini_id in mini_by_batch.get(str(row.ID_Kcl), set()):
                candidates.update(house_by_mini.get(mini_id, set()))
        return {value for value in candidates if value}

    for row in data.get("ayamvaksin", []):
        has_vaccine = bool(str(getattr(row, "Vaksin", "") or "").strip())
        has_medicine = bool(str(getattr(row, "Obat", "") or "").strip())
        if not (has_vaccine or has_medicine):
            continue
        # Global period totals count each source row once.
        if not (
            str(getattr(row, "ID_Bsr", "")) in selected_ids
            or str(getattr(row, "ID_Mini", "")) in selected_mini_ids
            or str(getattr(row, "ID_Kcl", "")) in selected_batch_ids
        ):
            continue
        candidate_houses = candidate_houses_for_vaccine(row)
        # Farm-wide totals count each source row once. A selected-house total only
        # accepts records whose three ID paths resolve uniquely to that house.
        if selected_name is None or {_normal(value) for value in candidate_houses} == {selected_name}:
            item = bucket(getattr(row, "Tgl", None))
            if item is not None:
                if str(getattr(row, "Vaksin", "") or "").strip(): item["catatan_vaksin"] += 1
                if str(getattr(row, "Obat", "") or "").strip(): item["catatan_obat"] += 1

        dt = _to_date(getattr(row, "Tgl", None))
        if len(candidate_houses) != 1 or dt is None:
            unmapped_vaccine_records += 1
            continue
        house = next(iter(candidate_houses))
        key = (dt.strftime("%Y-%m"), house.casefold())
        target = per_house_vaccine.setdefault(key, {
            "bulan": key[0], "kandang": house,
            "jumlah_catatan_vaksin": 0, "jumlah_catatan_obat": 0,
        })
        if str(getattr(row, "Vaksin", "") or "").strip():
            target["jumlah_catatan_vaksin"] += 1
        if str(getattr(row, "Obat", "") or "").strip():
            target["jumlah_catatan_obat"] += 1

    return {
        "granularitas": "bulanan",
        "periode": {"mulai": start.isoformat(), "sampai": end.isoformat()},
        "kandang": selected.get("kandang") if selected else "semua kandang",
        "data": [{"bulan": key, **{k: round(v, 3) for k, v in values.items()}} for key, values in sorted(monthly.items())],
        "vaksin_obat_per_kandang": [per_house_vaccine[key] for key in sorted(per_house_vaccine)],
        "catatan_vaksin_obat_tidak_terpetakan": unmapped_vaccine_records,
        "aturan_pemetaan_vaksin_obat": "Satu catatan dihitung satu kali; tiga jalur ID_Bsr, ID_Mini, ID_Kcl harus menunjuk ke satu kandang unik. Data ambigu tidak dibagikan ke kandang mana pun.",
    }



def _sql_month_expression(column: Any) -> Any:
    """Normalize DATE/DATETIME/ISO text/yyyymmdd values to YYYY-MM in MariaDB."""
    raw = cast(column, String)
    normalized = case(
        (raw.op("REGEXP")(r"^[0-9]{8}$"), func.str_to_date(raw, "%Y%m%d")),
        else_=func.str_to_date(func.left(raw, 10), "%Y-%m-%d"),
    )
    return func.date_format(normalized, "%Y-%m")


def _build_monthly_sql_summary(
    session: Session,
    start: date,
    end: date,
    selected_kandang: str | None = None,
    domains: set[str] | None = None,
    group_by_kandang: bool = False,
) -> dict[str, Any]:
    """Aggregate long-range operational facts inside MariaDB, not in model context."""
    selected_domains = set(domains or {"ayam", "telur", "pakan"})
    month_rows: dict[str, dict[str, Any]] = {}
    status: dict[str, Any] = {}
    ayam_ids = select(Ayam.ID)
    if selected_kandang:
        ayam_ids = ayam_ids.where(Ayam.Kandang == selected_kandang)

    def run(label: str, statement: Any, fields: tuple[str, ...]) -> None:
        rows, state = _safe_query(session, label, statement)
        status[label] = state
        if state.get("status") != "ok":
            return
        for row in rows:
            month = str(getattr(row, "bulan", "") or "")
            if not month:
                continue
            item = month_rows.setdefault(month, {"bulan": month})
            for field in fields:
                value = getattr(row, field, None)
                if value is None:
                    continue
                try:
                    item[field] = round(float(item.get(field, 0) or 0) + float(value), 3)
                except (TypeError, ValueError):
                    continue

    if "telur" in selected_domains:
        egg = select(
            _sql_month_expression(Telurpro.Tgl).label("bulan"),
            func.sum(cast(Telurpro.Jmlh, Float)).label("telur_butir"),
            func.avg(cast(Telurpro.Persen, Float)).label("persen_rata_rata"),
            func.count(Telurpro.ID).label("catatan_produksi"),
        ).where(_sql_date_filter(Telurpro.Tgl, start, end))
        if selected_kandang:
            egg = egg.where(Telurpro.ID.in_(ayam_ids))
        egg = egg.group_by(_sql_month_expression(Telurpro.Tgl)).order_by(_sql_month_expression(Telurpro.Tgl))
        run("monthly_telur", egg, ("telur_butir", "persen_rata_rata", "catatan_produksi"))

    if "ayam" in selected_domains:
        if not selected_kandang:
            vaccine_total = select(
                _sql_month_expression(Ayamvaksin.Tgl).label("bulan"),
                func.sum(case((and_(Ayamvaksin.Vaksin.is_not(None), func.length(func.trim(Ayamvaksin.Vaksin)) > 0), 1), else_=0)).label("jumlah_catatan_vaksin"),
                func.sum(case((and_(Ayamvaksin.Obat.is_not(None), func.length(func.trim(Ayamvaksin.Obat)) > 0), 1), else_=0)).label("jumlah_catatan_obat"),
                func.count(Ayamvaksin.Tgl).label("jumlah_catatan_vaksin_obat"),
            ).where(_sql_date_filter(Ayamvaksin.Tgl, start, end))
            vaccine_total = vaccine_total.group_by(_sql_month_expression(Ayamvaksin.Tgl)).order_by(_sql_month_expression(Ayamvaksin.Tgl))
            run("monthly_vaksin_obat_total_farm", vaccine_total, ("jumlah_catatan_vaksin", "jumlah_catatan_obat", "jumlah_catatan_vaksin_obat"))

        exits = select(
            _sql_month_expression(Ayamklr.Tgl).label("bulan"),
            func.sum(cast(Ayamklr.mati, Float)).label("mati_ekor"),
            func.sum(cast(Ayamklr.sakit, Float)).label("sakit_ekor"),
            func.sum(cast(Ayamklr.jual, Float)).label("jual_ekor"),
            func.count(Ayamklr.ID).label("catatan_keluar"),
        ).where(_sql_date_filter(Ayamklr.Tgl, start, end))
        if selected_kandang:
            exits = exits.where(Ayamklr.ID.in_(ayam_ids))
        exits = exits.group_by(_sql_month_expression(Ayamklr.Tgl)).order_by(_sql_month_expression(Ayamklr.Tgl))
        run("monthly_ayam_keluar", exits, ("mati_ekor", "sakit_ekor", "jual_ekor", "catatan_keluar"))

        mini_ids = select(Ayammini.ID)
        batch_ids = select(Mskanakayam.ID).join(Ayammini, Ayammini.ID_kcl == Mskanakayam.ID)
        if selected_kandang:
            mini_ids = mini_ids.join(Ayam, Ayam.ID_Mini == Ayammini.ID).where(Ayam.Kandang == selected_kandang)
            batch_ids = batch_ids.join(Ayam, Ayam.ID_Mini == Ayammini.ID).where(Ayam.Kandang == selected_kandang)
        vaccine = select(
            _sql_month_expression(Ayamvaksin.Tgl).label("bulan"),
            func.sum(case((and_(Ayamvaksin.Vaksin.is_not(None), Ayamvaksin.Vaksin != ""), 1), else_=0)).label("jumlah_catatan_vaksin"),
            func.sum(case((and_(Ayamvaksin.Obat.is_not(None), Ayamvaksin.Obat != ""), 1), else_=0)).label("jumlah_catatan_obat"),
            func.count(Ayamvaksin.Tgl).label("catatan_vaksin_obat"),
        ).where(_sql_date_filter(Ayamvaksin.Tgl, start, end))
        if selected_kandang:
            vaccine = vaccine.where(or_(
                Ayamvaksin.ID_Bsr.in_(ayam_ids),
                Ayamvaksin.ID_Mini.in_(mini_ids),
                Ayamvaksin.ID_Kcl.in_(batch_ids),
            ))
        vaccine = vaccine.group_by(_sql_month_expression(Ayamvaksin.Tgl)).order_by(_sql_month_expression(Ayamvaksin.Tgl))
        run("monthly_vaksin_obat", vaccine, ("jumlah_catatan_vaksin", "jumlah_catatan_obat", "catatan_vaksin_obat"))

    if "pakan" in selected_domains:
        mini_ids = select(Ayammini.ID)
        batch_ids = select(Mskanakayam.ID).join(Ayammini, Ayammini.ID_kcl == Mskanakayam.ID)
        if selected_kandang:
            mini_ids = mini_ids.join(Ayam, Ayam.ID_Mini == Ayammini.ID).where(Ayam.Kandang == selected_kandang)
            batch_ids = batch_ids.join(Ayam, Ayam.ID_Mini == Ayammini.ID).where(Ayam.Kandang == selected_kandang)
        mini_feed = select(
            _sql_month_expression(InpAyammini.Tgl).label("bulan"),
            func.sum(cast(InpAyammini.JmlhMkn, Float)).label("pakan_ayammini_kg"),
            func.sum(cast(InpAyammini.Jmlh2, Float)).label("pakan_ayammini_kedua_kg"),
            func.count(InpAyammini.ID).label("catatan_pakan_ayammini"),
        ).where(_sql_date_filter(InpAyammini.Tgl, start, end))
        if selected_kandang:
            mini_feed = mini_feed.where(InpAyammini.ID.in_(mini_ids))
        mini_feed = mini_feed.group_by(_sql_month_expression(InpAyammini.Tgl)).order_by(_sql_month_expression(InpAyammini.Tgl))
        run("monthly_pakan_ayammini", mini_feed, ("pakan_ayammini_kg", "pakan_ayammini_kedua_kg", "catatan_pakan_ayammini"))

        chick_feed = select(
            _sql_month_expression(InpHarAnakAyam.Tgl).label("bulan"),
            func.sum(cast(InpHarAnakAyam.Makanan, Float)).label("pakan_anak_ayam_kg"),
            func.sum(cast(InpHarAnakAyam.Mati, Float)).label("mati_anak_ayam_ekor"),
            func.count(InpHarAnakAyam.ID).label("catatan_anak_ayam"),
        ).where(_sql_date_filter(InpHarAnakAyam.Tgl, start, end))
        if selected_kandang:
            chick_feed = chick_feed.where(InpHarAnakAyam.ID.in_(batch_ids))
        chick_feed = chick_feed.group_by(_sql_month_expression(InpHarAnakAyam.Tgl)).order_by(_sql_month_expression(InpHarAnakAyam.Tgl))
        run("monthly_pakan_anak_ayam", chick_feed, ("pakan_anak_ayam_kg", "mati_anak_ayam_ekor", "catatan_anak_ayam"))

    per_house_rows: dict[tuple[str, str], dict[str, Any]] = {}
    per_house_status: dict[str, Any] = {}
    if group_by_kandang:
        def run_per_house(label: str, statement: Any, fields: tuple[str, ...]) -> None:
            rows, state = _safe_query(session, label, statement)
            per_house_status[label] = state
            if state.get("status") != "ok":
                return
            for row in rows:
                month = str(getattr(row, "bulan", "") or "")
                house = str(getattr(row, "kandang", "") or "").strip()
                if not month or not house:
                    continue
                item = per_house_rows.setdefault((month, house.casefold()), {"bulan": month, "kandang": house})
                for field in fields:
                    value = getattr(row, field, None)
                    if value is None:
                        continue
                    try:
                        item[field] = round(float(item.get(field, 0) or 0) + float(value), 3)
                    except (TypeError, ValueError):
                        pass

        if "telur" in selected_domains:
            per_house_egg = select(
                _sql_month_expression(Telurpro.Tgl).label("bulan"),
                Ayam.Kandang.label("kandang"),
                func.sum(cast(Telurpro.Jmlh, Float)).label("telur_butir"),
                func.avg(cast(Telurpro.Persen, Float)).label("persen_rata_rata"),
            ).select_from(Telurpro.__table__.join(Ayam.__table__, Telurpro.ID == Ayam.ID))
            per_house_egg = per_house_egg.where(_sql_date_filter(Telurpro.Tgl, start, end))
            if selected_kandang:
                per_house_egg = per_house_egg.where(Ayam.Kandang == selected_kandang)
            per_house_egg = per_house_egg.group_by(_sql_month_expression(Telurpro.Tgl), Ayam.Kandang)
            run_per_house("monthly_house_telur", per_house_egg, ("telur_butir", "persen_rata_rata"))

        if "ayam" in selected_domains:
            per_house_exit = select(
                _sql_month_expression(Ayamklr.Tgl).label("bulan"),
                Ayam.Kandang.label("kandang"),
                func.sum(cast(Ayamklr.mati, Float)).label("mati_ekor"),
                func.sum(cast(Ayamklr.sakit, Float)).label("sakit_ekor"),
                func.sum(cast(Ayamklr.jual, Float)).label("jual_ekor"),
            ).select_from(Ayamklr.__table__.join(Ayam.__table__, Ayamklr.ID == Ayam.ID))
            per_house_exit = per_house_exit.where(_sql_date_filter(Ayamklr.Tgl, start, end))
            if selected_kandang:
                per_house_exit = per_house_exit.where(Ayam.Kandang == selected_kandang)
            per_house_exit = per_house_exit.group_by(_sql_month_expression(Ayamklr.Tgl), Ayam.Kandang)
            run_per_house("monthly_house_ayam_keluar", per_house_exit, ("mati_ekor", "sakit_ekor", "jual_ekor"))

        if "pakan" in selected_domains:
            # Pakan ayam mini dikelompokkan melalui Ayam.ID_Mini -> Ayammini.ID.
            mini_house_map = (
                select(
                    Ayam.ID_Mini.label("id_mini"),
                    func.min(Ayam.Kandang).label("kandang"),
                )
                .where(Ayam.ID_Mini.is_not(None), Ayam.Kandang.is_not(None))
                .group_by(Ayam.ID_Mini)
                .having(func.count(func.distinct(Ayam.Kandang)) == 1)
                .subquery()
            )
            per_house_mini_feed = select(
                _sql_month_expression(InpAyammini.Tgl).label("bulan"),
                mini_house_map.c.kandang.label("kandang"),
                func.sum(cast(InpAyammini.JmlhMkn, Float)).label("pakan_ayammini_kg"),
                func.sum(cast(InpAyammini.Jmlh2, Float)).label("pakan_ayammini_kedua_kg"),
            ).select_from(
                InpAyammini.__table__
                .join(Ayammini.__table__, cast(InpAyammini.ID, String) == cast(Ayammini.ID, String))
                .join(mini_house_map, cast(Ayammini.ID, String) == cast(mini_house_map.c.id_mini, String))
            )
            per_house_mini_feed = per_house_mini_feed.where(_sql_date_filter(InpAyammini.Tgl, start, end))
            if selected_kandang:
                per_house_mini_feed = per_house_mini_feed.where(mini_house_map.c.kandang == selected_kandang)
            per_house_mini_feed = per_house_mini_feed.group_by(_sql_month_expression(InpAyammini.Tgl), mini_house_map.c.kandang)
            run_per_house("monthly_house_pakan_ayammini", per_house_mini_feed, ("pakan_ayammini_kg", "pakan_ayammini_kedua_kg"))

            # Pakan anak ayam: InpHarAnakAyam.ID -> Mskanakayam.ID <- Ayammini.ID_kcl.
            batch_house_map = (
                select(
                    Ayammini.ID_kcl.label("id_kcl"),
                    func.min(Ayam.Kandang).label("kandang"),
                )
                .select_from(Ayammini.__table__.join(
                    Ayam.__table__, cast(Ayam.ID_Mini, String) == cast(Ayammini.ID, String)
                ))
                .where(Ayammini.ID_kcl.is_not(None), Ayam.Kandang.is_not(None))
                .group_by(Ayammini.ID_kcl)
                .having(func.count(func.distinct(Ayam.Kandang)) == 1)
                .subquery()
            )
            per_house_chick_feed = select(
                _sql_month_expression(InpHarAnakAyam.Tgl).label("bulan"),
                batch_house_map.c.kandang.label("kandang"),
                func.sum(cast(InpHarAnakAyam.Makanan, Float)).label("pakan_anak_ayam_kg"),
                func.sum(cast(InpHarAnakAyam.Mati, Float)).label("mati_anak_ayam_ekor"),
            ).select_from(
                InpHarAnakAyam.__table__
                .join(Mskanakayam.__table__, cast(InpHarAnakAyam.ID, String) == cast(Mskanakayam.ID, String))
                .join(batch_house_map, cast(Mskanakayam.ID, String) == cast(batch_house_map.c.id_kcl, String))
            )
            per_house_chick_feed = per_house_chick_feed.where(_sql_date_filter(InpHarAnakAyam.Tgl, start, end))
            if selected_kandang:
                per_house_chick_feed = per_house_chick_feed.where(batch_house_map.c.kandang == selected_kandang)
            per_house_chick_feed = per_house_chick_feed.group_by(_sql_month_expression(InpHarAnakAyam.Tgl), batch_house_map.c.kandang)
            run_per_house("monthly_house_pakan_anak_ayam", per_house_chick_feed, ("pakan_anak_ayam_kg", "mati_anak_ayam_ekor"))

        if "ayam" in selected_domains:
            # Map each vaccine row through all three supported ID paths. A row is
            # assigned only when every valid path resolves to exactly one kandang.
            vaccine_key_columns = (
                Ayamvaksin.ID_Kcl.label("id_kcl"),
                Ayamvaksin.ID_Mini.label("id_mini"),
                Ayamvaksin.ID_Bsr.label("id_bsr"),
                Ayamvaksin.Tgl.label("tgl"),
            )
            vaccine_candidates = union_all(
                select(*vaccine_key_columns, Ayam.Kandang.label("kandang"))
                .select_from(Ayamvaksin.__table__.join(
                    Ayam.__table__, cast(Ayamvaksin.ID_Bsr, String) == cast(Ayam.ID, String)
                ))
                .where(Ayamvaksin.ID_Bsr.is_not(None), Ayam.Kandang.is_not(None)),
                select(*vaccine_key_columns, Ayam.Kandang.label("kandang"))
                .select_from(
                    Ayamvaksin.__table__
                    .join(Ayammini.__table__, cast(Ayamvaksin.ID_Mini, String) == cast(Ayammini.ID, String))
                    .join(Ayam.__table__, cast(Ayam.ID_Mini, String) == cast(Ayammini.ID, String))
                )
                .where(Ayamvaksin.ID_Mini.is_not(None), Ayam.Kandang.is_not(None)),
                select(*vaccine_key_columns, Ayam.Kandang.label("kandang"))
                .select_from(
                    Ayamvaksin.__table__
                    .join(Mskanakayam.__table__, cast(Ayamvaksin.ID_Kcl, String) == cast(Mskanakayam.ID, String))
                    .join(Ayammini.__table__, cast(Ayammini.ID_kcl, String) == cast(Mskanakayam.ID, String))
                    .join(Ayam.__table__, cast(Ayam.ID_Mini, String) == cast(Ayammini.ID, String))
                )
                .where(Ayamvaksin.ID_Kcl.is_not(None), Ayam.Kandang.is_not(None)),
            ).subquery()
            vaccine_house_map = (
                select(
                    vaccine_candidates.c.id_kcl,
                    vaccine_candidates.c.id_mini,
                    vaccine_candidates.c.id_bsr,
                    vaccine_candidates.c.tgl,
                    func.min(vaccine_candidates.c.kandang).label("kandang"),
                )
                .group_by(
                    vaccine_candidates.c.id_kcl,
                    vaccine_candidates.c.id_mini,
                    vaccine_candidates.c.id_bsr,
                    vaccine_candidates.c.tgl,
                )
                .having(func.count(func.distinct(vaccine_candidates.c.kandang)) == 1)
                .subquery()
            )
            vaccine_join = Ayamvaksin.__table__.join(
                vaccine_house_map,
                and_(
                    Ayamvaksin.ID_Kcl.is_not_distinct_from(vaccine_house_map.c.id_kcl),
                    Ayamvaksin.ID_Mini.is_not_distinct_from(vaccine_house_map.c.id_mini),
                    Ayamvaksin.ID_Bsr.is_not_distinct_from(vaccine_house_map.c.id_bsr),
                    Ayamvaksin.Tgl == vaccine_house_map.c.tgl,
                ),
            )
            per_house_vaccine = select(
                _sql_month_expression(Ayamvaksin.Tgl).label("bulan"),
                vaccine_house_map.c.kandang.label("kandang"),
                func.sum(case((and_(Ayamvaksin.Vaksin.is_not(None), Ayamvaksin.Vaksin != ""), 1), else_=0)).label("jumlah_catatan_vaksin"),
                func.sum(case((and_(Ayamvaksin.Obat.is_not(None), Ayamvaksin.Obat != ""), 1), else_=0)).label("jumlah_catatan_obat"),
            ).select_from(vaccine_join)
            per_house_vaccine = per_house_vaccine.where(_sql_date_filter(Ayamvaksin.Tgl, start, end))
            if selected_kandang:
                per_house_vaccine = per_house_vaccine.where(vaccine_house_map.c.kandang == selected_kandang)
            per_house_vaccine = per_house_vaccine.group_by(
                _sql_month_expression(Ayamvaksin.Tgl), vaccine_house_map.c.kandang
            )
            run_per_house("monthly_house_vaksin_obat", per_house_vaccine, ("jumlah_catatan_vaksin", "jumlah_catatan_obat"))

    return {
        "granularitas": "bulanan_sql",
        "periode": {"mulai": start.isoformat(), "sampai": end.isoformat()},
        "kandang": selected_kandang or "semua kandang",
        "domains": sorted(selected_domains),
        "data": [month_rows[key] for key in sorted(month_rows)],
        "per_kandang": [per_house_rows[key] for key in sorted(per_house_rows)] if group_by_kandang else [],
        "source_status": {**status, **per_house_status},
        "catatan": "Agregasi dihitung di MariaDB. Sumber gagal tidak dianggap nol; hanya domain yang diperlukan yang ditanyakan.",
    }

def _build_26_week_house_production_summary(
    session: Session,
    start: date,
    end: date,
    selected_kandang: str | None = None,
) -> dict[str, Any]:
    """Rata-rata persen produksi per kandang per minggu: SUM(Persen) / 7.

    Persen diambil langsung dari Telurpro, dikelompokkan menurut kandang dan
    blok 7 hari sejak tanggal awal periode. Tidak menggunakan Jmlh atau Pro1.
    """
    text_date = cast(Telurpro.Tgl, String)
    parsed_date = case(
        (text_date.op("REGEXP")(r"^[0-9]{8}$"), func.str_to_date(text_date, "%Y%m%d")),
        else_=func.date(text_date),
    )
    week_number = (func.floor(func.datediff(parsed_date, start.isoformat()) / 7) + 1).label("minggu_ke")
    stmt = select(
        Ayam.Kandang.label("kandang"),
        week_number,
        func.sum(cast(Telurpro.Persen, Float)).label("jumlah_persen"),
        func.count(func.distinct(parsed_date)).label("jumlah_tanggal_tercatat"),
        func.count(Telurpro.Persen).label("jumlah_baris_persen"),
        func.min(parsed_date).label("tanggal_awal_data"),
        func.max(parsed_date).label("tanggal_akhir_data"),
    ).select_from(
        Telurpro.__table__.join(Ayam.__table__, Telurpro.ID == Ayam.ID)
    ).where(
        _sql_date_filter(Telurpro.Tgl, start, end),
        Telurpro.Persen.is_not(None),
        Ayam.Kandang.is_not(None),
    )
    if selected_kandang:
        stmt = stmt.where(Ayam.Kandang == selected_kandang)
    stmt = stmt.group_by(Ayam.Kandang, week_number).order_by(Ayam.Kandang, week_number)

    rows, state = _safe_query(session, "weekly_house_telur_persen", stmt)
    if state.get("status") != "ok":
        return {
            "metode": "SUM(Telurpro.Persen) / 7 per kandang per minggu",
            "periode": {"mulai": start.isoformat(), "sampai": end.isoformat()},
            "status": "error", "source_status": state,
            "tabel_mingguan": [], "peringkat_kandang": [],
            "catatan": "Rata-rata tidak dihitung karena query Telurpro.Persen gagal.",
        }

    weeks_total = max(1, ((end - start).days + 1 + 6) // 7)
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        house = str(getattr(row, "kandang", "") or "").strip()
        if not house:
            continue
        week = int(getattr(row, "minggu_ke", 0) or 0)
        if week < 1 or week > weeks_total:
            continue
        total = float(getattr(row, "jumlah_persen", 0) or 0)
        recorded_dates = int(getattr(row, "jumlah_tanggal_tercatat", 0) or 0)
        entry = grouped.setdefault(house, {"kandang": house, "mingguan": [], "total_persen": 0.0})
        week_start = start + timedelta(days=(week - 1) * 7)
        week_end = min(end, week_start + timedelta(days=6))
        avg = total / 7.0
        entry["mingguan"].append({
            "minggu_ke": week,
            "tanggal_mulai": week_start.isoformat(),
            "tanggal_selesai": week_end.isoformat(),
            "jumlah_persen": round(total, 4),
            "rata_rata_persen_per_hari": round(avg, 4),
            "tanggal_tercatat": recorded_dates,
            "hari_dalam_minggu": (week_end - week_start).days + 1,
            "cakupan_lengkap": recorded_dates == (week_end - week_start).days + 1,
        })
        entry["total_persen"] += total

    weekly_table = []
    ranking = []
    for house, entry in grouped.items():
        week_values = entry["mingguan"]
        observed_weeks = len(week_values)
        # Period score is the mean of the weekly SUM/7 values; missing weeks are
        # not silently treated as zero and are exposed through coverage fields.
        period_avg = sum(x["rata_rata_persen_per_hari"] for x in week_values) / observed_weeks if observed_weeks else None
        ranking.append({
            "kandang": house,
            "rata_rata_persen_26_minggu": round(period_avg, 4) if period_avg is not None else None,
            "minggu_tercatat": observed_weeks,
            "total_minggu_periode": weeks_total,
            "cakupan_minggu_lengkap": sum(1 for x in week_values if x["cakupan_lengkap"]),
            "tanggal_produksi_tercatat": sum(x["tanggal_tercatat"] for x in week_values),
            "status_cakupan": "lengkap" if observed_weeks == weeks_total and all(x["cakupan_lengkap"] for x in week_values) else "perlu_periksa_kelengkapan",
        })
        for week in week_values:
            weekly_table.append({"kandang": house, **week})
    ranking.sort(key=lambda x: (x["rata_rata_persen_26_minggu"] is not None, x["rata_rata_persen_26_minggu"] or 0), reverse=True)
    for index, item in enumerate(ranking, 1):
        item["peringkat"] = index
    weekly_table.sort(key=lambda x: (x["minggu_ke"], x["kandang"].casefold()))

    return {
        "metode": "Untuk setiap kandang dan setiap blok 7 hari: jumlahkan Telurpro.Persen lalu bagi 7. Skor 26 minggu adalah rata-rata nilai mingguan yang memiliki data.",
        "sumber": "Telurpro.Persen; relasi Telurpro.ID = Ayam.ID; pengelompokan Ayam.Kandang.",
        "periode": {"mulai": start.isoformat(), "sampai": end.isoformat(), "jumlah_minggu": weeks_total},
        "status": "ok",
        "jumlah_kandang": len(ranking),
        "tabel_mingguan": weekly_table,
        "peringkat_kandang": ranking,
        "kandang_tertinggi": ranking[0] if ranking else None,
        "source_status": state,
        "catatan": "Minggu/tanggal yang tidak memiliki data tidak dianggap 0. Periksa status_cakupan sebelum menyimpulkan peringkat; skor tiap kandang memakai minggu yang tercatat dan menampilkan jumlah minggu cakupannya.",
    }


def build_question_context(
    session: Session,
    question: str,
    days: int | None = CONTEXT_DAYS,
    start_date: date | None = None,
    end_date: date | None = None,
    planned_domains: set[str] | None = None,
    query_plan: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not question or not question.strip():
        raise ValueError("Pertanyaan tidak boleh kosong.")
    start, end = _resolve_analysis_period(question, days, start_date, end_date)
    period_days = (end - start).days + 1
    houses, directory_status = _house_directory(session)
    selected = _find_house(question, houses)
    is_comparison = _is_comparison_question(question)

    domains = set(planned_domains or _select_query_domains(question))
    allowed_domains = {"ayam", "telur", "pakan", "referensi"}
    domains = domains.intersection(allowed_domains)
    if not domains:
        domains = _select_query_domains(question)

    long_range = period_days > LONG_RANGE_DAYS
    detail_start = max(start, end - timedelta(days=DETAIL_DAYS_FOR_LONG_RANGE - 1)) if long_range else start
    data, statuses = _build_dataset(
        session=session,
        start=start,
        end=end,
        domains=domains,
        selected_kandang=(selected.get("kandang") if selected and not is_comparison else None),
        detail_start=detail_start,
    )

    composed = _compose_context(
        data, houses, selected, detail_start, end, is_comparison=is_comparison,
    )

    default_limit = 30
    per_house_limit = 7 if is_comparison else 3
    for key, value in list(composed.items()):
        if isinstance(value, list) and key != "benchmark_eksternal_isa_brown":
            if key == "umur_semua_kandang":
                composed[key] = value[:300]
            elif key in {"produksi_telur"}:
                composed[key] = _limit_per_house(value, per_house=per_house_limit)
            else:
                composed[key] = value[:default_limit]

    if long_range:
        historical_summary = _build_monthly_sql_summary(
            session=session,
            start=start,
            end=end,
            selected_kandang=(selected.get("kandang") if selected and not is_comparison else None),
            domains=domains,
            group_by_kandang=is_comparison or selected is not None or any(term in _normal(question) for term in ("semua kandang", "seluruh kandang", "per kandang")),
        )
        if "telur" in domains and any(term in _normal(question) for term in ("persen", "persentase", "rata-rata", "rata rata", "26 minggu", "26minggu", "tertinggi", "terendah", "peringkat")):
            historical_summary["analisis_persen_produksi_26_minggu"] = _build_26_week_house_production_summary(
                session=session,
                start=start,
                end=end,
                selected_kandang=(selected.get("kandang") if selected and not is_comparison else None),
            )
            weekly_state = historical_summary["analisis_persen_produksi_26_minggu"].get("source_status", {})
            historical_summary.setdefault("source_status", {})["weekly_house_telur_persen"] = weekly_state
    else:
        historical_summary = _build_period_summary(
            data, None if is_comparison else selected, start, end,
        )

    trend_start = max(start, end - timedelta(days=14))
    trend_end = end - timedelta(days=1)
    trend_summary = _build_14day_trend_summary(data, trend_start, trend_end) if trend_start <= trend_end else {
        "catatan": "Tidak tersedia 14 hari penuh sebelum tanggal akhir dalam periode yang dipilih."
    }

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "database_scope": "Farm / SessionDB1",
        "question": question.strip(),
        "period": {"start": start.isoformat(), "end": end.isoformat(), "days": period_days},
        "selected_domains": sorted(domains),
        "query_plan": {
            "strategy": "farm_domain_context_with_generative_sql_extension",
            "planner": (query_plan or {}).get("planner", "local_intent_fallback"),
            "metrics": (query_plan or {}).get("metrics", []),
            "granularity": (query_plan or {}).get("granularity", "daily" if not long_range else "monthly"),
            "date_filter": {"start": start.isoformat(), "end": end.isoformat()},
            "house_filter": selected.get("kandang") if selected and not is_comparison else None,
            "domains": sorted(domains),
            "historical_aggregation": "mariadb_monthly_aggregate" if long_range else "daily_detail",
            "detail_period": {"start": detail_start.isoformat(), "end": end.isoformat()},
        },
        "selected_kandang": selected,
        "mode_perbandingan": is_comparison,
        "perbandingan_hari_ini_vs_kemarin": _build_today_vs_yesterday_summary(data, end, selected, is_comparison),
        "ringkasan_tren_14_hari": trend_summary,
        "ringkasan_periode_historis": historical_summary,
        "analisis_persen_produksi_26_minggu": historical_summary.get("analisis_persen_produksi_26_minggu") if isinstance(historical_summary, dict) else None,
        "data": composed,
        "source_status": {"directory": directory_status, **statuses},
        "historical_aggregate_status": historical_summary.get("source_status", {}) if long_range else {},
        "data_quality_warnings": [
            f"Sumber {name} gagal dibaca; metrik terkait tidak boleh dianggap nol."
            for name, state in statuses.items() if state.get("status") == "error"
        ] + [
            f"Agregasi historis {name} gagal; angka domain tersebut tidak tersedia."
            for name, state in (historical_summary.get("source_status", {}) if long_range else {}).items()
            if state.get("status") == "error"
        ] + [
            f"Sumber {name} mencapai batas {MAX_ROWS:,} baris; detail sumber dipotong. Ringkasan historis SQL tetap disediakan bila query agregasi berhasil."
            for name, state in statuses.items() if state.get("truncated")
        ],
        "analysis_guidance": {
            "fourteen_day_context": bool(trend_summary.get("rata_rata_per_hari_tercatat")),
            "historical_period_is_unbounded": True,
            "instruction": (
                "Gunakan ringkasan_periode_historis untuk rentang panjang. Detail harian hanya berasal dari detail_period. "
                "Jika pertanyaan meminta rata-rata/persentase produksi kandang untuk 26 minggu, WAJIB gunakan "
                "ringkasan_periode_historis.analisis_persen_produksi_26_minggu: tabel_mingguan dan peringkat_kandang. "
                "Rumus wajib per kandang per minggu adalah SUM(Telurpro.Persen) / 7; jangan gunakan Jmlh, AVG SQL "
                "per baris, atau StandartPro.Pro1 sebagai pengganti Persen aktual. Sebutkan rentang tanggal, "
                "cakupan tanggal/minggu, dan kandang tertinggi dari hasil terhitung; jangan mengarang angka jika query gagal. "
                "Hari tanpa catatan bukan nol. Bandingkan tanggal akhir dengan hari sebelumnya menggunakan tanggal aktual. "
                "Pisahkan fakta database, perhitungan, indikasi, hipotesis, dan rekomendasi."
            ),
        },
    }


    }

