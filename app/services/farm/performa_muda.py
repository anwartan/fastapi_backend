"""Analisa performa ayam mini / kecil langsung dari database (tanpa model, cepat)."""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select as sa_select
from sqlmodel import Session

from app.model.farm.ayammini import Ayammini
from app.model.farm.mskanakayam import Mskanakayam
from app.services.farm.pakan_dewasa import selisih_persen
from app.services.farm.pakan_muda import NAMA, _angka_id, _flag, _kelompok, _sumber, hitung

logger = logging.getLogger("farm_ai.performa_muda")

_SALAH_KETIK = (
    (r"\b(?:di)?(?:kandnag|kandagn|kandag|kandng|kndang|kdang|kndg|kdg)\b", "kandang"),
    (r"\b(?:analksi|analisi|anlisa|anlisis|analsia|anaisa|analiss|analisia)\b", "analisa"),
    (r"\b(?:perfoma|performan|peforma|preforma)\b", "performa"),
)
_MINTA = re.compile(r"performa|analis|evaluasi|kondisi|perkembangan|\bcek\b|laporan|ringkas")
# Pertanyaan sebab/saran tetap dijawab model, dengan angka dari sini.
_PERLU_MODEL = re.compile(r"kenapa|mengapa|penyebab|saran|bagaimana cara|vaksin|obat|telur|harga|^\s*(?:ingat|catat)")

# Ambang kematian per 7 hari (% populasi). Sesuaikan dengan standar farm.
MATI_WASPADA = 0.2
MATI_BAHAYA = 0.5


def rapikan_pertanyaan(teks: str) -> str:
    for pola, ganti in _SALAH_KETIK:
        teks = re.sub(pola, ganti, teks, flags=re.I)
    return teks


def data_performa(session: Session, kelompok: str, pertanyaan: str, today: date | None = None) -> dict[str, Any]:
    today = today or date.today()
    # Hanya penanda kelompok/kelas/kandang, supaya kata lain tidak mengubah periode atau jenis pakan.
    pilih = re.search(r"\bmini\s+([a-z]|\d{1,2}[a-z]?)\b", pertanyaan.lower())
    kandang = re.search(r"kandang\s+(\d+[a-z]?)\b", pertanyaan.lower())
    dasar = f"mini {pilih.group(1)}" if pilih and kelompok == "mini" else kelompok
    if kandang:
        dasar += f" kandang {kandang.group(1)}"

    semua = hitung(session, kelompok, dasar + " riwayat", today, (date.min, today))
    if semua["mini_tidak_dikenal"]:
        return {"tidak_dikenal": semua["mini_tidak_dikenal"], "baris": []}

    induk = Ayammini if kelompok == "mini" else Mskanakayam
    kolom_pos = "PosAyamMini" if kelompok == "mini" else "PosAyamKcl"
    info = {x.ID: x for x in session.execute(sa_select(induk.__table__)).all()}
    aktif = {i for i, x in info.items() if _flag(getattr(x, kolom_pos))}
    baris = [r for r in semua["baris"] if r["id"] in aktif]
    ada_aktif = bool(baris)
    if not ada_aktif:  # tidak ada yang aktif: tampilkan data terakhir, bukan menolak
        baris = sorted(semua["baris"], key=lambda r: r["tanggal"][-10:], reverse=True)[:5]

    cache: dict[tuple[date, date], dict[int, dict]] = {}

    def jendela(dari: date, sampai: date) -> dict[int, dict]:
        if (dari, sampai) not in cache:
            hasil = hitung(session, kelompok, dasar + " riwayat", today, (dari, sampai))
            cache[(dari, sampai)] = {r["id"]: r for r in hasil["baris"]}
        return cache[(dari, sampai)]

    hasil = []
    for r in baris:
        akhir = date.fromisoformat(r["tanggal"][-10:])
        ini = jendela(akhir - timedelta(days=6), akhir).get(r["id"], {})
        lalu = jendela(akhir - timedelta(days=13), akhir - timedelta(days=7)).get(r["id"], {})
        x = info.get(r["id"])
        awal = 0.0
        if x is not None:
            awal = float(x.Jmlh or 0) + (float(x.Bonus or 0) if kelompok == "kecil" else 0)
        populasi = int(awal - r["mati"] - r["jual"]) if awal else None
        mati7 = ini.get("mati", 0)
        persen_mati = round(mati7 * 100 / (populasi + mati7), 2) if populasi and populasi + mati7 > 0 else None
        fi, fi_lalu, std = ini.get("gram_per_ekor_per_hari"), lalu.get("gram_per_ekor_per_hari"), ini.get("standar_gram")
        selisih = selisih_persen(fi, *std) if fi and std else None

        masalah, tindakan, tingkat = [], [], 0
        if persen_mati is not None and persen_mati > MATI_WASPADA:
            tingkat = 2 if persen_mati > MATI_BAHAYA else 1
            masalah.append(f"kematian {persen_mati:g}% dalam 7 hari")
            tindakan.append("periksa ayam sakit, ventilasi, dan air minum")
        if selisih is not None and selisih < 0:
            tingkat = max(tingkat, 2 if selisih < -5 else 1)
            masalah.append(f"pakan {abs(selisih):g}% di bawah standar")
            tindakan.append("cek jatah pakan, sisa di tempat pakan, dan nafsu makan")
        elif selisih is not None and selisih > 5:
            tingkat = max(tingkat, 1)
            masalah.append(f"pakan {selisih:g}% di atas standar")
            tindakan.append("cek takaran dan pakan tumpah")
        if populasi is not None and populasi < 0:
            tingkat = max(tingkat, 1)
            masalah.append("mati + jual melebihi jumlah masuk")
            tindakan.append("periksa input jumlah")

        hasil.append({
            "id": r["id"], "kandang": r["kandang"] or "belum masuk kandang", "kelas": r["kelas"],
            "jenis_pakan": r["jenis_pakan"], "umur_hari": r["umur_hari"], "data_sampai": akhir.isoformat(),
            "populasi": populasi, "mati_7_hari": mati7, "mati_7_hari_sebelumnya": lalu.get("mati", 0),
            "persen_mati_7_hari": persen_mati, "pakan_kg_7_hari": ini.get("total_kg", 0),
            "gram_per_ekor": fi, "gram_per_ekor_sebelumnya": fi_lalu, "standar_gram": std,
            "tingkat": tingkat, "masalah": masalah, "tindakan": tindakan,
        })
    hasil.sort(key=lambda h: (-h["tingkat"], str(h["kandang"]), h["id"]))
    tercatat = {r["id"] for r in semua["baris"]}
    tanpa_input = sorted(aktif - tercatat) if not (pilih or kandang) else []
    return {"ada_aktif": ada_aktif, "baris": hasil, "tanpa_input": tanpa_input, "sumber": semua["sumber"]}


