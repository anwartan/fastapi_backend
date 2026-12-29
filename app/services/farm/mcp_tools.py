"""Tools Farm AI sebagai server MCP. Semua angka dihitung Python dari database.

Dipakai di dalam proses FastAPI oleh agent.py (tanpa jaringan tambahan).
"""
from __future__ import annotations

import inspect
import json
import logging
import re
from collections import defaultdict
from contextvars import ContextVar
from datetime import date
from types import SimpleNamespace

from pydantic import create_model
from sqlalchemy import column, select as sa_select, table
from sqlmodel import Session, select

from app.database import engine_db
from app.model.farm.ai_memory import FarmAIKnowledge
from app.model.farm.ayam import Ayam
from app.model.farm.ayammkn import Ayammkn
from app.model.farm.ayammini import Ayammini
from app.model.farm.mskanakayam import Mskanakayam
from app.services.farm.global_learning import contribute_global_learning
from app.services.farm import pakan_muda as pm
from app.services.farm.pakan_dewasa import _angka, tanggal_pakan

USER_KEY: ContextVar[str] = ContextVar("farm_tool_user", default="")


class _RegistriLokal:
    """Pengganti FastMCP bila paket `mcp` belum terpasang: tool dan skemanya sama."""

    def __init__(self):
        self._tool = {}

    def tool(self):
        def daftar(fn):
            isian = {n: (p.annotation, ... if p.default is p.empty else p.default)
                     for n, p in inspect.signature(fn, eval_str=True).parameters.items()}
            self._tool[fn.__name__] = (fn, create_model(fn.__name__ + "Args", **isian))
            return fn
        return daftar

    async def list_tools(self):
        return [SimpleNamespace(name=n, description=inspect.getdoc(f), inputSchema=m.model_json_schema())
                for n, (f, m) in self._tool.items()]

    async def call_tool(self, nama, argumen):
        fn, model = self._tool[nama]
        return [SimpleNamespace(text=str(fn(**dict(model(**argumen)))))]


MCP_SDK_AVAILABLE = False
try:
    # Farm AI memakai API FastMCP SDK v1; dependency dipin <2 pada
    # requirements-farm-ai-mcp.txt agar tidak diam-diam jatuh ke registry lokal.
    from mcp.server.fastmcp import FastMCP

    mcp = FastMCP("ternak-farm")
    MCP_SDK_AVAILABLE = True
except ImportError:
    logging.getLogger("farm_ai.mcp").warning(
        "MCP SDK v1 tidak tersedia. Registry lokal hanya mode development; "
        "pasang requirements-farm-ai-mcp.txt untuk menjalankan MCP SDK."
    )
    mcp = _RegistriLokal()


def _tgl(teks: str) -> date | None:
    return date.fromisoformat(teks) if teks else None


def _rapi(v) -> str:
    return "".join(c for c in str(v or "").lower().replace("kandang", "").replace("mini", "") if c.isalnum())


def _json(data) -> str:
    return json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":"))


def _nama_kandang(s: Session) -> tuple[list, dict[int, list[str]]]:
    ayam = s.execute(sa_select(Ayam.__table__)).all()
    per_mini = defaultdict(list)
    for a in ayam:
        if a.ID_Mini and str(a.Kandang or "").strip():
            per_mini[a.ID_Mini].append(str(a.Kandang).strip())
    return ayam, per_mini


@mcp.tool()
def daftar_kandang() -> str:
    """Daftar kandang besar, kelompok mini, dan bibit anak ayam beserta posisi aktif. Pakai bila nama kandang/kelas tidak jelas."""
    with Session(engine_db) as s:
        ayam, per_mini = _nama_kandang(s)
        return _json({
            "kandang_besar": [str(a.Kandang).strip() for a in ayam if str(a.Kandang or "").strip()],
            "mini": [{"id": m.ID, "kelas": m.Kelas, "ket": m.Ket, "aktif": pm._flag(m.PosAyamMini),
                      "kandang": per_mini.get(m.ID)}
                     for m in s.execute(sa_select(Ayammini.__table__)).all() if pm._flag(m.PosAyamMini) is not False],
            "anak_ayam": [{"id": b.ID, "kelas": b.Kelas, "masuk": b.TglMsk}
                          for b in s.execute(sa_select(Mskanakayam.__table__)).all() if pm._flag(b.PosAyamKcl)],
        })


