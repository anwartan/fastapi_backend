# from collections import defaultdict
# from datetime import date, datetime, timedelta
# from typing import Any, Callable

# from fastapi import APIRouter, Depends, HTTPException
# from sqlmodel import Session, select

# from app.auth import get_current_user_farm
# from app.database import SessionDB1

# from app.model.farm.ayamklr import Ayamklr
# from app.model.farm.telurpro import Telurpro
# from app.services.farm.external_benchmarks import build_external_comparison


# router = APIRouter()


# # ============================================================
# # KONFIGURASI
# # ============================================================

# MONITORING_DAYS = 30
# BASELINE_DAYS = 7

# BIRD_MEDIUM_MULTIPLIER = 2
# BIRD_HIGH_MULTIPLIER = 3

# EGG_DROP_MEDIUM = 0.30
# EGG_DROP_HIGH = 0.50

# FEED_INCREASE_MEDIUM = 1.50
# FEED_INCREASE_HIGH = 2.00

# FEED_DECREASE_MEDIUM = 0.60
# FEED_DECREASE_HIGH = 0.40

# # Selisih (%) dari tabel standard yang dianggap tidak sesuai.
# FEED_STANDARD_TOLERANCE_PCT = 20.0

# HOUSE_COMPARISON_DAYS = 7
# HOUSE_MORTALITY_MIN_INCREASE = 5
# HOUSE_EGG_DROP_MEDIUM = 0.20
# HOUSE_EGG_DROP_HIGH = 0.35


# # ============================================================
# # UTILITIES
# # ============================================================

# def _to_date(value: Any) -> date | None:
#     if value is None:
#         return None

#     if isinstance(value, datetime):
#         return value.date()

#     if isinstance(value, date):
#         return value

#     raw = str(value).strip()
#     if raw.isdigit() and len(raw) == 8:
#         try:
#             return datetime.strptime(raw, "%Y%m%d").date()
#         except ValueError:
#             pass

#     formats = (
#         "%Y-%m-%d",
#         "%Y-%m-%d %H:%M:%S",
#         "%d-%m-%Y",
#         "%d/%m/%Y",
#         "%Y/%m/%d",
#     )

#     for fmt in formats:
#         try:
#             return datetime.strptime(raw[:19], fmt).date()
#         except ValueError:
#             continue

#     return None


# def _integer(value: Any) -> int:
#     try:
#         return max(0, int(float(value or 0)))
#     except (TypeError, ValueError, OverflowError):
#         return 0


# def _decimal(value: Any) -> float:
#     try:
#         result = float(value or 0)
#         return max(0.0, result)
#     except (TypeError, ValueError, OverflowError):
#         return 0.0


# def _safe_int_id(value: Any) -> int | None:
#     if value is None:
#         return None
#     try:
#         return int(str(value).strip())
#     except (TypeError, ValueError):
#         return None


# def _row_value(row: Any, key: str, default: Any = None) -> Any:
#     if isinstance(row, dict):
#         return row.get(key, default)
#     mapping = getattr(row, "_mapping", None)
#     if mapping is not None:
#         return mapping.get(key, default)
#     try:
#         return row[key]
#     except (KeyError, IndexError, TypeError):
#         return getattr(row, key, default)


# def _mean(values: list[float]) -> float:
#     return sum(values) / len(values) if values else 0.0


# def _daily_sum(
#     rows: list[Any],
#     date_getter: Callable[[Any], Any],
#     value_getter: Callable[[Any], Any],
#     *,
#     decimal_value: bool = False,
# ) -> dict[date, float]:
#     result: dict[date, float] = defaultdict(float)

#     for row in rows:
#         tanggal = _to_date(date_getter(row))
#         if tanggal is None:
#             continue

#         value = (
#             _decimal(value_getter(row))
#             if decimal_value
#             else _integer(value_getter(row))
#         )
#         result[tanggal] += value

#     return dict(result)


# def _change_percent(actual: float, average: float) -> float | None:
#     if average <= 0:
#         return None
#     return round(((actual - average) / average) * 100, 1)


# def _make_warning(
#     *,
#     key: str,
#     title: str,
#     metric_type: str,
#     tanggal: date,
#     actual: float,
#     average: float,
#     unit: str,
#     risk: str,
#     description: str,
#     analysis: str,
#     recommendations: list[str],
#     baseline_days: int,
#     direction: str,
# ) -> dict[str, Any]:
#     return {
#         "id": f"{key}-{tanggal.isoformat()}",
#         "type": metric_type,
#         "title": title,
#         "tanggal": tanggal.isoformat(),
#         "actual": round(actual, 2),
#         "average": round(average, 2),
#         "unit": unit,
#         "change_percent": _change_percent(actual, average),
#         "risk": risk,
#         "direction": direction,
#         "baseline_days": baseline_days,
#         "description": description,
#         "analysis": analysis,
#         "recommendations": recommendations,
#         "scope": (
#             "Analisis mencakup data seluruh peternakan; "
#             "belum dipisahkan per kandang."
#         ),
#     }


# def get_scan_start_date() -> date:
#     return date.today() - timedelta(days=MONITORING_DAYS - 1)


# def _previous_recorded_average(
#     daily: dict[date, float],
#     latest: date,
# ) -> tuple[float, int]:
#     previous_dates = sorted(
#         (tanggal for tanggal in daily if tanggal < latest),
#         reverse=True,
#     )[:BASELINE_DAYS]

#     if len(previous_dates) < 5:
#         return 0.0, len(previous_dates)

#     average = sum(daily[tanggal] for tanggal in previous_dates) / len(previous_dates)
#     return average, len(previous_dates)


# def _empty_result(message: str) -> dict[str, Any]:
#     return {
#         "status": "kosong",
#         "pesan": message,
#     }


# # ============================================================
# # DETEKSI KEMATIAN DAN AYAM SAKIT
# # ============================================================

# def _detect_bird_events(
#     session: Session,
#     start: date,
# ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
#     rows = session.exec(
#         select(Ayamklr)
#         .where(Ayamklr.Tgl >= start)
#         .order_by(Ayamklr.Tgl)
#     ).all()

#     daily: dict[date, dict[str, int]] = defaultdict(
#         lambda: {"mati": 0, "sakit": 0}
#     )

#     for row in rows:
#         tanggal = _to_date(row.Tgl)
#         if tanggal is None:
#             continue
#         daily[tanggal]["mati"] += _integer(row.mati)
#         daily[tanggal]["sakit"] += _integer(row.sakit)

#     if not daily:
#         return [], _empty_result(
#             "Belum ada catatan kematian atau ayam sakit "
#             "dalam periode pemantauan."
#         )

#     latest = max(daily)
#     baseline_dates = sorted(
#         (tanggal for tanggal in daily if tanggal < latest),
#         reverse=True,
#     )[:BASELINE_DAYS]

#     warnings: list[dict[str, Any]] = []
#     metrics = (
#         ("mati", "Kematian ayam meningkat", "kematian"),
#         ("sakit", "Jumlah ayam sakit meningkat", "ayam sakit"),
#     )

#     for metric, title, label in metrics:
#         if len(baseline_dates) < 5:
#             continue

#         values = [daily[tanggal][metric] for tanggal in baseline_dates]
#         average = sum(values) / len(values)
#         actual = daily[latest][metric]

#         if actual <= 0:
#             continue

#         if actual < max(average * BIRD_MEDIUM_MULTIPLIER, average + 5):
#             continue

#         high = actual >= max(average * BIRD_HIGH_MULTIPLIER, average + 10)
#         risk = "tinggi" if high else "sedang"

#         warnings.append(
#             _make_warning(
#                 key=metric,
#                 title=title,
#                 metric_type=metric,
#                 tanggal=latest,
#                 actual=actual,
#                 average=average,
#                 unit="ekor",
#                 risk=risk,
#                 direction="naik",
#                 baseline_days=len(baseline_dates),
#                 description=(
#                     f"Tercatat {actual} ekor {label} pada "
#                     f"{latest:%d-%m-%Y}; rata-rata {len(baseline_dates)} "
#                     f"hari pencatatan sebelumnya {average:.1f} ekor per hari."
#                 ),
#                 analysis=(
#                     "Jumlah hari terakhir melewati ambang "
#                     "pemantauan statistik. Ini bukan diagnosis "
#                     "penyakit. Periksa kondisi ayam dan pastikan "
#                     "pencatatan hariannya benar."
#                 ),
#                 recommendations=[
#                     "Periksa kondisi ayam dan catat gejala yang terlihat.",
#                     "Periksa ketersediaan pakan dan air minum.",
#                     "Periksa suhu dan ventilasi kandang.",
#                     "Pisahkan ayam yang menunjukkan gejala sesuai prosedur.",
#                     "Jika kondisi berlanjut, minta pemeriksaan petugas kesehatan hewan.",
#                 ],
#             )
#         )

#     return warnings, {
#         "tanggal_terakhir": latest.isoformat(),
#         "baseline": f"{len(baseline_dates)} hari pencatatan sebelumnya",
#         "jumlah_hari_pembanding": len(baseline_dates),
#         "jumlah_hari_data": len(daily),
#         "catatan_kualitas": (
#             "Hari tanpa catatan tidak dihitung sebagai nol. "
#             "Deteksi kematian/sakit memerlukan minimal 5 hari pembanding tercatat."
#         ),
#     }


