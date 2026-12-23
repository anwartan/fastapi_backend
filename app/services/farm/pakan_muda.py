"""Pakan ayam kecil (inpharanakayam) dan ayam mini (inpayamini), dijawab tanpa token AI.

Belajar sumber data: "pakan ayam mini ambil dari tabel X kolom A, B" disimpan di
farm_ai_knowledge (Category "sumber_pakan:<kelompok>") dan langsung dipakai.

  FI (gram/ekor/hari) = total pakan (kg) x 1000 / total ekor-hari
  Ekor ayam kecil = Mskanakayam.Jmlh + Bonus - mati - yang sudah masuk Ayammini
  Ekor ayam mini  = Ayammini.Jmlh - JmlhKlr (mati) - JmlhJual
"""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import column, inspect, select as sa_select, table
from sqlmodel import Session, select

from app.model.farm.ai_memory import FarmAIKnowledge
from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.standart import Standart
from app.services.farm.farm_metrics import KELUARAN_HARI_PAKAN_IKUT
from app.services.farm.farm_query_engine import _period_from_question, _requested_age_days, _to_date
from app.services.farm.pakan_dewasa import _angka, rentang_standar, selisih_persen, tanggal_pakan
from app.services.farm.self_learning import _BLOCKED_COLUMN, _BLOCKED_TABLE

logger = logging.getLogger("farm_ai.pakan_muda")

BAWAAN = {
    "mini": {"tabel": "inpayamini", "kolom": ["JmlhMkn", "Jmlh2"]},
    "kecil": {"tabel": "inpharanakayam", "kolom": ["Makanan", "Jmlh2"]},
}
NAMA = {"mini": "Ayam mini", "kecil": "Ayam kecil"}
_POLA = {
    "mini": r"ayam\s*mini|\bmini\b",
    "kecil": r"ayam\s*(?:kcl|kecil)|anak\s*ayam|\bkcl\b",
}
_ALIAS_TABEL = {
    "inputharianayammini": "inpayamini", "inputayammini": "inpayamini", "inpayammini": "inpayamini",
    "inputharayammini": "inpayamini",
    "inputhariananakayam": "inpharanakayam", "inputanakayam": "inpharanakayam",
    "inputharanakayam": "inpharanakayam",
}
_PAKAN = re.compile(r"pakan|makan|\bfeed\b|\bfi\b")
_AJAR = re.compile(r"\b(?:ambil|baca)\w*\b.*?\bdari\s+(?P<tabel_kata>tabel\s+)?(?P<sisa>.+)$", re.I | re.S)


def _sumber(session: Session) -> dict[str, dict[str, Any]]:
    hasil = dict(BAWAAN)
    rows = session.exec(select(FarmAIKnowledge).where(
        FarmAIKnowledge.Category.like("sumber_pakan:%"), FarmAIKnowledge.Status == "active",
    ).order_by(FarmAIKnowledge.ID)).all()
    for row in rows:  # yang terbaru menang
        try:
            data = json.loads(row.Content)
            hasil[row.Category.split(":", 1)[1]] = {"tabel": data["tabel"], "kolom": list(data["kolom"])}
        except (ValueError, KeyError, TypeError):
            continue
    return hasil


def _kelompok(q: str, sumber: dict) -> list[str]:
    q = q.lower()
    hasil = [k for k, pola in _POLA.items() if re.search(pola, q)]
    hasil += [k for k in sumber if k not in _POLA and re.search(rf"\b{re.escape(k)}\b", q)]
    return hasil