@mcp.tool()
def pakan_ayam_muda(kelompok: str, kelas: str = "", kandang: str = "", dari: str = "", sampai: str = "",
                    termasuk_masa_anak: bool = True, hanya_aktif: bool = True) -> str:
    """Pakan ayam mini atau anak ayam (kecil): total DAN rincian per jenis pakan (A26, L14, dst).

    kelompok: "mini" atau "kecil". kelas: huruf, mis. "A" untuk "mini a". dari/sampai: YYYY-MM-DD, kosong = semua data.
    termasuk_masa_anak: untuk mini, ikutkan pakan bibit yang sama sewaktu masih anak ayam (dilaporkan terpisah).
    """
    if kelompok not in ("mini", "kecil"):
        return _json({"error": "kelompok harus mini atau kecil"})
    rentang = (_tgl(dari), _tgl(sampai))
    with Session(engine_db) as s:
        _, per_mini = _nama_kandang(s)
        mini = {m.ID: m for m in s.execute(sa_select(Ayammini.__table__)).all()}
        batch = {b.ID: b for b in s.execute(sa_select(Mskanakayam.__table__)).all()}
        kelas_r = kelas.strip().lower()

        pilih: dict[int, float] = {}  # id -> porsi
        if kelompok == "mini":
            for i, m in mini.items():
                b = batch.get(m.ID_kcl)
                pos = pm._flag(m.PosAyamMini)
                if pos is None and b:
                    pos = pm._flag(b.PosAyamMini)
                if hanya_aktif and not pos:
                    continue
                # kelas milik kelompok mini sendiri; kelas bibit hanya dipakai bila mini belum diberi kelas
                sendiri = {str(x or "").strip().lower() for x in (m.Kelas, m.Ket)} - {""}
                if kelas_r and kelas_r not in (sendiri or {str((b.Kelas if b else "") or "").strip().lower()}):
                    continue
                if kandang and _rapi(kandang) not in {_rapi(n) for n in per_mini.get(i, [])}:
                    continue
                pilih[i] = 1.0
        else:
            for i, b in batch.items():
                if hanya_aktif and not pm._flag(b.PosAyamKcl):
                    continue
                if kelas_r and str(b.Kelas or "").strip().lower() != kelas_r:
                    continue
                pilih[i] = 1.0
        if not pilih:
            return _json({"hasil": "tidak ada kelompok yang cocok", "petunjuk": "cek daftar_kandang"})

        fase = [(kelompok, pilih)]
        if kelompok == "mini" and termasuk_masa_anak:
            porsi: dict[int, float] = defaultdict(float)
            for i in pilih:
                m = mini[i]
                saudara = sum(float(x.Jmlh or 0) for x in mini.values() if x.ID_kcl == m.ID_kcl)
                porsi[m.ID_kcl] += float(m.Jmlh or 0) / saudara if saudara else 1.0
            fase.insert(0, ("kecil", porsi))

        hasil, total_jenis, catatan = [], defaultdict(float), []
        for nama_fase, anggota in fase:
            h = pm.hitung(s, nama_fase, "sejak riwayat", rentang=rentang if any(rentang) else None)
            if h["catatan_jenis"]:
                catatan.append(h["catatan_jenis"])
            for r in h["baris"]:
                bagi = anggota.get(r["id"])
                if bagi is None:
                    continue
                jenis = {n: round(kg * bagi, 2) for n, kg in r["rincian_per_jenis_kg"].items()}
                for n, kg in jenis.items():
                    total_jenis[n] += kg
                hasil.append({
                    "fase": "masa anak ayam" if nama_fase == "kecil" else "masa mini",
                    "id": r["id"], "kandang": r["kandang"], "tanggal": r["tanggal"],
                    "kg_per_jenis": jenis, "total_kg": round(r["total_kg"] * bagi, 2),
                })
        return _json({
            "total_kg": round(sum(r["total_kg"] for r in hasil), 2),
            "total_kg_per_jenis": {n: round(v, 2) for n, v in total_jenis.items()},
            "rincian": hasil, "catatan": catatan,
        })


