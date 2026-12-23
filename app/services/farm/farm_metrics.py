"""Hitungan pasti pakan (feed intake) dan vaksin/obat, dari SEMUA baris database.

Dua mode:
1. hitung_pakan_vaksin       -> per periode kalender (mis. 14 hari terakhir).
2. hitung_pakan_vaksin_umur  -> pada UMUR tertentu (mis. "umur 30 minggu"), tiap kandang
                                dihitung pada jendela umurnya sendiri, tanpa batas kalender.

Rumus feed intake (FI), sesuai perhitungan manual peternak:
    FI (gram/ekor/hari) = pakan hari itu (kg, Ayammkn.Jmlh + Jmlh1) x 1000 / populasi hari itu
    populasi hari itu   = PerubahanDataAyam.JmlhSkrg terbaru pada/sebelum tanggal pakan
                          - (mati + sakit + jual, Ayamklr) yang tercatat setelah tanggal perubahan
                            sampai SEHARI SEBELUM tanggal pakan
    FI jendela          = total gram pakan / total ekor-hari (rata-rata tertimbang)
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlmodel import Session, select

from app.model.farm.ayam import Ayam
from app.model.farm.ayamklr import Ayamklr
from app.model.farm.ayammini import Ayammini
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.perubahandataayam import PerubahanDataAyam
from app.model.farm.standart import Standart
from app.model.farm.telurpro import Telurpro
from app.services.farm.pakan_dewasa import baca_pakan_dewasa, diagnosa_pakan, rentang_standar, selisih_persen
from app.services.farm.farm_query_engine import (
    _asks_current_state,
    _period_from_question,
    _requested_age_days,
    _sql_date_at_or_before,
    _sql_date_filter,
    _to_date,
)

# Ayam keluar (mati/sakit/jual) pada tanggal pakan itu sendiri tidak mengurangi populasi
# yang makan hari itu; hanya keluaran sampai sehari sebelumnya. Ubah ke True bila ingin ikut.
KELUARAN_HARI_PAKAN_IKUT = False

LEBAR_JENDELA_UMUR = 7  # "umur 30 minggu" = hari ke-210 s.d. ke-216 sejak TglMsk

_KATA_PAKAN = ("pakan", "makan", "feed", "intake", "konsumsi", "ayammkn", "fcr", "gram per ekor", "gram/ekor")
_KATA_VAKSIN = ("vaksin", "obat", "vitamin", "antibiotik", "suntik")
_KATA_TELUR = ("telur", "produksi", "persen", "hdp", "butir", "papan", "ikat", "henday")
_KATA_SEMUA_KANDANG = (
    "banding", "semua", "seluruh", "antar kandang", "kandang lain", "tiap kandang",
    "setiap kandang", "per kandang", "masing-masing", "masing masing", "tiap-tiap",
)


def _num(value: Any) -> float:
    try:
        return float(str(value or 0).strip().replace(",", "."))
    except (TypeError, ValueError):
        return 0.0


def _id_key(value: Any) -> str | None:
    """Normalisasi ID lintas tipe DB (INT, DECIMAL, dan VARCHAR) tanpa mengubah relasi."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    # ID numerik seperti 30, '30', dan '30.0' harus cocok; ID alfanumerik tetap utuh.
    try:
        number = float(raw.replace(",", "."))
        if number.is_integer():
            return str(int(number))
    except (TypeError, ValueError):
        pass
    return raw.casefold()


def _rows(session: Session, model: Any, *where: Any) -> list[Any]:
    return list(session.execute(select(model.__table__).where(*where)).all())


def _ada_kata(q: str, kata: tuple[str, ...]) -> bool:
    return any(k in q for k in kata)


def _minta_pakan(q: str) -> bool:
    return _ada_kata(q, _KATA_PAKAN) or bool(re.search(r"\bfi\b", q))