# # ============================================================
# # DETEKSI PRODUKSI TELUR
# # ============================================================

# def _detect_egg_production(
#     session: Session,
#     start_iso: str,
# ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
#     rows = session.exec(
#         select(Telurpro)
#         .where(Telurpro.Tgl >= start_iso)
#         .order_by(Telurpro.Tgl)
#     ).all()

#     daily = _daily_sum(
#         rows,
#         lambda row: row.Tgl,
#         lambda row: row.Jmlh,
#     )

#     if not daily:
#         return [], _empty_result(
#             "Belum ada data produksi telur pada periode pemantauan."
#         )

#     latest = max(daily)
#     average, count = _previous_recorded_average(daily, latest)

#     if count < 5 or average <= 0:
#         return [], {
#             "tanggal_terakhir": latest.isoformat(),
#             "status": "data_pembanding_belum_cukup",
#             "jumlah_hari_pembanding": count,
#         }

#     actual = daily[latest]
#     drop = (average - actual) / average

#     if drop < EGG_DROP_MEDIUM:
#         return [], {
#             "tanggal_terakhir": latest.isoformat(),
#             "jumlah_hari_pembanding": count,
#             "status": "normal",
#         }

#     high = drop >= EGG_DROP_HIGH
#     warning = _make_warning(
#         key="produksi-telur",
#         title="Produksi telur turun",
#         metric_type="produksi_telur",
#         tanggal=latest,
#         actual=actual,
#         average=average,
#         unit="butir",
#         risk="tinggi" if high else "sedang",
#         direction="turun",
#         baseline_days=count,
#         description=(
#             f"Produksi tercatat {actual} butir pada "
#             f"{latest:%d-%m-%Y}, turun {drop * 100:.1f}% "
#             f"dari rata-rata {average:.1f} butir pada "
#             f"{count} hari pencatatan sebelumnya."
#         ),
#         analysis=(
#             "Penurunan produksi melewati ambang pemantauan. "
#             "Periksa konsistensi pengambilan dan input telur, "
#             "kondisi ayam, kualitas pakan, air minum, "
#             "serta perubahan lingkungan."
#         ),
#         recommendations=[
#             "Pastikan semua hasil produksi hari tersebut sudah dicatat.",
#             "Periksa konsumsi pakan dan ketersediaan air minum.",
#             "Periksa suhu, pencahayaan, dan ventilasi.",
#             "Periksa kondisi ayam petelur.",
#             "Bandingkan hasil per jenis ayam atau kandang jika datanya tersedia.",
#         ],
#     )

#     return [warning], {
#         "tanggal_terakhir": latest.isoformat(),
#         "baseline": f"{count} hari pencatatan sebelumnya",
#         "jumlah_hari_pembanding": count,
#         "status": "anomali" if warning else "normal",
#     }


# # ============================================================
# # FAKTOR PAKAN
# # ============================================================

# def _check_feed_factor(
#     feed_info: dict[str, Any] | None,
#     house: str,
#     start: date,
#     end: date,
# ) -> dict[str, Any]:
#     """Faktor pakan ayam dewasa: Ayammkn (kg) / populasi dibanding tabel Standard menurut umur.

#     Aturan: bila produksi tidak sesuai rata-rata, cek pakan; bila pakan tidak sesuai
#     tabel standar, laporkan pakan sebagai salah satu faktor penurunan.
#     """
#     period = f"{start:%d-%m-%Y} s.d. {end:%d-%m-%Y}"
#     info = feed_info or {}
#     verdict = info.get("penilaian")
#     if verdict is None:
#         reason = info.get("catatan") or info.get("status") or "data pakan tidak ditemukan"
#         return {
#             "status": "data_belum_cukup",
#             "faktor_pakan": None,
#             "kesimpulan": f"Faktor pakan kandang {house} belum dapat dinilai ({period}): {reason}.",
#         }
#     actual = info.get("gram_per_ekor_per_hari")
#     standard = info.get("standar_gram_per_ekor_per_hari")
#     deviation = info.get("selisih_vs_standar_persen")
#     if verdict == "di_bawah_standar":
#         text = (
#             f"Pakan kandang {house} {actual} g/ekor/hari, {abs(deviation)}% di bawah standar {standard} g. "
#             "Pakan menjadi salah satu faktor penurunan produksi."
#         )
#         factor = True
#     elif verdict == "di_atas_standar":
#         text = (
#             f"Pakan kandang {house} {actual} g/ekor/hari, {deviation}% di atas standar {standard} g; "
#             "periksa pemborosan atau kesalahan input. Bukan penjelasan penurunan produksi."
#         )
#         factor = False
#     else:
#         text = (
#             f"Pakan kandang {house} {actual} g/ekor/hari, sesuai standar {standard} g "
#             f"(selisih {deviation}%). Pakan bukan faktor utama penurunan produksi."
#         )
#         factor = False
#     return {"status": "diperiksa", "faktor_pakan": factor, "kesimpulan": text, "detail": info}


# # ============================================================
# # ANALISIS PER KANDANG: KEMATIAN + PRODUKSI TELUR
# # ============================================================

# def _detect_house_anomalies(
#     session: Session,
#     start: date,
#     end: date,
#     shared_context: dict[str, Any] | None = None,
# ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
#     """Bandingkan kematian dan produksi per kandang dari konteks bersama Chat."""
#     warnings: list[dict[str, Any]] = []
#     try:
#         if shared_context is None:
#             from app.services.farm.farm_query_engine import build_question_context
#             shared_context = build_question_context(
#                 session=session,
#                 question="analisis seluruh kandang: kematian dan produksi telur",
#                 start_date=start,
#                 end_date=end,
#                 planned_domains={"ayam", "telur", "pakan", "referensi"},
#                 preserve_detail=True,
#             )

#         source_status = shared_context.get("source_status") or {}
#         required_sources = ("ayam", "ayamklr", "telurpro")
#         failed_sources = {
#             name: source_status.get(name)
#             for name in required_sources
#             if source_status.get(name, {}).get("status") == "error"
#         }
#         truncated_sources = {
#             name: source_status.get(name)
#             for name in required_sources
#             if source_status.get(name, {}).get("truncated")
#         }
#         if failed_sources or truncated_sources:
#             return [], {
#                 "status": "error",
#                 "keterangan": (
#                     "Scan dibatalkan karena data sumber wajib gagal dibaca atau melewati batas baris. "
#                     "Hasil parsial tidak dianggap normal."
#                 ),
#                 "sumber_gagal": list(failed_sources.keys()),
#                 "sumber_terpotong": list(truncated_sources.keys()),
#             }

#         context_data = shared_context.get("data") or {}
#         house_rows = context_data.get("data_ayam") or []
#         id_to_house: dict[int, str] = {}
#         for row in house_rows:
#             ayam_id = _safe_int_id(_row_value(row, "ID"))
#             kandang = _row_value(row, "Kandang")
#             if ayam_id is not None and kandang is not None and str(kandang).strip():
#                 id_to_house[ayam_id] = str(kandang).strip()

#         if not id_to_house:
#             return [], {"status": "data_kandang_kosong", "keterangan": "Tidak ada relasi Ayam.ID ke Ayam.Kandang."}

#         mortality_result = [
#             {
#                 "ayam_id": _row_value(row, "ID"),
#                 "tanggal": _row_value(row, "Tgl"),
#                 "mati": _row_value(row, "mati", 0),
#                 "sakit": _row_value(row, "sakit", 0),
#                 "jual": _row_value(row, "jual", 0),
#             }
#             for row in (context_data.get("ayam_keluar") or [])
#         ]
#         egg_result = [
#             {
#                 "ayam_id": _row_value(row, "ID_ayam"),
#                 "tanggal": _row_value(row, "Tgl"),
#                 "jumlah": _row_value(row, "Jmlh_butir", 0),
#                 "persen": _row_value(row, "Persen"),
#             }
#             for row in (context_data.get("produksi_telur") or [])
#         ]
#     except Exception as exc:
#         session.rollback()
#         return [], {
#             "status": "error",
#             "keterangan": "Mesin konteks bersama Farm gagal dibaca; data tidak dianggap nol.",
#             "error": str(exc)[:500],
#         }

#     mortality_by_house: dict[str, dict[date, dict[str, float]]] = defaultdict(
#         lambda: defaultdict(lambda: {"mati": 0.0, "sakit": 0.0, "jual": 0.0})
#     )
#     for row in mortality_result:
#         ayam_id = _safe_int_id(_row_value(row, "ayam_id"))
#         house = id_to_house.get(ayam_id) if ayam_id is not None else None
#         day = _to_date(_row_value(row, "tanggal"))
#         if not house or not day or day < start or day > end:
#             continue
#         bucket = mortality_by_house[house][day]
#         for field in ("mati", "sakit", "jual"):
#             bucket[field] += _integer(_row_value(row, field))

