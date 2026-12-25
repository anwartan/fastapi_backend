"""Penjawab serbaguna: model hanya MENERJEMAHKAN pertanyaan, angka dihitung Python dari database."""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import date

from sqlalchemy import column, inspect, select as sa_select, table
from sqlmodel import Session

from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.mskanakayam import Mskanakayam
from app.services.farm.farm_ai_service import ask_farm_ai
from app.services.farm.farm_query_engine import _to_date
from app.services.farm.pakan_dewasa import tanggal_pakan
from app.services.farm.pakan_muda import _angka, _angka_id, _flag, _rapat

logger = logging.getLogger("farm_ai.universal")

SATUAN = {"pakan": "kg", "mati": "ekor", "sakit": "ekor", "jual": "ekor", "telur": "butir",
          "populasi": "ekor", "vaksin": "kali", "obat": "kali"}
KELOMPOK = {"kecil": "Ayam kecil", "mini": "Ayam mini", "besar": "Ayam besar"}
# (kelompok, pola tabel, {jenis: kolom})
SUMBER = (
    ("kecil", r"inpharanakayam", {"pakan": ("makanan", "jmlh1", "jmlh2"), "mati": ("mati",)}),
    ("mini", r"inpaya?m+ini", {"pakan": ("jmlhmkn", "jmlh", "jmlh1", "jmlh2"), "mati": ("jmlhklr",), "jual": ("jmlhjual",)}),
    ("besar", r"ayammkn", {"pakan": ("jmlh", "jmlh1")}),
    ("besar", r"ayamklr", {"mati": ("mati",), "sakit": ("sakit",), "jual": ("jual",)}),
    ("besar", r"telurpro", {"telur": ("jmlh",)}),
)
_DATA = re.compile(r"pakan|makan|mkn|mati|sakit|jual|telur|telor|butir|produksi|populasi|jumlah|ekor|vaksin|obat|"
                   r"kandang|kdg|mini|kcl|kecil|anak|total|berapa|brp|hitung|ayam|\b\d+[a-z]\b")
_AJARAN = re.compile(r"^\s*(?:ingat|catat|kode)\b|\b(?:ambil|baca)\w*\b.*\bdari\b.*\b(?:tabel|input|inp\w+)")

PROMPT = """Anda menerjemahkan pertanyaan peternak ayam (bahasa Indonesia, sering disingkat dan salah ketik) menjadi JSON.
Balas HANYA JSON:
{"jenis": [pakan|mati|sakit|jual|telur|populasi|vaksin|obat], "kelompok": [kecil|mini|besar], "aktif": bool,
 "kelas": null atau "A", "kandang": [], "id": [], "dari": null atau "YYYY-MM-DD", "sampai": null atau "YYYY-MM-DD",
 "sejak_anak_ayam": bool, "rinci": total|kandang|hari|bulan, "analisa": bool}
Aturan:
- "mini a" = kelompok mini kelas A. "kandang 9c" = kelompok besar, kandang ["9c"]. "anak ayam"/"kcl" = kecil.
- Kelompok tidak disebut = semua kelompok. aktif = true kecuali diminta riwayat atau kelompok lama.
- "dari waktu anak ayam"/"sejak awal" untuk mini = sejak_anak_ayam true, dari null.
- "minggu ini", "bulan lalu", dll. diubah menjadi tanggal. Total sepanjang masa: dari dan sampai null.
- analisa = true bila ditanya kenapa, saran, evaluasi, atau penilaian.
- Pertanyaan lanjutan ("kalau kecil?", "napa gt?") memakai pertanyaan sebelumnya.
- jenis = [] bila soal standar/pembanding/FI, jenis pakan tertentu (mis. A26), harga, stok gudang,
  mengajari atau mengoreksi, sapaan, atau bukan data di atas."""


