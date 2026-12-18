from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any
from types import SimpleNamespace

from sqlalchemy import or_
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
from app.model.farm.standartpro import StandartPro
from app.model.farm.telurpro import Telurpro

CONTEXT_DAYS = 14
MAX_ROWS = 5000

# Benchmark eksternal ISA Brown (pullet/rearing), gram pakan per ekor per hari.
# Diambil dari ISA Product Guide - alternative housing, tabel rearing 0-126 hari.
# Ini pembanding eksternal, bukan pengganti standar internal tabel `standard`.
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
    "url": "https://www.congopoultry.com/web/content/3506?download=true&unique=092e592eb814d3dd9d08fc36ae97490b95eee69a",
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


def _to_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%Y%m%d"):
        try:
            return datetime.strptime(raw[:19], fmt).date()
        except ValueError:
            pass
    return None


def _in_period(value: Any, start: date, end: date) -> bool:
    parsed = _to_date(value)
    return parsed is not None and start <= parsed <= end


def _limit_per_house(rows: list[dict[str, Any]], per_house: int = 3) -> list[dict[str, Any]]:
    """Ambil maksimal N baris terbaru per kandang agar tidak ada kandang yang terpotong."""
    counts: dict[str, int] = {}
    result: list[dict[str, Any]] = []
    for row in rows:
        k = _normal(row.get("Kandang") or row.get("ID_ayam") or row.get("ID") or "")
        c = counts.get(k, 0)
        if c < per_house:
            result.append(row)
            counts[k] = c + 1
    return result


def _domain_selection(question: str) -> set[str]:
    q = question.casefold()

    # Jika bertanya perbandingan/performa keseluruhan, ambil semua domain utama
    # agar data pakan, populasi terkini, dan kesehatan tidak hilang.
    if any(x in q for x in (
        "terbaik", "paling baik", "paling bagus", "performa",
        "evaluasi", "keseluruhan", "banding", "bandingkan",
        "ranking", "peringkat", "juara", "terburuk", "paling jelek",
        "bagaimana kondisi", "ringkasan", "rekomendasi", "hari ini", "kemarin",
        "semalam", "14 hari", "dua minggu", "semua data", "seluruh data",
    )):
        return {"ayam", "telur", "pakan", "referensi"}

    domains = set()

    # Populasi, ayam, kandang, kematian, vaksin, umur/seumuran
    if any(x in q for x in (
        "ayam", "kandang", "populasi", "anak ayam",
        "mati", "kematian", "sakit", "jual",
        "vaksin", "obat", "pengobatan", "medis", "perubahan", "jumlah ekor",
        "seumuran", "umur", "usia",
    )):
        domains.add("ayam")

    # Produksi telur
    if any(x in q for x in (
        "telur", "produksi", "butir", "papan",
        "ikat", "persen", "persentase",
    )):
        domains.add("telur")

    # Pakan
    if any(x in q for x in (
        "pakan", "makan", "makanan", "konsumsi",
        "kg", "gram", "feed",
    )):
        domains.add("pakan")

    # Data referensi
    if any(x in q for x in (
        "harga", "standar", "standard", "kapasitas",
    )):
        domains.add("referensi")

    # Jangan otomatis mengirim seluruh domain untuk pertanyaan umum.
    return domains or {"ayam"}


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


