from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Callable

from fastapi import APIRouter, Depends
from sqlmodel import Session, select

from app.auth import get_current_user_farm
from app.database import SessionDB1

from app.model.farm.ayamklr import Ayamklr
from app.model.farm.telurpro import Telurpro
from app.model.farm.TempLangsirMkn import TempLangsirMkn
from app.model.farm.TempJmlhAyam import TempJmlhAyam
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
        if result < 0:
            return 0.0
        return result
    except (TypeError, ValueError, OverflowError):
        return 0.0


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


def _change_percent(
    actual: float,
    average: float,
) -> float | None:
    if average <= 0:
        return None

    return round(
        ((actual - average) / average) * 100,
        1,
    )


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

    average = sum(
        daily[tanggal]
        for tanggal in previous_dates
    ) / len(previous_dates)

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
        lambda: {
            "mati": 0,
            "sakit": 0,
        }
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

    # Hanya hari yang benar-benar memiliki catatan yang boleh menjadi baseline.
    # Hari tanpa baris bukan berarti nol kematian/ayam sakit.
    baseline_dates = sorted(
        (tanggal for tanggal in daily if tanggal < latest),
        reverse=True,
    )[:BASELINE_DAYS]

    warnings = []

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

        if actual < max(
            average * BIRD_MEDIUM_MULTIPLIER,
            average + 5,
        ):
            continue

        high = actual >= max(
            average * BIRD_HIGH_MULTIPLIER,
            average + 10,
        )

        risk = "tinggi" if high else "sedang"

        warning = _make_warning(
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

        warnings.append(warning)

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

    average, count = _previous_recorded_average(
        daily,
        latest,
    )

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
# DETEKSI PEMAKAIAN PAKAN
# ============================================================

def _detect_feed_consumption(
    session: Session,
    start_iso: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:

    rows = session.exec(
        select(TempLangsirMkn)
        .where(TempLangsirMkn.Tgl >= start_iso)
        .order_by(TempLangsirMkn.Tgl)
    ).all()

    daily = _daily_sum(
        rows,
        lambda row: row.Tgl,
        lambda row: row.Kg,
        decimal_value=True,
    )

    if not daily:
        return [], _empty_result(
            "Belum ada data langsir pakan pada periode pemantauan."
        )

    latest = max(daily)

    average, count = _previous_recorded_average(
        daily,
        latest,
    )

    if count < 5 or average <= 0:
        return [], {
            "tanggal_terakhir": latest.isoformat(),
            "status": "data_pembanding_belum_cukup",
            "jumlah_hari_pembanding": count,
        }

    actual = daily[latest]
    ratio = actual / average

    direction = None
    high = False
    title = ""
    description = ""
    analysis = ""
    recommendations = []

    if (
        ratio >= FEED_INCREASE_MEDIUM
        and actual - average >= max(10, average * 0.20)
    ):

        direction = "naik"
        high = ratio >= FEED_INCREASE_HIGH

        title = "Pemakaian pakan melonjak"

        description = (
            f"Pemakaian pakan tercatat {actual:.2f} kg "
            f"pada {latest:%d-%m-%Y}, dibandingkan rata-rata "
            f"{average:.2f} kg pada {count} hari pencatatan sebelumnya."
        )

        analysis = (
            "Pemakaian pakan meningkat tajam. Pastikan angka "
            "kilogram bukan hasil input ganda, lalu periksa "
            "jumlah ayam, pembagian pakan, sisa pakan, "
            "dan kemungkinan pakan tumpah atau tercecer."
        )

        recommendations = [
            "Validasi catatan langsir dan pastikan tidak ada input ganda.",
            "Periksa jumlah ayam dan perubahan populasi.",
            "Periksa sisa pakan dan kemungkinan pakan tumpah.",
            "Bandingkan pemakaian berdasarkan jenis pakan jika tersedia.",
        ]

    elif (
        ratio <= FEED_DECREASE_MEDIUM
        and average - actual >= max(10, average * 0.20)
    ):

        direction = "turun"
        high = ratio <= FEED_DECREASE_HIGH

        title = "Pemakaian pakan turun tajam"

        description = (
            f"Pemakaian pakan tercatat {actual:.2f} kg "
            f"pada {latest:%d-%m-%Y}, lebih rendah dari rata-rata "
            f"{average:.2f} kg pada {count} hari pencatatan sebelumnya."
        )

        analysis = (
            "Penurunan dapat disebabkan perubahan jumlah ayam, "
            "keterlambatan pencatatan, atau distribusi pakan "
            "yang berkurang. Perlu diperiksa sebelum dianggap "
            "sebagai masalah konsumsi."
        )

        recommendations = [
            "Pastikan semua distribusi pakan hari tersebut sudah dicatat.",
            "Periksa apakah jumlah ayam atau jumlah kandang berubah.",
            "Pastikan pakan tersedia dan terdistribusi sesuai jadwal.",
            "Periksa sisa pakan dan kondisi ayam.",
        ]

    if direction is None:
        return [], {
            "tanggal_terakhir": latest.isoformat(),
            "jumlah_hari_pembanding": count,
            "status": "normal",
        }

    warning = _make_warning(
        key="pemakaian-pakan",
        title=title,
        metric_type="pemakaian_pakan",
        tanggal=latest,
        actual=actual,
        average=average,
        unit="kg",
        risk="tinggi" if high else "sedang",
        direction=direction,
        baseline_days=count,
        description=description,
        analysis=analysis,
        recommendations=recommendations,
    )

    return [warning], {
        "tanggal_terakhir": latest.isoformat(),
        "baseline": f"{count} hari pencatatan sebelumnya",
        "jumlah_hari_pembanding": count,
        "status": "anomali",
    }


# ============================================================
# ENDPOINT UTAMA
# ============================================================


def _mortality_population_context(session: Session, today: date) -> dict[str, Any]:
    """Hitung mortalitas 7 hari terhadap populasi terbaru yang tercatat.

    TempJmlhAyam adalah snapshot populasi per kandang. Hanya tanggal terbaru
    yang dipakai agar histori populasi tidak terjumlah berulang.
    """
    start = today - timedelta(days=6)
    mortality_rows = session.exec(
        select(Ayamklr).where(Ayamklr.Tgl >= start).where(Ayamklr.Tgl <= today)
    ).all()
    mortality_7d = sum(_integer(row.mati) for row in mortality_rows)

    try:
        population_rows = session.exec(
            select(TempJmlhAyam).order_by(TempJmlhAyam.Tgl.desc())
        ).all()
        dated = [(_to_date(row.Tgl), row) for row in population_rows]
        dated = [(d, row) for d, row in dated if d is not None]
        if not dated:
            return {"mortality_7d": mortality_7d, "population": None, "population_date": None}
        latest_date = max(d for d, _ in dated)
        latest_rows = [row for d, row in dated if d == latest_date]
        population = sum(_integer(row.Jmlh) for row in latest_rows)
        return {
            "mortality_7d": mortality_7d,
            "population": population if population > 0 else None,
            "population_date": latest_date.isoformat(),
        }
    except Exception:
        session.rollback()
        return {"mortality_7d": mortality_7d, "population": None, "population_date": None}


def analyze_farm_anomalies(session: Session, today: date | None = None) -> dict[str, Any]:
    """Fungsi analisis murni yang dipakai API dan pemindai mingguan."""
    today = today or date.today()
    start = today - timedelta(days=MONITORING_DAYS)
    start_iso = start.isoformat()

    warnings: list[dict[str, Any]] = []
    bird_warnings, bird_meta = _detect_bird_events(session, start)
    egg_warnings, egg_meta = _detect_egg_production(session, start_iso)
    feed_warnings, feed_meta = _detect_feed_consumption(session, start_iso)
    mortality_context = _mortality_population_context(session, today)
    external_comparison = build_external_comparison(
        mortality_7d=mortality_context["mortality_7d"],
        population=mortality_context["population"],
        population_date=mortality_context["population_date"],
    )

    warnings.extend(bird_warnings)
    warnings.extend(egg_warnings)
    warnings.extend(feed_warnings)
    warnings.sort(key=lambda item: (
        item["risk"] != "tinggi",
        item["tanggal"],
        item["type"],
    ))

    return {
        "data": warnings,
        "meta": {
            "periode_pemantauan_hari": MONITORING_DAYS,
            "baseline": (
                "7 hari kalender untuk kematian dan sakit; "
                "hingga 7 hari pencatatan sebelumnya untuk produksi telur dan pakan."
            ),
            "metode": (
                "Aturan statistik konservatif; bukan diagnosis AI "
                "atau diagnosis kesehatan hewan."
            ),
            "total_anomali": len(warnings),
            "perbandingan_eksternal": external_comparison,
            "kategori": {
                "ayam": bird_meta,
                "produksi_telur": egg_meta,
                "pemakaian_pakan": feed_meta,
            },
            "catatan": (
                "Anomali internal dibandingkan dengan histori database Farm. "
                "Referensi eksternal disertakan sebagai pembanding; ambang numerik "
                "hanya boleh diterapkan jika jenis ayam, umur flock, dan sistem "
                "produksi cocok. Analisis kematian saat ini masih tingkat peternakan, "
                "belum dipisahkan per kandang."
            ),
        },
    }


def _require_farm_ai_level(user: Any) -> None:
    tingkat = str(user.get("Tingkat", "") if isinstance(user, dict) else getattr(user, "Tingkat", "")).strip()
    if tingkat not in {"1", "2"}:
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="Farm AI hanya dapat diakses oleh Tingkat 1 dan Tingkat 2.")


@router.get("/anomalies")
def get_anomalies(
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    return analyze_farm_anomalies(session)
