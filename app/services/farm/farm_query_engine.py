from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import or_, text
from sqlmodel import Session, select

from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.ayamklr import Ayamklr
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.datakandang import Datakandang
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.perubahandataayam import PerubahanDataAyam
from app.model.farm.telurklr import Telurklr
from app.model.farm.telurpro import Telurpro
from app.model.farm.telursisa import Telursisa
from app.model.farm.telursisaarab import Telursisaarab
from app.model.farm.TempJmlhAyam import TempJmlhAyam
from app.model.farm.TempLangsirMkn import TempLangsirMkn
from app.model.farm.TempPickTelur import TempPickTelur


CONTEXT_DAYS = 60
MAX_ROWS = 40

end_iso = date.today()
start_iso = end_iso - timedelta(days=60)

def _value(obj: Any, name: str, default: Any = None) -> Any:
    return getattr(obj, name, default)


def _json_value(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _row_dict(row: Any, fields: tuple[str, ...] | list[str]) -> dict[str, Any]:
    return {field: _json_value(_value(row, field)) for field in fields}


def _safe_query(session: Session, label: str, statement: Any) -> tuple[list[Any], dict[str, Any]]:
    try:
        rows = list(session.exec(statement).all())
        return rows, {"status": "ok", "rows": len(rows)}
    except Exception as exc:
        session.rollback()
        return [], {
            "status": "error",
            "rows": 0,
            "error_type": type(exc).__name__,
            "message": str(exc)[:300],
        }


def _normal(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _domain_selection(question: str) -> set[str]:
    q = question.casefold()
    selected: set[str] = set()

    bird_words = (
        "ayam", "kandang", "populasi", "anak ayam", "masuk", "keluar",
        "mati", "sakit", "jual", "vaksin", "perubahan",
    )
    egg_words = (
        "telur", "produksi", "gudang", "pecah", "sisa", "butir",
    )
    feed_words = ("pakan", "makan", "langsir", "goni", "kg", "dist")

    if any(word in q for word in bird_words):
        selected.add("ayam")
    if any(word in q for word in egg_words):
        selected.add("telur")
    if any(word in q for word in feed_words):
        selected.add("pakan")
    if not selected:
        selected = {"ayam", "telur", "pakan"}
    return selected


def _house_directory(session: Session) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ayam_rows, status = _safe_query(
        session,
        "ayam",
        select(Ayam).order_by(Ayam.Indexing.asc()).limit(3000),
    )
    capacity_rows, capacity_status = _safe_query(
        session,
        "datakandang",
        select(Datakandang).limit(1000),
    )
    capacities = {
        _normal(row.Kandang): row.kapasitas
        for row in capacity_rows
        if row.Kandang
    }

    seen: set[str] = set()
    houses: list[dict[str, Any]] = []
    for row in ayam_rows:
        name = str(row.Kandang or "").strip()
        key = _normal(name)
        if not name or key in seen:
            continue
        seen.add(key)
        houses.append({
            "kandang": name,
            "indexing": _json_value(row.Indexing),
            "jenis_ayam": row.Jenisayam,
            "kapasitas": capacities.get(key),
            "sumber_nama_dan_index": "ayam.Kandang dan ayam.Indexing",
            "sumber_kapasitas": "datakandang.Kandang -> datakandang.kapasitas"
                if key in capacities else None,
        })

    houses.sort(key=lambda x: (
        x["indexing"] if isinstance(x["indexing"], (int, float)) else 10**9,
        _normal(x["kandang"]),
    ))
    return houses, {
        "ayam": status,
        "datakandang": capacity_status,
    }


def _find_house(question: str, houses: list[dict[str, Any]]) -> dict[str, Any] | None:
    q = _normal(question)
    matches = []
    for house in houses:
        name = _normal(house.get("kandang"))
        if not name:
            continue
        aliases = [name]
        if name.startswith("kandang "):
            aliases.append(name[len("kandang "):].strip())
        if any(
            alias and re.search(
                rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])",
                q,
            )
            for alias in aliases
        ):
            matches.append(house)
    if not matches:
        return None
    return max(matches, key=lambda item: len(_normal(item["kandang"])))