def _build_dataset(
    session: Session,
    start: date,
    end: date,
    domains: set[str],
) -> tuple[dict[str, list[Any]], dict[str, Any]]:

    # Selalu sediakan semua key agar _compose_context tetap kompatibel.
    data: dict[str, list[Any]] = {
        name: [] for name in (
            "ayam", "ayammini", "mskanakayam",
            "ayamklr", "ayamvaksin", "telurpro",
            "perubahandataayam", "inpayamini",
            "inpharanakayam", "ketayammkn", "ayammkn",
            "standard", "standardpro", "harga", "datakandang",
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
            ("ayamklr", select(Ayamklr.__table__)
             .order_by(Ayamklr.Tgl.desc()).limit(1000)),
            ("ayamvaksin", select(Ayamvaksin.__table__)
             .order_by(Ayamvaksin.Tgl.desc()).limit(1000)),
            ("perubahandataayam", select(PerubahanDataAyam.__table__)
             .order_by(PerubahanDataAyam.Tgl.desc()).limit(1000)),
        ]

    if "telur" in domains:
        specs += [
            ("telurpro", select(Telurpro.__table__)
             .order_by(Telurpro.Tgl.desc()).limit(1000)),
        ]

    if "pakan" in domains:
        specs += [
            ("inpayamini", select(InpAyammini.__table__)
             .order_by(InpAyammini.Tgl.desc()).limit(1000)),
            ("inpharanakayam", select(InpHarAnakAyam.__table__)
             .order_by(InpHarAnakAyam.Tgl.desc()).limit(1000)),
            ("ketayammkn", select(KetAyamMkn.__table__)
             .order_by(KetAyamMkn.Tgl.desc()).limit(1000)),
            ("ayammkn", select(Ayammkn.__table__)
             .order_by(Ayammkn.Tgl.desc()).limit(1000)),
        ]

    if "referensi" in domains:
        specs += [
            ("harga", select(Harga.__table__)
             .order_by(Harga.Tgl.desc()).limit(200)),
            ("datakandang", select(Datakandang.__table__).limit(200)),
        ]

    # Standar pakan tetap dibaca bila pertanyaan menyangkut pakan.
    # StandartPro tidak digunakan sebagai standar pakan.
    if "pakan" in domains or "referensi" in domains:
        specs += [
            ("standard", select(Standart.__table__)
             .order_by(Standart.Day1.asc()).limit(200)),
        ]

    for name, statement in specs:
        rows, state = _safe_query(session, name, statement)

        if state.get("status") == "ok":
            # perubahandataayam TIDAK difilter 90 hari agar JmlhSkrg terbaru
            # tetap terbaca walau perubahan terakhir diinput lebih dari 3 bulan lalu.
            if name in {
                "ayamklr", "ayamvaksin", "telurpro",
                "inpayamini", "inpharanakayam",
                "ketayammkn", "ayammkn",
            }:
                rows = [
                    row for row in rows
                    if _in_period(row.Tgl, start, end)
                ]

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
    domains: set[str],
) -> dict[str, Any]:
    ayam_by_id = {int(x.ID): x for x in data["ayam"] if x.ID is not None}
    mini_by_id = {int(x.ID): x for x in data["ayammini"] if x.ID is not None}
    batch_by_id = {int(x.ID): x for x in data["mskanakayam"] if x.ID is not None}
    house_key = _normal(selected["kandang"]) if selected else None
    selected_ayam = [x for x in data["ayam"] if not house_key or _normal(x.Kandang) == house_key]
    ayam_ids = {int(x.ID) for x in selected_ayam if x.ID is not None}
    mini_ids = {int(x.ID_Mini) for x in selected_ayam if x.ID_Mini is not None}
    mini_rows = [x for x in data["ayammini"] if int(x.ID or -1) in mini_ids]
    batch_ids = {int(x.ID_kcl) for x in mini_rows if x.ID_kcl is not None}
    batch_rows = [x for x in data["mskanakayam"] if int(x.ID or -1) in batch_ids]
    house_batch_ids = batch_ids

    def in_scope_ayam(row: Any) -> bool:
        return getattr(row, "ID", None) in ayam_ids

    bird_exit = [x for x in data["ayamklr"] if in_scope_ayam(x)]
    changes = [x for x in data["perubahandataayam"] if in_scope_ayam(x)]
    eggs = [x for x in data["telurpro"] if in_scope_ayam(x)]
    vaccines = [x for x in data["ayamvaksin"] if (
        x.ID_Bsr in ayam_ids or x.ID_Mini in mini_ids or x.ID_Kcl in house_batch_ids
    )]
    feed_mini = [x for x in data["inpayamini"] if x.ID in mini_ids]
    feed_chick = [x for x in data["inpharanakayam"] if x.ID in house_batch_ids]
    food_notes = [x for x in data["ketayammkn"] if x.ID_ayam in ayam_ids]
    adult_feed = [x for x in data["ayammkn"] if str(x.ID).strip() in {str(v) for v in ayam_ids}]

    # Population: latest JmlhSkrg per Ayam.ID, lalu kurangi Ayamklr (mati + sakit + jual)
    # yang tanggalnya SETELAH tanggal catatan PerubahanDataAyam terbaru s.d. tanggal `end`.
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

    # Standart (tabel `standard`) khusus standar makanan berdasarkan umur ayam.
    # StandartPro tetap dibaca sebagai tabel terpisah dan tidak dipakai untuk pakan.
    food_standard_rows = sorted(
        data["standard"],
        key=lambda x: (int(x.Day1 or 0), int(x.Day2 or 0)),
    )
    standard_pro_rows = sorted(
        data["standardpro"],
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
            "ID_ayam": egg.ID, "Kandang": ayam.Kandang if ayam else None,
            "Indexing": ayam.Indexing if ayam else None, "Tgl": _json_value(egg.Tgl),
            "Jmlh_butir": butir, "Jmlh_papan": round(butir / 30, 3),
            "Jmlh_ikat": round(butir / 300, 3), "Persen": egg.Persen,
            "umur_ayam_hari": age_days,
            "catatan": "Standar makanan tidak digunakan untuk menilai persentase produksi telur.",
        })

    # Data konsumsi pakan ayam dewasa: AyamMkn.ID -> Ayam.ID.
    # Jmlh/Jmlh1 adalah kg; Jns1/Jmlh1 hanya diisi sebagai pakan kedua jika tersedia.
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

    # Umur SEMUA kandang lengkap dengan relasi ID_Mini & ID_kcl agar perbandingan
    # "kandang yang seumuran" bisa dijawab untuk kandang mana pun.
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
            "Seumuran = selisih umur_hari paling banyak 7 hari. "
            "Berlaku untuk semua kandang, sebutkan kandang yang dibandingkan beserta tgl_masuk dan umurnya. "
            "Kandang tanpa tgl_masuk disebut belum diketahui."
        ),
        "periode": {"mulai": start.isoformat(), "sampai": end.isoformat()},
        "kandang_terpilih": selected,
        "daftar_kandang": houses,
        "populasi_terkini": {
            "jumlah_ekor": population if latest_change else None,
            "pengurang_ayamklr_setelah_perubahan": total_exit_after_change if latest_change else None,
            "tanggal_data_terbaru": population_date.isoformat() if population_date else None,
            "metode": (
                "JmlhSkrg terbaru dari PerubahanDataAyam per Ayam.ID dikurangi total "
                "Ayamklr (mati + sakit + jual) yang tanggalnya setelah tanggal perubahan tersebut sampai tanggal akhir periode."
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
        "standar_pro": [_row_dict(x, ("Day1", "Day2", "Pro1", "Pro2", "minggu")) for x in standard_pro_rows],
        "benchmark_eksternal_isa_brown": ISA_BROWN_FEED_BENCHMARK,
        "sumber_benchmark_isa_brown": ISA_BROWN_SOURCE,
        "harga": [_row_dict(x, ("Tgl", "Harga", "Ket", "Jenis")) for x in data["harga"]],
        "data_kandang": [_row_dict(x, ("ID", "Kandang", "kapasitas")) for x in data["datakandang"]],
        "konversi_telur": {
            "30_butir": "1 papan",
            "300_butir": "1 ikat",
            "10_papan": "1 ikat",
            "rumus_papan": "butir / 30",
            "rumus_ikat": "butir / 300",
            "catatan": "Konversi hanya untuk penyajian; nilai asli Telurpro.Jmlh tetap dalam butir.",
        },
        "catatan_relasi": [
            "Ayammini.ID_kcl = Mskanakayam.ID; Ayam.ID_Mini = Ayammini.ID.",
            "Telurpro.ID = Ayam.ID; Telurpro.Jmlh dalam butir dan Telurpro.Persen adalah persen yang dicatat database.",
            "Ayamvaksin.ID_Kcl = Mskanakayam.ID; Ayamvaksin.ID_Mini = Ayammini.ID; Ayamvaksin.ID_Bsr = Ayam.ID.",
            "Ayamklr.ID = Ayam.ID; mati, sakit, jual dibaca terpisah.",
            "InpAyammini.ID = Ayammini.ID; JmlhMkn adalah pemakaian kg, JmlhJual jumlah dijual, JmlhKlr jumlah mati dan JmlhJual jumlah dijual.",
            "InpHarAnakAyam.ID = Mskanakayam.ID; Makanan kg dan Mati ekor.",
            "AyamMkn.ID = Ayam.ID; Jmlh kg adalah pakan utama; Jns1 dan Jmlh1 kg adalah pakan kedua bila terisi.",
            "Standart.Day1-Day2 adalah rentang umur hari; Makan1 dan Makan2 adalah standar makanan gram/ekor/hari.",
            "Standart.Day1-Day2 adalah rentang umur hari dari Mskanakayam.TglMsk; Makan1 dan Makan2 adalah standar pakan gram/ekor/hari. StandartPro adalah tabel terpisah dan tidak dipakai sebagai standar makanan maupun standar persentase telur.",
            "AyamMkn.ID dicocokkan dengan Ayam.ID; Jmlh dan Jmlh1 adalah jumlah pakan dalam kg; Jns1/Jmlh1 adalah pakan kedua jika tersedia.",
            "KetAyamMkn.ID_ayam = Ayam.ID; Tgl tanggal makan dan Jenis jenis pakan.",
        ],
        "scope_tabel": [
            "Telurpro", "Ayamvaksin", "Ayamklr", "Ayam", "Ayammini",
            "InpAyamini", "InpHarAnakAyam", "Mskanakayam", "Standart",
            "StandartPro", "AyamMkn", "KetAyamMkn", "Harga",
            "Datakandang", "PerubahanDataAyam",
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
    domains = _domain_selection(question)

    data, statuses = _build_dataset(
        session=session,
        start=start,
        end=today,
        domains=domains,
    )

    composed = _compose_context(
        data, houses, selected, start, today, domains
    )

    # Pertahankan hanya bagian yang relevan dengan pertanyaan.
    allowed_fields = {
        "ayam": {
            "daftar_kandang",
            "kandang_terpilih",
            "umur_semua_kandang",
            "aturan_seumuran",
            "data_ayam",
            "data_ayammini",
            "data_masukanakayam",
            "populasi_terkini",
            "ayam_keluar",
            "perubahan_data_ayam",
            "vaksin",
            "catatan_relasi",
        },
        "telur": {
            "daftar_kandang",
            "kandang_terpilih",
            "umur_semua_kandang",
            "aturan_seumuran",
            "data_ayam",
            "data_ayammini",
            "data_masukanakayam",
            "produksi_telur",
            "konversi_telur",
            "catatan_relasi",
        },
        "pakan": {
            "daftar_kandang",
            "kandang_terpilih",
            "umur_semua_kandang",
            "aturan_seumuran",
            "data_ayam",
            "data_ayammini",
            "data_masukanakayam",
            "pakan_ayammini",
            "pakan_anak_ayam",
            "catatan_jenis_pakan",
            "pakan_ayam_dewasa",
            "standar_makanan",
            "benchmark_eksternal_isa_brown",
            "sumber_benchmark_isa_brown",
            "catatan_relasi",
        },
        "referensi": {
            "daftar_kandang",
            "kandang_terpilih",
            "umur_semua_kandang",
            "aturan_seumuran",
            "data_kandang",
            "harga",
            "standar_makanan",
            "catatan_relasi",
        },
    }

    keep = set()
    for domain in domains:
        keep.update(allowed_fields.get(domain, set()))

    composed = {
        key: value
        for key, value in composed.items()
        if key in keep
    }

    # Batasi panjang daftar secara proporsional agar total token tetap di bawah limit provider (50.000).
    # Untuk produksi_telur & pakan_ayam_dewasa saat banyak domain aktif, ambil N hari terbaru PER KANDANG.
    default_limit = 30 if len(domains) >= 3 else 60
    for key, value in list(composed.items()):
        if isinstance(value, list) and key != "benchmark_eksternal_isa_brown":
            if key == "umur_semua_kandang":
                composed[key] = value[:300]
            elif key in {"produksi_telur", "pakan_ayam_dewasa"}:
                if len(domains) >= 3:
                    composed[key] = _limit_per_house(value, per_house=3)
                else:
                    composed[key] = value[:120]
            else:
                composed[key] = value[:default_limit]

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "database_scope": "Farm / SessionDB1",
        "question": question.strip(),
        "period": {"start": start.isoformat(), "end": today.isoformat(), "days": days},
        "selected_domains": sorted(domains),
        "data": composed,
        "source_status": {"directory": directory_status, **statuses},
        "analysis_guidance": {
            "fourteen_day_context": days == 14,
            "instruction": (
                "Gunakan histori 14 hari sebagai konteks tren. Setelah itu bandingkan tanggal hari ini dengan tanggal kemarin per kategori secara terpisah. "
                "Jangan mengganti tanggal yang tidak memiliki catatan dengan nol; tandai tidak tercatat. "
                "Populasi memakai JmlhSkrg terbaru per Ayam.ID dikurangi total Ayamklr (mati + sakit + jual) "
                "yang tanggalnya setelah tanggal perubahan tersebut sampai tanggal akhir periode. "
                "Produksi menggunakan Telurpro.Persen apa adanya tanpa membandingkan ke standar makanan. "
                "Umur dihitung dari Mskanakayam.TglMsk; standar pakan memakai Standart.Day1-Day2, Makan1 dan Makan2. "
                "Untuk pertanyaan kandang seumuran, selalu gunakan umur_semua_kandang."
            ),
        },
        "data_quality_rules": [
            "Hanya tabel yang tercantum pada scope_tabel yang digunakan.",
            "Jangan menganggap data gagal dibaca sebagai nol.",
            "Jangan mencampur satuan kg dengan ekor.",
            "Telurpro.Jmlh adalah butir; 30 butir = 1 papan; 300 butir = 1 ikat.",
            "Telurpro.Persen adalah nilai persen dari kolom database, bukan hasil hitung ulang.",
        ],
    }