# ------------------------------------------------------------------ dasar data
class _Dasar:
    """Data referensi yang dipakai kedua mode: kandang, tanggal masuk, populasi, standar."""

    def __init__(self, session: Session, end: date):
        ayam = _rows(session, Ayam)
        self.ayam = [r for r in ayam if r.Kandang and str(r.Kandang).strip()]
        # Semua kunci relasi dinormalisasi. MariaDB dapat mengembalikan satu sisi
        # relasi sebagai INT dan sisi lain sebagai VARCHAR; perbandingan Python
        # langsung (30 != "30") sebelumnya membuat sebagian kandang hilang.
        self.house = {_id_key(r.ID): str(r.Kandang).strip() for r in self.ayam if _id_key(r.ID)}
        self.mini = {_id_key(r.ID): r for r in _rows(session, Ayammini) if _id_key(r.ID)}
        self.batch = {_id_key(r.ID): r for r in _rows(session, Mskanakayam) if _id_key(r.ID)}

        # Relasi sesuai model Farm: Ayam.ID_Mini -> Ayammini.ID -> Ayammini.ID_kcl
        # -> Mskanakayam.ID. Tidak memakai Indexing sebagai foreign key.
        self.masuk: dict[str, date] = {}
        for r in self.ayam:
            ayam_id = _id_key(r.ID)
            m = self.mini.get(_id_key(r.ID_Mini))
            b = self.batch.get(_id_key(m.ID_kcl)) if m else None
            tgl = _to_date(b.TglMsk) if b else None
            if ayam_id and tgl:
                self.masuk[ayam_id] = tgl

        # Populasi historis per Ayam.ID. ID dari PerubahanDataAyam dan Ayamklr
        # juga dinormalisasi agar tidak gagal hanya karena tipe kolom berbeda.
        self.ubah: dict[str, list[tuple[date, float]]] = defaultdict(list)
        for r in _rows(session, PerubahanDataAyam, _sql_date_at_or_before(PerubahanDataAyam.Tgl, end)):
            tgl = _to_date(r.Tgl)
            rid = _id_key(r.ID)
            if rid in self.house and tgl:
                self.ubah[rid].append((tgl, _num(r.JmlhSkrg)))
        for catatan in self.ubah.values():
            catatan.sort()
        self.keluar: dict[str, list[tuple[date, float]]] = defaultdict(list)
        for r in _rows(session, Ayamklr, _sql_date_at_or_before(Ayamklr.Tgl, end)):
            tgl = _to_date(r.Tgl)
            rid = _id_key(r.ID)
            if rid and tgl:
                self.keluar[rid].append((tgl, _num(r.mati) + _num(r.sakit) + _num(r.jual)))

        self.standar = [s for s in _rows(session, Standart) if s.Day1 is not None]
        self.perkiraan: set[tuple[Any, date]] = set()

    def tanggal_masuk_kandang(self, nama: str) -> date | None:
        tgl = [self.masuk[i] for i, h in self.house.items() if h == nama and i in self.masuk]
        return min(tgl) if tgl else None

    def populasi_id(self, ayam_id: Any, hari: date) -> float | None:
        """Ekor pada tanggal `hari` untuk satu Ayam.ID; None bila belum ada catatan populasi."""
        key = _id_key(ayam_id)
        sebelum = [c for c in self.ubah.get(key, []) if c[0] <= hari]
        if not sebelum:
            # Belum ada catatan sebelum tanggal ini: hitung mundur dari catatan sesudahnya.
            sesudah = next((c for c in self.ubah.get(key, []) if c[0] > hari and c[1] > 0), None)
            if not sesudah:
                return None
            self.perkiraan.add((key, hari))
            return sesudah[1] + sum(v for d, v in self.keluar.get(key, []) if hari <= d <= sesudah[0])
        tgl, jumlah = sebelum[-1]
        batas = hari if KELUARAN_HARI_PAKAN_IKUT else hari - timedelta(days=1)
        keluar = sum(v for d, v in self.keluar.get(key, []) if tgl < d <= batas)
        return max(0.0, jumlah - keluar)

    def standar_rentang(self, umur: int | None) -> tuple[float, float] | None:
        if umur is None:
            return None
        for s in self.standar:
            if s.Day1 <= umur <= (s.Day2 if s.Day2 is not None else s.Day1):
                return rentang_standar(s.Makan1, s.Makan2)
        return None

    def populasi_kandang(self, nama: str, hari: date) -> float:
        total = 0.0
        for rid, h in self.house.items():
            if h == nama:
                total += self.populasi_id(rid, hari) or 0.0
        return total

    def standar_gram(self, umur: int | None) -> float | None:
        if umur is None:
            return None
        for s in self.standar:
            if s.Day1 <= umur <= (s.Day2 if s.Day2 is not None else s.Day1):
                return (_num(s.Makan1) + _num(s.Makan2)) or None
        return None

    # ----- vaksin / obat: satu catatan -> satu kandang, hanya bila pasti
    def kandang_catatan_vaksin(self, r: Any) -> tuple[str | None, date | None]:
        """(nama kandang atau None bila ambigu/tidak terpetakan, tanggal masuk bibit catatan itu)."""
        # 1) ID_Bsr menunjuk langsung satu Ayam.ID: paling pasti, mengalahkan jalur lain.
        id_besar = _id_key(r.ID_Bsr)
        if id_besar in self.house:
            return self.house[id_besar], self.masuk.get(id_besar)
        # 2) jalur anak ayam (ID_Mini / ID_Kcl): hanya bila ujungnya satu kandang.
        kena: set[str] = set()
        for a in self.ayam:
            m = self.mini.get(_id_key(a.ID_Mini))
            if m and ((_id_key(r.ID_Mini) and _id_key(m.ID) == _id_key(r.ID_Mini))
                      or (_id_key(r.ID_Kcl) and _id_key(m.ID_kcl) == _id_key(r.ID_Kcl))):
                kena.add(self.house[_id_key(a.ID)])
        masuk = None
        mini_key = _id_key(r.ID_Mini)
        batch_key = _id_key(r.ID_Kcl)
        if mini_key and mini_key in self.mini:
            b = self.batch.get(_id_key(self.mini[mini_key].ID_kcl))
            masuk = _to_date(b.TglMsk) if b else None
        if masuk is None and batch_key and batch_key in self.batch:
            masuk = _to_date(self.batch[batch_key].TglMsk)
        return (next(iter(kena)) if len(kena) == 1 else None), masuk