@mcp.tool()
def pakan_ayam_besar(kandang: str = "", dari: str = "", sampai: str = "") -> str:
    """Pakan ayam besar/dewasa (kg) per kandang dan per jenis pakan. kandang kosong = semua. Tanggal YYYY-MM-DD."""
    awal, akhir = _tgl(dari), _tgl(sampai) or date.today()
    with Session(engine_db) as s:
        kode = pm._kode_pakan(s)
        ket = table("ketayammkn", column("ID_ayam"), column("Tgl"), column("Jenis"))
        riwayat = defaultdict(list)
        for x in s.execute(sa_select(ket)).mappings():
            nama, hari = pm._nama_pakan(x["Jenis"], kode), tanggal_pakan(x["Tgl"])
            if nama and hari:
                riwayat[int(_angka(x["ID_ayam"]))].append((hari, nama))
        for isi in riwayat.values():
            isi.sort(key=lambda v: v[0])
        nama_kandang = {a.ID: str(a.Kandang or "").strip() for a in s.execute(sa_select(Ayam.__table__)).all()}
        data = defaultdict(lambda: defaultdict(float))
        tanggal = []
        for x in s.execute(sa_select(Ayammkn.__table__)).all():
            hari, rid = tanggal_pakan(x.Tgl, x.Bulan), int(_angka(x.ID))
            nk = nama_kandang.get(rid)
            if not hari or not nk or hari > akhir or (awal and hari < awal):
                continue
            if kandang and _rapi(kandang) != _rapi(nk):
                continue
            berlaku = next((j for t, j in reversed(riwayat.get(rid, [])) if t <= hari), "belum tercatat")
            tanggal.append(hari)
            for jenis, kg in ((berlaku, _angka(x.Jmlh)), (pm._nama_pakan(x.Jns1, kode) or berlaku, _angka(x.Jmlh1))):
                if kg:
                    data[nk][jenis] += kg
        total = defaultdict(float)
        for per in data.values():
            for j, kg in per.items():
                total[j] += kg
        return _json({
            "data": f"{min(tanggal)} s.d. {max(tanggal)}" if tanggal else None,
            "total_kg": round(sum(total.values()), 2),
            "total_kg_per_jenis": {j: round(v, 2) for j, v in total.items()},
            "per_kandang_urut_terbesar": [
                {"kandang": k, "total_kg": round(sum(per.values()), 2),
                 "per_jenis": {j: round(v, 2) for j, v in per.items()}}
                for k, per in sorted(data.items(), key=lambda x: -sum(x[1].values()))],
        })