def _date_sort_key(raw: Any) -> tuple[int, str]:
    """Urutkan tanggal ISO dan format tanggal operasional yang umum tanpa menebak."""
    if raw is None:
        return (0, "")
    value = str(raw).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return (1, datetime.strptime(value[:19], fmt).strftime("%Y%m%d%H%M%S"))
        except ValueError:
            continue
    return (0, value)


def _latest_daily_rows(rows: list[Any], date_field: str, value_field: str) -> dict[str, Any]:
    dated: list[tuple[tuple[int, str], str, Any]] = []
    for row in rows:
        raw = _value(row, date_field)
        if raw is not None:
            dated.append((_date_sort_key(raw), str(raw), row))
    if not dated:
        return {"available": False, "reason": "Belum ada catatan."}
    latest_key = max(x[0] for x in dated)
    selected = [row for sort_key, _, row in dated if sort_key == latest_key]
    latest = next(stamp for sort_key, stamp, _ in dated if sort_key == latest_key)
    total = sum(float(_value(row, value_field, 0) or 0) for row in selected)
    return {
        "available": True,
        "tanggal_terakhir": latest,
        "jumlah_baris": len(selected),
        "total": total,
    }


def _house_context(
    session: Session,
    house: dict[str, Any],
    domains: set[str],
    start: date,
) -> tuple[dict[str, Any], dict[str, Any]]:
    kandang = str(house["kandang"])
    start_iso = start.isoformat()
    end_iso = date.today().isoformat()
    source_status: dict[str, Any] = {}
    result: dict[str, Any] = {
        "kandang": house,
        "periode_data_riwayat_mulai": start_iso,
        "periode_data_riwayat_selesai": end_iso,
    }

    ayam_rows, source_status["ayam"] = _safe_query(
        session, "ayam",
        select(Ayam).where(Ayam.Kandang == kandang).order_by(Ayam.Indexing.asc()),
    )
    ayam_ids = [int(row.ID) for row in ayam_rows if row.ID is not None]
    mini_ids = [int(row.ID_Mini) for row in ayam_rows if row.ID_Mini is not None]

    result["data_ayam"] = [
        _row_dict(row, ("ID", "ID_Mini", "Kandang", "Indexing", "Jenisayam"))
        for row in ayam_rows[:MAX_ROWS]
    ]
    result["jumlah_record_ayam"] = len(ayam_rows)

    if "ayam" in domains:
        mini_rows: list[Any] = []
        batch_rows: list[Any] = []
        if mini_ids:
            mini_rows, source_status["ayammini"] = _safe_query(
                session, "ayammini",
                select(Ayammini).where(Ayammini.ID.in_(mini_ids)).limit(MAX_ROWS),
            )
        else:
            source_status["ayammini"] = {"status": "not_applicable", "rows": 0}

        batch_ids = sorted({
            int(row.ID_kcl) for row in mini_rows if row.ID_kcl is not None
        })
        if batch_ids:
            batch_rows, source_status["mskanakayam"] = _safe_query(
                session, "mskanakayam",
                select(Mskanakayam).where(Mskanakayam.ID.in_(batch_ids)).limit(MAX_ROWS),
            )
        else:
            source_status["mskanakayam"] = {
                "status": "not_found_by_verified_relation", "rows": 0
            }

        result["ayam_mini"] = [
            _row_dict(row, (
                "ID", "ID_kcl", "Tgl", "Jenis", "Jmlh", "Ket",
                "JenisAyam", "Kelas", "PosAyamMini",
            ))
            for row in mini_rows
        ]
        result["anak_ayam_masuk_terkait"] = [
            _row_dict(row, (
                "ID", "TglMsk", "Jmlh", "Bonus", "Jenis", "Ket",
                "Bibit", "PosAyamKcl", "Kelas", "PosAyamMini",
                "PosAyamBsr", "JenisAyam",
            ))
            for row in batch_rows
        ]
        result["relasi_ayam_mini_dan_anak_ayam"] = (
            "ayam.ID_Mini = ayammini.ID; ayammini.ID_kcl = mskanakayam.ID"
        )

        if ayam_ids:
            bird_rows, source_status["ayamklr"] = _safe_query(
                session, "ayamklr",
                select(Ayamklr)
                .where(Ayamklr.ID.in_(ayam_ids), Ayamklr.Tgl >= start)
                .order_by(Ayamklr.Tgl.desc())
                .limit(MAX_ROWS),
            )
            change_rows, source_status["perubahandataayam"] = _safe_query(
                session, "perubahandataayam",
                select(PerubahanDataAyam)
                .where(PerubahanDataAyam.ID.in_(ayam_ids))
                .order_by(PerubahanDataAyam.Tgl.desc())
                .limit(MAX_ROWS),
            )
            egg_rows, source_status["telurpro"] = _safe_query(
                session, "telurpro",
                select(Telurpro)
                .where(Telurpro.ID.in_(ayam_ids), Telurpro.Tgl >= start_iso)
                .order_by(Telurpro.Tgl.desc())
                .limit(MAX_ROWS),
            )
        else:
            bird_rows, change_rows, egg_rows = [], [], []
            for key in ("ayamklr", "perubahandataayam", "telurpro"):
                source_status[key] = {"status": "not_found_by_verified_relation", "rows": 0}

        result["ayam_keluar"] = [
            _row_dict(row, ("ID", "Tgl", "Bulan", "mati", "sakit", "jual", "ket"))
            for row in bird_rows
        ]
        result["perubahan_data_ayam"] = [
            _row_dict(row, ("ID", "Tgl", "Bulan", "JmlhAwal", "JmlhSkrg", "Ket", "Bulan1"))
            for row in change_rows
        ]
        result["produksi_telur_per_ayam"] = [
            _row_dict(row, ("ID", "Tgl", "Jmlh", "Persen", "Minggu", "bulan"))
            for row in egg_rows
        ]

        if ayam_ids or batch_ids:
            # Samakan relasi dengan vaksin_router.py:
            # ID_Bsr -> Ayam.ID; ID_Kcl -> Mskanakayam.ID untuk kelompok kecil;
            # ID_Mini -> Mskanakayam.ID dengan PosAyamMini=True.
            small_batch_ids = sorted({
                int(row.ID) for row in batch_rows
                if row.ID is not None and bool(row.PosAyamKcl)
            })
            mini_batch_ids = sorted({
                int(row.ID) for row in batch_rows
                if row.ID is not None and bool(row.PosAyamMini)
            })
            vaccine_conditions = []
            if ayam_ids:
                vaccine_conditions.append(Ayamvaksin.ID_Bsr.in_(ayam_ids))
            if small_batch_ids:
                vaccine_conditions.append(Ayamvaksin.ID_Kcl.in_(small_batch_ids))
            if mini_batch_ids:
                vaccine_conditions.append(Ayamvaksin.ID_Mini.in_(mini_batch_ids))
            if vaccine_conditions:
                vaccine_rows, source_status["ayamvaksin"] = _safe_query(
                    session, "ayamvaksin",
                    select(Ayamvaksin)
                    .where(or_(*vaccine_conditions), Ayamvaksin.Tgl >= start_iso)
                    .order_by(Ayamvaksin.Tgl.desc())
                    .limit(MAX_ROWS),
                )
            else:
                vaccine_rows = []
                source_status["ayamvaksin"] = {
                    "status": "no_matching_group_id", "rows": 0,
                    "note": "Tidak ada ID kelompok yang cocok dengan flag PosAyamKcl/PosAyamMini dan ID ayam besar.",
                }
        else:
            vaccine_rows = []
            source_status["ayamvaksin"] = {"status": "not_found_by_verified_relation", "rows": 0}

        result["vaksin_terkait"] = [
            _row_dict(row, (
                "ID_Kcl", "ID_Mini", "ID_Bsr", "Tgl", "Vaksin",
                "Obat", "BiayaVaksin", "BiayaObat", "PerVaksin",
                "KetUmum", "PerObat",
            ))
            for row in vaccine_rows
        ]
        result["relasi_vaksin"] = {
            "ayam_besar": "ayamvaksin.ID_Bsr = ayam.ID",
            "ayam_kecil": "ayamvaksin.ID_Kcl = mskanakayam.ID dengan PosAyamKcl=True",
            "ayam_mini": "ayamvaksin.ID_Mini = mskanakayam.ID dengan PosAyamMini=True",
            "jalur_asal_mini": "ayam.ID_Mini = ayammini.ID; ayammini.ID_kcl = mskanakayam.ID",
            "catatan": "Untuk vaksin mini, mengikuti join yang digunakan vaksin_router.py pada endpoint kandangmini/vaksin.",
        }

        # Jumlah ayam adalah catatan operasional per kandang; ambil tanggal terbaru,
        # bukan menjumlahkan seluruh histori.
        count_rows, source_status["temp_jumlah_ayam"] = _safe_query(
            session, "TempJmlhAyam",
            select(TempJmlhAyam)
            .where(TempJmlhAyam.Kandang == kandang)
            .order_by(TempJmlhAyam.Tgl.desc(), TempJmlhAyam.Indexing.asc())
            .limit(200),
        )
        result["jumlah_ayam_kandang"] = {
            "catatan_terbaru": _latest_daily_rows(count_rows, "Tgl", "Jmlh"),
            "riwayat_terbatas": [
                _row_dict(row, ("Tgl", "ID", "Kandang", "Indexing", "Jmlh"))
                for row in count_rows[:MAX_ROWS]
            ],
            "catatan": "Jumlah ayam tidak dijumlahkan lintas tanggal; yang dipakai adalah tanggal pencatatan terbaru.",
        }

    if "telur" in domains:
        # Model TempPickTelur mendefinisikan Kandang sebagai integer, sedangkan
        # Ayam.Kandang adalah string. Router laporan melakukan join langsung.
        # Hanya nama kandang numerik yang dapat dicocokkan tanpa konversi spekulatif.
        if kandang.strip().isdigit():
            pickup_rows, source_status["temp_pick_telur"] = _safe_query(
                session, "TempPickTelur",
                select(TempPickTelur)
                .where(TempPickTelur.Kandang == int(kandang.strip()), TempPickTelur.Tgl >= start_iso)
                .order_by(TempPickTelur.Tgl.desc(), TempPickTelur.Dist.desc())
                .limit(MAX_ROWS),
            )
        else:
            pickup_rows = []
            source_status["temp_pick_telur"] = {
                "status": "not_joined_key_type_mismatch", "rows": 0,
                "note": "TempPickTelur.Kandang dimodelkan integer, sedangkan nama kandang ini bukan angka. Tidak dipaksakan join.",
            }
        result["telur_dibawa_ke_gudang_dari_kandang"] = [
            _row_dict(row, (
                "id", "Tgl", "Dist", "Kandang", "Ikat", "Ppn",
                "Butir", "Tipe", "Jenisayam", "Input",
            ))
            for row in pickup_rows
        ]
        result["jumlah_perjalanan_pickup_telur"] = len({
            (str(row.Tgl), row.Dist) for row in pickup_rows
            if row.Dist is not None
        })
        result["relasi_pickup_telur"] = {
            "referensi_router": "report_router.py menggabungkan Ayam.Kandang dengan TempPickTelur.Kandang.",
            "tipe_model": "Ayam.Kandang adalah string; TempPickTelur.Kandang adalah integer.",
            "aturan_ai": "Join hanya dilakukan untuk nama kandang numerik; kandang alfanumerik tidak dipaksakan cocok.",
        }

    if "pakan" in domains:
        indexes = sorted({
            int(row.Indexing) for row in ayam_rows if row.Indexing is not None
        })
        if indexes:
            feed_rows, source_status["temp_langsir_mkn"] = _safe_query(
                session, "TempLangsirMkn",
                select(TempLangsirMkn)
                .where(
                    TempLangsirMkn.Kandang.in_(indexes),
                    TempLangsirMkn.Tgl >= start_iso,
                )
                .order_by(TempLangsirMkn.Tgl.desc(), TempLangsirMkn.Dist.desc())
                .limit(MAX_ROWS),
            )
            result["langsir_pakan"] = [
                _row_dict(row, (
                    "id", "Tgl", "Dist", "Kandang", "JenisMkn",
                    "Goni", "Kg", "Input", "Editor", "EditVal", "alasan",
                ))
                for row in feed_rows
            ]
            result["jumlah_perjalanan_langsir_pakan"] = len({
                (str(row.Tgl), row.Dist) for row in feed_rows
                if row.Dist is not None
            })
            result["relasi_langsir_pakan"] = {
                "kunci_pencocokan": "TempLangsirMkn.Kandang = ayam.Indexing",
                "status": "pencocokan nilai/indexing; model tidak mendeklarasikan foreign key",
                "catatan": "Validasi bahwa kolom Kandang pada TempLangsirMkn memang menyimpan Indexing ayam diperlukan sebelum menganggapnya relasi foreign key.",
            }
        else:
            source_status["temp_langsir_mkn"] = {"status": "no_indexing", "rows": 0}
            result["langsir_pakan"] = []

    return result, source_status