def _catatan_vaksin(r: Any, tgl: date, umur: int | None) -> dict[str, Any]:
    return {
        "tanggal": tgl.isoformat(), "umur_hari": umur,
        "umur_minggu": round(umur / 7, 1) if umur is not None else None,
        "vaksin": r.Vaksin, "cara_vaksin": r.PerVaksin, "obat": r.Obat, "cara_obat": r.PerObat,
        "keterangan": r.KetUmum,
        "biaya_vaksin": int(_num(r.BiayaVaksin)), "biaya_obat": int(_num(r.BiayaObat)),
    }


def _ada(teks: Any) -> bool:
    return bool(str(teks or "").strip())


# ------------------------------------------------------------ mode 1: periode
def hitung_pakan_vaksin(session: Session, start: date, end: date, kandang: str | None = None) -> dict[str, Any]:
    d = _Dasar(session, end)
    wanted = str(kandang or "").strip().casefold()
    pilih = lambda h: not wanted or h.casefold() == wanted

    pakan: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    for r in baca_pakan_dewasa(session, start, end):
        rid, tgl = _id_key(r.ID), r.Tgl
        if rid in d.house and tgl and pilih(d.house[rid]):
            pakan[d.house[rid]][tgl] += _num(r.Jmlh) + _num(r.Jmlh1)

    telur: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    for r in _rows(session, Telurpro, _sql_date_filter(Telurpro.Tgl, start, end)):
        if _id_key(r.ID) in d.house and _to_date(r.Tgl):
            telur[d.house[_id_key(r.ID)]][_to_date(r.Tgl)] += _num(r.Jmlh)

    per_kandang = []
    for nama, harian in sorted(pakan.items()):
        rincian, gram, ekor_hari = [], 0.0, 0.0
        for hari, kg in sorted(harian.items()):
            pop = d.populasi_kandang(nama, hari)
            if pop > 0:
                gram += kg * 1000
                ekor_hari += pop
            rincian.append({"tanggal": hari.isoformat(), "kg": round(kg, 2), "ekor": int(pop) or None,
                            "gram_per_ekor": round(kg * 1000 / pop, 1) if pop > 0 else None})
        intake = round(gram / ekor_hari, 1) if ekor_hari else None
        tgl_masuk = d.tanggal_masuk_kandang(nama)
        umur_akhir = (max(harian) - tgl_masuk).days if tgl_masuk else None
        std = d.standar_rentang(umur_akhir)
        hari_sama = set(harian) & set(telur.get(nama, {}))
        butir = sum(telur[nama][h] for h in hari_sama) if hari_sama else 0
        per_kandang.append({
            "kandang": nama,
            "total_pakan_kg": round(sum(harian.values()), 2),
            "hari_tercatat": len(harian),
            "rata_kg_per_hari": round(sum(harian.values()) / len(harian), 2),
            "feed_intake_gram_per_ekor_per_hari": intake,
            "umur_hari": umur_akhir,
            "standar_gram_rentang": list(std) if std else None,
            "selisih_vs_standar_persen": selisih_persen(intake, *std) if intake and std else None,
            "gram_pakan_per_butir_telur": round(sum(harian[h] for h in hari_sama) * 1000 / butir, 1) if butir else None,
            "rincian_harian": rincian[-(31 if wanted else 3):],
        })

    vaksin: dict[str, list[dict[str, Any]]] = defaultdict(list)
    tak_terpetakan = 0
    for r in _rows(session, Ayamvaksin, _sql_date_at_or_before(Ayamvaksin.Tgl, end)):
        tgl = _to_date(r.Tgl)
        nama, masuk = d.kandang_catatan_vaksin(r)
        if not tgl:
            continue
        if nama is None:
            if tgl >= start:
                tak_terpetakan += 1
            continue
        if pilih(nama):
            vaksin[nama].append(_catatan_vaksin(r, tgl, (tgl - masuk).days if masuk else None))

    ringkas_vaksin = []
    for nama, semua in sorted(vaksin.items()):
        semua.sort(key=lambda x: x["tanggal"], reverse=True)
        periode = [x for x in semua if x["tanggal"] >= start.isoformat()]
        ringkas_vaksin.append({
            "kandang": nama,
            "jumlah_vaksin_periode": sum(1 for x in periode if _ada(x["vaksin"])),
            "jumlah_obat_periode": sum(1 for x in periode if _ada(x["obat"])),
            "biaya_vaksin_periode": sum(x["biaya_vaksin"] for x in periode),
            "biaya_obat_periode": sum(x["biaya_obat"] for x in periode),
            "total_catatan_sepanjang_riwayat": len(semua),
            "catatan_terbaru": semua[:20 if wanted else 3],
        })

    return {
        "periode": f"{start.isoformat()} s.d. {end.isoformat()}",
        "pakan_dewasa_per_kandang": per_kandang,
        "total_pakan_farm_kg": round(sum(p["total_pakan_kg"] for p in per_kandang), 2),
        "vaksin_obat_per_kandang": ringkas_vaksin,
        "catatan_vaksin_obat_tidak_terpetakan_periode": tak_terpetakan,
        "rumus": RUMUS,
    }


