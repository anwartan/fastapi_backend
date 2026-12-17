from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Callable

from fastapi import APIRouter, Depends
from sqlmodel import Session, select
from sqlalchemy import text

from app.auth import get_current_user_farm
from app.database import SessionDB1

from app.model.farm.ayam import Ayam
from app.model.farm.ayamklr import Ayamklr
from app.model.farm.telurpro import Telurpro
from app.model.farm.TempLangsirMkn import TempLangsirMkn
from app.model.farm.TempJmlhAyam import TempJmlhAyam
from app.model.farm.ayammkn import Ayammkn
from app.model.farm.perubahandataayam import PerubahanDataAyam
from app.model.farm.standart import Standart
from app.model.farm.ayammini import Ayammini
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.ayamvaksin import Ayamvaksin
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



def get_scan_start_date():
    return date.today() - timedelta(days=MONITORING_DAYS)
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
# PEMERIKSAAN PAKAN PER EKOR (AYAM DEWASA)
# ============================================================

def _detect_feed_per_bird(
    session: Session,
    start: date,
    end: date,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Bandingkan kg pakan AyamMkn dengan populasi JmlhSkrg dan Standart.

    Hanya menghitung baris yang tanggal, populasi, umur, dan standar pakannya
    tersedia. Data TempLangsirMkn tidak dipakai untuk pembagian per ekor karena
    relasi Kandang/Indexing belum merupakan FK yang terverifikasi.
    """
    try:
        feed_rows = session.exec(select(Ayammkn)).all()
        ayam_rows = session.exec(select(Ayam)).all()
        change_rows = session.exec(select(PerubahanDataAyam)).all()
        mini_rows = session.exec(select(Ayammini)).all()
        batch_rows = session.exec(select(Mskanakayam)).all()
        standards = session.exec(select(Standart).order_by(Standart.Day1)).all()
    except Exception as exc:
        session.rollback()
        return [], {"status": "error", "keterangan": f"Data pakan per ekor gagal dibaca: {str(exc)[:250]}"}

    ayam_by_id = {int(x.ID): x for x in ayam_rows if x.ID is not None}
    mini_by_id = {int(x.ID): x for x in mini_rows if x.ID is not None}
    batch_by_id = {int(x.ID): x for x in batch_rows if x.ID is not None}

    # Populasi terbaru per ID flock; JmlhAwal tidak dipakai sebagai populasi aktual.
    population_history: dict[int, dict[date, set[int]]] = defaultdict(
        lambda: defaultdict(set)
    )

    for row in change_rows:
        try:
            flock_id = int(row.ID)
        except (TypeError, ValueError):
            continue

        row_date = _to_date(row.Tgl)
        population_value = _integer(row.JmlhSkrg)

        if row_date is None or population_value <= 0:
            continue

        population_history[flock_id][row_date].add(population_value)

    checked = 0
    insufficient = 0
    alerts: list[dict[str, Any]] = []
    for row in feed_rows:
        try:
            flock_id = int(row.ID)
        except (TypeError, ValueError):
            continue
        ayam = ayam_by_id.get(flock_id)
        if not ayam or not ayam.Kandang:
            continue
        feed_date = _to_date(row.Tgl)
        if not feed_date or feed_date < start or feed_date > end:
            continue
        # Gunakan populasi terbaru yang tanggalnya tidak melewati
        # tanggal catatan pakan.
        history = population_history.get(flock_id, {})

        eligible_dates = [
            tanggal
            for tanggal in history
            if tanggal <= feed_date
        ]

        population = 0

        if eligible_dates:
            latest_date = max(eligible_dates)
            values = history[latest_date]

            # Jika ada beberapa populasi berbeda pada tanggal yang sama,
            # jangan menebak mana yang benar.
            if len(values) == 1:
                population = next(iter(values))
        mini = mini_by_id.get(int(ayam.ID_Mini)) if ayam.ID_Mini is not None else None
        batch = batch_by_id.get(int(mini.ID_kcl)) if mini and mini.ID_kcl is not None else None
        entry_date = _to_date(batch.TglMsk) if batch else None
        age_days = (feed_date - entry_date).days if entry_date else None
        standard = next((s for s in standards if age_days is not None and s.Day1 is not None and s.Day2 is not None and int(s.Day1) <= age_days <= int(s.Day2)), None)
        kg = _decimal(row.Jmlh)
        if population <= 0 or age_days is None or standard is None or kg <= 0:
            insufficient += 1
            continue
        grams_per_bird = kg * 1000.0 / population
        standard_grams = _decimal(standard.Makan1)
        if standard_grams <= 0:
            insufficient += 1
            continue
        checked += 1
        deviation = ((grams_per_bird - standard_grams) / standard_grams) * 100.0
        if abs(deviation) < 20.0:
            continue
        direction = "di atas" if deviation > 0 else "di bawah"
        alerts.append({
            "id": f"pakan-per-ekor-{ayam.Kandang}-{flock_id}-{feed_date.isoformat()}",
            "type": "pakan_per_ekor",
            "title": f"Konsumsi pakan {direction} standar di kandang {ayam.Kandang}",
            "kandang": str(ayam.Kandang),
            "tanggal": feed_date.isoformat(),
            "actual": round(grams_per_bird, 2),
            "average": round(standard_grams, 2),
            "unit": "gram/ekor/hari",
            "change_percent": round(deviation, 1),
            "risk": "tinggi" if abs(deviation) >= 40.0 else "sedang",
            "direction": "naik" if deviation > 0 else "turun",
            "baseline_days": 0,
            "description": (
                f"Kandang {ayam.Kandang}: catatan pakan {kg:.2f} kg dibagi "
                f"populasi terkini {population} ekor = {grams_per_bird:.2f} gram/ekor/hari. "
                f"Standar internal Makan1 untuk umur {age_days} hari adalah {standard_grams:.2f} gram/ekor/hari."
            ),
            "analysis": "Perbedaan terhadap standar merupakan sinyal pemeriksaan, bukan bukti bahwa seluruh pakan benar-benar termakan. Pastikan catatan kg, populasi, sisa pakan, dan pembagian pakan valid.",
            "recommendations": [
                "Validasi catatan pakan dalam kg dan tanggal pencatatannya.",
                "Cocokkan populasi dengan kondisi ayam aktual.",
                "Periksa sisa pakan, pakan tercecer, dan distribusi pakan.",
            ],
            "scope": "AyamMkn.ID = Ayam.ID; populasi memakai PerubahanDataAyam.JmlhSkrg terbaru; standar memakai standard.Makan1.",
        })

        # Pakan kedua hanya dibandingkan jika jenis dan jumlah keduanya tercatat.
        second_kg = _decimal(row.Jmlh1)
        second_standard = _decimal(standard.Makan2)
        if row.Jns1 is not None and second_kg > 0 and second_standard > 0:
            second_actual = second_kg * 1000.0 / population
            second_deviation = ((second_actual - second_standard) / second_standard) * 100.0
            if abs(second_deviation) >= 20.0:
                second_direction = "di atas" if second_deviation > 0 else "di bawah"
                alerts.append({
                    "id": f"pakan-kedua-per-ekor-{ayam.Kandang}-{flock_id}-{feed_date.isoformat()}",
                    "type": "pakan_per_ekor",
                    "title": f"Pakan kedua {second_direction} standar di kandang {ayam.Kandang}",
                    "kandang": str(ayam.Kandang),
                    "tanggal": feed_date.isoformat(),
                    "actual": round(second_actual, 2),
                    "average": round(second_standard, 2),
                    "unit": "gram/ekor/hari",
                    "change_percent": round(second_deviation, 1),
                    "risk": "tinggi" if abs(second_deviation) >= 40.0 else "sedang",
                    "direction": "naik" if second_deviation > 0 else "turun",
                    "baseline_days": 0,
                    "description": (
                        f"Kandang {ayam.Kandang}: pakan kedua jenis {row.Jns1}, "
                        f"{second_kg:.2f} kg dibagi {population} ekor = "
                        f"{second_actual:.2f} gram/ekor/hari. Standar Makan2 "
                        f"untuk umur {age_days} hari adalah {second_standard:.2f} gram/ekor/hari."
                    ),
                    "analysis": "Perbedaan terhadap standar merupakan sinyal pemeriksaan, bukan bukti bahwa seluruh pakan benar-benar termakan.",
                    "recommendations": [
                        "Validasi jenis dan jumlah pakan kedua.",
                        "Periksa populasi, sisa pakan, dan distribusi pakan.",
                    ],
                    "scope": "AyamMkn.ID = Ayam.ID; Jmlh1 dibandingkan dengan standard.Makan2.",
                })

    return alerts, {
        "status": "diperiksa" if checked else "data_belum_cukup",
        "jumlah_catatan_diperiksa": checked,
        "jumlah_catatan_data_tidak_lengkap": insufficient,
        "jumlah_anomali": len(alerts),
        "rumus": "Jmlh (kg) x 1.000 / JmlhSkrg (ekor) = gram/ekor/hari",
        "standar": "Tabel standard: Makan1; rentang umur Day1-Day2.",
        "catatan": "Hanya AyamMkn yang tanggalnya dapat dibaca dan memiliki populasi serta umur/standar valid yang dihitung. Jmlh dibandingkan dengan Makan1; Jmlh1 dibandingkan dengan Makan2 hanya jika Jns1 dan Jmlh1 tersedia.",
    }


# ============================================================
# ANALISIS PER KANDANG: KEMATIAN + PRODUKSI TELUR
# ============================================================

HOUSE_COMPARISON_DAYS = 7
HOUSE_MORTALITY_MIN_INCREASE = 5
HOUSE_EGG_DROP_MEDIUM = 0.20
HOUSE_EGG_DROP_HIGH = 0.35


def _row_value(row: Any, key: str, default: Any = None) -> Any:
    try:
        return row._mapping.get(key, default)
    except Exception:
        try:
            return row[key]
        except Exception:
            return default


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _detect_house_anomalies(
    session: Session,
    start: date,
    end: date,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Bandingkan kematian dan produksi per kandang.

    Data diambil dengan SQL kolom mentah agar beberapa catatan historis yang
    memiliki ID flock sama tidak terlipat oleh identity-map ORM apabila skema
    model mendeklarasikan ID sebagai primary key tunggal.
    """
    warnings: list[dict[str, Any]] = []
    try:
        house_rows = session.exec(select(Ayam.ID, Ayam.Kandang)).all()
        id_to_house: dict[int, str] = {}
        for ayam_id, kandang in house_rows:
            if ayam_id is not None and kandang is not None and str(kandang).strip():
                id_to_house[int(ayam_id)] = str(kandang).strip()

        if not id_to_house:
            return [], {"status": "data_kandang_kosong", "keterangan": "Tidak ada relasi Ayam.ID ke Ayam.Kandang."}

        # Query raw SQL: satu ID ayam/flock dapat mempunyai beberapa tanggal histori.
        mortality_result = session.execute(text("""
            SELECT ID AS ayam_id, Tgl AS tanggal, mati, sakit, jual
            FROM ayamklr
            WHERE Tgl >= :start_date AND Tgl <= :end_date
            ORDER BY Tgl
        """), {"start_date": start.isoformat(), "end_date": end.isoformat()}).fetchall()

        egg_result = session.execute(text("""
            SELECT ID AS ayam_id, Tgl AS tanggal, Jmlh AS jumlah, Persen AS persen
            FROM telurpro
            WHERE Tgl >= :start_date
            AND Tgl <= :end_date
            ORDER BY Tgl
        """), {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }).fetchall()
    except Exception as exc:
        session.rollback()
        return [], {
            "status": "error",
            "keterangan": "Query analisis per kandang gagal; data tidak dianggap nol.",
            "error": str(exc)[:500],
        }

    mortality_by_house: dict[str, dict[date, dict[str, float]]] = defaultdict(
        lambda: defaultdict(lambda: {"mati": 0.0, "sakit": 0.0, "jual": 0.0})
    )
    for row in mortality_result:
        ayam_id = _row_value(row, "ayam_id")
        house = id_to_house.get(int(ayam_id)) if ayam_id is not None else None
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
        ayam_id = _row_value(row, "ayam_id")
        house = id_to_house.get(int(ayam_id)) if ayam_id is not None else None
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

    all_houses = sorted(set(id_to_house.values()), key=lambda value: value.casefold())
    summaries: list[dict[str, Any]] = []
    alerts_by_house: dict[str, dict[str, bool]] = defaultdict(lambda: {"mortality": False, "production": False})

    for house in all_houses:
        death_days = sorted(mortality_by_house.get(house, {}).keys())
        egg_days = sorted(eggs_by_house.get(house, {}).keys())
        house_alerts: list[str] = []
        mortality_detail: dict[str, Any] = {"status": "data_pembanding_belum_cukup"}
        production_detail: dict[str, Any] = {"status": "data_pembanding_belum_cukup"}

        # Bandingkan 7 tanggal tercatat terakhir dengan 7 tanggal tercatat sebelumnya.
        # Hari tanpa baris tidak diasumsikan bernilai nol.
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
                pct_text = f"naik {increase_pct:.1f}%" if increase_pct is not None else "meningkat dari periode sebelumnya yang tercatat 0 ekor"
                if prev_persen_avg is not None and recent_persen_avg is not None:
                    persen_description = (
                        f" Rata-rata Persen berubah dari {prev_persen_avg:.2f}% "
                        f"menjadi {recent_persen_avg:.2f}%."
                    )
                else:
                    persen_description = (
                        " Data Persen tidak lengkap sehingga tidak digunakan "
                        "sebagai pembanding."
                    )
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
                        f"Kandang {house}: rata-rata produksi turun dari "
                        f"{previous_avg:.2f} menjadi {recent_avg:.2f} butir "
                        f"per hari pencatatan, turun {drop_pct:.1f}%."
                        + (
                            f" Rata-rata Persen berubah dari "
                            f"{prev_persen_avg:.2f}% menjadi "
                            f"{recent_persen_avg:.2f}%."
                            if prev_persen_avg is not None
                            and recent_persen_avg is not None
                            else
                            " Data Telurpro.Persen tidak lengkap sehingga "
                            "tidak digunakan sebagai pembanding."
                        )
                    ),                  
                    "analysis": "Peningkatan kematian merupakan sinyal kejanggalan operasional, bukan diagnosis penyakit. Periksa penyebab kematian, gejala, pakan, air, ventilasi, suhu, dan perubahan populasi kandang.",
                    "recommendations": ["Periksa dan dokumentasikan ayam mati serta gejala sebelum mati.", "Periksa ayam sakit, konsumsi pakan dan air, suhu, serta ventilasi.", "Periksa catatan populasi kandang dan validasi jumlah kematian.", "Hubungi dokter hewan atau petugas kesehatan hewan jika kematian berlanjut atau terjadi mendadak."],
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
                    "description": f"Kandang {house}: rata-rata produksi turun dari {previous_avg:.2f} menjadi {recent_avg:.2f} butir per hari pencatatan, turun {drop_pct:.1f}% dibandingkan 7 tanggal pencatatan sebelumnya. Rata-rata Telurpro.Persen berubah dari {prev_persen_avg:.2f}% menjadi {recent_persen_avg:.2f}%{f' (turun {abs(persen_change):.1f}%)' if persen_change is not None and persen_change < 0 else ''}.",
                    "analysis": "Penurunan dihitung dari jumlah butir Telurpro per kandang dan dibandingkan dengan histori kandang itu sendiri. Tidak ada standar produksi telur yang disimpulkan dari tabel standard atau standardpro.",
                    "recommendations": ["Pastikan seluruh produksi pada tanggal pembanding sudah diinput.", "Periksa populasi aktif dan perubahan ayam di kandang.", "Periksa pakan, air minum, pencahayaan, suhu, ventilasi, dan kondisi kesehatan ayam.", "Bandingkan umur flock dan standar produksi sebelum menyimpulkan performa di bawah standar."],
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
                "description": f"Kandang {house} menunjukkan dua sinyal bersamaan: kematian ayam meningkat dan produksi telur menurun dibandingkan periode pencatatan sebelumnya. Ini perlu diprioritaskan untuk pemeriksaan langsung.",
                "analysis": "Kedua perubahan dapat berkaitan, tetapi hubungan sebab-akibat belum dapat dipastikan dari data agregat. Periksa apakah keduanya terjadi pada flock/kelompok ayam yang sama, validasi data, dan lakukan pemeriksaan kesehatan.",
                "recommendations": ["Prioritaskan pemeriksaan kandang ini.", "Cocokkan tanggal kematian dengan tanggal penurunan produksi.", "Periksa populasi aktif dan umur flock.", "Periksa gejala klinis dan konsultasikan dengan petugas kesehatan hewan."],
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
        "metode_perbandingan": "7 tanggal pencatatan terbaru dibandingkan 7 tanggal pencatatan sebelumnya per kandang; tanggal tanpa catatan tidak dianggap nol.",
        "kandang": summaries,
        "catatan": [
            "Kematian dihubungkan melalui Ayamklr.ID = Ayam.ID, lalu dikelompokkan memakai Ayam.Kandang.",
            "Produksi dihubungkan melalui Telurpro.ID = Ayam.ID, lalu dikelompokkan memakai Ayam.Kandang.",
            "Penurunan butir dihitung per hari pencatatan; Telurpro.Persen ditampilkan sebagai pendukung.",
            "Standar makanan tidak digunakan untuk menilai persentase produksi telur. Tabel standardpro tidak digunakan sebagai standar produksi telur.",
            "Hari tanpa baris tidak dianggap nol; jika kurang dari 14 tanggal pencatatan, hasil diberi status data pembanding belum cukup.",
        ],
    }