def _warehouse_context(session: Session, start: date) -> tuple[dict[str, Any], dict[str, Any]]:
    start_iso = start.isoformat()
    statuses: dict[str, Any] = {}
    result: dict[str, Any] = {}

    keluar, statuses["telurklr"] = _safe_query(
        session, "telurklr",
        select(Telurklr).where(Telurklr.Tgl >= start_iso)
        .order_by(Telurklr.Tgl.desc()).limit(MAX_ROWS),
    )
    result["telur_keluar_gudang"] = [
        _row_dict(row, ("ID", "Tgl", "Nama", "Jmlh", "lunas", "Butir", "Ket", "JenisTelur"))
        for row in keluar
    ]

    sisa, statuses["telursisa"] = _safe_query(
        session, "telursisa",
        select(Telursisa).order_by(Telursisa.Tgl.desc()).limit(10),
    )
    result["sisa_telur_layer"] = [
        _row_dict(row, ("Tgl", "JmlhKom", "JmlhLap", "JmlhMlm"))
        for row in sisa
    ]

    sisa_arab, statuses["telursisaarab"] = _safe_query(
        session, "telursisaarab",
        select(Telursisaarab).order_by(Telursisaarab.Tgl.desc()).limit(10),
    )
    result["sisa_telur_arab"] = [
        _row_dict(row, ("Tgl", "JmlhKom", "JmlhLap", "JmlhMlm"))
        for row in sisa_arab
    ]

    # Telurmsk has no declared primary key in the supplied SQLModel.
    # Read-only SQL is used so the source can be inspected without inventing a key.
    try:
        rows = session.execute(
            text(
                "SELECT Tgl, Nama, Jmlh, JenisTelur "
                "FROM telurmsk WHERE Tgl >= :start_date "
                "ORDER BY Tgl DESC LIMIT 40"
            ),
            {"start_date": start_iso},
        ).mappings().all()
        result["telur_masuk_gudang"] = [
            {key: _json_value(value) for key, value in dict(row).items()}
            for row in rows
        ]
        statuses["telurmsk"] = {"status": "ok", "rows": len(rows), "method": "read_only_sql"}
    except Exception as exc:
        session.rollback()
        result["telur_masuk_gudang"] = []
        statuses["telurmsk"] = {
            "status": "error", "rows": 0,
            "error_type": type(exc).__name__, "message": str(exc)[:300],
        }

    result["catatan_scope"] = (
        "Telur masuk/keluar dan sisa gudang adalah data gudang umum. "
        "Tidak ditempelkan ke satu kandang karena model sumber tidak memiliki kolom kandang."
    )
    return result, statuses