RUMUS = (
    "FI (gram/ekor/hari) = pakan (kg, Ayammkn.Jmlh + Jmlh1) x 1000 / populasi pada tanggal pakan. "
    "Populasi = PerubahanDataAyam.JmlhSkrg terbaru - (mati + sakit + jual dari Ayamklr yang tercatat "
    "setelah tanggal perubahan sampai sehari sebelum tanggal pakan). "
    "FI jendela = total gram pakan / total ekor-hari. Standar = rentang Standard.Makan1 sampai Makan2 menurut umur (tidak dijumlahkan)."
)


# --------------------------------------------------------------- mode 2: umur
def hitung_pakan_vaksin_umur(
    session: Session, umur_hari: int, end: date, kandang: str | None = None,
    lebar: int = LEBAR_JENDELA_UMUR,
) -> dict[str, Any]:
    """FI dan vaksin/obat tiap kandang pada umur `umur_hari` (jendela umur_hari .. umur_hari+lebar-1)."""
    d = _Dasar(session, end)
    dari, sampai = umur_hari, umur_hari + lebar - 1
    wanted = str(kandang or "").strip().casefold()

    # Ayam.ID per kandang, masing-masing memakai tanggal masuk kelompoknya.
    ids: dict[str, list[tuple[str, date]]] = defaultdict(list)
    for rid, nama in d.house.items():
        if wanted and nama.casefold() != wanted:
            continue
        masuk = d.masuk.get(rid)
        if masuk:
            ids[nama].append((rid, masuk))

    kandang_tanpa_masuk = sorted(
        {n for n in set(d.house.values())
         if (not wanted or n.casefold() == wanted) and n not in ids},
        key=str.casefold,
    )

    aktif: dict[str, list[tuple[str, date]]] = {}
    belum_cukup_umur: list[str] = []
    for nama, daftar in ids.items():
        # Kandang dianggap telah mencapai usia target bila minimal satu kelompok
        # yang tanggal masuknya diketahui sudah mencapai hari target.
        if (end - min(m for _, m in daftar)).days < dari:
            belum_cukup_umur.append(nama)
        else:
            aktif[nama] = daftar

    # Pakan: cocokkan Ayammkn.ID ke Ayam.ID setelah normalisasi tipe ID.
    # Tanggal pakan harus jatuh pada jendela umur masing-masing kelompok.
    jendela: dict[str, tuple[date, date]] = {}
    for nama, daftar in aktif.items():
        for rid, masuk in daftar:
            jendela[rid] = (
                masuk + timedelta(days=dari),
                min(masuk + timedelta(days=sampai), end),
            )
    pakan_id: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    pakan_rows = 0
    pakan_id_cocok: set[str] = set()
    pakan_id_tidak_cocok: set[str] = set()
    if jendela:
        awal = min(w[0] for w in jendela.values())
        semua_pakan = baca_pakan_dewasa(session, date(2000, 1, 1), end)
        for r in (x for x in semua_pakan if x.Tgl >= awal):
            rid, tgl = _id_key(r.ID), r.Tgl
            if not rid or not tgl:
                continue
            if rid in jendela and jendela[rid][0] <= tgl <= jendela[rid][1]:
                pakan_id[rid][tgl] += _num(r.Jmlh) + _num(r.Jmlh1)
                pakan_rows += 1
                pakan_id_cocok.add(rid)
            elif any(mulai <= tgl <= selesai for mulai, selesai in jendela.values()):
                # Hanya diagnostik: jangan paksa ID yang tidak cocok masuk ke kandang.
                pakan_id_tidak_cocok.add(rid)

    riwayat_pakan: dict[Any, list[date]] = defaultdict(list)
    for r in (semua_pakan if jendela else []):
        riwayat_pakan[_id_key(r.ID)].append(r.Tgl)

    hasil_pakan: list[dict[str, Any]] = []
    tanpa_pakan: list[str] = []
    for nama, daftar in sorted(aktif.items(), key=lambda kv: kv[0].casefold()):
        gram = ekor_hari = 0.0
        harian: dict[date, dict[str, float]] = defaultdict(lambda: {"kg": 0.0, "ekor": 0.0})
        hari_tanpa_populasi: set[date] = set()
        std_list: list[tuple[float, float]] = []
        ada_catatan_pakan = False
        for rid, masuk in daftar:
            for hari, kg in pakan_id.get(rid, {}).items():
                ada_catatan_pakan = True
                pop = d.populasi_id(rid, hari)
                if pop is None or pop <= 0:
                    hari_tanpa_populasi.add(hari)
                    continue
                gram += kg * 1000
                ekor_hari += pop
                harian[hari]["kg"] += kg
                harian[hari]["ekor"] += pop
                std = d.standar_rentang((hari - masuk).days)
                if std:
                    std_list.append(std)

        if not ada_catatan_pakan:
            tanpa_pakan.append(nama)
        rincian = [
            {"tanggal": h.isoformat(), "kg": round(v["kg"], 2), "ekor": int(v["ekor"]),
             "gram_per_ekor": round(v["kg"] * 1000 / v["ekor"], 1)}
            for h, v in sorted(harian.items())
        ]
        fi = round(gram / ekor_hari, 1) if ekor_hari else None
        std = tuple(round(sum(x[i] for x in std_list) / len(std_list), 1) for i in (0, 1)) if std_list else None
        tercatat = sorted(t for rid, _ in daftar for t in riwayat_pakan.get(rid, []))
        hari_perkiraan = sum(1 for rid, _ in daftar for h in harian if (rid, h) in d.perkiraan)
        awal_jendela = min(jendela[rid][0] for rid, _ in daftar)
        akhir_jendela = max(jendela[rid][1] for rid, _ in daftar)
        if fi is not None:
            alasan = "terhitung" + (" (populasi diperkirakan mundur)" if hari_perkiraan else "")
        elif ada_catatan_pakan:
            alasan = "pakan ada, tetapi catatan populasi (perubahandataayam) tidak ada"
        elif not tercatat:
            alasan = "tidak ada satu pun baris ayammkn untuk ID ayam kandang ini"
        elif tercatat[0] > akhir_jendela:
            alasan = f"pencatatan pakan baru mulai {tercatat[0].isoformat()}, sesudah umur itu lewat"
        else:
            alasan = f"tidak ada baris pakan pada {awal_jendela.isoformat()} s.d. {akhir_jendela.isoformat()}"
        masuk_awal = min(m for _, m in daftar)
        hasil_pakan.append({
            "kandang": nama,
            "status_data": (
                "berhasil_dihitung" if fi is not None else
                "pakan_ada_populasi_tidak_tersedia" if ada_catatan_pakan else
                "tidak_ada_baris_pakan_yang_cocok_dengan_id_ayam"
            ),
            "alasan": alasan,
            "id_ayam": [rid for rid, _ in daftar],
            "pakan_tercatat_dari": tercatat[0].isoformat() if tercatat else None,
            "pakan_tercatat_sampai": tercatat[-1].isoformat() if tercatat else None,
            "hari_populasi_perkiraan": hari_perkiraan,
            "jumlah_kelompok_ayam": len(daftar),
            "jumlah_id_ayam_dengan_pakan": sum(1 for rid, _ in daftar if rid in pakan_id_cocok),
            "umur_hari_sekarang": (end - masuk_awal).days,
            "jendela_tanggal": f"{(masuk_awal + timedelta(days=dari)).isoformat()} s.d. "
                               f"{(masuk_awal + timedelta(days=sampai)).isoformat()}",
            "hari_pakan_tercatat": len(harian),
            "total_pakan_kg": round(sum(v["kg"] for v in harian.values()), 2),
            "feed_intake_gram_per_ekor_per_hari": fi,
            "standar_gram_rentang": list(std) if std else None,
            "selisih_vs_standar_persen": selisih_persen(fi, *std) if fi is not None and std else None,
            "hari_pakan_tanpa_data_populasi": len(hari_tanpa_populasi),
            "rincian_harian": rincian,
        })
    hasil_pakan.sort(key=lambda x: (
        x["feed_intake_gram_per_ekor_per_hari"] is None,
        -(x["feed_intake_gram_per_ekor_per_hari"] or 0),
    ))

    # ---- vaksin dan obat menurut umur catatan (TglMsk jalur catatan itu sendiri)
    per_kandang: dict[str, list[dict[str, Any]]] = defaultdict(list)
    tak_terpetakan: list[dict[str, Any]] = []
    for r in _rows(session, Ayamvaksin, _sql_date_at_or_before(Ayamvaksin.Tgl, end)):
        tgl = _to_date(r.Tgl)
        if not tgl:
            continue
        nama, masuk = d.kandang_catatan_vaksin(r)
        umur = (tgl - masuk).days if masuk else None
        if nama is None:
            if umur is not None and dari <= umur <= sampai:
                tak_terpetakan.append(_catatan_vaksin(r, tgl, umur))
            continue
        if wanted and nama.casefold() != wanted:
            continue
        per_kandang[nama].append(_catatan_vaksin(r, tgl, umur))

    hasil_vaksin = []
    for nama in sorted(set(aktif) | set(belum_cukup_umur), key=str.casefold):
        if nama in belum_cukup_umur:
            continue
        semua = sorted(per_kandang.get(nama, []), key=lambda x: x["tanggal"])
        pada = [x for x in semua if x["umur_hari"] is not None and dari <= x["umur_hari"] <= sampai]
        sampai_umur = [x for x in semua if x["umur_hari"] is not None and x["umur_hari"] <= sampai]
        sebelum = [x for x in semua if x["umur_hari"] is not None and x["umur_hari"] < dari]
        hasil_vaksin.append({
            "kandang": nama,
            "pada_jendela_umur": {
                "jumlah_vaksin": sum(1 for x in pada if _ada(x["vaksin"])),
                "jumlah_obat": sum(1 for x in pada if _ada(x["obat"])),
                "biaya_vaksin": sum(x["biaya_vaksin"] for x in pada),
                "biaya_obat": sum(x["biaya_obat"] for x in pada),
                "catatan": pada,
            },
            "kumulatif_sampai_umur_itu": {
                "jumlah_vaksin": sum(1 for x in sampai_umur if _ada(x["vaksin"])),
                "jumlah_obat": sum(1 for x in sampai_umur if _ada(x["obat"])),
            },
            "catatan_terakhir_sebelum_jendela": sebelum[-3:],
            "catatan_tanpa_umur_diketahui": sum(1 for x in semua if x["umur_hari"] is None),
        })

    return {
        "patokan_umur_hari": umur_hari,
        "patokan_umur_minggu": round(umur_hari / 7, 1),
        "jendela_umur_hari": f"{dari}-{sampai}",
        "tanggal_acuan": end.isoformat(),
        "definisi": (f"Tiap kandang dihitung pada umur hari {dari}-{sampai} sejak Mskanakayam.TglMsk, "
                     "tanpa batas kalender. Kandang yang belum mencapai umur itu dilewati."),
        "jumlah_kandang_dihitung": len(aktif),
        "jumlah_kandang_berhasil_dihitung_fi": sum(1 for x in hasil_pakan if x["feed_intake_gram_per_ekor_per_hari"] is not None),
        "jumlah_kandang_tanpa_fi_valid": sum(1 for x in hasil_pakan if x["feed_intake_gram_per_ekor_per_hari"] is None),
        "jumlah_baris_pakan_cocok_jendela_umur": pakan_rows,
        "jumlah_id_ayam_dengan_pakan_cocok": len(pakan_id_cocok),
        "jumlah_id_pakan_tidak_cocok_dengan_ayam_pada_jendela": len(pakan_id_tidak_cocok),
        "contoh_id_pakan_tidak_cocok": sorted(pakan_id_tidak_cocok)[:30],
        "kandang_belum_mencapai_umur_dilewati": sorted(belum_cukup_umur, key=str.casefold),
        "kandang_tanpa_tanggal_masuk": kandang_tanpa_masuk,
        "kandang_tanpa_catatan_pakan_pada_jendela": tanpa_pakan,
        "feed_intake_per_kandang": hasil_pakan,
        "vaksin_obat_per_kandang": hasil_vaksin,
        "catatan_vaksin_obat_tidak_terpetakan_pada_jendela": tak_terpetakan[:10],
        "rumus": RUMUS,
    }