#     eggs_by_house: dict[str, dict[date, dict[str, Any]]] = defaultdict(
#         lambda: defaultdict(lambda: {"jumlah": 0.0, "persen_values": [], "standard_values": [], "age_values": [], "rows": 0})
#     )
#     for row in egg_result:
#         ayam_id = _safe_int_id(_row_value(row, "ayam_id"))
#         house = id_to_house.get(ayam_id) if ayam_id is not None else None
#         day = _to_date(_row_value(row, "tanggal"))
#         if not house or not day or day < start or day > end:
#             continue
#         bucket = eggs_by_house[house][day]
#         bucket["jumlah"] += _decimal(_row_value(row, "jumlah"))
#         persen = _row_value(row, "persen")
#         if persen is not None:
#             try:
#                 bucket["persen_values"].append(float(persen))
#             except (TypeError, ValueError):
#                 pass
#         bucket["rows"] += 1

#     feed_by_house: dict[str, dict[str, Any]] = {}
#     comparison_ctx = shared_context.get("analisa_perbandingan_kandang") or {}
#     for house_row in comparison_ctx.get("kandang") or []:
#         if isinstance(house_row, dict) and house_row.get("kandang"):
#             feed_by_house[str(house_row["kandang"]).strip()] = house_row.get("pakan_dewasa") or {}
#     all_houses = sorted(set(id_to_house.values()), key=lambda value: value.casefold())
#     summaries: list[dict[str, Any]] = []
#     alerts_by_house: dict[str, dict[str, bool]] = defaultdict(lambda: {"mortality": False, "production": False})

#     for house in all_houses:
#         death_days = sorted(mortality_by_house.get(house, {}).keys())
#         egg_days = sorted(eggs_by_house.get(house, {}).keys())
#         house_alerts: list[str] = []
#         mortality_detail: dict[str, Any] = {"status": "data_pembanding_belum_cukup"}
#         production_detail: dict[str, Any] = {"status": "data_pembanding_belum_cukup"}

#         if len(death_days) >= HOUSE_COMPARISON_DAYS * 2:
#             previous_days = death_days[-(HOUSE_COMPARISON_DAYS * 2):-HOUSE_COMPARISON_DAYS]
#             recent_days = death_days[-HOUSE_COMPARISON_DAYS:]
#             previous_deaths = sum(mortality_by_house[house][d]["mati"] for d in previous_days)
#             recent_deaths = sum(mortality_by_house[house][d]["mati"] for d in recent_days)
#             previous_sick = sum(mortality_by_house[house][d]["sakit"] for d in previous_days)
#             recent_sick = sum(mortality_by_house[house][d]["sakit"] for d in recent_days)
#             delta = recent_deaths - previous_deaths
#             increase_pct = _change_percent(recent_deaths, previous_deaths)
#             mortality_detail = {
#                 "status": "diperiksa",
#                 "hari_pembanding_sebelumnya": len(previous_days),
#                 "hari_pembanding_terbaru": len(recent_days),
#                 "kematian_sebelumnya": int(previous_deaths),
#                 "kematian_terbaru": int(recent_deaths),
#                 "perubahan_kematian_persen": increase_pct,
#                 "ayam_sakit_sebelumnya": int(previous_sick),
#                 "ayam_sakit_terbaru": int(recent_sick),
#                 "tanggal_terbaru": recent_days[-1].isoformat(),
#             }
#             mortality_anomaly = (
#                 recent_deaths >= previous_deaths * BIRD_MEDIUM_MULTIPLIER
#                 and delta >= HOUSE_MORTALITY_MIN_INCREASE
#             ) or (previous_deaths == 0 and recent_deaths >= HOUSE_MORTALITY_MIN_INCREASE)
#             if mortality_anomaly:
#                 alerts_by_house[house]["mortality"] = True
#                 house_alerts.append("kematian_meningkat")
#                 risk = "tinggi" if (
#                     recent_deaths >= max(previous_deaths * BIRD_HIGH_MULTIPLIER, previous_deaths + 10)
#                 ) else "sedang"
#                 pct_text = (
#                     f"naik {increase_pct:.1f}%"
#                     if increase_pct is not None
#                     else "meningkat dari periode sebelumnya yang tercatat 0 ekor"
#                 )
#                 previous_text = f" (sebelumnya {int(previous_deaths)} ekor)" if increase_pct is not None else ""
#                 warnings.append({
#                     "id": f"kematian-{house}-{recent_days[-1].isoformat()}",
#                     "type": "kematian_per_kandang",
#                     "title": f"Kematian ayam meningkat di kandang {house}",
#                     "kandang": house,
#                     "tanggal": recent_days[-1].isoformat(),
#                     "actual": int(recent_deaths),
#                     "average": round(previous_deaths, 1),
#                     "unit": "ekor / 7 hari tercatat",
#                     "change_percent": increase_pct,
#                     "risk": risk,
#                     "direction": "naik",
#                     "baseline_days": len(previous_days),
#                     "description": (
#                         f"Kandang {house}: kematian {int(recent_deaths)} ekor pada 7 tanggal "
#                         f"pencatatan terbaru, {pct_text}{previous_text}."
#                     ),
#                     "analysis": (
#                         "Peningkatan kematian merupakan sinyal kejanggalan operasional, bukan diagnosis penyakit. "
#                         "Periksa penyebab kematian, gejala, pakan, air, ventilasi, suhu, dan perubahan populasi kandang."
#                     ),
#                     "recommendations": [
#                         "Periksa dan dokumentasikan ayam mati serta gejala sebelum mati.",
#                         "Periksa ayam sakit, konsumsi pakan dan air, suhu, serta ventilasi.",
#                         "Periksa catatan populasi kandang dan validasi jumlah kematian.",
#                         "Hubungi dokter hewan atau petugas kesehatan hewan jika kematian berlanjut atau terjadi mendadak.",
#                     ],
#                     "scope": "Per kandang; relasi Ayamklr.ID = Ayam.ID = Ayam.Kandang.",
#                 })

#         if len(egg_days) >= HOUSE_COMPARISON_DAYS * 2:
#             previous_days = egg_days[-(HOUSE_COMPARISON_DAYS * 2):-HOUSE_COMPARISON_DAYS]
#             recent_days = egg_days[-HOUSE_COMPARISON_DAYS:]
#             previous_values = [eggs_by_house[house][d]["jumlah"] for d in previous_days]
#             recent_values = [eggs_by_house[house][d]["jumlah"] for d in recent_days]
#             previous_avg = _mean(previous_values)
#             recent_avg = _mean(recent_values)
#             drop_pct = ((previous_avg - recent_avg) / previous_avg * 100) if previous_avg > 0 else None
#             previous_persen = [v for d in previous_days for v in eggs_by_house[house][d]["persen_values"]]
#             recent_persen = [v for d in recent_days for v in eggs_by_house[house][d]["persen_values"]]
#             prev_persen_avg = _mean(previous_persen) if previous_persen else None
#             recent_persen_avg = _mean(recent_persen) if recent_persen else None
#             persen_change = (
#                 ((recent_persen_avg - prev_persen_avg) / prev_persen_avg * 100)
#                 if prev_persen_avg is not None and prev_persen_avg > 0 and recent_persen_avg is not None
#                 else None
#             )
#             production_detail = {
#                 "status": "diperiksa",
#                 "hari_pembanding_sebelumnya": len(previous_days),
#                 "hari_pembanding_terbaru": len(recent_days),
#                 "rata_rata_butir_sebelumnya_per_hari_tercatat": round(previous_avg, 2),
#                 "rata_rata_butir_terbaru_per_hari_tercatat": round(recent_avg, 2),
#                 "penurunan_produksi_persen": round(drop_pct, 1) if drop_pct is not None else None,
#                 "rata_rata_persen_telurpro_sebelumnya": round(prev_persen_avg, 2) if prev_persen_avg is not None else None,
#                 "rata_rata_persen_telurpro_terbaru": round(recent_persen_avg, 2) if recent_persen_avg is not None else None,
#                 "perubahan_persen_telurpro": round(persen_change, 1) if persen_change is not None else None,
#                 "tanggal_terbaru": recent_days[-1].isoformat(),
#             }
#             if drop_pct is not None and drop_pct >= HOUSE_EGG_DROP_MEDIUM:
#                 alerts_by_house[house]["production"] = True
#                 house_alerts.append("produksi_menurun")
#                 risk = "tinggi" if drop_pct >= HOUSE_EGG_DROP_HIGH else "sedang"
#                 feed_factor = _check_feed_factor(feed_by_house.get(house), house, recent_days[0], recent_days[-1])
#                 production_detail["faktor_pakan"] = feed_factor
#                 persen_text = ""
#                 if prev_persen_avg is not None and recent_persen_avg is not None:
#                     persen_text = (
#                         f" Rata-rata Telurpro.Persen berubah dari {prev_persen_avg:.2f}% "
#                         f"menjadi {recent_persen_avg:.2f}%."
#                     )
#                 warnings.append({
#                     "id": f"produksi-{house}-{recent_days[-1].isoformat()}",
#                     "type": "produksi_telur_per_kandang",
#                     "title": f"Produksi telur turun di kandang {house}",
#                     "kandang": house,
#                     "tanggal": recent_days[-1].isoformat(),
#                     "actual": round(recent_avg, 2),
#                     "average": round(previous_avg, 2),
#                     "unit": "butir per hari tercatat",
#                     "change_percent": round(-drop_pct, 1),
#                     "risk": risk,
#                     "direction": "turun",
#                     "baseline_days": len(previous_days),
#                     "description": (
#                         f"Kandang {house}: rata-rata produksi turun dari {previous_avg:.2f} menjadi "
#                         f"{recent_avg:.2f} butir per hari pencatatan, turun {drop_pct:.1f}% dibandingkan "
#                         f"7 tanggal pencatatan sebelumnya.{persen_text} {feed_factor['kesimpulan']}"
#                     ),
#                     "analysis": f"{feed_factor['kesimpulan']} Ini indikasi untuk pemeriksaan, bukan bukti sebab-akibat.",
#                     "faktor_pakan": feed_factor,
#                     "recommendations": [
#                         "Pastikan seluruh produksi pada tanggal pembanding sudah diinput.",
#                         "Periksa populasi aktif dan perubahan ayam di kandang.",
#                         "Periksa pakan, air minum, pencahayaan, suhu, ventilasi, dan kondisi kesehatan ayam.",
#                         "Bandingkan umur flock dan standar produksi sebelum menyimpulkan performa di bawah standar.",
#                     ],
#                     "scope": "Per kandang; relasi Telurpro.ID = Ayam.ID = Ayam.Kandang.",
#                 })