def build_question_context(
    session: Session,
    question: str,
    days: int = CONTEXT_DAYS,
) -> dict[str, Any]:
    """Ambil data live dari database Farm sesuai pertanyaan; tidak memakai snapshot lama."""
    if not question or not question.strip():
        raise ValueError("Pertanyaan tidak boleh kosong.")
    if days < 1 or days > 365:
        raise ValueError("days harus antara 1 sampai 365.")

    today = date.today()
    start = today - timedelta(days=days - 1)
    domains = _domain_selection(question)

    houses, directory_status = _house_directory(session)
    selected_house = _find_house(question, houses)
    # Analisis satu kandang harus mengumpulkan seluruh domain operasionalnya,
    # walaupun pengguna hanya menulis "jelaskan kondisi kandang X".
    if selected_house:
        domains = {"ayam", "telur", "pakan"}

    context: dict[str, Any] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "database_scope": "Farm / SessionDB1",
        "question": question.strip(),
        "period": {"start": start.isoformat(), "end": today.isoformat(), "days": days},
        "selected_domains": sorted(domains),
        "directory_kandang": houses[:300],
        "selected_kandang": selected_house,
        "source_status": {"directory": directory_status},
        "data": {},
        "data_quality_rules": [
            "Data yang diambil langsung dari database pada permintaan ini.",
            "Tidak menjumlahkan catatan populasi dari tanggal berbeda.",
            "Data gudang umum tidak dianggap sebagai data per kandang.",
            "Relasi yang belum memiliki foreign key eksplisit ditandai sebagai pencocokan yang perlu validasi.",
            "Sumber yang gagal dibaca ditandai error, bukan dianggap bernilai nol.",
        ],
    }

    if selected_house:
        house_data, statuses = _house_context(session, selected_house, domains, start)
        context["data"]["kondisi_kandang"] = house_data
        context["source_status"]["kandang"] = statuses
    else:
        context["catatan_pemilihan_kandang"] = (
            "Tidak ada nama kandang yang cocok secara persis dengan daftar Ayam.Kandang. "
            "Jika pertanyaan merujuk kandang tertentu, sebutkan nama kandang persis."
        )

    if "telur" in domains:
        warehouse, statuses = _warehouse_context(session, start)
        context["data"]["gudang_telur"] = warehouse
        context["source_status"]["gudang_telur"] = statuses

    # For non-house questions, provide a compact live operational view instead of
    # sending every table row to the model.
    if not selected_house:
        if "ayam" in domains:
            current_rows, status = _safe_query(
                session, "temp_jumlah_ayam",
                select(TempJmlhAyam)
                .order_by(TempJmlhAyam.Tgl.desc(), TempJmlhAyam.Indexing.asc())
                .limit(100),
            )
            context["data"]["jumlah_ayam_per_kandang"] = [
                _row_dict(row, ("Tgl", "Kandang", "Indexing", "Jmlh"))
                for row in current_rows
            ]
            latest_by_house: dict[str, dict[str, Any]] = {}
            for row in current_rows:
                key = _normal(row.Kandang)
                if not key:
                    continue
                stamp = str(row.Tgl or "")
                current = latest_by_house.get(key)
                if current is None or stamp > current["tanggal"]:
                    latest_by_house[key] = {
                        "kandang": row.Kandang,
                        "tanggal": stamp,
                        "jumlah": float(row.Jmlh or 0),
                        "jumlah_baris": 1,
                        "indexing": row.Indexing,
                    }
                elif stamp == current["tanggal"]:
                    current["jumlah"] += float(row.Jmlh or 0)
                    current["jumlah_baris"] += 1
            context["data"]["populasi_terbaru_per_kandang"] = list(latest_by_house.values())
            context["source_status"]["temp_jumlah_ayam"] = status

            bird_rows, status = _safe_query(
                session, "ayamklr",
                select(Ayamklr).where(Ayamklr.Tgl >= start)
                .order_by(Ayamklr.Tgl.desc()).limit(MAX_ROWS),
            )
            context["data"]["ayam_keluar_terbaru"] = [
                _row_dict(row, ("ID", "Tgl", "mati", "sakit", "jual", "ket"))
                for row in bird_rows
            ]
            context["source_status"]["ayamklr"] = status

            incoming_rows, status = _safe_query(
                session, "mskanakayam",
                select(Mskanakayam)
                .where(Mskanakayam.TglMsk >= start_iso)
                .order_by(Mskanakayam.TglMsk.desc())
                .limit(MAX_ROWS),
            )
            context["data"]["anak_ayam_masuk_terbaru"] = [
                _row_dict(row, (
                    "ID", "TglMsk", "Jmlh", "Bonus", "Jenis", "Ket",
                    "Bibit", "PosAyamKcl", "Kelas", "PosAyamMini",
                    "PosAyamBsr", "JenisAyam",
                ))
                for row in incoming_rows
            ]
            context["source_status"]["mskanakayam"] = status

            mini_rows, status = _safe_query(
                session, "ayammini",
                select(Ayammini).where(Ayammini.Tgl >= start_iso)
                .order_by(Ayammini.Tgl.desc()).limit(MAX_ROWS),
            )
            context["data"]["ayam_mini_terbaru"] = [
                _row_dict(row, (
                    "ID", "ID_kcl", "Tgl", "Jenis", "Jmlh",
                    "Ket", "JenisAyam", "Kelas", "PosAyamMini",
                ))
                for row in mini_rows
            ]
            context["source_status"]["ayammini"] = status

            vaccine_rows, status = _safe_query(
                session, "ayamvaksin",
                select(Ayamvaksin).where(Ayamvaksin.Tgl >= start_iso)
                .order_by(Ayamvaksin.Tgl.desc()).limit(MAX_ROWS),
            )
            context["data"]["vaksin_terbaru"] = [
                _row_dict(row, (
                    "ID_Kcl", "ID_Mini", "ID_Bsr", "Tgl", "Vaksin",
                    "Obat", "BiayaVaksin", "BiayaObat", "PerVaksin",
                    "KetUmum", "PerObat",
                ))
                for row in vaccine_rows
            ]
            context["source_status"]["ayamvaksin"] = status

            change_rows, status = _safe_query(
                session, "perubahandataayam",
                select(PerubahanDataAyam)
                .order_by(PerubahanDataAyam.Tgl.desc())
                .limit(MAX_ROWS),
            )
            context["data"]["perubahan_data_ayam_terbaru"] = [
                _row_dict(row, ("ID", "Tgl", "Bulan", "JmlhAwal", "JmlhSkrg", "Ket", "Bulan1"))
                for row in change_rows
            ]
            context["source_status"]["perubahandataayam"] = status

        if "telur" in domains:
            production_rows, status = _safe_query(
                session, "telurpro_join_ayam",
                select(Ayam, Telurpro)
                .join(Telurpro, Telurpro.ID == Ayam.ID)
                .where(Telurpro.Tgl >= start_iso)
                .order_by(Telurpro.Tgl.desc(), Ayam.Indexing.asc())
                .limit(MAX_ROWS),
            )
            context["data"]["produksi_telur_per_kandang"] = [
                {
                    "ID_ayam": _json_value(ayam.ID),
                    "Kandang": ayam.Kandang,
                    "Indexing": _json_value(ayam.Indexing),
                    "Jenisayam": ayam.Jenisayam,
                    "Tgl": _json_value(telur.Tgl),
                    "Jmlh": _json_value(telur.Jmlh),
                    "Persen": _json_value(telur.Persen),
                }
                for ayam, telur in production_rows
            ]
            context["source_status"]["telurpro_join_ayam"] = status

        if "pakan" in domains:
            feed_rows, status = _safe_query(
                session, "temp_langsir_mkn",
                select(TempLangsirMkn).where(TempLangsirMkn.Tgl >= start.isoformat())
                .order_by(TempLangsirMkn.Tgl.desc(), TempLangsirMkn.Dist.desc())
                .limit(MAX_ROWS),
            )
            index_to_house = {
                str(house.get("indexing")): house.get("kandang")
                for house in houses
                if house.get("indexing") is not None
            }
            context["data"]["langsir_pakan_terbaru"] = [
                {
                    **_row_dict(row, ("id", "Tgl", "Dist", "Kandang", "JenisMkn", "Goni", "Kg")),
                    "kandang_name_candidate": index_to_house.get(str(row.Kandang)),
                    "mapping_note": "Kecocokan berdasarkan Indexing; belum foreign key terverifikasi.",
                }
                for row in feed_rows
            ]
            context["source_status"]["temp_langsir_mkn"] = status

    return context