# ------------------------------------------------------------------- belajar
def _pelajari(session: Session, pesan: str, user_key: str, sebelumnya: list[str]) -> str | None:
    text = pesan.strip()
    m = _AJAR.search(text)
    if not m or text.endswith("?"):
        return None
    sisa = m.group("sisa")
    bagian = re.split(r"\bkolom\b", sisa, maxsplit=1, flags=re.I)

    inspector = inspect(session.connection())
    ada = {n.lower(): n for n in inspector.get_table_names()}
    rapat = re.sub(r"[^a-z0-9_]", "", bagian[0].lower())
    calon = {**{n: n for n in ada}, **_ALIAS_TABEL}
    cocok = [k for k in sorted(calon, key=len, reverse=True) if rapat.startswith(k)]
    nama_tabel = ada.get(calon[cocok[0]]) if cocok else None
    if not nama_tabel:
        if m.group("tabel_kata"):
            return f"Tabel `{bagian[0].strip()}` tidak ditemukan di database Farm. Sebutkan nama tabel persisnya."
        return None

    sumber = _sumber(session)
    depan = text[:m.start()].lower()
    kelompok = _kelompok(depan, sumber)
    if not kelompok:
        baru = re.search(r"(?:pakan|makan\w*)\s+(?:untuk\s+)?ayam\s+([a-z0-9]+)", depan)
        if baru and baru.group(1) not in ("ambil", "baca", "dari"):
            kelompok = [baru.group(1)]
    if not kelompok:  # "ambil dari tabel X" setelah pertanyaan yang gagal
        for lama in sebelumnya:
            kelompok = _kelompok(lama, sumber)
            if kelompok:
                break
    if not kelompok:
        kelompok = [k for k, v in BAWAAN.items() if v["tabel"] == nama_tabel.lower()]
    if not kelompok:
        return ("Data itu untuk ayam yang mana? Contoh: "
                f"`pakan ayam mini ambil dari tabel {nama_tabel}`")
    if len(kelompok) > 1:
        return "Ajarkan satu kelompok per pesan, contoh: `pakan ayam mini ambil dari tabel inpayamini`."

    if _BLOCKED_TABLE.search(nama_tabel.lower()):
        return "Tabel itu tidak boleh dibaca Farm AI."
    kolom_ada = {c["name"].lower(): c["name"] for c in inspector.get_columns(nama_tabel)
                 if not _BLOCKED_COLUMN.search(c["name"].lower())}
    if "id" not in kolom_ada or "tgl" not in kolom_ada:
        return f"Tabel {nama_tabel} harus punya kolom ID dan Tgl agar pakannya bisa dihitung."
    if len(bagian) > 1:
        diminta = [w for w in re.findall(r"[a-z0-9_]+", bagian[1].lower()) if w not in ("dan", "serta")]
        salah = [w for w in diminta if w not in kolom_ada]
        if salah or not diminta:
            return f"Kolom tidak dikenal. Kolom di {nama_tabel}: {', '.join(kolom_ada.values())}"
    else:
        bawaan = next((v["kolom"] for v in BAWAAN.values() if v["tabel"] == nama_tabel.lower()), None)
        diminta = [c.lower() for c in bawaan] if bawaan else [
            c for c in kolom_ada if re.search(r"makan|pakan|mkn", c)]
    if not diminta or any(c not in kolom_ada for c in diminta):
        return (f"Kolom jumlah pakan (kg) di {nama_tabel} yang mana? Kolomnya: {', '.join(kolom_ada.values())}.\n"
                f"Balas: `pakan ayam {kelompok[0]} ambil dari tabel {nama_tabel} kolom <nama>`")

    data = {"tabel": nama_tabel, "kolom": [kolom_ada[c] for c in diminta]}
    session.add(FarmAIKnowledge(
        Title=f"Sumber pakan {kelompok[0]}", Content=json.dumps(data),
        Category=f"sumber_pakan:{kelompok[0]}", CreatedBy=user_key))
    session.commit()

    tanya = next((t for t in sebelumnya if _PAKAN.search(t.lower()) and kelompok[0] in _kelompok(t, _sumber(session))), "")
    return (f"Sudah saya pelajari: pakan ayam {kelompok[0]} diambil dari `{nama_tabel}` "
            f"({' + '.join(data['kolom'])}).\n\n" + _jawab(session, tanya or f"pakan {kelompok[0]}", kelompok))


# ------------------------------------------------------------------- hitung
def _rapat(nama: str) -> str:
    return re.sub(r"[^a-z0-9]", "", nama.lower())