#         summaries.append({
#             "kandang": house,
#             "kematian": mortality_detail,
#             "produksi_telur": production_detail,
#             "kejanggalan": house_alerts,
#             "indikasi_gabungan": bool(alerts_by_house[house]["mortality"] and alerts_by_house[house]["production"]),
#         })

#         if alerts_by_house[house]["mortality"] and alerts_by_house[house]["production"]:
#             warnings.append({
#                 "id": f"gabungan-{house}-{end.isoformat()}",
#                 "type": "risiko_gabungan_per_kandang",
#                 "title": f"Kematian meningkat dan produksi turun di kandang {house}",
#                 "kandang": house,
#                 "tanggal": end.isoformat(),
#                 "actual": None,
#                 "average": None,
#                 "unit": "indikasi gabungan",
#                 "change_percent": None,
#                 "risk": "tinggi",
#                 "direction": "gabungan",
#                 "baseline_days": HOUSE_COMPARISON_DAYS,
#                 "description": (
#                     f"Kandang {house} menunjukkan dua sinyal bersamaan: kematian ayam meningkat "
#                     "dan produksi telur menurun dibandingkan periode pencatatan sebelumnya. "
#                     "Ini perlu diprioritaskan untuk pemeriksaan langsung."
#                 ),
#                 "analysis": (
#                     "Kedua perubahan dapat berkaitan, tetapi hubungan sebab-akibat belum dapat dipastikan "
#                     "dari data agregat. Periksa apakah keduanya terjadi pada flock/kelompok ayam yang sama, "
#                     "validasi data, dan lakukan pemeriksaan kesehatan."
#                 ),
#                 "recommendations": [
#                     "Prioritaskan pemeriksaan kandang ini.",
#                     "Cocokkan tanggal kematian dengan tanggal penurunan produksi.",
#                     "Periksa populasi aktif dan umur flock.",
#                     "Periksa gejala klinis dan konsultasikan dengan petugas kesehatan hewan.",
#                 ],
#                 "scope": "Indikasi gabungan per kandang; bukan diagnosis sebab-akibat.",
#             })

#     return warnings, {
#         "status": "berhasil",
#         "periode_mulai": start.isoformat(),
#         "periode_sampai": end.isoformat(),
#         "jumlah_kandang": len(all_houses),
#         "jumlah_kandang_dengan_anomali": sum(bool(x["kejanggalan"]) for x in summaries),
#         "jumlah_kandang_data_pembanding_cukup": sum(
#             x["kematian"].get("status") == "diperiksa" or x["produksi_telur"].get("status") == "diperiksa"
#             for x in summaries
#         ),
#         "metode_perbandingan": (
#             "7 tanggal pencatatan terbaru dibandingkan 7 tanggal pencatatan sebelumnya per kandang; "
#             "tanggal tanpa catatan tidak dianggap nol."
#         ),
#         "kandang": summaries,
#         "catatan": [
#             "Kematian dihubungkan melalui Ayamklr.ID = Ayam.ID, lalu dikelompokkan memakai Ayam.Kandang.",
#             "Produksi dihubungkan melalui Telurpro.ID = Ayam.ID, lalu dikelompokkan memakai Ayam.Kandang.",
#             "Penurunan butir dihitung per hari pencatatan; Telurpro.Persen ditampilkan sebagai pendukung.",
#             "Standar makanan tidak digunakan untuk menilai persentase produksi telur. Tabel datapebanding tidak digunakan sebagai standar produksi telur.",
#             "Hari tanpa baris tidak dianggap nol; jika kurang dari 14 tanggal pencatatan, hasil diberi status data pembanding belum cukup.",
#         ],
#     }


# def _vaccine_scan_summary(shared_context: dict[str, Any], start: date, end: date) -> dict[str, Any]:
#     """Ringkasan vaksin/obat dari tiga jalur ID yang sama dengan Chat."""
#     summary = shared_context.get("ringkasan_periode_historis") or {}
#     per_house = summary.get("vaksin_obat_per_kandang") or []
#     unmapped = summary.get("catatan_vaksin_obat_tidak_terpetakan")
#     return {
#         "status": "diperiksa",
#         "periode_mulai": start.isoformat(),
#         "periode_sampai": end.isoformat(),
#         "ringkasan_per_kandang": per_house,
#         "jumlah_catatan_tidak_terpetakan": unmapped,
#         "aturan": summary.get("aturan_pemetaan_vaksin_obat"),
#         "batasan": "Riwayat tercatat saja; status terlambat/belum waktunya tidak dinilai karena jadwal acuan belum tersedia.",
#     }


# # ============================================================
# # ENDPOINT UTAMA
# # ============================================================

# def _mortality_population_context(shared_context: dict[str, Any], today: date) -> dict[str, Any]:
#     """Population and mortality from the shared Farm context, not TempJmlhAyam."""
#     data = shared_context.get("data") or {}
#     start = today - timedelta(days=6)
#     mortality_7d = 0
#     mortality_has_rows = False
#     for row in data.get("ayam_keluar") or []:
#         row_date = _to_date(_row_value(row, "Tgl"))
#         if row_date and start <= row_date <= today:
#             mortality_has_rows = True
#             mortality_7d += _integer(_row_value(row, "mati", 0))
#     population_info = data.get("populasi_terkini") or {}
#     population = population_info.get("jumlah_ekor")
#     population_date = population_info.get("tanggal_data_terbaru")
#     return {
#         "mortality_7d": mortality_7d if mortality_has_rows else None,
#         "population": population,
#         "population_date": population_date,
#     }


# def analyze_farm_anomalies(session: Session, today: date | None = None) -> dict[str, Any]:
#     """Fungsi analisis murni yang dipakai API dan pemindai mingguan."""
#     today = today or date.today()
#     start = today - timedelta(days=MONITORING_DAYS - 1)
#     warnings: list[dict[str, Any]] = []
#     from app.services.farm.farm_query_engine import build_question_context

#     shared_context = build_question_context(
#         session=session,
#         question="analisis seluruh kandang: kematian produksi pakan vaksin obat",
#         start_date=start,
#         end_date=today,
#         planned_domains={"ayam", "telur", "pakan", "referensi"},
#         preserve_detail=True,
#     )
#     house_warnings, house_meta = _detect_house_anomalies(session, start, today, shared_context)
#     feed_warnings: list[dict[str, Any]] = []
#     feed_meta = {
#         "status": "tidak_dinilai",
#         "catatan": "Pakan ayam dewasa dinilai per kandang saat produksi turun (Ayammkn dibanding tabel Standard menurut umur).",
#     }
#     feed_bird_warnings: list[dict[str, Any]] = []
#     feed_bird_meta = {
#         "status": "belum_dinilai",
#         "catatan": "Perbandingan gram/ekor membutuhkan validasi populasi dan umur per flock pada data produksi aktual.",
#     }
#     vaccine_meta = _vaccine_scan_summary(shared_context, start, today)
#     mortality_context = _mortality_population_context(shared_context, today)
#     external_comparison = (
#         build_external_comparison(
#             mortality_7d=mortality_context["mortality_7d"],
#             population=mortality_context["population"],
#             population_date=mortality_context["population_date"],
#         )
#         if mortality_context["mortality_7d"] is not None
#         else {
#             "status": "data_mortalitas_tidak_tercatat",
#             "catatan": "Tidak ada catatan kematian pada periode pembanding; bukan berarti nol.",
#         }
#     )

#     warnings.extend(house_warnings)
#     warnings.extend(feed_bird_warnings)
#     warnings.sort(key=lambda item: (
#         item.get("risk") != "tinggi",
#         item.get("tanggal") or "",
#         item.get("type") or "",
#     ))

