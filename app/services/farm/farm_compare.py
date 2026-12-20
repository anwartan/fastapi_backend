"""Mesin perbandingan antar kandang Farm AI (deterministik, tanpa LLM).

Semua angka perbandingan dihitung di Python dari data LENGKAP (belum dipotong),
sehingga AI tidak perlu menghitung ulang dan tidak lagi menjawab
"tidak tersedia" hanya karena baris data dipotong atau hari ini belum diinput.

Yang dihasilkan per kandang:
- umur (dari Mskanakayam.TglMsk), populasi terkini
- produksi telur: rata-rata, dua tanggal pencatatan terakhir, tren jendela 7 hari
- Telurpro.Persen rata-rata, perbandingan dengan kandang seumuran & rata-rata farm
- kematian / sakit / jual
- pakan ayam dewasa (Ayammkn) vs tabel Standard -> faktor pakan
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from statistics import median
from typing import Any

SAME_AGE_TOLERANCE_DAYS = 7          # seumuran = selisih umur paling banyak 7 hari
TREND_WINDOW = 7                     # jendela tren (hari tercatat)
STABLE_BAND_PCT = 2.0                # |perubahan| <= 2% dianggap stabil
PRODUCTION_DROP_FLAG_PCT = 10.0      # turun >= 10% -> ditandai
COHORT_GAP_FLAG_POINTS = 5.0         # di bawah rata-rata seumuran >= 5 poin -> ditandai
FEED_TOLERANCE_PCT = 20.0            # sama dengan FEED_STANDARD_TOLERANCE_PCT di intelligence_router
COMPLETE_DAY_COVERAGE = 0.8          # hari dianggap lengkap jika >= 80% kandang sudah input


# ---------------------------------------------------------------- helpers
def _num(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"-?\d+(?:[.,]\d+)?", str(value))
    return float(match.group().replace(",", ".")) if match else 0.0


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
            continue
    return None


def _pct_change(current: float, previous: float) -> float | None:
    if previous is None or previous <= 0:
        return None
    return round((current - previous) / previous * 100, 2)


def _direction(change: float | None) -> str | None:
    if change is None:
        return None
    if change > STABLE_BAND_PCT:
        return "naik"
    if change < -STABLE_BAND_PCT:
        return "turun"
    return "stabil"


def _g(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    return getattr(row, key, default)


def _series_stats(daily: dict[date, float]) -> dict[str, Any]:
    """Statistik deret harian. Hari tanpa catatan TIDAK dianggap nol."""
    days = sorted(daily)
    n = len(days)
    out: dict[str, Any] = {"hari_tercatat": n}
    if n == 0:
        return out
    out["rata_per_hari_tercatat"] = round(sum(daily.values()) / n, 2)
    out["terakhir"] = {"tanggal": days[-1].isoformat(), "nilai": round(daily[days[-1]], 2)}
    if n >= 2:
        out["sebelumnya"] = {"tanggal": days[-2].isoformat(), "nilai": round(daily[days[-2]], 2)}
        change = _pct_change(daily[days[-1]], daily[days[-2]])
        out["perubahan_terakhir_vs_sebelumnya_persen"] = change
        out["arah_terakhir"] = _direction(change)
    k = min(TREND_WINDOW, n // 2)
    if k >= 2:
        recent = days[-k:]
        previous = days[-2 * k:-k]
        recent_avg = sum(daily[d] for d in recent) / k
        previous_avg = sum(daily[d] for d in previous) / k
        change = _pct_change(recent_avg, previous_avg)
        out["tren"] = {
            "jendela_hari_tercatat": k,
            "periode_terbaru": f"{recent[0].isoformat()} s.d. {recent[-1].isoformat()}",
            "periode_sebelumnya": f"{previous[0].isoformat()} s.d. {previous[-1].isoformat()}",
            "rata_terbaru": round(recent_avg, 2),
            "rata_sebelumnya": round(previous_avg, 2),
            "perubahan_persen": change,
            "arah": _direction(change),
        }
    return out


# ------------------------------------------------------------ main engine
def build_house_comparison(
    data: dict[str, list[Any]],
    start: date,
    end: date,
    selected: dict[str, Any] | None = None,
    only_selected: bool = False,
    min_age_days: int | None = None,
) -> dict[str, Any]:
    ayam_rows = data.get("ayam", []) or []
    ayam_house: dict[str, str] = {}
    for row in ayam_rows:
        rid, house = _g(row, "ID"), _g(row, "Kandang")
        if rid is not None and house and str(house).strip():
            ayam_house[str(rid)] = str(house).strip()

    mini_by_id = {str(_g(r, "ID")): r for r in data.get("ayammini", []) or [] if _g(r, "ID") is not None}
    batch_by_id = {str(_g(r, "ID")): r for r in data.get("mskanakayam", []) or [] if _g(r, "ID") is not None}

    # ---- umur per kandang (median umur seluruh Ayam.ID di kandang itu)
    ages_by_house: dict[str, list[int]] = defaultdict(list)
    for row in ayam_rows:
        house = ayam_house.get(str(_g(row, "ID")))
        if not house:
            continue
        mini = mini_by_id.get(str(_g(row, "ID_Mini"))) if _g(row, "ID_Mini") is not None else None
        batch = batch_by_id.get(str(_g(mini, "ID_kcl"))) if mini is not None and _g(mini, "ID_kcl") is not None else None
        entry = _to_date(_g(batch, "TglMsk")) if batch is not None else None
        if entry:
            ages_by_house[house].append((end - entry).days)
    house_age: dict[str, int] = {h: int(median(v)) for h, v in ages_by_house.items() if v}

    # ---- populasi terkini per kandang
    latest_change: dict[str, tuple[date, Any]] = {}
    for row in data.get("perubahandataayam", []) or []:
        rid, dt = _g(row, "ID"), _to_date(_g(row, "Tgl"))
        if rid is None or dt is None or dt > end:
            continue
        key = str(rid)
        old = latest_change.get(key)
        if old is None or dt > old[0]:
            latest_change[key] = (dt, row)
    exits_by_id: dict[str, list[tuple[date, float]]] = defaultdict(list)
    for row in data.get("ayamklr", []) or []:
        rid, dt = _g(row, "ID"), _to_date(_g(row, "Tgl"))
        if rid is None or dt is None:
            continue
        exits_by_id[str(rid)].append((dt, _num(_g(row, "mati")) + _num(_g(row, "sakit")) + _num(_g(row, "jual"))))
    population: dict[str, float] = defaultdict(float)
    population_known: set[str] = set()
    for rid, (change_dt, change_row) in latest_change.items():
        house = ayam_house.get(rid)
        if not house:
            continue
        base = _num(_g(change_row, "JmlhSkrg"))
        after = sum(v for dt, v in exits_by_id.get(rid, []) if change_dt < dt <= end)
        population[house] += max(0.0, base - after)
        population_known.add(house)

    # ---- telur per kandang per tanggal
    egg_daily: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    persen_by_house: dict[str, list[float]] = defaultdict(list)
    for row in data.get("telurpro", []) or []:
        house = ayam_house.get(str(_g(row, "ID")))
        dt = _to_date(_g(row, "Tgl"))
        if not house or dt is None or not (start <= dt <= end):
            continue
        egg_daily[house][dt] += _num(_g(row, "Jmlh"))
        persen = _g(row, "Persen")
        if persen is not None and _num(persen) > 0:
            persen_by_house[house].append(_num(persen))

    # ---- kematian / sakit / jual per kandang
    exit_totals: dict[str, dict[str, float]] = defaultdict(lambda: {"mati": 0.0, "sakit": 0.0, "jual": 0.0})
    for row in data.get("ayamklr", []) or []:
        house = ayam_house.get(str(_g(row, "ID")))
        dt = _to_date(_g(row, "Tgl"))
        if not house or dt is None or not (start <= dt <= end):
            continue
        for field in ("mati", "sakit", "jual"):
            exit_totals[house][field] += _num(_g(row, field))

    # ---- pakan ayam dewasa (Ayammkn) per kandang per tanggal, kg
    feed_daily: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    for row in data.get("ayammkn", []) or []:
        house = ayam_house.get(str(_g(row, "ID")))
        dt = _to_date(_g(row, "Tgl"))
        if not house or dt is None or not (start <= dt <= end):
            continue
        feed_daily[house][dt] += _num(_g(row, "Jmlh")) + _num(_g(row, "Jmlh1"))

    standard_rows = sorted(
        [r for r in data.get("standart", []) or [] if _g(r, "Day1") is not None],
        key=lambda r: (int(_num(_g(r, "Day1"))), int(_num(_g(r, "Day2")))),
    )

    def standard_for_age(age: int | None) -> dict[str, float] | None:
        if age is None:
            return None
        for r in standard_rows:
            if int(_num(_g(r, "Day1"))) <= age <= int(_num(_g(r, "Day2"))):
                m1, m2 = _num(_g(r, "Makan1")), _num(_g(r, "Makan2"))
                return {"makan1_g": m1, "makan2_g": m2, "total_g": m1 + m2}
        return None

    houses = sorted(
        set(egg_daily) | set(exit_totals) | set(feed_daily) | set(house_age) | set(population),
        key=lambda h: h.casefold(),
    )

    if only_selected and selected and selected.get("kandang"):
        wanted = str(selected["kandang"]).strip().casefold()
        houses = [h for h in houses if h.casefold() == wanted]

    if min_age_days:
        # Hanya kandang yang sudah berumur >= patokan; yang belum cukup umur tidak dihitung.
        houses = [h for h in houses if house_age.get(h) is not None and house_age[h] >= min_age_days]

    # ---- ringkasan dasar per kandang
    rows: dict[str, dict[str, Any]] = {}
    for house in houses:
        pop = population.get(house) if house in population_known else None
        egg_stats = _series_stats(egg_daily.get(house, {}))
        persen_list = persen_by_house.get(house, [])
        persen_avg = round(sum(persen_list) / len(persen_list), 2) if persen_list else None
        hdp = None
        if pop and pop > 0 and egg_daily.get(house):
            hdp = round(sum(egg_daily[house].values()) / len(egg_daily[house]) / pop * 100, 2)
        exits = exit_totals.get(house, {"mati": 0.0, "sakit": 0.0, "jual": 0.0})
        mati_per_1000 = round(exits["mati"] / pop * 1000, 2) if pop and pop > 0 else None

        feed_info: dict[str, Any] = {"status": "tidak_ada_catatan_ayammkn_pada_periode"}
        fd = feed_daily.get(house)
        if fd:
            feed_stats = _series_stats(fd)
            feed_info = {"status": "ada_catatan", "kg_per_hari_tercatat": feed_stats.get("rata_per_hari_tercatat"),
                         "hari_tercatat": feed_stats["hari_tercatat"]}
            if pop and pop > 0:
                g_per_bird = round(feed_stats["rata_per_hari_tercatat"] * 1000 / pop, 1)
                feed_info["gram_per_ekor_per_hari"] = g_per_bird
                std = standard_for_age(house_age.get(house))
                if std and std["total_g"] > 0:
                    deviation = round((g_per_bird - std["total_g"]) / std["total_g"] * 100, 1)
                    feed_info["standar_gram_per_ekor_per_hari"] = std["total_g"]
                    feed_info["standar_makan1_g"] = std["makan1_g"]
                    feed_info["standar_makan2_g"] = std["makan2_g"]
                    feed_info["selisih_vs_standar_persen"] = deviation
                    if deviation <= -FEED_TOLERANCE_PCT:
                        feed_info["penilaian"] = "di_bawah_standar"
                    elif deviation >= FEED_TOLERANCE_PCT:
                        feed_info["penilaian"] = "di_atas_standar"
                    else:
                        feed_info["penilaian"] = "sesuai_standar"
                else:
                    feed_info["catatan"] = "Umur kandang atau baris Standard untuk umur tersebut tidak ditemukan."
            else:
                feed_info["catatan"] = "Populasi terkini tidak diketahui; gram/ekor tidak dihitung."

        rows[house] = {
            "kandang": house,
            "umur_hari": house_age.get(house),
            "populasi_ekor": int(pop) if pop is not None else None,
            "telur_butir": egg_stats,
            "persen_telurpro_rata": persen_avg,
            "hdp_persen_terhitung": hdp,
            "kematian": {
                "mati": int(exits["mati"]), "sakit": int(exits["sakit"]), "jual": int(exits["jual"]),
                "mati_per_1000_ekor": mati_per_1000,
            },
            "pakan_dewasa": feed_info,
        }

    # ---- kandang seumuran + rata-rata pembanding
    persen_values = [r["persen_telurpro_rata"] for r in rows.values() if r["persen_telurpro_rata"] is not None]
    farm_persen_avg = round(sum(persen_values) / len(persen_values), 2) if persen_values else None
    mati_values = [r["kematian"]["mati_per_1000_ekor"] for r in rows.values() if r["kematian"]["mati_per_1000_ekor"] is not None]
    farm_mati_avg = (sum(mati_values) / len(mati_values)) if mati_values else None

    for house, row in rows.items():
        age = row["umur_hari"]
        peers = [
            other for other, orow in rows.items()
            if other != house and age is not None and orow["umur_hari"] is not None
            and abs(orow["umur_hari"] - age) <= SAME_AGE_TOLERANCE_DAYS
        ]
        row["kandang_seumuran"] = peers
        peer_persen = [rows[p]["persen_telurpro_rata"] for p in peers if rows[p]["persen_telurpro_rata"] is not None]
        if peer_persen and row["persen_telurpro_rata"] is not None:
            peer_avg = sum(peer_persen) / len(peer_persen)
            row["rata_persen_seumuran"] = round(peer_avg, 2)
            row["selisih_vs_seumuran_poin"] = round(row["persen_telurpro_rata"] - peer_avg, 2)
        else:
            row["rata_persen_seumuran"] = None
            row["selisih_vs_seumuran_poin"] = None
        row["selisih_vs_rata_farm_poin"] = (
            round(row["persen_telurpro_rata"] - farm_persen_avg, 2)
            if row["persen_telurpro_rata"] is not None and farm_persen_avg is not None else None
        )

        flags: list[str] = []
        trend = row["telur_butir"].get("tren") or {}
        drop = trend.get("perubahan_persen")
        production_issue = False
        if drop is not None and drop <= -PRODUCTION_DROP_FLAG_PCT:
            flags.append("produksi_turun")
            production_issue = True
        gap = row["selisih_vs_seumuran_poin"]
        if gap is not None and gap <= -COHORT_GAP_FLAG_POINTS:
            flags.append("di_bawah_rata_seumuran")
            production_issue = True
        mpt = row["kematian"]["mati_per_1000_ekor"]
        if mpt is not None and farm_mati_avg and row["kematian"]["mati"] >= 5 and mpt >= 2 * farm_mati_avg:
            flags.append("kematian_tinggi_vs_rata_farm")
        row["penanda"] = flags

        # Aturan pengguna: produksi tidak sesuai rata-rata -> cek pakan; pakan tidak sesuai standar -> laporkan sebagai faktor.
        if production_issue:
            fi = row["pakan_dewasa"]
            if fi.get("penilaian") == "di_bawah_standar":
                row["faktor_pakan"] = (
                    f"Pakan {fi['gram_per_ekor_per_hari']} g/ekor/hari, {abs(fi['selisih_vs_standar_persen'])}% "
                    f"di bawah standar {fi['standar_gram_per_ekor_per_hari']} g untuk umur {row['umur_hari']} hari: "
                    "salah satu faktor penurunan produksi."
                )
            elif fi.get("penilaian") == "di_atas_standar":
                row["faktor_pakan"] = (
                    f"Pakan {fi['gram_per_ekor_per_hari']} g/ekor/hari, {fi['selisih_vs_standar_persen']}% "
                    "di atas standar: perlu dicek pemborosan atau kesalahan input."
                )
            elif fi.get("penilaian") == "sesuai_standar":
                dev = fi.get("selisih_vs_standar_persen")
                if dev is not None and dev <= -10:
                    row["faktor_pakan"] = (
                        f"Pakan {fi['gram_per_ekor_per_hari']} g/ekor/hari, {abs(dev)}% di bawah standar "
                        f"(masih dalam toleransi {FEED_TOLERANCE_PCT:.0f}%): kemungkinan faktor kecil, perlu dipantau."
                    )
                else:
                    row["faktor_pakan"] = "Pakan sesuai standar; pakan bukan faktor utama penurunan produksi."
            else:
                row["faktor_pakan"] = "Pakan belum dapat dinilai (catatan Ayammkn, populasi, atau standar umur tidak lengkap)."

    # ---- agregat farm + kelengkapan input harian
    farm_daily: dict[date, float] = defaultdict(float)
    houses_per_day: dict[date, set[str]] = defaultdict(set)
    for house, series in egg_daily.items():
        for dt, value in series.items():
            farm_daily[dt] += value
            houses_per_day[dt].add(house)
    houses_with_egg = {h for h, s in egg_daily.items() if s}
    complete_days = sorted(
        d for d, hs in houses_per_day.items()
        if houses_with_egg and len(hs) / len(houses_with_egg) >= COMPLETE_DAY_COVERAGE
    )
    all_days = sorted(farm_daily)
    last_day = all_days[-1] if all_days else None
    last_day_missing = sorted(houses_with_egg - houses_per_day[last_day], key=str.casefold) if last_day else []

    farm_trend_daily = {d: farm_daily[d] for d in complete_days} if len(complete_days) >= 2 else dict(farm_daily)
    farm_stats = _series_stats(farm_trend_daily)

    total_mati = int(sum(r["kematian"]["mati"] for r in rows.values()))
    total_sakit = int(sum(r["kematian"]["sakit"] for r in rows.values()))
    total_jual = int(sum(r["kematian"]["jual"] for r in rows.values()))

    ranked = sorted(
        [r for r in rows.values() if r["persen_telurpro_rata"] is not None],
        key=lambda r: r["persen_telurpro_rata"], reverse=True,
    )
    top_mati = sorted(rows.values(), key=lambda r: r["kematian"]["mati"], reverse=True)[:5]

    result: dict[str, Any] = {
        "periode": {"mulai": start.isoformat(), "sampai": end.isoformat()},
        "jumlah_kandang": len(rows),
        "kandang_fokus": (selected or {}).get("kandang") if selected else None,
        "filter_umur_minimal_hari": min_age_days,
        "rata_persen_telurpro_farm": farm_persen_avg,
        "total_farm": {
            "telur_butir": int(sum(farm_daily.values())),
            "hari_catat_telur": len(all_days),
            "mati_ekor": total_mati, "sakit_ekor": total_sakit, "jual_ekor": total_jual,
        },
        "tren_produksi_farm": {
            **farm_stats,
            "dasar": "hanya tanggal lengkap (>= 80% kandang sudah input)" if len(complete_days) >= 2 else "semua tanggal tercatat (tanggal lengkap < 2)",
        },
        "kelengkapan_input_terakhir": {
            "tanggal_terakhir_ada_catatan": last_day.isoformat() if last_day else None,
            "kandang_belum_input_pada_tanggal_itu": last_day_missing,
            "tanggal_lengkap_terakhir": complete_days[-1].isoformat() if complete_days else None,
        },
        "peringkat_persen_telurpro": [
            {"peringkat": i + 1, "kandang": r["kandang"], "persen": r["persen_telurpro_rata"], "umur_hari": r["umur_hari"]}
            for i, r in enumerate(ranked)
        ],
        "kandang_kematian_tertinggi": [
            {"kandang": r["kandang"], "mati": r["kematian"]["mati"], "mati_per_1000_ekor": r["kematian"]["mati_per_1000_ekor"]}
            for r in top_mati if r["kematian"]["mati"] > 0
        ],
        "kandang": list(rows.values()),
        "catatan": [
            "Semua angka dihitung pasti oleh Python dari data lengkap periode ini; jangan dihitung ulang.",
            "Hari tanpa catatan BUKAN nol. Naik/turun dibandingkan antar tanggal pencatatan, bukan 'hari ini vs kemarin' bila hari ini belum diinput.",
            "Seumuran = selisih umur paling banyak 7 hari. Telurpro.Persen adalah persen dari database; hdp_persen_terhitung memakai populasi terkini (perkiraan).",
            "Pakan dewasa: Ayammkn (Jmlh + Jmlh1, kg) dibagi populasi terkini, dibandingkan tabel Standard (Makan1 + Makan2, gram) menurut umur. Penjumlahan Makan1+Makan2 adalah asumsi; validasi dengan peternak.",
        ],
    }
    if selected and selected.get("kandang"):
        focus = rows.get(str(selected["kandang"]).strip())
        if focus is None:
            lowered = {k.casefold(): v for k, v in rows.items()}
            focus = lowered.get(str(selected["kandang"]).strip().casefold())
        if focus:
            result["fokus"] = focus
    return result