def terjemahkan(pesan: str, sebelumnya: list[str], today: date) -> dict | None:
    isi = json.dumps({"hari_ini": today.isoformat(), "sebelumnya": sebelumnya[:3][::-1], "pertanyaan": pesan},
                     ensure_ascii=False)
    raw, _, _ = ask_farm_ai([{"role": "system", "content": PROMPT}, {"role": "user", "content": isi}],
                            tier="fast", timeout=15, effort="low")
    cocok = re.search(r"\{.*\}", raw, re.S)
    return json.loads(cocok[0]) if cocok else None


def _baca(session: Session, pola: str, kolom: tuple[str, ...]):
    """Baris mentah: (ID, tanggal, {kolom: nilai}). Nama kolom asli dicari otomatis."""
    ins = inspect(session.connection())
    nama = next((n for n in ins.get_table_names() if re.fullmatch(pola, _rapat(n))), None)
    if not nama:
        return
    asli = {_rapat(c["name"]): c["name"] for c in ins.get_columns(nama)}
    pakai = [c for c in dict.fromkeys(("id", "tgl", "bulan", *kolom)) if c in asli]
    for r in session.execute(sa_select(table(nama, *[column(asli[c]) for c in pakai]))).mappings():
        v = {c: r[asli[c]] for c in pakai}
        hari = _to_date(v.get("tgl")) or tanggal_pakan(v.get("tgl"), v.get("bulan"))
        yield int(_angka(v.get("id"))), hari, v