@mcp.tool()
def total_produksi_kandang(kandang: str, dari: str = "", sampai: str = "") -> str:
    """Hitung TOTAL BUTIR TELUR AKTUAL dari Telurpro.Jmlh untuk satu kandang.
    Gunakan untuk pertanyaan berapa total telur/produksi kandang tertentu, sejak awal,
    sepanjang masa, dari awal sampai sekarang, atau rentang tanggal tertentu.
    Tanggal YYYY-MM-DD; tanggal kosong berarti seluruh histori sampai hari ini.
    Jangan gunakan bandingkan_produksi untuk menjawab total aktual saja.
    """
    from app.model.farm.telurpro import Telurpro
    from app.services.farm.farm_query_engine import _to_date

    nama = _rapi(kandang)
    if not nama:
        return "Nama kandang wajib disebutkan."
    awal, akhir = _tgl(dari), _tgl(sampai) or date.today()
    if awal and awal > akhir:
        return "Rentang tanggal tidak valid: tanggal awal melewati tanggal akhir."
    with Session(engine_db) as s:
        ayam_rows = s.execute(sa_select(Ayam.__table__).where(Ayam.Kandang.is_not(None))).all()
        selected = [a for a in ayam_rows if _rapi(a.Kandang) == nama]
        if not selected:
            return _json({"status": "not_found", "kandang": kandang,
                          "message": "Kandang tidak ditemukan pada data Ayam.Kandang."})
        mini_by_id = {m.ID: m for m in s.execute(sa_select(Ayammini.__table__)).all()}
        batch_by_id = {b.ID: b for b in s.execute(sa_select(Mskanakayam.__table__)).all()}
        masuk_by_ayam = {}
        for a in selected:
            mini = mini_by_id.get(a.ID_Mini)
            batch = batch_by_id.get(mini.ID_kcl) if mini else None
            masuk_by_ayam[int(a.ID)] = _to_date(batch.TglMsk) if batch else None
        ids = list(masuk_by_ayam)
        stmt = sa_select(Telurpro.__table__).where(
            Telurpro.ID.in_(ids), Telurpro.Tgl <= akhir
        )
        if awal:
            stmt = stmt.where(Telurpro.Tgl >= awal)
        rows = s.execute(stmt).all()
        valid = []
        skipped_missing_entry = 0
        for row in rows:
            hari = _to_date(row.Tgl)
            masuk = masuk_by_ayam.get(int(row.ID))
            if hari is None or row.Jmlh is None:
                continue
            if masuk is None:
                skipped_missing_entry += 1
                continue  # tanggal masuk tidak diketahui: jangan campurkan histori yang tak terverifikasi
            if hari < masuk or (awal and hari < awal):
                continue
            valid.append((row, hari))
        total = sum(int(r.Jmlh) for r, _ in valid)
        if not valid:
            return _json({"status": "no_data", "kandang": kandang,
                          "periode": {"dari": awal.isoformat() if awal else "awal histori",
                                      "sampai": akhir.isoformat()},
                          "message": "Tidak ada catatan produksi telur pada kandang dan periode tersebut. "
                                     "Ini bukan berarti produksinya nol."})
        return _json({
            "status": "ok", "kandang": kandang,
            "total_butir": total, "jumlah_catatan": len(valid),
            "periode_data_tersedia": {
                "dari": min(d for _, d in valid).isoformat(),
                "sampai": max(d for _, d in valid).isoformat(),
            },
            "filter_periode": {"dari": awal.isoformat() if awal else "awal histori",
                               "sampai": akhir.isoformat()},
            "sumber": "Telurpro.Jmlh; ID ayam terhubung ke Ayam.Kandang saat ini dan tanggal produksi tidak mendahului tanggal masuk batch ayam.",
        })


@mcp.tool()
def rekap(jenis: list[str], kelompok: list[str] | None = None, kelas: str = "", kandang: list[str] | None = None,
          dari: str = "", sampai: str = "", rinci: str = "total", hanya_aktif: bool = True, urut: str = "") -> str:
    """Rekap mati, sakit, jual, telur, populasi, vaksin, obat.

    jenis: pilihan dari [mati,sakit,jual,telur,populasi,vaksin,obat]. kelompok: [kecil,mini,besar], kosong = semua.
    rinci: total | kandang | hari | bulan. Tanggal YYYY-MM-DD, kosong = semua data. urut: "terbesar" atau "terkecil" bila diminta diurutkan.
    """
    from app.services.farm.universal import hitung_spek

    if "pakan" in jenis:
        return "Pakan tidak lewat rekap. Pakai pakan_ayam_muda (mini/kecil) atau pakan_ayam_besar: hasilnya per jenis."

    spek = {"jenis": jenis, "kelompok": kelompok or [], "kelas": kelas, "kandang": kandang or [],
            "dari": dari or None, "sampai": sampai or None, "rinci": rinci, "aktif": hanya_aktif}
    with Session(engine_db) as s:
        teks = hitung_spek(s, spek, date.today()) or "Tidak ada jenis yang dikenali."
    return _urutkan(teks, urut) if urut in ("terbesar", "terkecil") else teks