def _vaccine_scan_summary(session: Session, start: date, end: date) -> dict[str, Any]:
    """Ringkas catatan vaksin yang benar-benar tercatat; tidak menebak jadwal wajib."""
    try:
        rows = session.exec(select(Ayamvaksin)).all()
    except Exception as exc:
        session.rollback()
        return {"status": "error", "keterangan": str(exc)[:250], "jumlah_catatan": None}
    records = []
    for row in rows:
        vaccine_date = _to_date(row.Tgl)
        if vaccine_date and start <= vaccine_date <= end and (row.Vaksin or row.Obat):
            records.append({
                "tanggal": vaccine_date.isoformat(),
                "vaksin": row.Vaksin,
                "obat": row.Obat,
                "id_kecil": row.ID_Kcl,
                "id_mini": row.ID_Mini,
                "id_besar": row.ID_Bsr,
                "keterangan": row.KetUmum,
            })
    return {
        "status": "ada_catatan" if records else "belum_ada_catatan_pada_periode",
        "jumlah_catatan": len(records),
        "periode_mulai": start.isoformat(),
        "periode_sampai": end.isoformat(),
        "catatan_terbaru": sorted(records, key=lambda x: x["tanggal"], reverse=True)[:20],
        "batasan": "Ini hanya pemeriksaan riwayat pemberian yang tercatat. Status terlambat/belum waktunya tidak dinilai karena tabel jadwal vaksin acuan tidak ditemukan.",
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
    house_warnings, house_meta = _detect_house_anomalies(session, start, today)
    feed_warnings, feed_meta = _detect_feed_consumption(session, start_iso)
    feed_bird_warnings, feed_bird_meta = _detect_feed_per_bird(session, start, today)
    vaccine_meta = _vaccine_scan_summary(session, start, today)
    mortality_context = _mortality_population_context(session, today)
    external_comparison = build_external_comparison(
        mortality_7d=mortality_context["mortality_7d"],
        population=mortality_context["population"],
        population_date=mortality_context["population_date"],
    )

    # Warning card hanya berisi anomali yang memiliki kandang teridentifikasi.
    # Pemakaian pakan tetap dihitung sebagai metadata peternakan karena relasi
    # TempLangsirMkn.Kandang ke Ayam.Kandang belum terverifikasi.
    warnings.extend(house_warnings)
    warnings.extend(feed_bird_warnings)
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
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="Farm AI hanya dapat diakses oleh Tingkat 1 dan Tingkat 2.")


@router.get("/anomalies")
def get_anomalies(
    session: SessionDB1,
    current_user=Depends(get_current_user_farm),
):
    _require_farm_ai_level(current_user)
    return analyze_farm_anomalies(session)