def _skema(session: Session, kelompok: str, src: dict) -> tuple[str, dict[str, str]]:
    """Nama tabel dan kolom ASLI di database: {nama_dipakai_kode: nama_asli}."""
    inspector = inspect(session.connection())
    tabel_ada = inspector.get_table_names()
    nama = next((n for n in tabel_ada if _rapat(n) == _rapat(src["tabel"])), None)
    if nama is None and kelompok == "mini":  # ejaan lain: inpayammini, inp_ayam_mini, ...
        nama = next((n for n in tabel_ada if re.fullmatch(r"inp\w*aya?m+ini", _rapat(n))), None)
    if nama is None:
        raise LookupError(f"Tabel `{src['tabel']}` tidak ada di database Farm.")
    asli = {_rapat(c["name"]): c["name"] for c in inspector.get_columns(nama)}
    kurang = [c for c in ["ID", "Tgl", *src["kolom"]] if _rapat(c) not in asli]
    if kurang:
        raise LookupError(
            f"Kolom {', '.join(kurang)} tidak ada di tabel `{nama}`. Kolom yang ada: {', '.join(asli.values())}.\n"
            f"Balas: `pakan ayam {kelompok} ambil dari tabel {nama} kolom <kolom pakan>`")
    perlu = ["ID", "Tgl", *src["kolom"], *_kolom_keluar(src["tabel"])]
    perlu += ["Makanan2", "Jenis2"]
    return nama, {c: asli[_rapat(c)] for c in perlu if _rapat(c) in asli}