def _format(kelompok: str, data: dict[str, Any], today: date) -> str:
    nama = NAMA.get(kelompok, "Ayam " + kelompok)
    if data.get("tidak_dikenal"):
        minta, ada = data["tidak_dikenal"]
        return (f"Tidak ada **{nama} {minta}** di data. Yang tercatat: {', '.join(ada[:30]) or '(kosong)'}. "
                "Mana yang Anda maksud?")
    baris = data["baris"]
    if not baris:
        return f"Tabel input {nama.lower()} belum berisi data pakan sama sekali. Mohon cek input hariannya."
    bermasalah = [b for b in baris if b["tingkat"]]
    total = sum(b["populasi"] for b in baris if b["populasi"] and b["populasi"] > 0)
    judul = f"## 🐥 Performa {nama}"
    if not data["ada_aktif"]:
        ringkasan = "Tidak ada yang berstatus aktif, jadi ini data terakhir yang tercatat."
    elif bermasalah:
        ringkasan = f"**{len(bermasalah)} dari {len(baris)} kelompok perlu perhatian.** Populasi {_angka_id(total)} ekor."
    else:
        ringkasan = f"**Semua {len(baris)} kelompok aman.** Populasi {_angka_id(total)} ekor."
    isi = [judul, ringkasan]
    for b in baris[:20]:
        ikon = ("🟢", "🟡", "🔴")[b["tingkat"]]
        isi += ["", f"### {ikon} {b['kandang']} · ID {b['id']}",
                f"Kelas {b['kelas'] or '-'} · umur {b['umur_hari'] if b['umur_hari'] is not None else '-'} hari · pakan {b['jenis_pakan'] or '-'}"]
        if b["populasi"] is not None:
            isi.append(f"- Populasi: **{_angka_id(b['populasi'])} ekor**")
        isi.append(f"- Mati 7 hari: **{b['mati_7_hari']}** (sebelumnya {b['mati_7_hari_sebelumnya']})")
        if b["gram_per_ekor"]:
            teks = f"- Pakan: **{_angka_id(b['gram_per_ekor'])} g/ekor/hari**"
            if b["standar_gram"]:
                teks += f", standar {'–'.join(f'{v:g}' for v in b['standar_gram'])} g"
            if b["gram_per_ekor_sebelumnya"]:
                naik = b["gram_per_ekor"] - b["gram_per_ekor_sebelumnya"]
                teks += f", {'naik' if naik >= 0 else 'turun'} {_angka_id(abs(naik))} g"
            isi.append(teks)
        else:
            isi.append(f"- Pakan 7 hari: {_angka_id(b['pakan_kg_7_hari'])} kg")
        if b["masalah"]:
            isi.append(f"- Masalah: {'; '.join(b['masalah'])}")
            isi.append(f"- **Tindakan:** {'; '.join(b['tindakan'])}")
        if date.fromisoformat(b["data_sampai"]) < today - timedelta(days=1):
            isi.append(f"- ⚠️ Input terakhir {b['data_sampai']}")
    if data["tanpa_input"]:
        isi += ["", "Aktif tetapi belum ada input harian: ID " + ", ".join(map(str, data["tanpa_input"]))]
    isi += ["", f"_Sumber: {data['sumber']}. Dibandingkan 7 hari terakhir dengan 7 hari sebelumnya._"]
    return "\n".join(isi)


def jawab_performa_muda(session: Session, pertanyaan: str, today: date | None = None) -> str | None:
    q = pertanyaan.lower()
    if not _MINTA.search(q) or _PERLU_MODEL.search(q):
        return None
    kelompok = [k for k in _kelompok(q, _sumber(session)) if k in ("mini", "kecil")]
    if not kelompok:
        return None
    today = today or date.today()
    try:
        return "\n\n".join(_format(k, data_performa(session, k, q, today), today) for k in kelompok)
    except LookupError as exc:
        session.rollback()
        return str(exc)
    except Exception as exc:
        session.rollback()
        logger.exception("Gagal menganalisa performa ayam muda")
        return f"Gagal membaca data: {type(exc).__name__}: {str(exc)[:300]}"
