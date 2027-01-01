"""Fast-path deterministik untuk pertanyaan performa kandang (harian / semalam / kemarin / semua kandang).

Tujuan:
- Menjawab pertanyaan sederhana seperti:
  - "cek performa setiap kandang semalam"
  - "cek performa semua kandang kemarin"
  - "performa kandang hari ini"
  - "rekap performa kandang 4 semalam"
  langsung dari database dalam < 1 detik, 0 token LLM, tanpa risiko timeout atau fallback kosong.
- Tetap transparan jika data belum diinput (tidak menganggap data kosong = 0).
- Tidak membocorkan nama tabel/kolom internal database ke pengguna.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select as sa_select
from sqlmodel import Session

from app.model.farm.ayam import Ayam
from app.model.farm.ayamklr import Ayamklr
from app.model.farm.ayammini import Ayammini
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.perubahandataayam import PerubahanDataAyam
from app.model.farm.telurpro import Telurpro
from app.services.farm import produksi_standar as ps
from app.services.farm.farm_query_engine import _period_from_question, _to_date

WIB = timezone(timedelta(hours=7))


def today_wib() -> date:
    return datetime.now(WIB).date()


# Pertanyaan yang membutuhkan penalaran LLM atau handler khusus lain
_BLOCK_INTENT = re.compile(
    r"\b("
    r"kenapa|mengapa|penyebab|alasan|faktor|hipotesis|dugaan|solusi|"
    r"saran|rekomendasi|harus\s*apa|tindakan\s*apa|cara\s*mengatasi|"
    r"prediksi|forecast|proyeksi|estimasi\s*ke\s*depan|"
    r"vaksin\w*|obat\w*|vitamin\w*|penyakit|diagnosis|"
    r"harga|biaya|omzet|rugi|untung|laba|pendapatan|stok|gudang|afkir|"
    r"mini|kcl|kecil|anak\s*ayam|bibit|doc|"
    r"jenis\s*pakan|rincian\s*pakan|detail\s*pakan|a26|l14|"
    r"grafik|chart|tren|trend|naik\s*turun|vs|versus|"
    r"dibanding\s*(?:kemarin|semalam|minggu|bulan|hari)|"
    r"ingat|catat|salah|keliru|koreksi|seharusnya|maksud(?:ku| saya| aku)|hapus|pelajaran|"
    r"dari\s*mana|yang\s*tadi|jawaban\s*tadi|"
    r"total\s*(?:butir|telur|telor|tlr)\s*(?:sejak|dari\s*awal|sepanjang\s*masa)"
    r")\b",
    re.I,
)

# Kata kunci bahwa pengguna menanyakan performa / ringkasan / laporan kandang
_PERF_WORD = re.compile(
    r"\b("
    r"performa\w*|perfoma\w*|peforma\w*|preforma\w*|performan\w*|"
    r"kinerja|kondisi|status|laporan|lapor|ringkas\w*|rekap\w*|"
    r"evaluasi|hasil|perkembangan|keadaan|update|rangkum\w*"
    r")\b",
    re.I,
)

# Kata kunci sebutan semua kandang
_ALL_HOUSE_WORD = re.compile(
    r"\b("
    r"semua\s*(?:kandang|kandng|kndg|kdg|kd)|"
    r"seluruh\s*(?:kandang|kandng|kndg|kdg|kd)|"
    r"setiap\s*(?:kandang|kandng|kndg|kdg|kd)|"
    r"tiap\s*(?:kandang|kandng|kndg|kdg|kd)|"
    r"per\s*(?:kandang|kandng|kndg|kdg|kd)|"
    r"masing[\s-]*masing\s*(?:kandang|kdg)|"
    r"all\s*(?:kandang|kdg|house)"
    r")\b",
    re.I,
)

_HOUSE_PATTERNS = (
    re.compile(r"\b(?:kandang|kandng|kndg|kdg|kd|knd|house)\s*[-:#]?\s*([0-9]{1,3}[a-z]?)\b", re.I),
    re.compile(r"\b(?:k)\s*[-:#]?\s*([0-9]{1,3}[a-z]?)\b", re.I),
)

_GENERIC_HOUSE = re.compile(r"\b(?:kandang|kandng|kndg|kdg|kd|knd|house|farm|peternakan)\b", re.I)

_DATE_HINT = re.compile(
    r"\b("
    r"semalam|smlm|tadi\s*mal[ae]m|td\s*mlm|"
    r"kemarin|kemaren|kmrn|kmarin|kmren|"
    r"lusa|hari\s*ini|hr\s*ini|skrg|sekarang|today|"
    r"h\s*-\s*\d+|"
    r"\d+\s*hari\s*(?:yang\s*)?lalu|\d+\s*hari\s*terakhir|"
    r"minggu\s*(?:ini|lalu)|bulan\s*(?:ini|lalu)"
    r")\b"
    r"|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{4}"
    r"|\d{1,2}\s*(?:jan|feb|mar|apr|mei|jun|jul|agu|ags|sep|okt|nov|des)[a-z]*",
    re.I,
)


def _rapi_kandang(v: Any) -> str:
    return "".join(c for c in str(v or "").lower().replace("kandang", "").replace("kdg", "") if c.isalnum())


def _fmt_int(n: float | int) -> str:
    return f"{int(round(n)):,}".replace(",", ".")


def _fmt_pct(n: float) -> str:
    return f"{n:.1f}".replace(".", ",") + "%"


def parse_performa_kandang(question: str, today: date | None = None) -> dict[str, Any] | None:
    """Kembalikan {"kandang": str|None, "dari": str, "sampai": str} jika cocok fast-path, else None."""
    q = (question or "").strip()
    if not q or len(q) > 220:
        return None
    if _BLOCK_INTENT.search(q):
        return None
    if not _PERF_WORD.search(q):
        return None

    # Harus menyebut kandang / semua kandang / atau konteks farm dengan petunjuk tanggal
    has_all = bool(_ALL_HOUSE_WORD.search(q))
    has_house_word = bool(_GENERIC_HOUSE.search(q))
    has_date = bool(_DATE_HINT.search(q))
    if not (has_all or has_house_word or has_date):
        return None

    # Ekstrak nama kandang jika hanya 1 kandang spesifik yang diminta
    found: list[str] = []
    if not has_all:
        for pat in _HOUSE_PATTERNS:
            for m in pat.finditer(q):
                val = m.group(1).strip().lower()
                if val and val not in found:
                    found.append(val)
            if found:
                break
    # Jika disebut multi-kandang eksplisit ("kdg 4 dan 5"), biarkan LLM yang menangani
    if not has_all and len(found) > 1:
        return None
    if not has_all and re.search(
        r"\b(?:kandang|kdg|kd)\s*[0-9]{1,3}[a-z]?\s*(?:,|dan|&|\+|sama|dengan|s/d|-)\s*[0-9]{1,3}[a-z]?\b",
        q, re.I,
    ):
        return None

    ref = today or today_wib()
    periode = _period_from_question(q, ref)
    if periode is None:
        # Jika tidak ada tanggal disebut (mis. "cek performa semua kandang"), gunakan hari ini (WIB)
        dari_d, sampai_d = ref, ref
    else:
        dari_d, sampai_d = periode

    return {
        "kandang": found[0].upper() if len(found) == 1 else None,
        "dari": dari_d.isoformat(),
        "sampai": sampai_d.isoformat(),
    }


def hitung_performa_kandang(
    session: Session,
    dari: date,
    sampai: date,
    kandang: str | None = None,
) -> dict[str, Any]:
    """Hitung ringkasan performa setiap kandang (atau 1 kandang) untuk periode [dari, sampai]."""
    if dari > sampai:
        dari, sampai = sampai, dari

    std = ps.load_standard(session)
    ayam_all = sorted(
        (a for a in session.execute(sa_select(Ayam.__table__)).all() if str(a.Kandang or "").strip()),
        key=lambda a: (a.Indexing is None, a.Indexing, a.ID),
    )
    if kandang:
        target = _rapi_kandang(kandang)
        ayam_all = [a for a in ayam_all if _rapi_kandang(a.Kandang) == target]
        if not ayam_all:
            return {
                "status": "not_found",
                "kandang": kandang,
                "dari": dari.isoformat(),
                "sampai": sampai.isoformat(),
                "message": f"Kandang {kandang} tidak ditemukan di database.",
            }

    ids = [a.ID for a in ayam_all]
    mini = {m.ID: m for m in session.execute(sa_select(Ayammini.__table__)).all()}
    batch = {b.ID: b for b in session.execute(sa_select(Mskanakayam.__table__)).all()}

    # Populasi terbaru <= sampai
    ubah: dict[int, tuple[date, int]] = {}
    for r in session.execute(
        sa_select(PerubahanDataAyam.__table__).where(
            PerubahanDataAyam.ID.in_(ids),
            PerubahanDataAyam.Tgl < (sampai + timedelta(days=1)),
        )
    ).all():
        d = _to_date(r.Tgl)
        if d and d <= sampai and r.JmlhSkrg is not None:
            if r.ID not in ubah or d > ubah[r.ID][0]:
                ubah[r.ID] = (d, int(r.JmlhSkrg))

    # Kematian / sakit / jual dalam periode + setelah perubahan populasi terakhir
    awal_klr = min((d for d, _ in ubah.values()), default=dari)
    if awal_klr > dari:
        awal_klr = dari

    mati_periode: dict[int, int] = defaultdict(int)
    sakit_periode: dict[int, int] = defaultdict(int)
    jual_periode: dict[int, int] = defaultdict(int)
    keluar_sejak_ubah: dict[int, int] = defaultdict(int)

    for r in session.execute(
        sa_select(Ayamklr.__table__).where(
            Ayamklr.ID.in_(ids),
            Ayamklr.Tgl >= awal_klr,
            Ayamklr.Tgl < (sampai + timedelta(days=1)),
        )
    ).all():
        d = _to_date(r.Tgl)
        if not d or d > sampai:
            continue
        m_val = int(r.mati or 0)
        s_val = int(r.sakit or 0)
        j_val = int(r.jual or 0)
        if d >= dari:
            mati_periode[r.ID] += m_val
            sakit_periode[r.ID] += s_val
            jual_periode[r.ID] += j_val
        if r.ID in ubah and d > ubah[r.ID][0]:
            keluar_sejak_ubah[r.ID] += m_val + s_val + j_val

    # Produksi telur dalam periode [dari, sampai]
    telur_butir: dict[int, int] = defaultdict(int)
    telur_persen_list: dict[int, list[float]] = defaultdict(list)
    telur_hari: dict[int, set[date]] = defaultdict(set)
    for r in session.execute(
        sa_select(Telurpro.__table__).where(
            Telurpro.ID.in_(ids),
            Telurpro.Tgl >= dari,
            Telurpro.Tgl < (sampai + timedelta(days=1)),
        )
    ).all():
        d = _to_date(r.Tgl)
        if not d or d < dari or d > sampai:
            continue
        if r.Jmlh is not None:
            telur_butir[r.ID] += int(r.Jmlh)
            telur_hari[r.ID].add(d)
        if r.Persen is not None and float(r.Persen) > 0:
            p_val = float(r.Persen)
            telur_persen_list[r.ID].append(p_val * 100.0 if p_val <= 1.5 else p_val)

    jumlah_hari = max(1, (sampai - dari).days + 1)
    baris: list[dict[str, Any]] = []
    for a in ayam_all:
        m = mini.get(a.ID_Mini)
        b = batch.get(m.ID_kcl) if m else None
        masuk = _to_date(b.TglMsk) if b else None
        umur_hari = (sampai - masuk).days if masuk else None
        if umur_hari is not None and umur_hari < 0:
            continue

        if a.ID in ubah:
            pop = max(0, ubah[a.ID][1] - keluar_sejak_ubah[a.ID])
        elif m and m.Jmlh:
            pop = int(m.Jmlh)
        else:
            pop = None

        if pop == 0 and a.ID not in telur_hari and mati_periode[a.ID] == 0:
            continue

        ada_telur = a.ID in telur_hari
        butir = telur_butir[a.ID] if ada_telur else None
        hd_persen = None
        if telur_persen_list[a.ID]:
            hd_persen = sum(telur_persen_list[a.ID]) / len(telur_persen_list[a.ID])
        elif ada_telur and pop and pop > 0:
            hd_persen = (butir * 100.0) / (pop * len(telur_hari[a.ID]))

        std_persen = None
        if std and umur_hari is not None:
            s_info = ps.standard_for_age(std, umur_hari)
            std_persen = s_info.get("persen")

        selisih_std = None
        if hd_persen is not None and std_persen is not None and std_persen > 0:
            selisih_std = hd_persen - std_persen

        mati = mati_periode[a.ID]
        sakit = sakit_periode[a.ID]
        jual = jual_periode[a.ID]

        if not ada_telur:
            status = "belum_input"
        elif selisih_std is not None and selisih_std < -10:
            status = "merah"
        elif selisih_std is not None and selisih_std < -5:
            status = "kuning"
        elif pop and pop > 0 and (mati * 100.0 / pop) >= 0.3:
            status = "kuning"
        else:
            status = "hijau"

        baris.append({
            "kandang": str(a.Kandang).strip(),
            "umur_hari": umur_hari,
            "umur_minggu": (umur_hari // 7) if umur_hari is not None else None,
            "populasi": pop,
            "butir": butir,
            "hari_input": len(telur_hari[a.ID]),
            "hd_persen": hd_persen,
            "std_persen": std_persen,
            "selisih_std": selisih_std,
            "mati": mati,
            "sakit": sakit,
            "jual": jual,
            "status": status,
        })

    return {
        "status": "ok",
        "dari": dari.isoformat(),
        "sampai": sampai.isoformat(),
        "jumlah_hari": jumlah_hari,
        "kandang_filter": kandang,
        "baris": baris,
    }


def format_performa_jawaban(data: dict[str, Any]) -> str:
    """Format jawaban performa kandang yang ringkas, rapi untuk HP, tanpa nama tabel internal."""
    if data.get("status") != "ok":
        return str(data.get("message") or "Data performa kandang tidak tersedia.")

    baris = data.get("baris") or []
    dari = data["dari"]
    sampai = data["sampai"]
    label_tgl = dari if dari == sampai else f"{dari} s.d. {sampai}"

    if not baris:
        return f"Belum ada catatan performa kandang aktif pada tanggal **{label_tgl}**."

    terisi = [b for b in baris if b["butir"] is not None]
    belum = [b for b in baris if b["butir"] is None]
    total_butir = sum(b["butir"] for b in terisi)
    total_pop = sum(b["populasi"] for b in baris if b["populasi"])
    total_mati = sum(b["mati"] for b in baris)
    rata_hd = (
        sum(b["hd_persen"] for b in terisi if b["hd_persen"] is not None)
        / max(1, sum(1 for b in terisi if b["hd_persen"] is not None))
        if any(b["hd_persen"] is not None for b in terisi)
        else None
    )

    papan = total_butir // 30
    ikat = total_butir // 300
    judul_kdg = f"Kandang {data['kandang_filter']}" if data.get("kandang_filter") else "Semua Kandang"

    lines = [
        f"**Performa {judul_kdg} — {label_tgl}**",
    ]
    if terisi:
        ringkas = (
            f"- Total produksi: **{_fmt_int(total_butir)} butir** "
            f"({_fmt_int(ikat)} ikat / {_fmt_int(papan)} papan)"
        )
        if rata_hd is not None:
            ringkas += f" · Rata-rata HD: **{_fmt_pct(rata_hd)}**"
        lines.append(ringkas)
    else:
        lines.append(f"- Produksi telur tanggal **{label_tgl}** belum ada yang diinput.")

    lines.append(
        f"- Total populasi: **{_fmt_int(total_pop)} ekor** · Kematian tercatat: **{_fmt_int(total_mati)} ekor**"
    )

    perlu_cek = [b for b in baris if b["status"] in ("merah", "kuning")]
    if perlu_cek:
        daftar_cek = ", ".join(b["kandang"] for b in perlu_cek)
        lines.append(f"- Perlu perhatian ({len(perlu_cek)} kandang): **{daftar_cek}**")
    elif terisi:
        lines.append(f"- Semua {len(terisi)} kandang yang sudah input berada dalam batas aman.")

    lines.append("")
    lines.append("| Kandang | Umur | Ekor | Telur | HD% | Std% | Mati | Status |")
    lines.append("|---|---|---|---|---|---|---|---|")

    ikon_map = {
        "hijau": "🟢 Aman",
        "kuning": "🟡 Waspada",
        "merah": "🔴 Cek",
        "belum_input": "⚪ Belum input",
    }
    for b in baris:
        umur_str = f"{b['umur_minggu']} mg" if b["umur_minggu"] is not None else "-"
        pop_str = _fmt_int(b["populasi"]) if b["populasi"] is not None else "-"
        telur_str = _fmt_int(b["butir"]) if b["butir"] is not None else "-"
        hd_str = _fmt_pct(b["hd_persen"]) if b["hd_persen"] is not None else "-"
        std_str = _fmt_pct(b["std_persen"]) if b["std_persen"] is not None else "-"
        mati_str = _fmt_int(b["mati"]) if b["mati"] else "0"
        lines.append(
            f"| {b['kandang']} | {umur_str} | {pop_str} | {telur_str} | {hd_str} | {std_str} | {mati_str} | {ikon_map[b['status']]} |"
        )

    if belum:
        nama_belum = ", ".join(b["kandang"] for b in belum)
        lines.append("")
        lines.append(
            f"- Catatan: {len(belum)} kandang belum memiliki input produksi pada {label_tgl} ({nama_belum}); "
            "data kosong tidak dihitung sebagai nol."
        )
    return "\n".join(lines)