#     return {
#         "data": warnings,
#         "meta": {
#             "periode_pemantauan_hari": MONITORING_DAYS,
#             "baseline": (
#                 "Pemantauan 30 hari; per kandang membandingkan 7 tanggal "
#                 "pencatatan terbaru dengan 7 tanggal pencatatan sebelumnya. "
#                 "Hari tanpa catatan tidak dianggap nol."
#             ),
#             "metode": (
#                 "Aturan statistik konservatif; bukan diagnosis AI "
#                 "atau diagnosis kesehatan hewan."
#             ),
#             "total_anomali": len(warnings),
#             "perbandingan_eksternal": external_comparison,
#             "kategori": {
#                 "analisis_per_kandang": house_meta,
#                 "pemakaian_pakan_total": feed_meta,
#                 "pakan_per_ekor": feed_bird_meta,
#                 "riwayat_vaksin": vaccine_meta,
#             },
#             "catatan": (
#                 "Anomali kematian dan produksi dibandingkan per kandang menggunakan "
#                 "relasi Ayamklr.ID/Telurpro.ID ke Ayam.ID lalu Ayam.Kandang. "
#                 "Hasil gabungan adalah indikasi untuk pemeriksaan, bukan diagnosis "
#                 "atau bukti sebab-akibat. Hari tanpa catatan tidak dianggap nol."
#             ),
#         },
#     }


# def _require_farm_ai_level(user: Any) -> None:
#     tingkat = str(user.get("Tingkat", "") if isinstance(user, dict) else getattr(user, "Tingkat", "")).strip()
#     if tingkat not in {"1", "2"}:
#         raise HTTPException(
#             status_code=403,
#             detail="Farm AI hanya dapat diakses oleh Tingkat 1 dan Tingkat 2.",
#         )


# @router.get("/anomalies")
# def get_anomalies(
#     session: SessionDB1,
#     current_user=Depends(get_current_user_farm),
# ):
#     _require_farm_ai_level(current_user)
#     return analyze_farm_anomalies(session)
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.auth import get_current_user_farm
from app.database import SessionDB1

from app.model.farm.ayamklr import Ayamklr
from app.model.farm.telurpro import Telurpro
from app.services.farm.external_benchmarks import build_external_comparison


router = APIRouter()


# ============================================================
# KONFIGURASI
# ============================================================

MONITORING_DAYS = 30
BASELINE_DAYS = 7

BIRD_MEDIUM_MULTIPLIER = 2
BIRD_HIGH_MULTIPLIER = 3

EGG_DROP_MEDIUM = 0.30
EGG_DROP_HIGH = 0.50

FEED_INCREASE_MEDIUM = 1.50
FEED_INCREASE_HIGH = 2.00

FEED_DECREASE_MEDIUM = 0.60
FEED_DECREASE_HIGH = 0.40

# Selisih (%) dari tabel standard yang dianggap tidak sesuai.
FEED_STANDARD_TOLERANCE_PCT = 20.0

HOUSE_COMPARISON_DAYS = 7
HOUSE_MORTALITY_MIN_INCREASE = 5
HOUSE_EGG_DROP_MEDIUM = 0.20
HOUSE_EGG_DROP_HIGH = 0.35


# ============================================================
# UTILITIES
# ============================================================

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

    formats = (
        "%Y-%m-%d",
        "%Y-%m-%d %H:%M:%S",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%Y/%m/%d",
    )

    for fmt in formats:
        try:
            return datetime.strptime(raw[:19], fmt).date()
        except ValueError:
            continue

    return None


def _integer(value: Any) -> int:
    try:
        return max(0, int(float(value or 0)))
    except (TypeError, ValueError, OverflowError):
        return 0


