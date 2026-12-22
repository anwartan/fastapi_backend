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
from app.services.farm.pakan_dewasa import baca_pakan_dewasa, diagnosa_pakan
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
    except ValueError:
        return 0.0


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
        self.house = {r.ID: str(r.Kandang).strip() for r in self.ayam}
        self.mini = {r.ID: r for r in _rows(session, Ayammini)}
        self.batch = {r.ID: r for r in _rows(session, Mskanakayam)}

        # Tanggal masuk bibit (Mskanakayam.TglMsk) per Ayam.ID: Ayam -> Ayammini -> Mskanakayam
        self.masuk: dict[int, date] = {}
        for r in self.ayam:
            m = self.mini.get(r.ID_Mini)
            b = self.batch.get(m.ID_kcl) if m else None
            tgl = _to_date(b.TglMsk) if b else None
            if tgl:
                self.masuk[r.ID] = tgl

        # Populasi: catatan perubahan dan ayam keluar per Ayam.ID
        self.ubah: dict[int, list[tuple[date, float]]] = defaultdict(list)
        for r in _rows(session, PerubahanDataAyam, _sql_date_at_or_before(PerubahanDataAyam.Tgl, end)):
            tgl = _to_date(r.Tgl)
            if r.ID in self.house and tgl:
                self.ubah[r.ID].append((tgl, _num(r.JmlhSkrg)))
        for catatan in self.ubah.values():
            catatan.sort()
        self.keluar: dict[int, list[tuple[date, float]]] = defaultdict(list)
        for r in _rows(session, Ayamklr, _sql_date_at_or_before(Ayamklr.Tgl, end)):
            tgl = _to_date(r.Tgl)
            if tgl:
                self.keluar[r.ID].append((tgl, _num(r.mati) + _num(r.sakit) + _num(r.jual)))

        self.standar = [s for s in _rows(session, Standart) if s.Day1 is not None]

    def tanggal_masuk_kandang(self, nama: str) -> date | None:
        tgl = [self.masuk[i] for i, h in self.house.items() if h == nama and i in self.masuk]
        return min(tgl) if tgl else None

    def populasi_id(self, ayam_id: int, hari: date) -> float | None:
        """Ekor pada tanggal `hari` untuk satu Ayam.ID; None bila belum ada catatan populasi."""
        sebelum = [c for c in self.ubah.get(ayam_id, []) if c[0] <= hari]
        if not sebelum:
            return None
        tgl, jumlah = sebelum[-1]
        batas = hari if KELUARAN_HARI_PAKAN_IKUT else hari - timedelta(days=1)
        keluar = sum(v for d, v in self.keluar.get(ayam_id, []) if tgl < d <= batas)
        return max(0.0, jumlah - keluar)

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
        if r.ID_Bsr in self.house:
            return self.house[r.ID_Bsr], self.masuk.get(r.ID_Bsr)
        # 2) jalur anak ayam (ID_Mini / ID_Kcl): hanya bila ujungnya satu kandang.
        kena: set[str] = set()
        for a in self.ayam:
            m = self.mini.get(a.ID_Mini)
            if m and ((r.ID_Mini and m.ID == r.ID_Mini) or (r.ID_Kcl and m.ID_kcl == r.ID_Kcl)):
                kena.add(self.house[a.ID])
        masuk = None
        if r.ID_Mini and r.ID_Mini in self.mini:
            b = self.batch.get(self.mini[r.ID_Mini].ID_kcl)
            masuk = _to_date(b.TglMsk) if b else None
        if masuk is None and r.ID_Kcl and r.ID_Kcl in self.batch:
            masuk = _to_date(self.batch[r.ID_Kcl].TglMsk)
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
        rid, tgl = r.ID, r.Tgl
        if rid in d.house and tgl and pilih(d.house[rid]):
            pakan[d.house[rid]][tgl] += _num(r.Jmlh) + _num(r.Jmlh1)

    telur: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    for r in _rows(session, Telurpro, _sql_date_filter(Telurpro.Tgl, start, end)):
        if r.ID in d.house and _to_date(r.Tgl):
            telur[d.house[r.ID]][_to_date(r.Tgl)] += _num(r.Jmlh)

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
        std = d.standar_gram(umur_akhir)
        hari_sama = set(harian) & set(telur.get(nama, {}))
        butir = sum(telur[nama][h] for h in hari_sama) if hari_sama else 0
        per_kandang.append({
            "kandang": nama,
            "total_pakan_kg": round(sum(harian.values()), 2),
            "hari_tercatat": len(harian),
            "rata_kg_per_hari": round(sum(harian.values()) / len(harian), 2),
            "feed_intake_gram_per_ekor_per_hari": intake,
            "umur_hari": umur_akhir,
            "standar_gram": std,
            "selisih_vs_standar_persen": round((intake - std) / std * 100, 1) if intake and std else None,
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
    "FI jendela = total gram pakan / total ekor-hari. Standar = Standard.Makan1 + Makan2 menurut umur."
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

    # Ayam.ID per kandang (dengan tanggal masuk tiap ID; cadangan: tanggal masuk kandang)
    ids: dict[str, list[tuple[int, date]]] = defaultdict(list)
    for rid, nama in d.house.items():
        if wanted and nama.casefold() != wanted:
            continue
        masuk = d.masuk.get(rid) or d.tanggal_masuk_kandang(nama)
        if masuk:
            ids[nama].append((rid, masuk))
    kandang_tanpa_masuk = sorted({n for n in set(d.house.values())
                                  if (not wanted or n.casefold() == wanted) and n not in ids})

    aktif: dict[str, list[tuple[int, date]]] = {}
    belum_cukup_umur: list[str] = []
    kelompok_belum_cukup: dict[str, int] = {}
    for nama, daftar in ids.items():
        # Kelayakan harus diperiksa per kelompok/ID, bukan hanya memakai umur
        # kelompok paling tua di kandang. Ini mencegah kelompok baru ikut dihitung
        # pada tanggal umur yang belum pernah dicapainya.
        layak = [(rid, masuk) for rid, masuk in daftar if (end - masuk).days >= dari]
        belum = len(daftar) - len(layak)
        if belum:
            kelompok_belum_cukup[nama] = belum
        if layak:
            aktif[nama] = layak
        else:
            belum_cukup_umur.append(nama)

    # ---- pakan: satu query, lalu disaring per Ayam.ID menurut jendela umurnya
    jendela: dict[int, tuple[date, date]] = {}
    for nama, daftar in aktif.items():
        for rid, masuk in daftar:
            awal_jendela = masuk + timedelta(days=dari)
            akhir_jendela = min(masuk + timedelta(days=sampai), end)
            if awal_jendela <= akhir_jendela:
                jendela[rid] = (awal_jendela, akhir_jendela)
    pakan_id: dict[int, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    jumlah_baris_pakan_dibaca = 0
    jumlah_baris_pakan_cocok_jendela = 0
    jumlah_baris_pakan_id_tidak_dikenal = 0
    if jendela:
        awal = min(w[0] for w in jendela.values())
        feed_rows = baca_pakan_dewasa(session, awal, end)
        jumlah_baris_pakan_dibaca = len(feed_rows)
        for r in feed_rows:
            rid, tgl = r.ID, r.Tgl
            if rid in jendela and tgl and jendela[rid][0] <= tgl <= jendela[rid][1]:
                pakan_id[rid][tgl] += _num(r.Jmlh) + _num(r.Jmlh1)
                jumlah_baris_pakan_cocok_jendela += 1
            elif rid not in d.house:
                jumlah_baris_pakan_id_tidak_dikenal += 1

    hasil_pakan: list[dict[str, Any]] = []
    tanpa_pakan: list[str] = []
    for nama, daftar in sorted(aktif.items(), key=lambda kv: kv[0].casefold()):
        gram = ekor_hari = 0.0
        harian: dict[date, dict[str, float]] = defaultdict(lambda: {"kg": 0.0, "ekor": 0.0})
        hari_tanpa_populasi: set[date] = set()
        std_list: list[float] = []
        for rid, masuk in daftar:
            for hari, kg in pakan_id.get(rid, {}).items():
                pop = d.populasi_id(rid, hari)
                if not pop or pop <= 0:
                    hari_tanpa_populasi.add(hari)
                    continue
                gram += kg * 1000
                ekor_hari += pop
                harian[hari]["kg"] += kg
                harian[hari]["ekor"] += pop
                std = d.standar_gram((hari - masuk).days)
                if std:
                    std_list.append(std)
        if not harian and not hari_tanpa_populasi:
            tanpa_pakan.append(nama)
            masuk_awal = min(m for _, m in daftar)
            hasil_pakan.append({
                "kandang": nama,
                "umur_hari_sekarang": (end - masuk_awal).days,
                "jendela_tanggal": f"{(masuk_awal + timedelta(days=dari)).isoformat()} s.d. "
                                   f"{(masuk_awal + timedelta(days=sampai)).isoformat()}",
                "hari_pakan_tercatat": 0,
                "total_pakan_kg": None,
                "feed_intake_gram_per_ekor_per_hari": None,
                "standar_gram": None,
                "selisih_vs_standar_persen": None,
                "hari_pakan_tanpa_data_populasi": 0,
                "rincian_harian": [],
                "status": "tidak_ada_catatan_pakan_pada_jendela_umur",
            })
            continue
        rincian = [{"tanggal": h.isoformat(), "kg": round(v["kg"], 2), "ekor": int(v["ekor"]),
                    "gram_per_ekor": round(v["kg"] * 1000 / v["ekor"], 1)} for h, v in sorted(harian.items())]
        fi = round(gram / ekor_hari, 1) if ekor_hari else None
        std = round(sum(std_list) / len(std_list), 1) if std_list else None
        masuk_awal = min(m for _, m in daftar)
        hasil_pakan.append({
            "kandang": nama,
            "umur_hari_sekarang": (end - masuk_awal).days,
            "jendela_tanggal": f"{(masuk_awal + timedelta(days=dari)).isoformat()} s.d. "
                               f"{(masuk_awal + timedelta(days=sampai)).isoformat()}",
            "hari_pakan_tercatat": len(harian),
            "total_pakan_kg": round(sum(v["kg"] for v in harian.values()), 2),
            "feed_intake_gram_per_ekor_per_hari": fi,
            "standar_gram": std,
            "selisih_vs_standar_persen": round((fi - std) / std * 100, 1) if fi and std else None,
            "hari_pakan_tanpa_data_populasi": len(hari_tanpa_populasi),
            "rincian_harian": rincian,
        })
    sudah_ada = {str(x.get("kandang", "")).casefold() for x in hasil_pakan}
    for nama in sorted(set(d.house.values()), key=str.casefold):
        if nama.casefold() in sudah_ada:
            continue
        if nama in belum_cukup_umur:
            status_nama = "belum_mencapai_umur_target"
        elif nama in kandang_tanpa_masuk:
            status_nama = "tanggal_masuk_tidak_tersedia"
        else:
            status_nama = "tidak_ada_kelompok_terpetakan"
        hasil_pakan.append({
            "kandang": nama,
            "umur_hari_sekarang": None,
            "jendela_tanggal": None,
            "hari_pakan_tercatat": 0,
            "total_pakan_kg": None,
            "feed_intake_gram_per_ekor_per_hari": None,
            "standar_gram": None,
            "selisih_vs_standar_persen": None,
            "hari_pakan_tanpa_data_populasi": 0,
            "rincian_harian": [],
            "status": status_nama,
        })

    hasil_pakan.sort(key=lambda x: (x["feed_intake_gram_per_ekor_per_hari"] is None,
                                    -(x["feed_intake_gram_per_ekor_per_hari"] or 0)))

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
        "kandang_belum_mencapai_umur_dilewati": sorted(belum_cukup_umur, key=str.casefold),
        "kelompok_belum_mencapai_umur_per_kandang": kelompok_belum_cukup,
        "kandang_tanpa_tanggal_masuk": kandang_tanpa_masuk,
        "kandang_tanpa_catatan_pakan_pada_jendela": tanpa_pakan,
        "diagnostik_pemetaan_pakan": {
            "jumlah_id_ayam_terdaftar": len(d.house),
            "jumlah_id_ayam_dengan_tanggal_masuk": len(d.masuk),
            "jumlah_id_ayam_mencapai_umur_target": len(jendela),
            "jumlah_baris_pakan_dibaca": jumlah_baris_pakan_dibaca,
            "jumlah_baris_pakan_cocok_jendela_umur": jumlah_baris_pakan_cocok_jendela,
            "jumlah_baris_pakan_dengan_id_tidak_dikenal": jumlah_baris_pakan_id_tidak_dikenal,
        },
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
            "dan tanggalnya, bandingkan dengan standar_gram, dan sebut kandang yang belum mencapai umur itu cukup "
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