def hitung_spek(session: Session, s: dict, today: date) -> str | None:
    jenis = [j for j in s.get("jenis") or [] if j in SATUAN]
    if not jenis:
        return None
    kelompok = [k for k in s.get("kelompok") or [] if k in KELOMPOK] or list(KELOMPOK)
    aktif = s.get("aktif", True)
    kelas = str(s.get("kelas") or "").lower()
    bersih = lambda v: re.sub(r"kandang|kdg|[^a-z0-9]", "", str(v or "").lower())
    minta_kandang = {bersih(k) for k in s.get("kandang") or []}
    minta_id = {int(_angka(i)) for i in s.get("id") or []}
    dari = date.fromisoformat(s["dari"]) if s.get("dari") else None
    sampai = date.fromisoformat(s["sampai"]) if s.get("sampai") else today

    ayam = session.execute(sa_select(Ayam.__table__)).all()
    mini = {m.ID: m for m in session.execute(sa_select(Ayammini.__table__)).all()}
    batch = {b.ID: b for b in session.execute(sa_select(Mskanakayam.__table__)).all()}

    # Anggota tiap kelompok: {ID: (nama, porsi)}
    nama_mini = defaultdict(list)
    for a in ayam:
        if a.ID_Mini and str(a.Kandang or "").strip():
            nama_mini[a.ID_Mini].append(str(a.Kandang).strip())
    anggota: dict[str, dict[int, str]] = {k: {} for k in KELOMPOK}
    for a in ayam:
        n = str(a.Kandang or "").strip()
        if n and not kelas and (not minta_kandang or bersih(n) in minta_kandang):
            anggota["besar"][a.ID] = f"Kandang {n}"
    for i, m in mini.items():
        b = batch.get(m.ID_kcl)
        pos = _flag(m.PosAyamMini)
        if pos is None and b:
            pos = _flag(b.PosAyamMini)
        milik = {bersih(x) for x in nama_mini[i]}
        if aktif and not pos:
            continue
        sendiri = {str(x or "").strip().lower() for x in (m.Kelas, m.Ket)} - {""}
        if kelas and kelas not in (sendiri or {str((b.Kelas if b else "") or "").strip().lower()}):
            continue
        if minta_kandang and not milik & minta_kandang:
            continue
        anggota["mini"][i] = ", ".join(nama_mini[i]) or f"Mini ID {i}"
    for i, b in batch.items():
        if (aktif and not _flag(b.PosAyamKcl)) or (kelas and str(b.Kelas or "").strip().lower() != kelas) or minta_kandang:
            continue
        anggota["kecil"][i] = f"Anak ayam ID {i}"
    if minta_id:
        anggota = {k: {i: n for i, n in v.items() if i in minta_id} for k, v in anggota.items()}

    # Pakan anak ayam milik kelompok mini yang dipilih (dibagi bila satu bibit dipecah).
    porsi: dict[int, float] = {}
    if s.get("sejak_anak_ayam"):
        for i in anggota["mini"]:
            m = mini[i]
            total = sum(float(x.Jmlh or 0) for x in mini.values() if x.ID_kcl == m.ID_kcl)
            porsi[m.ID_kcl] = porsi.get(m.ID_kcl, 0) + (float(m.Jmlh or 0) / total if total else 1)

    fakta = []  # (jenis, kelompok, nama, tanggal, nilai)
    for kel, pola, peta in SUMBER:
        dipakai = kel in kelompok or (kel == "kecil" and porsi)
        perlu = [j for j in peta if j in jenis]
        if "populasi" in jenis:  # butuh catatan keluar
            perlu = list(peta)
        if not dipakai or not perlu:
            continue
        for rid, hari, v in _baca(session, pola, tuple(c for j in perlu for c in peta[j])):
            if kel == "kecil" and porsi:
                if rid not in porsi:
                    continue
                nama, bagi, kel_tampil = "Masa anak ayam", porsi[rid], "mini"
            elif rid in anggota[kel]:
                nama, bagi, kel_tampil = anggota[kel][rid], 1.0, kel
            else:
                continue
            for j in perlu:
                nilai = sum(_angka(v.get(c)) for c in peta[j]) * bagi
                if nilai:
                    fakta.append((j, kel_tampil, nama, hari, nilai))

    for j in ("vaksin", "obat"):
        if j not in jenis:
            continue
        for _, hari, v in _baca(session, "ayamvaksin", ("idkcl", "idmini", "idbsr", j)):
            teks = str(v.get(j) or "").strip()
            for kel, k in (("kecil", "idkcl"), ("mini", "idmini"), ("besar", "idbsr")):
                rid = int(_angka(v.get(k)))
                if teks and teks not in ("0", "-") and kel in kelompok and rid in anggota[kel]:
                    fakta.append((j, kel, f"{anggota[kel][rid]}: {teks}", hari, 1))
                    break

    bagian = []
    for j in jenis:
        if j == "populasi":
            bagian.append(_populasi(session, kelompok, anggota, mini, batch, sampai))
            continue
        baris = [f for f in fakta if f[0] == j and (f[3] is None or f[3] <= sampai) and (not dari or (f[3] and f[3] >= dari))]
        if not baris:
            semua = [f[3] for f in fakta if f[0] == j and f[3]]
            info = f" Data terakhir {max(semua).isoformat()}." if semua else ""
            bagian.append(f"**{j.title()}**: tidak ada catatan pada pilihan ini.{info}")
            continue
        tgl = [f[3] for f in baris if f[3]]
        isi = [f"## Total {j}: {_angka_id(sum(f[4] for f in baris))} {SATUAN[j]}"]
        if tgl:
            isi.append(f"Data {min(tgl).isoformat()} s.d. {max(tgl).isoformat()}")
        rinci = s.get("rinci")
        grup: dict[tuple, float] = defaultdict(float)
        for _, kel, nama, hari, nilai in baris:
            kunci = (hari.isoformat() if hari else "?") if rinci == "hari" else \
                    (hari.strftime("%Y-%m") if hari else "?") if rinci == "bulan" else f"{KELOMPOK[kel]} · {nama}"
            grup[(kunci,)] += nilai
        urut = sorted(grup.items())
        isi += [f"- {k[0]}: {_angka_id(n)} {SATUAN[j]}" for k, n in urut[-400:]]
        if len(urut) > 400:
            isi.append(f"_Ditampilkan 400 terakhir dari {len(urut)} baris; total tetap mencakup semua._")
        bagian.append("\n".join(isi))
    catatan = "\n\n_Hanya kelompok yang masih aktif._" if aktif else "\n\n_Termasuk kelompok yang sudah tidak aktif._"
    return "\n\n".join(bagian) + catatan


