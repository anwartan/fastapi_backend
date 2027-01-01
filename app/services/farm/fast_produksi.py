"""Fast-path deterministik untuk pertanyaan total produksi telur 1 kandang.

Tujuan:
- Menjawab pertanyaan seperti "hitungkan total butir yg dipro kdg 4" langsung dari DB
  tanpa menunggu LLM (< 1 detik, 0 token, tidak pernah timeout / fallback kosong).
- Menghindari selisih angka karena memisahkan:
  1. total_sejak_batch_masuk (sesuai TglMsk batch aktif saat ini),
  2. total_seluruh_histori_id (jika ada data sebelum TglMsk atau TglMsk kosong).
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select as sa_select
from sqlmodel import Session

from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.telurpro import Telurpro
from app.services.farm.farm_query_engine import _period_from_question, _to_date, _today_wib

# Pola yang menandakan pertanyaan BUKAN sekadar "total butir 1 kandang"
_BLOCK_INTENT = re.compile(
    r"\b("
    r"banding\w*|pembanding|pebanding|vs|versus|standar\w*|std|selisih|"
    r"ranking|peringkat|terbaik|terburuk|tertinggi|terendah|urut\w*|"
    r"kenapa|mengapa|penyebab|alasan|analis\w*|evaluasi|saran|rekomendasi|hipotesis|"
    r"pakan|makan\w*|mkn|fi|feed|vaksin\w*|obat\w*|"
    r"mati|kematian|sakit|jual|afkir|populasi|ekor|"
    r"harga|biaya|omzet|rugi|untung|stok|gudang|"
    r"mini|kcl|kecil|anak\s*ayam|bibit|doc|"
    r"harian|per\s*hari|tiap\s*hari|setiap\s*hari|bulanan|per\s*bulan|tiap\s*bulan|"
    r"mingguan|per\s*minggu|grafik|tren|chart|persen|persentase|hdp|"
    r"semua\s*kandang|seluruh\s*kandang|tiap\s*kandang|setiap\s*kandang|antar\s*kandang|"
    r"ingat|catat|salah|keliru|koreksi|seharusnya|maksud(?:ku| saya| aku)|hapus|pelajaran|"
    r"dari\s*mana|yang\s*tadi|jawaban\s*tadi"
    r")\b",
    re.I,
)

# Kata kunci bahwa pengguna menanyakan telur/produksi (termasuk typo & singkatan umum)
_EGG_OR_PROD = re.compile(
    r"\b("
    r"telur|telor|tlr|tlur|butir|btr|papan|ikat|"
    r"produksi|pro|prod|dipro|diprod|diproduksi|di\s*pro|di\s*prod|di\s*produksi|"
    r"hasil(?:kan)?|dihasilkan|menghasilkan|nyetor|setor"
    r")\b",
    re.I,
)

# Kata tanya/perintah jumlah/total
_TOTAL_WORD = re.compile(
    r"\b("
    r"total\w*|totl|tot|jumlah\w*|jml\w*|jmlh|brp|berapa|hitung\w*|htg|"
    r"rekap\w*|akumulasi|keseluruhan|sepanjang\s*masa|sejak\s*awal|dari\s*awal|"
    r"cek\w*|lihat|tampil\w*|kasih\s*tau|info|berapa\s*banyak"
    r")\b",
    re.I,
)

# Ekstrak nama kandang tunggal: kdg 4, kdg4, kandang 9c, kandang9c, k 4, kd 11, house 4
_HOUSE_PATTERNS = (
    re.compile(r"\b(?:kandang|kandng|kndg|kdg|kd|knd|house)\s*[-:#]?\s*([0-9]{1,3}[a-z]?)\b", re.I),
    re.compile(r"\b(?:k)\s*[-:#]?\s*([0-9]{1,3}[a-z]?)\b", re.I),
)


def _rapi_kandang(v: Any) -> str:
    return "".join(c for c in str(v or "").lower().replace("kandang", "").replace("kdg", "") if c.isalnum())


def _fmt_id(n: int) -> str:
    return f"{int(n):,}".replace(",", ".")


def parse_total_produksi_kandang(question: str, today: date | None = None) -> dict[str, Any] | None:
    """Kembalikan {"kandang": str, "dari": str|None, "sampai": str|None} jika cocok fast-path, else None."""
    q = (question or "").strip()
    if not q or len(q) > 220:
        return None
    if _BLOCK_INTENT.search(q):
        return None
    if not _EGG_OR_PROD.search(q):
        return None
    if not _TOTAL_WORD.search(q):
        return None

    # Cari semua sebutan kandang; hanya proses fast-path jika TEPAT 1 kandang unik.
    found: list[str] = []
    for pat in _HOUSE_PATTERNS:
        for m in pat.finditer(q):
            val = m.group(1).strip().lower()
            if val and val not in found:
                found.append(val)
        if found:
            break
    if len(found) != 1:
        return None

    # Hindari multi-kandang seperti "kdg 4 dan 5" atau "kdg 4, 5"
    if re.search(r"\b(?:kandang|kdg|kd)\s*[0-9]{1,3}[a-z]?\s*(?:,|dan|&|\+|sama|dengan|s/d|-)\s*[0-9]{1,3}[a-z]?\b", q, re.I):
        return None

    ref = today or _today_wib()
    periode = _period_from_question(q, ref)
    dari = periode[0].isoformat() if periode and periode[0] else None
    sampai = periode[1].isoformat() if periode and periode[1] else None
    return {"kandang": found[0].upper(), "dari": dari, "sampai": sampai}


def hitung_total_produksi_kandang(
    session: Session,
    kandang: str,
    dari: str = "",
    sampai: str = "",
    today: date | None = None,
) -> dict[str, Any]:
    """Hitung total butir telur aktual 1 kandang secara akurat dan transparan."""
    ref = today or _today_wib()
    nama = _rapi_kandang(kandang)
    if not nama:
        return {"status": "invalid", "message": "Nama kandang wajib disebutkan."}

    awal = date.fromisoformat(dari) if dari else None
    akhir = date.fromisoformat(sampai) if sampai else ref
    if awal and awal > akhir:
        return {"status": "invalid", "message": "Rentang tanggal tidak valid: tanggal awal melewati tanggal akhir."}

    ayam_rows = session.execute(sa_select(Ayam.__table__).where(Ayam.Kandang.is_not(None))).all()
    selected = [a for a in ayam_rows if _rapi_kandang(a.Kandang) == nama]
    if not selected:
        return {
            "status": "not_found",
            "kandang": kandang,
            "message": f"Kandang {kandang} tidak ditemukan di database.",
        }

    mini_by_id = {m.ID: m for m in session.execute(sa_select(Ayammini.__table__)).all()}
    batch_by_id = {b.ID: b for b in session.execute(sa_select(Mskanakayam.__table__)).all()}

    masuk_by_ayam: dict[int, date | None] = {}
    for a in selected:
        mini = mini_by_id.get(getattr(a, "ID_Mini", None))
        batch_id = getattr(mini, "ID_kcl", None) if mini else getattr(a, "ID_Kcl", None)
        batch = batch_by_id.get(batch_id) if batch_id is not None else None
        masuk_by_ayam[int(a.ID)] = _to_date(getattr(batch, "TglMsk", None)) if batch else None

    ids = list(masuk_by_ayam.keys())
    # Gunakan < akhir + 1 hari agar aman untuk kolom bertipe DATETIME maupun DATE.
    stmt = sa_select(Telurpro.__table__).where(
        Telurpro.ID.in_(ids),
        Telurpro.Tgl < (akhir + timedelta(days=1)),
    )
    if awal:
        stmt = stmt.where(Telurpro.Tgl >= awal)
    rows = session.execute(stmt).all()

    total_batch = 0
    total_all_history = 0
    valid_batch_dates: list[date] = []
    valid_all_dates: list[date] = []
    skipped_missing_entry = 0
    skipped_before_entry = 0
    count_batch = 0

    for row in rows:
        hari = _to_date(row.Tgl)
        if hari is None or row.Jmlh is None:
            continue
        if hari > akhir or (awal and hari < awal):
            continue
        jml = int(row.Jmlh)
        total_all_history += jml
        valid_all_dates.append(hari)

        masuk = masuk_by_ayam.get(int(row.ID))
        if masuk is None:
            skipped_missing_entry += 1
            continue
        if hari < masuk:
            skipped_before_entry += 1
            continue
        total_batch += jml
        count_batch += 1
        valid_batch_dates.append(hari)

    label_kandang = str(selected[0].Kandang).strip()
    if not valid_all_dates:
        return {
            "status": "no_data",
            "kandang": label_kandang,
            "periode": {"dari": awal.isoformat() if awal else "awal histori", "sampai": akhir.isoformat()},
            "message": f"Tidak ada catatan produksi telur untuk Kandang {label_kandang} pada periode tersebut.",
        }

    # Jika semua baris dilewati karena TglMsk kosong, kembalikan total seluruh histori ID dengan peringatan jelas.
    if count_batch == 0 and skipped_missing_entry > 0:
        return {
            "status": "ok",
            "kandang": label_kandang,
            "total_butir": total_all_history,
            "total_seluruh_histori_id": total_all_history,
            "jumlah_catatan": len(valid_all_dates),
            "skipped_missing_entry": skipped_missing_entry,
            "skipped_before_entry": skipped_before_entry,
            "periode_data_tersedia": {
                "dari": min(valid_all_dates).isoformat(),
                "sampai": max(valid_all_dates).isoformat(),
            },
            "filter_periode": {"dari": awal.isoformat() if awal else "awal histori", "sampai": akhir.isoformat()},
            "catatan": "Tanggal masuk batch ayam belum terisi, sehingga dihitung dari seluruh histori ID kandang.",
        }

    return {
        "status": "ok",
        "kandang": label_kandang,
        "total_butir": total_batch,
        "total_seluruh_histori_id": total_all_history,
        "jumlah_catatan": count_batch,
        "skipped_missing_entry": skipped_missing_entry,
        "skipped_before_entry": skipped_before_entry,
        "periode_data_tersedia": {
            "dari": min(valid_batch_dates).isoformat(),
            "sampai": max(valid_batch_dates).isoformat(),
        },
        "periode_seluruh_histori": {
            "dari": min(valid_all_dates).isoformat(),
            "sampai": max(valid_all_dates).isoformat(),
        },
        "filter_periode": {"dari": awal.isoformat() if awal else "awal histori", "sampai": akhir.isoformat()},
        "sumber": "Telurpro.Jmlh; ID ayam terhubung ke Ayam.Kandang saat ini dan tanggal produksi tidak mendahului tanggal masuk batch ayam.",
    }


def format_total_produksi_jawaban(data: dict[str, Any]) -> str:
    """Format jawaban HP yang ringkas, jelas, tanpa nama tabel/kolom internal."""
    if data.get("status") != "ok":
        return str(data.get("message") or "Data produksi telur tidak tersedia.")

    kandang = data["kandang"]
    total = int(data["total_butir"])
    papan = total // 30
    sisa_papan = total % 30
    ikat = total // 300
    sisa_ikat = total % 300
    p_dari = data["periode_data_tersedia"]["dari"]
    p_sampai = data["periode_data_tersedia"]["sampai"]

    lines = [
        f"Total produksi telur **Kandang {kandang}**: **{_fmt_id(total)} butir**",
        f"- Setara: {_fmt_id(ikat)} ikat" + (f" ({_fmt_id(sisa_ikat)} butir sisa)" if sisa_ikat else "")
        + f" · {_fmt_id(papan)} papan" + (f" ({sisa_papan} butir sisa)" if sisa_papan else ""),
        f"- Periode data: {p_dari} s.d. {p_sampai} ({_fmt_id(data['jumlah_catatan'])} catatan harian)",
    ]

    seluruh = int(data.get("total_seluruh_histori_id", total))
    if seluruh != total:
        selisih = seluruh - total
        p_all = data.get("periode_seluruh_histori") or {}
        lines.append(
            f"- Catatan transparansi: jika seluruh histori lama sebelum batch ayam saat ini masuk ikut dihitung "
            f"({p_all.get('dari', '-')} s.d. {p_all.get('sampai', '-')}), totalnya **{_fmt_id(seluruh)} butir** "
            f"(selisih {_fmt_id(selisih)} butir)."
        )
    if data.get("catatan"):
        lines.append(f"- Catatan: {data['catatan']}")
    return "\n".join(lines)