# ----------------------------------------------------------- dipanggil router
def _lampirkan_diagnosa(
    session: Session, analisa: dict[str, Any], kunci: str, daftar: str, minta_pakan: bool,
) -> None:
    """Pakan ditanya tetapi hasilnya kosong: sertakan alasan yang bisa diperiksa."""
    hasil = analisa.get(kunci) or {}
    if not minta_pakan or hasil.get(daftar) or hasil.get("status") == "gagal":
        return
    try:
        analisa["diagnosa_pakan"] = diagnosa_pakan(session)
    except Exception as exc:
        session.rollback()
        analisa["diagnosa_pakan"] = {"error": str(exc)[:200]}


def _umur_dari_riwayat(riwayat: list[dict[str, Any]] | None) -> int | None:
    """Pertanyaan lanjutan ('hitung manual...') tanpa umur: pakai umur dari pertanyaan pengguna sebelumnya."""
    for item in reversed(riwayat or []):
        if item.get("role") == "user":
            umur = _requested_age_days(str(item.get("content") or ""))
            if umur:
                return umur
    return None


def tambah_pakan_vaksin(
    session: Session, question: str, farm_context: dict[str, Any], analisa: dict[str, Any],
    riwayat: list[dict[str, Any]] | None = None,
) -> None:
    q = question.lower()
    minta_pakan, minta_vaksin = _minta_pakan(q), _ada_kata(q, _KATA_VAKSIN)
    period = farm_context.get("period") or {}
    if not period and not (minta_pakan or minta_vaksin):
        return
    end = _to_date(period.get("end")) or date.today()
    selected = farm_context.get("selected_kandang") or {}
    if _ada_kata(q, _KATA_SEMUA_KANDANG):
        selected = {}

    # ---- berpatokan umur ("umur 30 minggu"): jendela umur, bukan kalender
    umur = None
    if minta_pakan or minta_vaksin:
        umur = _requested_age_days(question)
        if not umur and not _asks_current_state(question) and _period_from_question(question, date.today()) is None:
            umur = _umur_dari_riwayat(riwayat)
    if umur:
        try:
            analisa["pakan_dan_vaksin_umur"] = hitung_pakan_vaksin_umur(
                session, int(umur), min(end, date.today()), selected.get("kandang"))
        except Exception as exc:
            session.rollback()
            analisa["pakan_dan_vaksin_umur"] = {"status": "gagal", "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        # Jangan biarkan model menjawab dari perbandingan produksi bila yang ditanya pakan/vaksin/obat.
        if not _ada_kata(q, _KATA_TELUR):
            analisa.pop("perbandingan_umur_sama", None)
        analisa["catatan_penting"] = (
            "Pertanyaan ini tentang pakan (feed intake) dan/atau vaksin/obat pada UMUR tertentu. Jawab dari "
            "`pakan_dan_vaksin_umur`: urutkan kandang menurut feed_intake_gram_per_ekor_per_hari, sebut jendela umur "
            "dan tanggalnya, bandingkan dengan standar_gram_rentang, tampilkan SEMUA kandang di `feed_intake_per_kandang` dalam tabel (yang FI-nya kosong tulis `alasan`-nya apa adanya), dan sebut kandang yang belum mencapai umur itu cukup "
            "jumlahnya. Untuk vaksin/obat sebut jumlah dan nama pada jendela umur per kandang; bila kosong, "
            "tulis tidak ada catatan pada jendela itu (bukan berarti tidak diberikan) dan tampilkan "
            "`catatan_terakhir_sebelum_jendela`. Jangan beralih ke produksi telur dan jangan menyatakan data tidak tersedia."
        )
        _lampirkan_diagnosa(session, analisa, "pakan_dan_vaksin_umur", "feed_intake_per_kandang", minta_pakan)
        return

    # ---- periode kalender
    start = _to_date(period.get("start")) or end - timedelta(days=13)
    try:
        analisa["pakan_dan_vaksin"] = hitung_pakan_vaksin(session, start, end, selected.get("kandang"))
    except Exception as exc:
        session.rollback()
        analisa["pakan_dan_vaksin"] = {"status": "gagal", "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    _lampirkan_diagnosa(session, analisa, "pakan_dan_vaksin", "pakan_dewasa_per_kandang", minta_pakan)