def _decimal(value: Any) -> float:
    try:
        result = float(value or 0)
        return max(0.0, result)
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _safe_int_id(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _row_value(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    mapping = getattr(row, "_mapping", None)
    if mapping is not None:
        return mapping.get(key, default)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return getattr(row, key, default)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _daily_sum(
    rows: list[Any],
    date_getter: Callable[[Any], Any],
    value_getter: Callable[[Any], Any],
    *,
    decimal_value: bool = False,
) -> dict[date, float]:
    result: dict[date, float] = defaultdict(float)

    for row in rows:
        tanggal = _to_date(date_getter(row))
        if tanggal is None:
            continue

        value = (
            _decimal(value_getter(row))
            if decimal_value
            else _integer(value_getter(row))
        )
        result[tanggal] += value

    return dict(result)


def _change_percent(actual: float, average: float) -> float | None:
    if average <= 0:
        return None
    return round(((actual - average) / average) * 100, 1)


def _make_warning(
    *,
    key: str,
    title: str,
    metric_type: str,
    tanggal: date,
    actual: float,
    average: float,
    unit: str,
    risk: str,
    description: str,
    analysis: str,
    recommendations: list[str],
    baseline_days: int,
    direction: str,
) -> dict[str, Any]:
    return {
        "id": f"{key}-{tanggal.isoformat()}",
        "type": metric_type,
        "title": title,
        "tanggal": tanggal.isoformat(),
        "actual": round(actual, 2),
        "average": round(average, 2),
        "unit": unit,
        "change_percent": _change_percent(actual, average),
        "risk": risk,
        "direction": direction,
        "baseline_days": baseline_days,
        "description": description,
        "analysis": analysis,
        "recommendations": recommendations,
        "scope": (
            "Analisis mencakup data seluruh peternakan; "
            "belum dipisahkan per kandang."
        ),
    }


def get_scan_start_date() -> date:
    return date.today() - timedelta(days=MONITORING_DAYS - 1)


def _previous_recorded_average(
    daily: dict[date, float],
    latest: date,
) -> tuple[float, int]:
    previous_dates = sorted(
        (tanggal for tanggal in daily if tanggal < latest),
        reverse=True,
    )[:BASELINE_DAYS]

    if len(previous_dates) < 5:
        return 0.0, len(previous_dates)

    average = sum(daily[tanggal] for tanggal in previous_dates) / len(previous_dates)
    return average, len(previous_dates)


def _empty_result(message: str) -> dict[str, Any]:
    return {
        "status": "kosong",
        "pesan": message,
    }


# ============================================================
# DETEKSI KEMATIAN DAN AYAM SAKIT
# ============================================================

def _detect_bird_events(
    session: Session,
    start: date,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows = session.exec(
        select(Ayamklr)
        .where(Ayamklr.Tgl >= start)
        .order_by(Ayamklr.Tgl)
    ).all()

    daily: dict[date, dict[str, int]] = defaultdict(
        lambda: {"mati": 0, "sakit": 0}
    )

    for row in rows:
        tanggal = _to_date(row.Tgl)
        if tanggal is None:
            continue
        daily[tanggal]["mati"] += _integer(row.mati)
        daily[tanggal]["sakit"] += _integer(row.sakit)

    if not daily:
        return [], _empty_result(
            "Belum ada catatan kematian atau ayam sakit "
            "dalam periode pemantauan."
        )

    latest = max(daily)
    baseline_dates = sorted(
        (tanggal for tanggal in daily if tanggal < latest),
        reverse=True,
    )[:BASELINE_DAYS]

    warnings: list[dict[str, Any]] = []
    metrics = (
        ("mati", "Kematian ayam meningkat", "kematian"),
        ("sakit", "Jumlah ayam sakit meningkat", "ayam sakit"),
    )

    for metric, title, label in metrics:
        if len(baseline_dates) < 5:
            continue

        values = [daily[tanggal][metric] for tanggal in baseline_dates]
        average = sum(values) / len(values)
        actual = daily[latest][metric]

        if actual <= 0:
            continue

        if actual < max(average * BIRD_MEDIUM_MULTIPLIER, average + 5):
            continue

        high = actual >= max(average * BIRD_HIGH_MULTIPLIER, average + 10)
        risk = "tinggi" if high else "sedang"

        warnings.append(
            _make_warning(
                key=metric,
                title=title,
                metric_type=metric,
                tanggal=latest,
                actual=actual,
                average=average,
                unit="ekor",
                risk=risk,
                direction="naik",
                baseline_days=len(baseline_dates),
                description=(
                    f"Tercatat {actual} ekor {label} pada "
                    f"{latest:%d-%m-%Y}; rata-rata {len(baseline_dates)} "
                    f"hari pencatatan sebelumnya {average:.1f} ekor per hari."
                ),
                analysis=(
                    "Jumlah hari terakhir melewati ambang "
                    "pemantauan statistik. Ini bukan diagnosis "
                    "penyakit. Periksa kondisi ayam dan pastikan "
                    "pencatatan hariannya benar."
                ),
                recommendations=[
                    "Periksa kondisi ayam dan catat gejala yang terlihat.",
                    "Periksa ketersediaan pakan dan air minum.",
                    "Periksa suhu dan ventilasi kandang.",
                    "Pisahkan ayam yang menunjukkan gejala sesuai prosedur.",
                    "Jika kondisi berlanjut, minta pemeriksaan petugas kesehatan hewan.",
                ],
            )
        )

    return warnings, {
        "tanggal_terakhir": latest.isoformat(),
        "baseline": f"{len(baseline_dates)} hari pencatatan sebelumnya",
        "jumlah_hari_pembanding": len(baseline_dates),
        "jumlah_hari_data": len(daily),
        "catatan_kualitas": (
            "Hari tanpa catatan tidak dihitung sebagai nol. "
            "Deteksi kematian/sakit memerlukan minimal 5 hari pembanding tercatat."
        ),
    }


# ============================================================
# DETEKSI PRODUKSI TELUR
# ============================================================

def _detect_egg_production(
    session: Session,
    start_iso: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows = session.exec(
        select(Telurpro)
        .where(Telurpro.Tgl >= start_iso)
        .order_by(Telurpro.Tgl)
    ).all()

    daily = _daily_sum(
        rows,
        lambda row: row.Tgl,
        lambda row: row.Jmlh,
    )

    if not daily:
        return [], _empty_result(
            "Belum ada data produksi telur pada periode pemantauan."
        )

    latest = max(daily)
    average, count = _previous_recorded_average(daily, latest)

    if count < 5 or average <= 0:
        return [], {
            "tanggal_terakhir": latest.isoformat(),
            "status": "data_pembanding_belum_cukup",
            "jumlah_hari_pembanding": count,
        }

    actual = daily[latest]
    drop = (average - actual) / average

    if drop < EGG_DROP_MEDIUM:
        return [], {
            "tanggal_terakhir": latest.isoformat(),
            "jumlah_hari_pembanding": count,
            "status": "normal",
        }

    high = drop >= EGG_DROP_HIGH
    warning = _make_warning(
        key="produksi-telur",
        title="Produksi telur turun",
        metric_type="produksi_telur",
        tanggal=latest,
        actual=actual,
        average=average,
        unit="butir",
        risk="tinggi" if high else "sedang",
        direction="turun",
        baseline_days=count,
        description=(
            f"Produksi tercatat {actual} butir pada "
            f"{latest:%d-%m-%Y}, turun {drop * 100:.1f}% "
            f"dari rata-rata {average:.1f} butir pada "
            f"{count} hari pencatatan sebelumnya."
        ),
        analysis=(
            "Penurunan produksi melewati ambang pemantauan. "
            "Periksa konsistensi pengambilan dan input telur, "
            "kondisi ayam, kualitas pakan, air minum, "
            "serta perubahan lingkungan."
        ),
        recommendations=[
            "Pastikan semua hasil produksi hari tersebut sudah dicatat.",
            "Periksa konsumsi pakan dan ketersediaan air minum.",
            "Periksa suhu, pencahayaan, dan ventilasi.",
            "Periksa kondisi ayam petelur.",
            "Bandingkan hasil per jenis ayam atau kandang jika datanya tersedia.",
        ],
    )

    return [warning], {
        "tanggal_terakhir": latest.isoformat(),
        "baseline": f"{count} hari pencatatan sebelumnya",
        "jumlah_hari_pembanding": count,
        "status": "anomali" if warning else "normal",
    }


# ============================================================
# FAKTOR PAKAN
# ============================================================

def _check_feed_factor(
    feed_info: dict[str, Any] | None,
    house: str,
    start: date,
    end: date,
) -> dict[str, Any]:
    """Faktor pakan ayam dewasa: Ayammkn (kg) / populasi dibanding tabel Standard menurut umur.

    Aturan: bila produksi tidak sesuai rata-rata, cek pakan; bila pakan tidak sesuai
    tabel standar, laporkan pakan sebagai salah satu faktor penurunan.
    """
    period = f"{start:%d-%m-%Y} s.d. {end:%d-%m-%Y}"
    info = feed_info or {}
    verdict = info.get("penilaian")
    if verdict is None:
        reason = info.get("catatan") or info.get("status") or "data pakan tidak ditemukan"
        return {
            "status": "data_belum_cukup",
            "faktor_pakan": None,
            "kesimpulan": f"Faktor pakan kandang {house} belum dapat dinilai ({period}): {reason}.",
        }
    actual = info.get("gram_per_ekor_per_hari")
    standard = info.get("standar_gram_per_ekor_per_hari")
    deviation = info.get("selisih_vs_standar_persen")
    if verdict == "di_bawah_standar":
        text = (
            f"Pakan kandang {house} {actual} g/ekor/hari, {abs(deviation)}% di bawah standar {standard} g. "
            "Pakan menjadi salah satu faktor penurunan produksi."
        )
        factor = True
    elif verdict == "di_atas_standar":
        text = (
            f"Pakan kandang {house} {actual} g/ekor/hari, {deviation}% di atas standar {standard} g; "
            "periksa pemborosan atau kesalahan input. Bukan penjelasan penurunan produksi."
        )
        factor = False
    else:
        text = (
            f"Pakan kandang {house} {actual} g/ekor/hari, sesuai standar {standard} g "
            f"(selisih {deviation}%). Pakan bukan faktor utama penurunan produksi."
        )
        factor = False
    return {"status": "diperiksa", "faktor_pakan": factor, "kesimpulan": text, "detail": info}


# ============================================================
# ANALISIS PER KANDANG: KEMATIAN + PRODUKSI TELUR
# ============================================================

def _detect_house_anomalies(
    session: Session,
    start: date,
    end: date,
    shared_context: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Bandingkan kematian dan produksi per kandang dari konteks bersama Chat."""
    warnings: list[dict[str, Any]] = []
    try:
        if shared_context is None:
            from app.services.farm.farm_query_engine import build_question_context
            shared_context = build_question_context(
                session=session,
                question="analisis seluruh kandang: kematian dan produksi telur",
                start_date=start,
                end_date=end,
                planned_domains={"ayam", "telur", "pakan", "referensi"},
                preserve_detail=True,
            )

        source_status = shared_context.get("source_status") or {}
        required_sources = ("ayam", "ayamklr", "telurpro")
        failed_sources = {
            name: source_status.get(name)
            for name in required_sources
            if source_status.get(name, {}).get("status") == "error"
        }
        truncated_sources = {
            name: source_status.get(name)
            for name in required_sources
            if source_status.get(name, {}).get("truncated")
        }
        if failed_sources or truncated_sources:
            return [], {
                "status": "error",
                "keterangan": (
                    "Scan dibatalkan karena data sumber wajib gagal dibaca atau melewati batas baris. "
                    "Hasil parsial tidak dianggap normal."
                ),
                "sumber_gagal": list(failed_sources.keys()),
                "sumber_terpotong": list(truncated_sources.keys()),
            }

        context_data = shared_context.get("data") or {}
        house_rows = context_data.get("data_ayam") or []
        id_to_house: dict[int, str] = {}
        for row in house_rows:
            ayam_id = _safe_int_id(_row_value(row, "ID"))
            kandang = _row_value(row, "Kandang")
            if ayam_id is not None and kandang is not None and str(kandang).strip():
                id_to_house[ayam_id] = str(kandang).strip()

        if not id_to_house:
            return [], {"status": "data_kandang_kosong", "keterangan": "Tidak ada relasi Ayam.ID ke Ayam.Kandang."}

        mortality_result = [
            {
                "ayam_id": _row_value(row, "ID"),
                "tanggal": _row_value(row, "Tgl"),
                "mati": _row_value(row, "mati", 0),
                "sakit": _row_value(row, "sakit", 0),
                "jual": _row_value(row, "jual", 0),
            }
            for row in (context_data.get("ayam_keluar") or [])
        ]
        egg_result = [
            {
                "ayam_id": _row_value(row, "ID_ayam"),
                "tanggal": _row_value(row, "Tgl"),
                "jumlah": _row_value(row, "Jmlh_butir", 0),
                "persen": _row_value(row, "Persen"),
            }
            for row in (context_data.get("produksi_telur") or [])
        ]
    except Exception as exc:
        session.rollback()
        return [], {
            "status": "error",
            "keterangan": "Mesin konteks bersama Farm gagal dibaca; data tidak dianggap nol.",
            "error": str(exc)[:500],
        }

    mortality_by_house: dict[str, dict[date, dict[str, float]]] = defaultdict(
        lambda: defaultdict(lambda: {"mati": 0.0, "sakit": 0.0, "jual": 0.0})
    )
    for row in mortality_result:
        ayam_id = _safe_int_id(_row_value(row, "ayam_id"))
        house = id_to_house.get(ayam_id) if ayam_id is not None else None
        day = _to_date(_row_value(row, "tanggal"))
        if not house or not day or day < start or day > end:
            continue
        bucket = mortality_by_house[house][day]
        for field in ("mati", "sakit", "jual"):
            bucket[field] += _integer(_row_value(row, field))

    eggs_by_house: dict[str, dict[date, dict[str, Any]]] = defaultdict(
        lambda: defaultdict(lambda: {"jumlah": 0.0, "persen_values": [], "standard_values": [], "age_values": [], "rows": 0})
    )
    for row in egg_result:
        ayam_id = _safe_int_id(_row_value(row, "ayam_id"))
        house = id_to_house.get(ayam_id) if ayam_id is not None else None
        day = _to_date(_row_value(row, "tanggal"))
        if not house or not day or day < start or day > end:
            continue
        bucket = eggs_by_house[house][day]
        bucket["jumlah"] += _decimal(_row_value(row, "jumlah"))
        persen = _row_value(row, "persen")
        if persen is not None:
            try:
                bucket["persen_values"].append(float(persen))
            except (TypeError, ValueError):
                pass
        bucket["rows"] += 1

    feed_by_house: dict[str, dict[str, Any]] = {}
    comparison_ctx = shared_context.get("analisa_perbandingan_kandang") or {}
    for house_row in comparison_ctx.get("kandang") or []:
        if isinstance(house_row, dict) and house_row.get("kandang"):
            feed_by_house[str(house_row["kandang"]).strip()] = house_row.get("pakan_dewasa") or {}
    all_houses = sorted(set(id_to_house.values()), key=lambda value: value.casefold())
    summaries: list[dict[str, Any]] = []
    alerts_by_house: dict[str, dict[str, bool]] = defaultdict(lambda: {"mortality": False, "production": False})

    for house in all_houses:
        death_days = sorted(mortality_by_house.get(house, {}).keys())
        egg_days = sorted(eggs_by_house.get(house, {}).keys())
        house_alerts: list[str] = []
        mortality_detail: dict[str, Any] = {"status": "data_pembanding_belum_cukup"}
        production_detail: dict[str, Any] = {"status": "data_pembanding_belum_cukup"}

        if len(death_days) >= HOUSE_COMPARISON_DAYS * 2:
            previous_days = death_days[-(HOUSE_COMPARISON_DAYS * 2):-HOUSE_COMPARISON_DAYS]
            recent_days = death_days[-HOUSE_COMPARISON_DAYS:]
            previous_deaths = sum(mortality_by_house[house][d]["mati"] for d in previous_days)
            recent_deaths = sum(mortality_by_house[house][d]["mati"] for d in recent_days)
            previous_sick = sum(mortality_by_house[house][d]["sakit"] for d in previous_days)
            recent_sick = sum(mortality_by_house[house][d]["sakit"] for d in recent_days)
            delta = recent_deaths - previous_deaths
            increase_pct = _change_percent(recent_deaths, previous_deaths)
            mortality_detail = {
                "status": "diperiksa",
                "hari_pembanding_sebelumnya": len(previous_days),
                "hari_pembanding_terbaru": len(recent_days),
                "kematian_sebelumnya": int(previous_deaths),
                "kematian_terbaru": int(recent_deaths),
                "perubahan_kematian_persen": increase_pct,
                "ayam_sakit_sebelumnya": int(previous_sick),
                "ayam_sakit_terbaru": int(recent_sick),
                "tanggal_terbaru": recent_days[-1].isoformat(),
            }
            mortality_anomaly = (
                recent_deaths >= previous_deaths * BIRD_MEDIUM_MULTIPLIER
                and delta >= HOUSE_MORTALITY_MIN_INCREASE
            ) or (previous_deaths == 0 and recent_deaths >= HOUSE_MORTALITY_MIN_INCREASE)
            if mortality_anomaly:
                alerts_by_house[house]["mortality"] = True
                house_alerts.append("kematian_meningkat")
                risk = "tinggi" if (
                    recent_deaths >= max(previous_deaths * BIRD_HIGH_MULTIPLIER, previous_deaths + 10)
                ) else "sedang"
                pct_text = (
                    f"naik {increase_pct:.1f}%"
                    if increase_pct is not None
                    else "meningkat dari periode sebelumnya yang tercatat 0 ekor"
                )
                previous_text = f" (sebelumnya {int(previous_deaths)} ekor)" if increase_pct is not None else ""
                warnings.append({
                    "id": f"kematian-{house}-{recent_days[-1].isoformat()}",
                    "type": "kematian_per_kandang",
                    "title": f"Kematian ayam meningkat di kandang {house}",
                    "kandang": house,
                    "tanggal": recent_days[-1].isoformat(),
                    "actual": int(recent_deaths),
                    "average": round(previous_deaths, 1),
                    "unit": "ekor / 7 hari tercatat",
                    "change_percent": increase_pct,
                    "risk": risk,
                    "direction": "naik",
                    "baseline_days": len(previous_days),
                    "description": (
                        f"Kandang {house}: kematian {int(recent_deaths)} ekor pada 7 tanggal "
                        f"pencatatan terbaru, {pct_text}{previous_text}."
                    ),
                    "analysis": (
                        "Peningkatan kematian merupakan sinyal kejanggalan operasional, bukan diagnosis penyakit. "
                        "Periksa penyebab kematian, gejala, pakan, air, ventilasi, suhu, dan perubahan populasi kandang."
                    ),
                    "recommendations": [
                        "Periksa dan dokumentasikan ayam mati serta gejala sebelum mati.",
                        "Periksa ayam sakit, konsumsi pakan dan air, suhu, serta ventilasi.",
                        "Periksa catatan populasi kandang dan validasi jumlah kematian.",
                        "Hubungi dokter hewan atau petugas kesehatan hewan jika kematian berlanjut atau terjadi mendadak.",
                    ],
                    "scope": "Per kandang; relasi Ayamklr.ID = Ayam.ID = Ayam.Kandang.",
                })

        if len(egg_days) >= HOUSE_COMPARISON_DAYS * 2:
            previous_days = egg_days[-(HOUSE_COMPARISON_DAYS * 2):-HOUSE_COMPARISON_DAYS]
            recent_days = egg_days[-HOUSE_COMPARISON_DAYS:]
            previous_values = [eggs_by_house[house][d]["jumlah"] for d in previous_days]
            recent_values = [eggs_by_house[house][d]["jumlah"] for d in recent_days]
            previous_avg = _mean(previous_values)
            recent_avg = _mean(recent_values)
            drop_pct = ((previous_avg - recent_avg) / previous_avg * 100) if previous_avg > 0 else None
            previous_persen = [v for d in previous_days for v in eggs_by_house[house][d]["persen_values"]]
            recent_persen = [v for d in recent_days for v in eggs_by_house[house][d]["persen_values"]]
            prev_persen_avg = _mean(previous_persen) if previous_persen else None
            recent_persen_avg = _mean(recent_persen) if recent_persen else None
            persen_change = (
                ((recent_persen_avg - prev_persen_avg) / prev_persen_avg * 100)
                if prev_persen_avg is not None and prev_persen_avg > 0 and recent_persen_avg is not None
                else None
            )
            production_detail = {
                "status": "diperiksa",
                "hari_pembanding_sebelumnya": len(previous_days),
                "hari_pembanding_terbaru": len(recent_days),
                "rata_rata_butir_sebelumnya_per_hari_tercatat": round(previous_avg, 2),
                "rata_rata_butir_terbaru_per_hari_tercatat": round(recent_avg, 2),
                "penurunan_produksi_persen": round(drop_pct, 1) if drop_pct is not None else None,
                "rata_rata_persen_telurpro_sebelumnya": round(prev_persen_avg, 2) if prev_persen_avg is not None else None,
                "rata_rata_persen_telurpro_terbaru": round(recent_persen_avg, 2) if recent_persen_avg is not None else None,
                "perubahan_persen_telurpro": round(persen_change, 1) if persen_change is not None else None,
                "tanggal_terbaru": recent_days[-1].isoformat(),
            }
            if drop_pct is not None and drop_pct >= HOUSE_EGG_DROP_MEDIUM:
                alerts_by_house[house]["production"] = True
                house_alerts.append("produksi_menurun")
                risk = "tinggi" if drop_pct >= HOUSE_EGG_DROP_HIGH else "sedang"
                feed_factor = _check_feed_factor(feed_by_house.get(house), house, recent_days[0], recent_days[-1])
                production_detail["faktor_pakan"] = feed_factor
                persen_text = ""
                if prev_persen_avg is not None and recent_persen_avg is not None:
                    persen_text = (
                        f" Rata-rata Telurpro.Persen berubah dari {prev_persen_avg:.2f}% "
                        f"menjadi {recent_persen_avg:.2f}%."
                    )
                warnings.append({
                    "id": f"produksi-{house}-{recent_days[-1].isoformat()}",
                    "type": "produksi_telur_per_kandang",
                    "title": f"Produksi telur turun di kandang {house}",
                    "kandang": house,
                    "tanggal": recent_days[-1].isoformat(),
                    "actual": round(recent_avg, 2),
                    "average": round(previous_avg, 2),
                    "unit": "butir per hari tercatat",
                    "change_percent": round(-drop_pct, 1),
                    "risk": risk,
                    "direction": "turun",
                    "baseline_days": len(previous_days),
                    "description": (
                        f"Kandang {house}: rata-rata produksi turun dari {previous_avg:.2f} menjadi "
                        f"{recent_avg:.2f} butir per hari pencatatan, turun {drop_pct:.1f}% dibandingkan "
                        f"7 tanggal pencatatan sebelumnya.{persen_text} {feed_factor['kesimpulan']}"
                    ),
                    "analysis": f"{feed_factor['kesimpulan']} Ini indikasi untuk pemeriksaan, bukan bukti sebab-akibat.",
                    "faktor_pakan": feed_factor,
                    "recommendations": [
                        "Pastikan seluruh produksi pada tanggal pembanding sudah diinput.",
                        "Periksa populasi aktif dan perubahan ayam di kandang.",
                        "Periksa pakan, air minum, pencahayaan, suhu, ventilasi, dan kondisi kesehatan ayam.",
                        "Bandingkan umur flock dan standar produksi sebelum menyimpulkan performa di bawah standar.",
                    ],
                    "scope": "Per kandang; relasi Telurpro.ID = Ayam.ID = Ayam.Kandang.",
                })

        summaries.append({
            "kandang": house,
            "kematian": mortality_detail,
            "produksi_telur": production_detail,
            "kejanggalan": house_alerts,
            "indikasi_gabungan": bool(alerts_by_house[house]["mortality"] and alerts_by_house[house]["production"]),
        })

        if alerts_by_house[house]["mortality"] and alerts_by_house[house]["production"]:
            warnings.append({
                "id": f"gabungan-{house}-{end.isoformat()}",
                "type": "risiko_gabungan_per_kandang",
                "title": f"Kematian meningkat dan produksi turun di kandang {house}",
                "kandang": house,
                "tanggal": end.isoformat(),
                "actual": None,
                "average": None,
                "unit": "indikasi gabungan",
                "change_percent": None,
                "risk": "tinggi",
                "direction": "gabungan",
                "baseline_days": HOUSE_COMPARISON_DAYS,
                "description": (
                    f"Kandang {house} menunjukkan dua sinyal bersamaan: kematian ayam meningkat "
                    "dan produksi telur menurun dibandingkan periode pencatatan sebelumnya. "
                    "Ini perlu diprioritaskan untuk pemeriksaan langsung."
                ),
                "analysis": (
                    "Kedua perubahan dapat berkaitan, tetapi hubungan sebab-akibat belum dapat dipastikan "
                    "dari data agregat. Periksa apakah keduanya terjadi pada flock/kelompok ayam yang sama, "
                    "validasi data, dan lakukan pemeriksaan kesehatan."
                ),
                "recommendations": [
                    "Prioritaskan pemeriksaan kandang ini.",
                    "Cocokkan tanggal kematian dengan tanggal penurunan produksi.",
                    "Periksa populasi aktif dan umur flock.",
                    "Periksa gejala klinis dan konsultasikan dengan petugas kesehatan hewan.",
                ],
                "scope": "Indikasi gabungan per kandang; bukan diagnosis sebab-akibat.",
            })

    return warnings, {
        "status": "berhasil",
        "periode_mulai": start.isoformat(),
        "periode_sampai": end.isoformat(),
        "jumlah_kandang": len(all_houses),
        "jumlah_kandang_dengan_anomali": sum(bool(x["kejanggalan"]) for x in summaries),
        "jumlah_kandang_data_pembanding_cukup": sum(
            x["kematian"].get("status") == "diperiksa" or x["produksi_telur"].get("status") == "diperiksa"
            for x in summaries
        ),
        "metode_perbandingan": (
            "7 tanggal pencatatan terbaru dibandingkan 7 tanggal pencatatan sebelumnya per kandang; "
            "tanggal tanpa catatan tidak dianggap nol."
        ),
        "kandang": summaries,
        "catatan": [
            "Kematian dihubungkan melalui Ayamklr.ID = Ayam.ID, lalu dikelompokkan memakai Ayam.Kandang.",
            "Produksi dihubungkan melalui Telurpro.ID = Ayam.ID, lalu dikelompokkan memakai Ayam.Kandang.",
            "Penurunan butir dihitung per hari pencatatan; Telurpro.Persen ditampilkan sebagai pendukung.",
            "Standar makanan tidak digunakan untuk menilai persentase produksi telur. Tabel datapebanding tidak digunakan sebagai standar produksi telur.",
            "Hari tanpa baris tidak dianggap nol; jika kurang dari 14 tanggal pencatatan, hasil diberi status data pembanding belum cukup.",
        ],
    }


def _vaccine_scan_summary(shared_context: dict[str, Any], start: date, end: date) -> dict[str, Any]:
    """Ringkasan vaksin/obat dari tiga jalur ID yang sama dengan Chat."""
    summary = shared_context.get("ringkasan_periode_historis") or {}
    per_house = summary.get("vaksin_obat_per_kandang") or []
    unmapped = summary.get("catatan_vaksin_obat_tidak_terpetakan")
    return {
        "status": "diperiksa",
        "periode_mulai": start.isoformat(),
        "periode_sampai": end.isoformat(),
        "ringkasan_per_kandang": per_house,
        "jumlah_catatan_tidak_terpetakan": unmapped,
        "aturan": summary.get("aturan_pemetaan_vaksin_obat"),
        "batasan": "Riwayat tercatat saja; status terlambat/belum waktunya tidak dinilai karena jadwal acuan belum tersedia.",
    }


# ============================================================
# ENDPOINT UTAMA
# ============================================================

def _mortality_population_context(shared_context: dict[str, Any], today: date) -> dict[str, Any]:
    """Population and mortality from the shared Farm context, not TempJmlhAyam."""
    data = shared_context.get("data") or {}
    start = today - timedelta(days=6)
    mortality_7d = 0
    mortality_has_rows = False
    for row in data.get("ayam_keluar") or []:
        row_date = _to_date(_row_value(row, "Tgl"))
        if row_date and start <= row_date <= today:
            mortality_has_rows = True
            mortality_7d += _integer(_row_value(row, "mati", 0))
    population_info = data.get("populasi_terkini") or {}
    population = population_info.get("jumlah_ekor")
    population_date = population_info.get("tanggal_data_terbaru")
    return {
        "mortality_7d": mortality_7d if mortality_has_rows else None,
        "population": population,
        "population_date": population_date,
    }


def analyze_farm_anomalies(session: Session, today: date | None = None) -> dict[str, Any]:
    """Fungsi analisis murni yang dipakai API dan pemindai mingguan."""
    today = today or date.today()
    start = today - timedelta(days=MONITORING_DAYS - 1)
    warnings: list[dict[str, Any]] = []
    from app.services.farm.farm_query_engine import build_question_context

    shared_context = build_question_context(
        session=session,
        question="analisis seluruh kandang: kematian produksi pakan vaksin obat",
        start_date=start,
        end_date=today,
        planned_domains={"ayam", "telur", "pakan", "referensi"},
        preserve_detail=True,
    )
    house_warnings, house_meta = _detect_house_anomalies(session, start, today, shared_context)
    feed_warnings: list[dict[str, Any]] = []
    feed_meta = {
        "status": "tidak_dinilai",
        "catatan": "Pakan ayam dewasa dinilai per kandang saat produksi turun (Ayammkn dibanding tabel Standard menurut umur).",
    }
    feed_bird_warnings: list[dict[str, Any]] = []
    feed_bird_meta = {
        "status": "belum_dinilai",
        "catatan": "Perbandingan gram/ekor membutuhkan validasi populasi dan umur per flock pada data produksi aktual.",
    }
    vaccine_meta = _vaccine_scan_summary(shared_context, start, today)
    mortality_context = _mortality_population_context(shared_context, today)
    external_comparison = (
        build_external_comparison(
            mortality_7d=mortality_context["mortality_7d"],
            population=mortality_context["population"],
            population_date=mortality_context["population_date"],
        )
        if mortality_context["mortality_7d"] is not None
        else {
            "status": "data_mortalitas_tidak_tercatat",
            "catatan": "Tidak ada catatan kematian pada periode pembanding; bukan berarti nol.",
        }
    )

    warnings.extend(house_warnings)
    warnings.extend(feed_bird_warnings)
    warnings.sort(key=lambda item: (
        item.get("risk") != "tinggi",
        item.get("tanggal") or "",
        item.get("type") or "",
    ))

    return {
        "data": warnings,
        "meta": {
            "periode_pemantauan_hari": MONITORING_DAYS,
            "baseline": (
                "Pemantauan 30 hari; per kandang membandingkan 7 tanggal "
                "pencatatan terbaru dengan 7 tanggal pencatatan sebelumnya. "
                "Hari tanpa catatan tidak dianggap nol."
            ),
            "metode": (
                "Aturan statistik konservatif; bukan diagnosis AI "
                "atau diagnosis kesehatan hewan."
            ),
            "total_anomali": len(warnings),
            "perbandingan_eksternal": external_comparison,
            "kategori": {
                "analisis_per_kandang": house_meta,
                "pemakaian_pakan_total": feed_meta,
                "pakan_per_ekor": feed_bird_meta,
                "riwayat_vaksin": vaccine_meta,
            },
            "catatan": (
                "Anomali kematian dan produksi dibandingkan per kandang menggunakan "
                "relasi Ayamklr.ID/Telurpro.ID ke Ayam.ID lalu Ayam.Kandang. "
                "Hasil gabungan adalah indikasi untuk pemeriksaan, bukan diagnosis "
                "atau bukti sebab-akibat. Hari tanpa catatan tidak dianggap nol."
            ),
        },
    }


def _require_farm_ai_level(user: Any) -> None:
    tingkat = str(user.get("Tingkat", "") if isinstance(user, dict) else getattr(user, "Tingkat", "")).strip()
    if tingkat not in {"1", "2"}:
        raise HTTPException(
            status_code=403,
            detail="Farm AI hanya dapat diakses oleh Tingkat 1 dan Tingkat 2.",
        )


@router.get("/anomalies")
def get_anomalies(
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    return analyze_farm_anomalies(session)