def hitung(session: Session, kelompok: str, pertanyaan: str, today: date | None = None,
           rentang: tuple[date | None, date | None] | None = None) -> dict[str, Any]:
    today = today or date.today()
    src = _sumber(session)[kelompok]
    nama_tabel, asli = _skema(session, kelompok, src)
    t = table(nama_tabel, *[column(c) for c in dict.fromkeys(asli.values())])
    pakan: dict[int, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    keluar: dict[int, list[tuple[date, float]]] = defaultdict(list)
    mentah = []
    utama: dict[int, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    tambahan: dict[int, dict[date, list[tuple[str, float]]]] = defaultdict(lambda: defaultdict(list))
    mati: dict[int, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    jual: dict[int, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    for row in session.execute(sa_select(t)).mappings():
        r = {kunci: row[nyata] for kunci, nyata in asli.items()}
        if len(mentah) < 3:
            mentah.append(str(r["Tgl"]))
        hari = _to_date(r["Tgl"]) or tanggal_pakan(r["Tgl"])
        rid = int(_angka(r["ID"]))
        if not hari or not rid or hari > today:
            continue
        pakan[rid][hari] += sum(_angka(r[c]) for c in src["kolom"])
        utama[rid][hari] += _angka(r[src["kolom"][0]])
        nama2 = str(r.get("Makanan2") or r.get("Jenis2") or "").strip()
        tambahan[rid][hari].append((nama2, sum(_angka(r[c]) for c in src["kolom"][1:])))
        mati[rid][hari] += _angka(r.get("Mati", r.get("JmlhKlr")))
        jual[rid][hari] += _angka(r.get("JmlhJual"))
        keluar[rid].append((hari, sum(_angka(r[c]) for c in _kolom_keluar(src["tabel"]) if c in r)))

    mini = {m.ID: m for m in session.execute(sa_select(Ayammini.__table__)).all()}
    batch = {b.ID: b for b in session.execute(sa_select(Mskanakayam.__table__)).all()}
    standar = session.execute(sa_select(Standart.__table__)).all()
    kandang: dict[int, set[str]] = defaultdict(set)  # ID mini -> nama kandang
    for a in session.execute(sa_select(Ayam.__table__)).all():
        if a.ID_Mini and str(a.Kandang or "").strip():
            kandang[a.ID_Mini].add(str(a.Kandang).strip())

    q = pertanyaan.lower()
    umur = _requested_age_days(pertanyaan)
    periode = None if umur else _period_from_question(pertanyaan, today)
    riwayat_jenis, catatan_jenis = jenis_pakan(session, kelompok)
    jenis = {rid: h[-1][1] for rid, h in riwayat_jenis.items()}
    dikenal = {j for h in riwayat_jenis.values() for _, j in h}
    dikenal |= {n for harian in tambahan.values() for isi in harian.values() for n, _ in isi if n}
    jenis_minta = next((j for j in sorted(dikenal) if len(j) > 1 and not j.isdigit()
                        and re.search(rf"(?<!\w){re.escape(j.lower())}(?!\w)", q)), None)
    if jenis_minta:
        for rid, harian in pakan.items():
            for d in list(harian):
                berlaku = next((j for t, j in reversed(riwayat_jenis.get(rid, [])) if t <= d), "")
                cocok = lambda n: (n or berlaku).lower() == jenis_minta.lower()
                harian[d] = (utama[rid][d] if berlaku.lower() == jenis_minta.lower() else 0.0) \
                    + sum(kg for n, kg in tambahan[rid][d] if cocok(n))
                if not harian[d]:
                    del harian[d]
    kumulatif = bool(jenis_minta or re.search(r"\b(?:telah|sudah|keseluruhan|sejak)\b", q))
    if rentang and any(rentang) and not umur:
        periode = (rentang[0] or date.min, rentang[1] or today)
        dipilih = True
    else:
        dipilih = False
    if not umur and not periode and kumulatif:
        semua_hari = [d for h in pakan.values() for d in h]
        periode = (min(semua_hari, default=today), max(semua_hari, default=today))
    if not umur and not periode:
        akhir = max((d for h in pakan.values() for d in h), default=today)
        periode = (akhir - timedelta(days=13), akhir)
    minta_kandang = re.search(r"kandang\s+([0-9]+[a-z]?)\b", q)

    minta_mini = re.search(r"\bmini\s+([a-z]|\d{1,2}[a-z]?)\b", q) if kelompok == "mini" else None
    rapikan = lambda v: re.sub(r"kandang|kdg|mini|[^a-z0-9]", "", str(v or "").lower())
    pilihan_mini: set[str] = set()
    cocok_mini: set[int] = set()
    for rid in pakan:
        m = mini.get(rid)
        b = batch.get(m.ID_kcl) if m else None
        nilai = [m.Kelas, m.Ket, m.Jenis, b.Kelas if b else None] if m else []
        nilai = [v for v in [*nilai, *kandang.get(rid, set())] if v]
        pilihan_mini.update(str(v).strip() for v in nilai)
        if minta_mini and any(rapikan(v) == minta_mini.group(1) for v in nilai):
            cocok_mini.add(rid)
    saat_ini = (not umur and periode[1] >= today - timedelta(days=1)
                or not umur and _period_from_question(pertanyaan, today) is None) and "riwayat" not in q and not kumulatif
    baris, dilewati = [], 0
    for rid, harian in pakan.items():
        if cocok_mini and rid not in cocok_mini:
            continue
        if kelompok == "mini":
            m = mini.get(rid)
            b = batch.get(m.ID_kcl) if m else None
            awal = _angka(m.Jmlh) if m else 0
            nama_kandang = kandang.get(rid, set())
            di_pos = _flag(m.PosAyamMini) if m else None
            if di_pos is None and b:
                di_pos = _flag(b.PosAyamMini)
            jenis_ayam = (m.JenisAyam or m.Jenis) if m else None
        elif kelompok == "kecil":
            b = batch.get(rid)
            awal = _angka(b.Jmlh) + _angka(b.Bonus) if b else 0
            nama_kandang = {n for i, m in mini.items() if m.ID_kcl == rid for n in kandang.get(i, set())}
            di_pos = _flag(b.PosAyamKcl) if b else None
            jenis_ayam = (b.JenisAyam or b.Jenis) if b else None
        else:  # kelompok baru: relasi populasi belum diketahui, hanya total kg
            b, awal, nama_kandang, di_pos, jenis_ayam = None, 0, set(), None, None
        if minta_kandang and not any(
                re.sub(r"^kandang\s*", "", n.lower()) == minta_kandang.group(1) for n in nama_kandang):
            continue
        masuk = _to_date(b.TglMsk) if b else None
        if umur:
            if not masuk:
                continue
            dari, sampai = masuk + timedelta(days=umur), masuk + timedelta(days=umur + 6)
        else:
            dari, sampai = periode
        hari_dipakai = sorted(d for d in harian if dari <= d <= sampai)
        if not hari_dipakai:
            continue
        if saat_ini and di_pos is False:
            dilewati += 1
            continue
        pindah = []
        if kelompok == "kecil":
            pindah = [(_to_date(m.Tgl) or tanggal_pakan(m.Tgl), _angka(m.Jmlh))
                      for m in mini.values() if m.ID_kcl == rid]
        gram = ekor_hari = 0.0
        stds = []
        for d in hari_dipakai:
            ekor = awal - sum(v for k, v in keluar[rid] if (k <= d if KELUARAN_HARI_PAKAN_IKUT else k < d)) - sum(v for k, v in pindah if k and k < d)
            if awal and ekor > 0:
                gram += harian[d] * 1000
                ekor_hari += ekor
            if masuk:
                for s in standar:
                    if s.Day1 is not None and s.Day1 <= (d - masuk).days <= (s.Day2 or s.Day1):
                        r = rentang_standar(s.Makan1, s.Makan2)
                        if r:
                            stds.append(r)
                        break
        fi = round(gram / ekor_hari, 1) if ekor_hari else None
        std = tuple(round(sum(x[i] for x in stds) / len(stds), 1) for i in (0, 1)) if stds else None
        total = sum(harian[d] for d in hari_dipakai)
        baris.append({
            "id": rid,
            "jenis_ayam": jenis_ayam, "jenis_pakan": jenis_minta or jenis.get(rid),
            "mati": int(sum(mati[rid].get(d, 0) for d in hari_dipakai)),
            "jual": int(sum(jual[rid].get(d, 0) for d in hari_dipakai)),
            "gram": gram, "ekor_hari": ekor_hari, "stds": stds,
            "kandang": ", ".join(sorted(nama_kandang)) or None,
            "tanggal": f"{hari_dipakai[0].isoformat()} s.d. {hari_dipakai[-1].isoformat()}",
            "umur_hari": (hari_dipakai[-1] - masuk).days if masuk else None,
            "hari_tercatat": len(hari_dipakai),
            "total_kg": round(total, 2),
            "rata_kg_per_hari": round(total / len(hari_dipakai), 2),
            "gram_per_ekor_per_hari": fi,
            "standar_gram": list(std) if std else None,
            "selisih_persen": selisih_persen(fi, *std) if fi is not None and std else None,
        })
    baris.sort(key=lambda x: x["id"])
    semua = [d for h in pakan.values() for d in h]
    return {
        "kelompok": kelompok, "jenis_diminta": jenis_minta, "periode_dipilih": dipilih,
        "mini_tidak_dikenal": (minta_mini.group(1).upper(), sorted(pilihan_mini))
        if minta_mini and not cocok_mini else None,
        "sumber": f"{nama_tabel} ({' + '.join(asli[c] for c in src['kolom'])})",
        "patokan": f"umur {umur}-{umur + 6} hari" if umur else f"{periode[0].isoformat()} s.d. {periode[1].isoformat()}",
        "contoh_tgl": mentah, "dilewati_posisi": dilewati, "catatan_jenis": catatan_jenis,
        "data_tersedia": f"{min(semua).isoformat()} s.d. {max(semua).isoformat()}" if semua else None,
        "baris": baris,
    }


def _kolom_keluar(tabel: str) -> list[str]:
    return {"inpayamini": ["JmlhKlr", "JmlhJual"], "inpharanakayam": ["Mati"]}.get(tabel.lower(), [])


def _jawab(session: Session, pertanyaan: str, kelompok: list[str],
           rentang: tuple[date | None, date | None] | None = None) -> str:
    bagian = []
    for k in kelompok:
        h = hitung(session, k, pertanyaan, rentang=rentang)
        nama = NAMA.get(k, "Ayam " + k)
        jenis = f" {h['jenis_diminta']}" if h["jenis_diminta"] else ""
        if h["mini_tidak_dikenal"]:
            huruf, ada = h["mini_tidak_dikenal"]
            bagian.append(f"Kandang mini **{huruf}** tidak ditemukan di data. Nama/kelas yang ada: "
                          f"{', '.join(ada[:30]) or '(kosong)'}.")
            continue
        if not h["baris"]:
            ada = f"Data yang ada: {h['data_tersedia']}." if h["data_tersedia"] else "Tabel itu belum berisi data yang terbaca."
            if not h["data_tersedia"] and h["contoh_tgl"]:
                ada = f"Tabel berisi data, tetapi format Tgl tidak dikenali, contoh: {', '.join(h['contoh_tgl'])}."
            bagian.append(f"**Pakan{jenis} {nama}** ({h['patokan']})\n\nTidak ada pakan yang cocok. {ada}")
            continue
        total = sum(r["total_kg"] for r in h["baris"])
        isi = [f"**{nama}: {_angka_id(total)} kg{' pakan' + jenis if jenis else ''}**",
               f"Periode {h['patokan']}" + (" (dari pilihan tanggal)" if h["periode_dipilih"] else "")]
        per_kandang = bool(re.search(r"kand\w*g|kndg", pertanyaan.lower()))
        isi += _daftar(h["baris"], per_kandang)
        if h["dilewati_posisi"]:
            isi.append(f"\n{h['dilewati_posisi']} ID sudah pindah posisi (tambahkan kata `riwayat` untuk melihatnya).")
        if h["catatan_jenis"]:
            isi.append(f"\n{h['catatan_jenis']}")
        isi.append(f"\nSumber: {h['sumber']}")
        bagian.append("\n".join(isi))
    return "\n\n".join(bagian)


def _angka_id(n: float) -> str:
    teks = f"{round(n, 2):,.2f}".rstrip("0").rstrip(".")
    return teks.replace(",", "_").replace(".", ",").replace("_", ".")


def _daftar(baris: list[dict[str, Any]], per_kandang: bool) -> list[str]:
    """Satu blok pendek per kandang/ID; tabel lebar terpotong di layar HP."""
    grup: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in baris:
        grup[(r["kandang"] or "Belum masuk kandang") if per_kandang else str(r["id"])].append(r)
    urut = lambda n: [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", n) if x]
    teks = lambda g, k: ", ".join(dict.fromkeys(str(r[k]) for r in g if r[k] is not None)) or "-"
    isi: list[str] = []
    for nama in sorted(grup, key=urut)[:40]:
        g = grup[nama]
        ekor = sum(r["ekor_hari"] for r in g)
        fi = round(sum(r["gram"] for r in g) / ekor, 1) if ekor else None
        stds = [x for r in g for x in r["stds"]]
        std = tuple(round(sum(x[i] for x in stds) / len(stds), 1) for i in (0, 1)) if stds else None
        selisih = selisih_persen(fi, *std) if fi is not None and std else None
        judul = f"{nama} (ID {teks(g, 'id')})" if per_kandang else f"ID {nama}, kandang {teks(g, 'kandang')}"
        isi += ["", f"**{judul}**",
                f"- Total: {_angka_id(sum(r['total_kg'] for r in g))} kg, {max(r['hari_tercatat'] for r in g)} hari tercatat",
                f"- Ayam {teks(g, 'jenis_ayam')}, pakan {teks(g, 'jenis_pakan')}, umur {teks(g, 'umur_hari')} hari",
                f"- Per ekor: {_angka_id(fi) + ' g/hari' if fi else '-'}"
                + (f" (standar {'–'.join(f'{v:g}' for v in std)} g, {_nilai(selisih)})" if std else ""),
                f"- Mati {sum(r['mati'] for r in g)}, jual {sum(r['jual'] for r in g)}"]
    return isi


def _nilai(selisih: float | None) -> str:
    if selisih is None:
        return "-"
    if selisih == 0:
        return "sesuai"
    return f"{selisih:+g}% ({'di atas' if selisih > 0 else 'di bawah'})"


# ------------------------------------------------------- posisi & jenis pakan
def _flag(nilai: Any) -> bool | None:
    """1 = ada di posisi itu, 0 = tidak. None = belum diisi (BIT MySQL datang sebagai bytes)."""
    if nilai is None:
        return None
    if isinstance(nilai, bytes):
        return any(nilai)
    return str(nilai).strip().lower() in ("1", "true")


_TABEL_JENIS = {
    "kecil": r"(?:ket)?ayamk(?:cl|ecil)\w*(?:mkn|makan)",
    "mini": r"(?:ket)?ayammini\w*(?:mkn|makan)",
}


def jenis_pakan(session: Session, kelompok: str) -> tuple[dict[int, list[tuple[date, str]]], str | None]:
    """Riwayat jenis pakan per ID, urut tanggal. (hasil, catatan bila gagal)."""
    pola = _TABEL_JENIS.get(kelompok)
    if not pola:
        return {}, None
    inspector = inspect(session.connection())
    nama = next((n for n in inspector.get_table_names() if re.fullmatch(pola, _rapat(n))), None)
    if not nama:
        return {}, f"Tabel keterangan jenis pakan ayam {kelompok} tidak ditemukan."
    asli = {_rapat(c["name"]): c["name"] for c in inspector.get_columns(nama)}
    khusus = "idkcl" if kelompok == "kecil" else "idmini"
    kolom_id = next((asli[k] for k in (khusus, "idayam", "id") if k in asli), None)
    kolom_jenis = next((asli[k] for k in ("jenis", "jenismkn", "jenismakan", "jns", "makan", "makanan") if k in asli), None)
    if not kolom_id or not kolom_jenis:
        return {}, f"Kolom ID/Jenis di `{nama}` tidak dikenali. Kolomnya: {', '.join(asli.values())}."
    kolom = [kolom_id, kolom_jenis] + ([asli["tgl"]] if "tgl" in asli else [])
    riwayat: dict[int, list[tuple[date, str]]] = defaultdict(list)
    for r in session.execute(sa_select(table(nama, *[column(c) for c in dict.fromkeys(kolom)]))).mappings():
        rid = int(_angka(r[kolom_id]))
        hari = (tanggal_pakan(r[asli["tgl"]]) if "tgl" in asli else None) or date.min
        jenis = str(r[kolom_jenis] if r[kolom_jenis] is not None else "").strip()
        if rid and jenis:
            riwayat[rid].append((hari, jenis))
    for isi in riwayat.values():
        isi.sort(key=lambda x: x[0])
    return dict(riwayat), None


def jawab_posisi(session: Session) -> str:
    isi = ["| ID | Masuk | Jenis ayam | Kelas | Posisi |", "|---|---|---|---|---|"]
    for b in session.execute(sa_select(Mskanakayam.__table__).order_by(Mskanakayam.ID)).all():
        posisi = [n for n, v in (("Kecil", b.PosAyamKcl), ("Mini", b.PosAyamMini), ("Besar", b.PosAyamBsr)) if _flag(v)]
        if posisi:
            isi.append(f"| {b.ID} | {b.TglMsk or '-'} | {b.JenisAyam or b.Jenis or '-'} | {b.Kelas or '-'} "
                       f"| {', '.join(posisi)} |")
    if len(isi) == 2:
        return "Tidak ada bibit yang posisinya terisi (PosAyamKcl/Mini/Bsr = 1) di mskanakayam."
    return "**Posisi ayam saat ini**\n\n" + "\n".join(isi)


def sudah_terhitung(session: Session, pertanyaan: str) -> bool:
    """True bila angkanya sudah dihitung di sini, jadi Text-to-SQL tidak perlu dipanggil."""
    q = pertanyaan.lower()
    return bool(_PAKAN.search(q) and _kelompok(q, _sumber(session))
                and not re.search(r"telur|produksi|vaksin|obat|harga", q))


# ----------------------------------------------------------- dipanggil router
def jawab_pakan_muda(session: Session, pesan: str, user_key: str, sebelumnya: list[str] | None = None,
                     rentang: tuple[date | None, date | None] | None = None) -> str | None:
    """Ajaran sumber data atau pertanyaan pakan sederhana. None = teruskan ke alur biasa."""
    sebelumnya = sebelumnya or []
    ajar = _pelajari(session, pesan, user_key, sebelumnya)
    if ajar:
        return ajar
    q = pesan.lower()
    if re.search(r"\bposisi\b|\bpos\s*ayam", q) and not _PAKAN.search(q) and not re.search(r"^\s*(?:ingat|catat)|kenapa|mengapa", q):
        return jawab_posisi(session)
    if not _PAKAN.search(q) or re.search(
            r"kenapa|mengapa|penyebab|analis|vaksin|obat|telur|produksi|saran|bagaimana|^\s*(?:ingat|catat)", q):
        return None
    kelompok = _kelompok(q, _sumber(session))
    if not kelompok:
        return None
    try:
        return _jawab(session, pesan, kelompok, rentang)
    except LookupError as exc:
        session.rollback()
        return str(exc)
    except Exception as exc:  # tampilkan sebab asli, jangan diteruskan ke model
        session.rollback()
        logger.exception("Gagal membaca pakan")
        return f"Gagal membaca data pakan: {type(exc).__name__}: {str(exc)[:300]}"


def tambah_pakan_muda(session: Session, pertanyaan: str, analisa: dict[str, Any]) -> None:
    """Untuk pertanyaan analisa (dijawab model): sertakan angka pasti pakan kecil/mini."""
    if not _PAKAN.search(pertanyaan.lower()):
        return
    for k in _kelompok(pertanyaan, _sumber(session)):
        data = hitung(session, k, pertanyaan)
        data["baris"] = [{k2: v for k2, v in r.items() if k2 not in ("gram", "ekor_hari", "stds")}
                         for r in data["baris"][:40]]
        analisa[f"pakan_ayam_{k}"] = data