def _urutkan(teks: str, urut: str) -> str:
    """Urutkan setiap blok baris "- nama: angka satuan" (format angka Indonesia)."""
    def nilai(baris: str) -> float:
        m = re.search(r":\s*\**([\d.]+(?:,\d+)?)", baris)
        return float(m.group(1).replace(".", "").replace(",", ".")) if m else 0.0

    hasil: list[str] = []
    blok: list[str] = []
    for baris in [*teks.split("\n"), None]:
        if baris is not None and baris.startswith("- "):
            blok.append(baris)
            continue
        hasil += sorted(blok, key=nilai, reverse=urut == "terbesar")
        blok = []
        if baris is not None:
            hasil.append(baris)
    return "\n".join(hasil)


@mcp.tool()
def fi_dan_vaksin(pertanyaan: str) -> str:
    """Feed intake (gram/ekor/hari) ayam besar vs standar, serta vaksin/obat, per kandang.

    pertanyaan: kalimat lengkap, mis. "FI semua kandang umur 30 minggu" atau "FI kandang 9C 14 hari terakhir".
    """
    from app.services.farm.farm_metrics import tambah_pakan_vaksin
    from app.services.farm.farm_query_engine import _find_house, _house_directory, _period_from_question

    with Session(engine_db) as s:
        periode = _period_from_question(pertanyaan, date.today())
        konteks = {
            "period": {"start": periode[0].isoformat(), "end": periode[1].isoformat()} if periode
            else {"end": date.today().isoformat()},
            "selected_kandang": _find_house(pertanyaan, _house_directory(s)[0]),
        }
        analisa: dict = {}
        tambah_pakan_vaksin(s, "pakan vaksin " + pertanyaan, konteks, analisa)
        analisa.pop("catatan_penting", None)
        return _json(analisa)


@mcp.tool()
def standar_produksi(tanggal: str = "") -> str:
    """Produksi telur aktual tiap kandang dibanding standar (datapembanding) pada satu tanggal YYYY-MM-DD."""
    from app.services.farm.produksi_standar import hitung, ringkas

    with Session(engine_db) as s:
        return _json(ringkas(hitung(s, _tgl(tanggal) or date.today(), USER_KEY.get())))


@mcp.tool()
def analisa_produksi(pertanyaan: str) -> str:
    """Tren produksi telur, perbandingan antar kandang/seumuran, kematian dan pakan terkait.

    Pakai untuk "naik/turun", "bandingkan kandang", "kenapa". pertanyaan: kalimat lengkap dengan kandang dan periode.
    """
    from app.services.farm.farm_analytics import build_precomputed_analytics
    from app.services.farm.farm_query_engine import build_question_context
    from app.services.farm.tahan_timeout import buang_rincian

    with Session(engine_db) as s:
        konteks = build_question_context(session=s, question=pertanyaan, days=None)
        return _json(buang_rincian(build_precomputed_analytics(konteks), pertanyaan))


