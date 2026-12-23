"""Mesin kalkulasi deterministik Farm AI.
Semua penjumlahan, rata-rata, persentase, dan ranking dihitung di Python
agar LLM tidak pernah salah hitung dan bisa fokus menganalisis.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Any


def _to_float(val: Any) -> float:
    try:
        return float(val or 0)
    except (TypeError, ValueError):
        return 0.0


def _to_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    raw = str(val).strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y", "%d/%m/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(raw[:19], fmt).date()
        except ValueError:
            continue
    return None


def _pct_change(current: float, previous: float) -> float | None:
    if previous <= 0:
        return None
    return round(((current - previous) / previous) * 100, 2)


def _get(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    mapping = getattr(row, "_mapping", None)
    if mapping is not None:
        return mapping.get(key, default)
    return getattr(row, key, default)




def _historical_house_summary(farm_context: dict[str, Any]) -> dict[str, Any] | None:
    """Aggregate SQL monthly rows by house so long-range analysis is not limited to recent detail."""
    historical = farm_context.get("ringkasan_periode_historis") or {}
    monthly_rows = historical.get("per_kandang") or []
    if not monthly_rows:
        return None

    grouped: dict[str, dict[str, Any]] = {}
    for row in monthly_rows:
        if not isinstance(row, dict):
            continue
        house = str(row.get("kandang") or "").strip()
        if not house:
            continue
        item = grouped.setdefault(house, {
            "kandang": house, "bulan_tercatat": 0,
            "total_telur_butir": 0.0, "persen_bulanan": [],
            "total_mati_ekor": 0.0, "total_sakit_ekor": 0.0,
            "total_jual_ekor": 0.0, "pakan_ayammini_kg": 0.0,
            "pakan_anak_ayam_kg": 0.0, "bulan_telur_tercatat": 0,
            "bulan_kematian_tercatat": 0,
        })
        item["bulan_tercatat"] += 1
        for source, target, counter in (
            ("telur_butir", "total_telur_butir", "bulan_telur_tercatat"),
            ("mati_ekor", "total_mati_ekor", "bulan_kematian_tercatat"),
            ("sakit_ekor", "total_sakit_ekor", None),
            ("jual_ekor", "total_jual_ekor", None),
            ("pakan_ayammini_kg", "pakan_ayammini_kg", None),
            ("pakan_anak_ayam_kg", "pakan_anak_ayam_kg", None),
        ):
            value = row.get(source)
            if value is not None:
                item[target] += _to_float(value)
                if counter:
                    item[counter] += 1
        percent = row.get("persen_rata_rata")
        if percent is not None:
            item["persen_bulanan"].append(_to_float(percent))

    result = []
    for item in grouped.values():
        vals = item.pop("persen_bulanan")
        item["rata_persen_bulanan"] = round(sum(vals) / len(vals), 2) if vals else None
        for key in ("total_telur_butir", "total_mati_ekor", "total_sakit_ekor",
                    "total_jual_ekor", "pakan_ayammini_kg", "pakan_anak_ayam_kg"):
            item[key] = round(item[key], 2)
        result.append(item)

    return {
        "periode": historical.get("periode"),
        "granularitas": "agregat_bulanan_per_kandang",
        "cakupan": "seluruh periode yang diminta; metrik diringkas dari agregat bulanan SQL",
        "peringkat_persen": sorted(
            [r for r in result if r["rata_persen_bulanan"] is not None],
            key=lambda r: r["rata_persen_bulanan"], reverse=True,
        ),
        "peringkat_produksi": sorted(
            [r for r in result if r["bulan_telur_tercatat"] > 0],
            key=lambda r: r["total_telur_butir"], reverse=True,
        ),
        "peringkat_kematian": sorted(
            [r for r in result if r["bulan_kematian_tercatat"] > 0],
            key=lambda r: r["total_mati_ekor"], reverse=True,
        ),
        "per_kandang": sorted(result, key=lambda r: r["kandang"].casefold()),
        "source_status": historical.get("source_status", {}),
        "catatan": (
            "Persen adalah rata-rata dari nilai rata-rata bulanan yang tersedia, bukan rata-rata harian tertimbang. "
            "Total butir/mati/sakit/jual dijumlahkan dari agregat bulanan. Bulan tanpa catatan tidak dianggap nol."
        ),
    }


def build_precomputed_analytics(farm_context: dict[str, Any]) -> dict[str, Any]:
    """Hitung metrik matang (siap analisis) dari konteks database Farm."""
    # Mode umur-sama: hanya hasil perbandingan umur yang relevan (hemat token).
    age_ctx = farm_context.get("perbandingan_umur_sama")
    if isinstance(age_ctx, dict) and not farm_context.get("analisa_perbandingan_kandang"):
        return {
            "perbandingan_umur_sama": age_ctx,
            "ringkasan_historis_per_kandang": _historical_house_summary(farm_context),
            "catatan_penting": (
                "Jawab HANYA dari perbandingan_umur_sama: peringkat menurut jumlah_persen_dibagi_7, sebutkan kandang tertinggi, "
                "deskripsikan, lalu buat rangkuman. Kandang yang belum mencapai umur cukup disebut jumlahnya. "
                "Jangan memakai data periode terkini sebagai pengganti dan jangan menyatakan data tidak tersedia."
            ),
        }

    # Jalur utama: perbandingan antar kandang yang dihitung dari data LENGKAP (belum dipotong).
    cmp_ctx = farm_context.get("analisa_perbandingan_kandang")
    if isinstance(cmp_ctx, dict) and cmp_ctx.get("kandang"):
        totals = cmp_ctx.get("total_farm") or {}
        return {
            "sumber": "analisa_perbandingan_kandang (data lengkap, bukan sampel)",
            "ringkasan_pasti": {
                "total_kematian_ekor": totals.get("mati_ekor"),
                "total_ayam_sakit_ekor": totals.get("sakit_ekor"),
                "total_jual_ekor": totals.get("jual_ekor"),
                "total_produksi_telur_butir": totals.get("telur_butir"),
                "jumlah_hari_catat_telur": totals.get("hari_catat_telur"),
                "rata_persen_telurpro_farm": cmp_ctx.get("rata_persen_telurpro_farm"),
            },
            "tren_produksi_telur": cmp_ctx.get("tren_produksi_farm"),
            "kelengkapan_input_terakhir": cmp_ctx.get("kelengkapan_input_terakhir"),
            "peringkat_persen_telurpro": cmp_ctx.get("peringkat_persen_telurpro"),
            "kandang_kematian_tertinggi": cmp_ctx.get("kandang_kematian_tertinggi"),
            "perbandingan_per_kandang": cmp_ctx.get("kandang"),
            "ringkasan_historis_per_kandang": _historical_house_summary(farm_context),
            "kandang_fokus": cmp_ctx.get("fokus"),
            "perbandingan_umur_sama": farm_context.get("perbandingan_umur_sama"),
            "catatan_penting": (
                "Semua angka sudah dihitung pasti oleh Python dari data lengkap. WAJIB dipakai langsung. "
                "Nilai null berarti tidak ada catatan/data pendukung, bukan nol. Untuk naik/turun gunakan "
                "'tren' (jendela hari tercatat) atau 'terakhir' vs 'sebelumnya', bukan 'hari ini' bila belum diinput. "
                "Jika produksi turun / di bawah rata-rata seumuran, laporkan 'faktor_pakan' kandang tersebut."
            ),
        }

    data = farm_context.get("data") or {}
    ayam_rows = data.get("data_ayam") or []
    keluar_rows = data.get("ayam_keluar") or []
    telur_rows = data.get("produksi_telur") or []

    # Peta ID Ayam -> Nama Kandang
    id_to_house: dict[str, str] = {}
    pop_per_house: dict[str, float] = defaultdict(float)
    for row in ayam_rows:
        aid = str(_get(row, "ID", "")).strip()
        kandang = str(_get(row, "Kandang", "")).strip()
        jml = _to_float(_get(row, "Jmlh", _get(row, "Jumlah", 0)))
        if aid and kandang:
            id_to_house[aid] = kandang
        if kandang and jml > 0:
            pop_per_house[kandang] += jml

    # Agregasi kematian & ayam sakit per tanggal dan per kandang
    mati_by_day: dict[date, float] = defaultdict(float)
    sakit_by_day: dict[date, float] = defaultdict(float)
    mati_by_house: dict[str, float] = defaultdict(float)
    sakit_by_house: dict[str, float] = defaultdict(float)

    for row in keluar_rows:
        tgl = _to_date(_get(row, "Tgl"))
        aid = str(_get(row, "ID", "")).strip()
        kandang = id_to_house.get(aid, "Tidak terpetakan")
        mati = _to_float(_get(row, "mati", 0))
        sakit = _to_float(_get(row, "sakit", 0))
        if tgl:
            mati_by_day[tgl] += mati
            sakit_by_day[tgl] += sakit
        mati_by_house[kandang] += mati
        sakit_by_house[kandang] += sakit

    # Agregasi produksi telur per tanggal dan per kandang
    telur_by_day: dict[date, float] = defaultdict(float)
    telur_by_house: dict[str, float] = defaultdict(float)
    persen_by_house: dict[str, list[float]] = defaultdict(list)

    for row in telur_rows:
        tgl = _to_date(_get(row, "Tgl"))
        aid = str(_get(row, "ID_ayam", _get(row, "ID", ""))).strip()
        kandang = id_to_house.get(aid, "Tidak terpetakan")
        butir = _to_float(_get(row, "Jmlh_butir", _get(row, "Jmlh", 0)))
        persen = _get(row, "Persen")
        if tgl:
            telur_by_day[tgl] += butir
        telur_by_house[kandang] += butir
        if persen is not None:
            p = _to_float(persen)
            if p > 0:
                persen_by_house[kandang].append(p)

    # Hitung tren paruh awal vs paruh terbaru (untuk produksi & kematian)
    def _trend(daily_map: dict[date, float]) -> dict[str, Any]:
        days = sorted(daily_map.keys())
        if len(days) < 2:
            return {"status": "data_kurang", "jumlah_hari_tercatat": len(days)}
        mid = len(days) // 2
        prev_days, curr_days = days[:mid], days[mid:]
        prev_total = sum(daily_map[d] for d in prev_days)
        curr_total = sum(daily_map[d] for d in curr_days)
        prev_avg = prev_total / len(prev_days)
        curr_avg = curr_total / len(curr_days)
        return {
            "status": "terhitung",
            "periode_awal": f"{prev_days[0].isoformat()} s.d. {prev_days[-1].isoformat()}",
            "periode_terbaru": f"{curr_days[0].isoformat()} s.d. {curr_days[-1].isoformat()}",
            "rata_rata_awal_per_hari": round(prev_avg, 2),
            "rata_rata_terbaru_per_hari": round(curr_avg, 2),
            "perubahan_persen": _pct_change(curr_avg, prev_avg),
            "hari_tertinggi": {
                "tanggal": max(daily_map, key=daily_map.get).isoformat(),
                "nilai": round(max(daily_map.values()), 2),
            },
            "hari_terendah": {
                "tanggal": min(daily_map, key=daily_map.get).isoformat(),
                "nilai": round(min(daily_map.values()), 2),
            },
        }

    # Ringkasan per kandang (urutkan dari masalah terbesar)
    all_houses = sorted(set(list(mati_by_house.keys()) + list(telur_by_house.keys())))
    per_kandang: list[dict[str, Any]] = []
    for h in all_houses:
        if h == "Tidak terpetakan" and mati_by_house[h] == 0 and telur_by_house[h] == 0:
            continue
        p_list = persen_by_house.get(h, [])
        avg_persen = round(sum(p_list) / len(p_list), 2) if p_list else None
        per_kandang.append({
            "kandang": h,
            "total_mati_ekor": int(mati_by_house[h]),
            "total_sakit_ekor": int(sakit_by_house[h]),
            "total_telur_butir": int(telur_by_house[h]),
            "rata_rata_persen_produksi": avg_persen,
        })

    top_kematian = sorted(per_kandang, key=lambda x: x["total_mati_ekor"], reverse=True)[:5]
    top_produksi = sorted(per_kandang, key=lambda x: x["total_telur_butir"], reverse=True)[:5]

    total_mati = int(sum(mati_by_day.values()))
    total_sakit = int(sum(sakit_by_day.values()))
    total_telur = int(sum(telur_by_day.values()))
    avg_telur_hari = round(total_telur / len(telur_by_day), 2) if telur_by_day else 0.0
    avg_mati_hari = round(total_mati / len(mati_by_day), 2) if mati_by_day else 0.0

    return {
        "perbandingan_umur_sama": farm_context.get("perbandingan_umur_sama"),
        "ringkasan_historis_per_kandang": _historical_house_summary(farm_context),
        "ringkasan_pasti": {
            "total_kematian_ekor": total_mati,
            "total_ayam_sakit_ekor": total_sakit,
            "rata_rata_kematian_per_hari_tercatat": avg_mati_hari,
            "jumlah_hari_catat_kematian": len(mati_by_day),
            "total_produksi_telur_butir": total_telur,
            "rata_rata_telur_per_hari_tercatat": avg_telur_hari,
            "jumlah_hari_catat_telur": len(telur_by_day),
        },
        "tren_kematian": _trend(mati_by_day),
        "tren_produksi_telur": _trend(telur_by_day),
        "top_5_kandang_kematian_tertinggi": top_kematian,
        "top_5_kandang_produksi_tertinggi": top_produksi,
        "catatan_penting": (
            "Semua angka di bagian ini sudah dihitung pasti oleh Python. "
            "WAJIB gunakan angka ini langsung tanpa menghitung ulang dari baris mentah."
        ),
    }