def _populasi(session, kelompok, anggota, mini, batch, sampai) -> str:
    hasil = []
    keluar = lambda pola, kolom: list(_baca(session, pola, kolom))
    if "kecil" in kelompok:
        rows = keluar("inpharanakayam", ("mati",))
        for i, nama in anggota["kecil"].items():
            b = batch[i]
            n = float(b.Jmlh or 0) + float(b.Bonus or 0) - sum(_angka(v.get("mati")) for r, h, v in rows if r == i and (not h or h <= sampai))
            n -= sum(float(m.Jmlh or 0) for m in mini.values() if m.ID_kcl == i)
            hasil.append((nama, max(n, 0)))
    if "mini" in kelompok:
        rows = keluar("inpaya?m+ini", ("jmlhklr", "jmlhjual"))
        for i, nama in anggota["mini"].items():
            n = float(mini[i].Jmlh or 0) - sum(_angka(v.get("jmlhklr")) + _angka(v.get("jmlhjual")) for r, h, v in rows if r == i and (not h or h <= sampai))
            hasil.append((nama, max(n, 0)))
    if "besar" in kelompok:
        ubah = defaultdict(list)
        for r, h, v in _baca(session, "perubahandataayam", ("jmlhskrg",)):
            if h and h <= sampai:
                ubah[r].append((h, _angka(v.get("jmlhskrg"))))
        rows = keluar("ayamklr", ("mati", "sakit", "jual"))
        for i, nama in anggota["besar"].items():
            if not ubah[i]:
                continue
            tgl, n = max(ubah[i])
            n -= sum(_angka(v.get(c)) for r, h, v in rows if r == i and h and tgl < h <= sampai for c in ("mati", "sakit", "jual"))
            hasil.append((nama, max(n, 0)))
    isi = [f"## Populasi: {_angka_id(sum(n for _, n in hasil))} ekor", f"Per {sampai.isoformat()}"]
    isi += [f"- {nama}: {_angka_id(n)} ekor" for nama, n in hasil[:60]]
    return "\n".join(isi)


def jawab_universal(session: Session, pesan: str, sebelumnya: list[str] | None = None,
                    rentang: tuple[date | None, date | None] | None = None, today: date | None = None) -> str | None:
    """None = biarkan alur lama yang menjawab (termasuk bila model penerjemah gagal)."""
    sebelumnya = list(sebelumnya or [])
    q = pesan.lower()
    if _AJARAN.search(q) or not (_DATA.search(q) or (len(q) < 40 and sebelumnya)):
        return None
    today = today or date.today()
    try:
        session.commit()  # lepas koneksi selama menunggu model
        spek = terjemahkan(pesan, sebelumnya, today)
        if not spek:
            return None
        if rentang and any(rentang):
            spek["dari"] = rentang[0].isoformat() if rentang[0] else None
            spek["sampai"] = rentang[1].isoformat() if rentang[1] else None
        angka = hitung_spek(session, spek, today)
    except Exception:
        session.rollback()
        logger.exception("Penjawab serbaguna gagal")
        return None
    if not angka or not spek.get("analisa"):
        return angka
    try:
        session.commit()
        ulasan, _, _ = ask_farm_ai([
            {"role": "system", "content": "Analisa data peternakan ini dalam bahasa Indonesia: kesimpulan, dugaan "
             "penyebab (tandai sebagai dugaan), dan tindakan. Maksimal 120 kata. Jangan menambah angka baru."},
            {"role": "user", "content": f"Pertanyaan: {pesan}\n\n{angka[:6000]}"}], tier="fast", timeout=25, effort="low")
        return f"{ulasan}\n\n{angka}"
    except Exception:
        logger.exception("Ulasan gagal")
        return angka