@mcp.tool()
def bandingkan_produksi(dari: str = "", sampai: str = "", kandang: str = "") -> str:
    """Total produksi telur AKTUAL vs PEMBANDING (datapembanding) per kandang untuk satu periode, dengan selisih.

    Pakai untuk "total produksi vs pembanding", "selisih", "lebih/kurang". Tanggal YYYY-MM-DD; dari kosong = sejak
    ayam yang sekarang masuk. Satu tanggal: isi dari = sampai. Hasilnya sudah siap tampil: salin apa adanya.
    """
    from app.services.farm import produksi_standar as ps
    from app.services.farm.farm_query_engine import _to_date

    awal, akhir = _tgl(dari), _tgl(sampai) or date.today()
    with Session(engine_db) as s:
        std = ps.load_standard(s)
        if not std:
            return "Tabel datapebanding masih kosong."
        ayam = sorted((a for a in s.execute(sa_select(Ayam.__table__)).all() if str(a.Kandang or "").strip()),
                      key=lambda a: (a.Indexing is None, a.Indexing, a.ID))
        mini = {m.ID: m for m in s.execute(sa_select(Ayammini.__table__)).all()}
        batch = {b.ID: b for b in s.execute(sa_select(Mskanakayam.__table__)).all()}
        ubah, keluar, telur = defaultdict(list), defaultdict(list), defaultdict(lambda: defaultdict(list))
        for r in s.execute(sa_select(ps.PerubahanDataAyam.__table__)).all():
            d = _to_date(r.Tgl)
            if d and r.JmlhSkrg is not None:
                ubah[r.ID].append((d, int(r.JmlhSkrg)))
        for r in s.execute(sa_select(ps.Ayamklr.__table__)).all():
            d = _to_date(r.Tgl)
            if d:
                keluar[r.ID].append((d, (r.mati or 0) + (r.sakit or 0) + (r.jual or 0)))
        # Dorong filter periode ke MariaDB. Tanpa ini pertanyaan satu hari tetap
        # memuat seluruh histori Telurpro ke RAM sebelum menyaring di Python.
        telur_stmt = sa_select(ps.Telurpro.__table__).where(ps.Telurpro.Tgl <= akhir)
        if awal is not None:
            telur_stmt = telur_stmt.where(ps.Telurpro.Tgl >= awal)
        for r in s.execute(telur_stmt).all():
            d = _to_date(r.Tgl)
            if d and d <= akhir and (awal is None or d >= awal) and r.Jmlh is not None:
                telur[r.ID][d].append(r)

        baris, lewat, tanpa = [], 0, []
        dipakai: list[date] = []
        for a in ayam:
            m = mini.get(a.ID_Mini)
            b = batch.get(m.ID_kcl) if m else None
            masuk = _to_date(b.TglMsk) if b else None
            if not masuk:
                tanpa.append(str(a.Kandang).strip())
                continue
            aktual = standar = 0
            for d, isi in sorted(telur.get(a.ID, {}).items()):
                if (awal and d < awal) or d < masuk:
                    continue
                st = ps.standard_for_age(std, (d - masuk).days)
                sebelum = [x for x in ubah.get(a.ID, []) if x[0] <= d]
                pop = None
                if sebelum:
                    tgl_ubah, jumlah = max(sebelum, key=lambda x: x[0])
                    pop = max(0, jumlah - sum(n for t, n in keluar.get(a.ID, []) if tgl_ubah < t <= d))
                else:
                    r = isi[-1]
                    if r.Jmlh and r.Persen:
                        pop = round(r.Jmlh * 100 / (r.Persen * (100 if r.Persen <= 1.5 else 1)))
                    elif m.Jmlh:
                        pop = m.Jmlh
                if pop is None or st["persen"] is None:
                    lewat += 1
                    continue
                dipakai.append(d)
                aktual += sum(x.Jmlh for x in isi)
                standar += round(pop * st["persen"] / 100)
            if aktual or standar:
                baris.append((str(a.Kandang).strip(), aktual, standar))
    if kandang:
        baris = [x for x in baris if _rapi(x[0]) == _rapi(kandang)]
    if not baris:
        return "Tidak ada data produksi yang bisa dibandingkan pada periode itu."

    def fmt(n: int) -> str:
        return f"{n:,}".replace(",", ".")

    def tanda(n: int) -> str:
        return f"🟢 +{fmt(n)}" if n > 0 else f"🔴 -{fmt(-n)}" if n < 0 else "⚪ 0"

    jml_a, jml_s = sum(x[1] for x in baris), sum(x[2] for x in baris)
    teks = [f"## Total selisih: {tanda(jml_a - jml_s)} butir",
            f"Aktual {fmt(jml_a)} · Pembanding {fmt(jml_s)}",
            f"Data {min(dipakai)} s.d. {max(dipakai)}, hanya hari yang telurnya sudah diinput.",
            "", "No. Kandang: aktual / pembanding (selisih)"]
    teks += [f"- {i}. 🏠 **{n}**: {fmt(x)} / {fmt(y)} ({tanda(x - y)})" for i, (n, x, y) in enumerate(baris, 1)]
    teks += ["", "🟢 lebih · 🔴 kurang · ⚪ sama",
             "Dihitung untuk ayam yang sekarang ada (sejak tanggal masuknya), bukan ayam periode sebelumnya."]
    if tanpa:
        teks.append(f"Tidak ikut (tanggal masuk ayam tidak diketahui): {', '.join(tanpa)}")
    if lewat:
        teks.append(f"{lewat} hari-kandang dilewati karena populasi atau standar kosong.")
    return "\n".join(teks)


# ------------------------------------------------------------------- belajar
def pelajaran(session: Session, user_key: str) -> list[FarmAIKnowledge]:
    return list(session.exec(select(FarmAIKnowledge).where(
        FarmAIKnowledge.Category == f"pelajaran:{user_key}"[:100], FarmAIKnowledge.Status == "active",
    ).order_by(FarmAIKnowledge.ID.desc()).limit(30)).all())


def tambah_pelajaran(session: Session, user_key: str, isi: str) -> None:
    isi = " ".join(isi.split())[:500]
    if not isi or any(p.Content.lower() == isi.lower() for p in pelajaran(session, user_key)):
        return
    session.add(FarmAIKnowledge(Title=isi[:100], Content=isi,
                                Category=f"pelajaran:{user_key}"[:100], CreatedBy=user_key))


@mcp.tool()
def simpan_pelajaran(isi: str) -> str:
    """Simpan koreksi atau aturan dari pengguna agar dipakai di percakapan berikutnya.

    Panggil SETIAP kali pengguna bilang jawaban salah dan menjelaskan yang benar, atau mengajarkan cara hitung.
    isi: satu aturan umum yang jelas, bukan angka sesaat.
    """
    user_key = USER_KEY.get()
    if not user_key:
        return "gagal: identitas akun Farm tidak tersedia; pelajaran tidak disimpan."
    with Session(engine_db) as s:
        tambah_pelajaran(s, user_key, isi)
        global_result = {"status": "unavailable"}
        try:
            with s.begin_nested():
                global_result = contribute_global_learning(
                    s, user_key=user_key, correction=isi, category="operasional"
                )
        except Exception:
            logging.getLogger("farm_ai.mcp").exception(
                "Pelajaran pribadi tersimpan; kontribusi global gagal."
            )
        s.commit()
    return _json({
        "status": "tersimpan_pribadi",
        "global_learning": global_result,
        "keterangan": (
            "Aturan pribadi langsung tersedia pada chat berikutnya. "
            "Pengetahuan global baru aktif setelah minimal 2 akun berbeda memberi koreksi generik yang sama."
        ),
    })


@mcp.tool()
def hapus_pelajaran(id: int) -> str:
    """Nonaktifkan pelajaran yang ternyata keliru (id ada di daftar pelajaran)."""
    with Session(engine_db) as s:
        baris = s.get(FarmAIKnowledge, id)
        if not baris or baris.Category != f"pelajaran:{USER_KEY.get()}"[:100]:
            return "id tidak ditemukan"
        baris.Status = "inactive"
        s.add(baris)
        s.commit()
    return "dihapus"


@mcp.tool()
def ajari_sumber_pakan(pesan: str) -> str:
    """Ubah tabel sumber pakan atau nama kode pakan bila pengguna memintanya.

    pesan: "pakan ayam mini ambil dari tabel X kolom A, B" atau "kode pakan 1 = A26, 2 = L14".
    """
    with Session(engine_db) as s:
        return (pm._ajar_kode(s, pesan, USER_KEY.get()) or pm._pelajari(s, pesan, USER_KEY.get(), [])
                or "Format tidak dikenali.")
