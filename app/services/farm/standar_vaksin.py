"""Standar vaksin & evaluator jadwal (deterministik, tanpa token AI).

Membaca aturan teks bebas langsung dari tabel ``standard_vaksin`` setiap kali
dipanggil, sehingga perubahan isi tabel langsung berlaku pada Vaksin Monitor,
Scan Kejanggalan, maupun konteks AI.

Mendukung dua pola utama:
1. Berbasis umur langsung, contoh:
   - "8 day vaksin ND AI Kill"
   - "umur 14 hari vaksin Gumboro A. Source PT. Medion"
2. Berbasis jeda hari setelah vaksin acuan, contoh:
   - "5 days setelah Vaksin ND LS Live di 40 an day baru vaksin IB 120 - IB Varian.
      Source IB 120 dari PT.Medion dan IB Varian dari PT.Ceva"

Catatan anti-"ratusan hari":
- Jadwal yang sudah lewat jauh melewati ``MAX_OVERDUE_DAYS`` (default 30 hari)
  tidak dimunculkan sebagai peringatan aktif agar ayam dewasa/layer yang riwayat
  masa kecilnya tidak tercatat tidak memunculkan status terlambat ratusan hari.
- Riwayat vaksin fase kecil (ID_Kcl) dan mini (ID_Mini) tetap diwariskan ke
  kelompok turunannya.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import MetaData, Table, select as sa_select
from sqlmodel import Session

from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.datakandang import Datakandang
from app.model.farm.mskanakayam import Mskanakayam
from app.services.farm import pakan_muda as pm
from app.services.farm.farm_query_engine import _to_date

MAX_OVERDUE_DAYS = 30
UPCOMING_DAYS = 14
AGE_MATCH_TOLERANCE_EARLY = 7
ANCHOR_WINDOW_BEFORE = 20
ANCHOR_WINDOW_AFTER = 60

_NOISE_WORDS = (
    "vaksin",
    "vaccine",
    "baru",
    "lalu",
    "kemudian",
    "source",
    "sumber",
    "dari",
    "di",
    "pada",
    "umur",
    "usia",
    "hari",
    "day",
    "days",
    "an",
)


def _kunci(v: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(v or "").lower()).replace("kandang", "")


def _id(v: Any) -> str:
    teks = str(v if v is not None else "").strip()
    if teks.endswith(".0"):
        teks = teks[:-2]
    return "" if teks in ("", "0", "None", "null") else teks


def _date_iso(v: Any) -> str | None:
    d = _to_date(v)
    return d.isoformat() if d else None


def _norm_tokens(text: str) -> list[str]:
    """Tokenisasi nama vaksin yang konsisten (mis. 'IB-120' -> ['ib', '120'])."""
    cleaned = str(text or "").lower()
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned)
    # Pisahkan huruf & angka yang menempel (mis. 'ib120' -> 'ib 120', 'ndls' -> 'ndls')
    cleaned = re.sub(r"([a-z]+)(\d+)", r"\1 \2", cleaned)
    cleaned = re.sub(r"(\d+)([a-z]+)", r"\1 \2", cleaned)
    return [t for t in cleaned.split() if t]


def _clean_vaccine_name(raw: str) -> str:
    """Rapikan nama vaksin hasil potongan regex."""
    text = str(raw or "").strip()
    # Buang kalimat source/sumber jika masih menempel
    text = re.split(r"(?i)(?:[.;,]\s*)?\b(?:source|sumber)\b", text)[0]
    # Buang keterangan dalam kurung seperti (PT. Medion)
    text = re.sub(r"\([^)]*PT\.?[^)]*\)", "", text, flags=re.IGNORECASE)
    text = re.sub(r"(?i)^(?:baru\s+|lalu\s+|kemudian\s+)?(?:di\s+)?(?:vaksin(?:asi)?|vaccine)\s+", "", text)
    text = re.sub(r"(?i)\s+(?:pada\s+|di\s+)?(?:umur\s+|usia\s+)?\d{1,3}\s*(?:-?\s*an\s*)?(?:hari|days?)\b.*$", "", text)
    text = re.sub(r"(?i)\s+(?:artinya|ket(?:erangan)?|note|catatan)\b.*$", "", text)
    text = text.strip(" \t\r\n.,;:-/")
    return re.sub(r"\s+", " ", text)


def _split_target_vaccines(raw: str) -> list[str]:
    """Pisahkan kombinasi vaksin seperti 'IB 120 - IB Varian' menjadi daftar."""
    cleaned = _clean_vaccine_name(raw)
    if not cleaned:
        return []
    # Pisah menggunakan ' - ', ' / ', ' + ', ' dan ', ',', ' & '
    parts = re.split(r"\s+(?:[-+/&]|dan|and)\s+|\s*[,;/+]\s*", cleaned, flags=re.IGNORECASE)
    hasil: list[str] = []
    seen: set[str] = set()
    for part in parts:
        name = _clean_vaccine_name(part)
        if not name or len(name) < 2:
            continue
        key = name.casefold()
        if key in _NOISE_WORDS or key in seen:
            continue
        seen.add(key)
        hasil.append(name)
    return hasil if hasil else ([cleaned] if len(cleaned) >= 2 else [])


def _extract_sources(text: str, target_vaccines: list[str]) -> dict[str, str]:
    """Ekstrak pasangan nama vaksin -> produsen PT. dari teks bebas."""
    sources: dict[str, str] = {}
    if not text:
        return sources

    # 1. Pola eksplisit: "Source IB 120 dari PT.Medion dan IB Varian dari PT.Ceva"
    source_block_match = re.search(r"(?i)\b(?:source|sumber)\b[\s:.-]*(.+)", text)
    search_area = source_block_match.group(1) if source_block_match else text

    # Cari pasangan "<nama> dari PT. <produsen>"
    for match in re.finditer(
        r"([A-Za-z0-9][A-Za-z0-9\s\-/+]{1,35}?)\s+(?:dari|by|oleh)\s+PT\.?\s*([A-Za-z0-9][A-Za-z0-9.\-]*)",
        search_area,
        flags=re.IGNORECASE,
    ):
        left_raw = match.group(1).strip(" \t\r\n.,;:-")
        left_raw = re.sub(r"(?i)^(?:dan|and|serta)\s+", "", left_raw).strip()
        company = match.group(2).strip(" \t\r\n.,;:-")
        if not company:
            continue
        company_fmt = f"PT. {company}"
        left_norm = " ".join(_norm_tokens(left_raw))
        matched_target = None
        for tv in target_vaccines:
            tv_norm = " ".join(_norm_tokens(tv))
            if tv_norm and (tv_norm == left_norm or tv_norm in left_norm or left_norm in tv_norm):
                matched_target = tv
                break
        if matched_target:
            sources[matched_target] = company_fmt

    # 2. Fallback per target: cari PT. terdekat setelah/sebelum nama vaksin
    for tv in target_vaccines:
        if tv in sources:
            continue
        escaped = re.escape(tv).replace(r"\ ", r"\s*[-/]?\s*")
        patterns = (
            rf"(?i){escaped}[^\n.;]{{0,40}}?\bPT\.?\s*([A-Za-z0-9][A-Za-z0-9.\-]*)",
            rf"(?i)\bPT\.?\s*([A-Za-z0-9][A-Za-z0-9.\-]*)[^\n.;]{{0,25}}?{escaped}",
        )
        for pattern in patterns:
            m = re.search(pattern, search_area)
            if m:
                company = m.group(1).strip(" \t\r\n.,;:-")
                if company:
                    sources[tv] = f"PT. {company}"
                    break

    # 3. Jika hanya ada 1 target vaksin dan ada 1 "PT. X" tanpa pasangan spesifik
    if len(target_vaccines) == 1 and target_vaccines[0] not in sources:
        all_pt = re.findall(r"(?i)\bPT\.?\s*([A-Za-z0-9][A-Za-z0-9.\-]*)", search_area)
        if len(set(p.lower() for p in all_pt)) == 1 and all_pt:
            sources[target_vaccines[0]] = f"PT. {all_pt[0].strip(' .,-')}"

    return sources


def cocok_nama_vaksin(target: str, record_text: str) -> bool:
    """Cocokkan nama vaksin standar dengan catatan lapangan secara akurat.

    Contoh cocok:
    - 'ND AI Kill' <-> 'ND-AI Kill', 'ND+AI Kill', 'NDAI Kill', 'ND AI'
    - 'ND LS Live' <-> 'ND-LS Live', 'NDLS Live', 'ND Lasota Live', 'ND LS'
    - 'IB 120' <-> 'IB120', 'IB-120', 'IB 120 - IB Varian' (TIDAK cocok 'IB Varian' saja)
    - 'IB Varian' <-> 'IB-Varian', 'IB Var', 'IB Variant'
    """
    t_tokens = _norm_tokens(target)
    r_tokens = _norm_tokens(record_text)
    if not t_tokens or not r_tokens:
        return False

    t_joined = "".join(t_tokens)
    r_joined = "".join(r_tokens)

    # Exact substring setelah normalisasi (spasi/dash dihapus)
    if len(t_joined) >= 4 and t_joined in r_joined:
        # Cegah 'ib' saja cocok ke apa pun; target minimal sudah 4 karakter
        return True

    r_set = set(r_tokens)
    # Ekspansi alias umum peternakan
    expanded = set(r_set)
    if "lasota" in r_set or "ls" in r_set:
        expanded.update({"lasota", "ls"})
    if "ndls" in r_set:
        expanded.update({"nd", "ls"})
    if "ndai" in r_set:
        expanded.update({"nd", "ai"})
    if "variant" in r_set or "varian" in r_set or "var" in r_set:
        expanded.update({"variant", "varian", "var"})
    if "kill" in r_set or "killed" in r_set or "inaktif" in r_set or "inactivated" in r_set:
        expanded.update({"kill", "killed", "inaktif", "inactivated"})

    # Semua token penting target harus ada (kecuali 'live' / 'kill' jika sisa token spesifik >= 2)
    req_tokens = list(t_tokens)
    if all(tok in expanded for tok in req_tokens):
        return True

    core_tokens = [tok for tok in req_tokens if tok not in ("live", "vaksin", "vaccine")]
    if len(core_tokens) >= 2 and all(tok in expanded for tok in core_tokens):
        # Hindari 'ND AI' cocok ke 'ND LS' dan sebaliknya
        return True

    return False


def _row_text(row: dict[str, Any]) -> str:
    """Gabungkan kolom teks relevan pada satu baris standard_vaksin."""
    parts: list[str] = []
    for k, v in row.items():
        kl = k.lower()
        if kl in ("nomor", "id"):
            continue
        text = str(v or "").strip()
        if text:
            parts.append(text)
    return " ".join(parts)


def parse_aturan_vaksin(standar_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ubah baris teks bebas di ``standard_vaksin`` menjadi aturan terstruktur."""
    aturan: list[dict[str, Any]] = []
    seen_keys: set[tuple] = set()

    def _tambah(rule: dict[str, Any]) -> None:
        key = (
            rule["tipe"],
            tuple(sorted(t.casefold() for t in rule["target_vaksin"])),
            rule.get("umur_hari"),
            (rule.get("anchor_vaksin") or "").casefold(),
            rule.get("jeda_hari"),
        )
        if key in seen_keys:
            return
        seen_keys.add(key)
        aturan.append(rule)

    for idx, row in enumerate(standar_rows, start=1):
        full_text = _row_text(row)
        if not full_text:
            continue
        nomor = row.get("nomor", row.get("Nomor", idx))

        # --- POLA 1: Relatif setelah vaksin lain ---
        # Contoh: "5 days setelah Vaksin ND LS Live di 40 an day baru vaksin IB 120 - IB Varian. Source ..."
        m_rel = re.search(
            r"(?i)(\d{1,2})\s*(?:hari|days?)\s*(?:setelah|sesudah|after)\s+"
            r"(?:vaksin(?:asi)?\s+)?([A-Za-z0-9][A-Za-z0-9\s\-/+]{1,40}?)"
            r"(?:\s+(?:di|pada)\s+(?:umur\s+|usia\s+)?(\d{1,3})\s*(?:-?\s*an\s*)?(?:hari|days?)?)?"
            r"(?:\s+(?:baru|lalu|kemudian|maka)\s+(?:(?:di\s+)?vaksin(?:asi)?\s+)?|\s*(?:->|:|,|;|\s+vaksin(?:asi)?\s+))"
            r"([A-Za-z0-9][^.\n;]{2,90})",
            full_text,
        )
        if m_rel:
            jeda = int(m_rel.group(1))
            anchor_raw = _clean_vaccine_name(m_rel.group(2))
            anchor_age = int(m_rel.group(3)) if m_rel.group(3) else None
            target_raw = m_rel.group(4)
            targets = _split_target_vaccines(target_raw)
            if 0 < jeda <= 60 and anchor_raw and targets:
                sources = _extract_sources(full_text, targets)
                # Simpan juga aturan acuan bila umur acuan disebutkan (mis. ND LS Live di ~40 hari)
                if anchor_age is not None and 0 < anchor_age <= 180:
                    anchor_sources = _extract_sources(full_text, [anchor_raw])
                    _tambah({
                        "nomor": nomor,
                        "tipe": "umur",
                        "umur_hari": anchor_age,
                        "perkiraan_umur": bool(re.search(r"(?i)\d{1,3}\s*-?\s*an\s*(?:hari|days?)", full_text)),
                        "anchor_vaksin": None,
                        "anchor_umur_hari": None,
                        "jeda_hari": None,
                        "target_vaksin": [anchor_raw],
                        "sources": anchor_sources,
                        "teks_asli": full_text,
                        "turunan_acuan": True,
                    })
                _tambah({
                    "nomor": nomor,
                    "tipe": "setelah_vaksin",
                    "umur_hari": (anchor_age + jeda) if anchor_age is not None else None,
                    "perkiraan_umur": bool(re.search(r"(?i)\d{1,3}\s*-?\s*an\s*(?:hari|days?)", full_text)),
                    "anchor_vaksin": anchor_raw,
                    "anchor_umur_hari": anchor_age,
                    "jeda_hari": jeda,
                    "target_vaksin": targets,
                    "sources": sources,
                    "teks_asli": full_text,
                    "turunan_acuan": False,
                })
                continue

        # --- POLA 1B: "setelah vaksin X, Y hari kemudian vaksin Z" ---
        m_rel_alt = re.search(
            r"(?i)(?:setelah|sesudah|after)\s+(?:vaksin(?:asi)?\s+)?([A-Za-z0-9][A-Za-z0-9\s\-/+]{1,40}?)"
            r"(?:\s+(?:di|pada)\s+(?:umur\s+|usia\s+)?(\d{1,3})\s*(?:-?\s*an\s*)?(?:hari|days?)?)?"
            r"[,;\s]+(\d{1,2})\s*(?:hari|days?)\s*(?:kemudian|setelahnya|later)?"
            r"(?:\s+(?:baru|lalu|kemudian|maka)\s+(?:(?:di\s+)?vaksin(?:asi)?\s+)?|\s*(?:->|:|,|;|\s+vaksin(?:asi)?\s+))"
            r"([A-Za-z0-9][^.\n;]{2,90})",
            full_text,
        )
        if m_rel_alt:
            anchor_raw = _clean_vaccine_name(m_rel_alt.group(1))
            anchor_age = int(m_rel_alt.group(2)) if m_rel_alt.group(2) else None
            jeda = int(m_rel_alt.group(3))
            targets = _split_target_vaccines(m_rel_alt.group(4))
            if 0 < jeda <= 60 and anchor_raw and targets:
                sources = _extract_sources(full_text, targets)
                if anchor_age is not None and 0 < anchor_age <= 180:
                    _tambah({
                        "nomor": nomor,
                        "tipe": "umur",
                        "umur_hari": anchor_age,
                        "perkiraan_umur": bool(re.search(r"(?i)\d{1,3}\s*-?\s*an\s*(?:hari|days?)", full_text)),
                        "anchor_vaksin": None,
                        "anchor_umur_hari": None,
                        "jeda_hari": None,
                        "target_vaksin": [anchor_raw],
                        "sources": _extract_sources(full_text, [anchor_raw]),
                        "teks_asli": full_text,
                        "turunan_acuan": True,
                    })
                _tambah({
                    "nomor": nomor,
                    "tipe": "setelah_vaksin",
                    "umur_hari": (anchor_age + jeda) if anchor_age is not None else None,
                    "perkiraan_umur": bool(re.search(r"(?i)\d{1,3}\s*-?\s*an\s*(?:hari|days?)", full_text)),
                    "anchor_vaksin": anchor_raw,
                    "anchor_umur_hari": anchor_age,
                    "jeda_hari": jeda,
                    "target_vaksin": targets,
                    "sources": sources,
                    "teks_asli": full_text,
                    "turunan_acuan": False,
                })
                continue

        # --- POLA 2: Berbasis umur langsung ---
        # Contoh: "8 day vaksin ND AI Kill", "umur 8 hari: ND AI Kill", "day 8 vaksin ND AI Kill"
        age_patterns = (
            r"(?i)(?:umur\s+|usia\s+|hari\s+ke[-\s]*|day\s*)?(\d{1,3})\s*(?:-?\s*an\s*)?(?:hari|days?)\s*(?:vaksin(?:asi)?|vaccine|:|-)?\s*([A-Za-z0-9][^.\n;]{2,80})",
            r"(?i)(?:day|hari\s+ke)[-\s]*(\d{1,3})\s*(?:vaksin(?:asi)?|vaccine|:|-)?\s*([A-Za-z0-9][^.\n;]{2,80})",
            r"(?i)(?:vaksin(?:asi)?\s+)?([A-Za-z0-9][A-Za-z0-9\s\-/+]{1,45}?)\s+(?:pada\s+|di\s+)?(?:umur\s+|usia\s+|hari\s+ke[-\s]*|day\s*)(\d{1,3})\s*(?:-?\s*an\s*)?(?:hari|days?)",
        )
        matched_age = False
        for pat_idx, pat in enumerate(age_patterns):
            m_age = re.search(pat, full_text)
            if not m_age:
                continue
            if pat_idx < 2:
                umur = int(m_age.group(1))
                target_raw = m_age.group(2)
            else:
                target_raw = m_age.group(1)
                umur = int(m_age.group(2))
            if not (0 <= umur <= 365):
                continue
            targets = _split_target_vaccines(target_raw)
            if not targets:
                continue
            sources = _extract_sources(full_text, targets)
            _tambah({
                "nomor": nomor,
                "tipe": "umur",
                "umur_hari": umur,
                "perkiraan_umur": bool(re.search(r"(?i)\d{1,3}\s*-?\s*an\s*(?:hari|days?)", full_text)),
                "anchor_vaksin": None,
                "anchor_umur_hari": None,
                "jeda_hari": None,
                "target_vaksin": targets,
                "sources": sources,
                "teks_asli": full_text,
                "turunan_acuan": False,
            })
            matched_age = True
            break

        if matched_age:
            continue

    # Hapus aturan turunan_acuan jika sudah ada aturan eksplisit umur untuk vaksin yang sama
    explicit_anchors = {
        t.casefold()
        for r in aturan
        if r["tipe"] == "umur" and not r.get("turunan_acuan")
        for t in r["target_vaksin"]
    }
    aturan = [
        r for r in aturan
        if not (r.get("turunan_acuan") and all(t.casefold() in explicit_anchors for t in r["target_vaksin"]))
    ]

    aturan.sort(key=lambda r: (
        r["umur_hari"] if r.get("umur_hari") is not None else 9999,
        1 if r["tipe"] == "setelah_vaksin" else 0,
        str(r.get("nomor") or ""),
    ))
    return aturan


def baca_standar(session: Session) -> list[dict]:
    tabel = Table("standard_vaksin", MetaData(), autoload_with=session.connection())
    urut = list(tabel.primary_key.columns) or list(tabel.columns)[:1]
    return [
        {k: v for k, v in r.items() if str(v or "").strip()}
        for r in session.execute(sa_select(tabel).order_by(*urut)).mappings()
    ]


def _kelompok(session: Session) -> list[dict]:
    """Kandang besar, kelompok mini aktif, dan anak ayam kecil aktif beserta ID silsilahnya."""
    ayam = session.execute(sa_select(Ayam.__table__)).all()
    mini = {_id(m.ID): m for m in session.execute(sa_select(Ayammini.__table__)).all()}
    bibit = {_id(b.ID): b for b in session.execute(sa_select(Mskanakayam.__table__)).all()}
    hasil = []

    def tambah(nama: str, fase: str, id_bsr: str, id_mini: str, id_kcl: str) -> None:
        b = bibit.get(id_kcl)
        hasil.append({
            "kandang": nama,
            "fase": fase,
            "masuk": _to_date(b.TglMsk) if b else None,
            "ID_Bsr": id_bsr,
            "ID_Mini": id_mini,
            "ID_Kcl": id_kcl,
        })

    for a in ayam:
        nama = str(a.Kandang or "").strip()
        if nama:
            m = mini.get(_id(a.ID_Mini))
            tambah(nama, "besar", _id(a.ID), _id(a.ID_Mini), _id(m.ID_kcl) if m else "")
    for i, m in mini.items():
        if pm._flag(m.PosAyamMini):
            tambah(f"Mini {str(m.Kelas or m.Ket or i).strip().upper()}", "mini", "", i, _id(m.ID_kcl))
    for i, b in bibit.items():
        if pm._flag(b.PosAyamKcl):
            tambah(f"Kecil {str(b.Kelas or i).strip().upper()}", "kecil", "", "", i)
    return hasil


def kumpulkan_data_monitoring(session: Session) -> dict[str, Any]:
    """Kumpulkan data kandang (termasuk Mini & Kecil aktif) beserta riwayat vaksin warisan silsilah."""
    ayam_rows = session.execute(sa_select(Ayam.__table__)).mappings().all()
    mini_rows = session.execute(sa_select(Ayammini.__table__)).mappings().all()
    batch_rows = session.execute(sa_select(Mskanakayam.__table__)).mappings().all()
    master_rows = session.execute(sa_select(Datakandang.__table__)).mappings().all()
    vaccine_rows = session.execute(sa_select(Ayamvaksin.__table__)).mappings().all()

    mini_by_id = {_id(r.get("ID")): r for r in mini_rows if _id(r.get("ID"))}
    batch_by_id = {_id(r.get("ID")): r for r in batch_rows if _id(r.get("ID"))}

    pens: dict[str, dict[str, Any]] = {}

    def ensure_pen(name: str, fase: str = "besar") -> dict[str, Any] | None:
        clean = str(name or "").strip()
        if not clean:
            return None
        key = clean.casefold()
        if key not in pens:
            pens[key] = {
                "kandang": clean,
                "fase": fase,
                "kelompok": [],
                "riwayat_vaksin": [],
                "_seen_vaccines": set(),
                "_ids_bsr": set(),
                "_ids_mini": set(),
                "_ids_kcl": set(),
            }
        return pens[key]

    for master in master_rows:
        ensure_pen(master.get("Kandang"), "besar")

    # Kandang besar
    for bird in ayam_rows:
        pen = ensure_pen(bird.get("Kandang"), "besar")
        if pen is None:
            continue
        id_bsr = _id(bird.get("ID"))
        id_mini = _id(bird.get("ID_Mini"))
        mini = mini_by_id.get(id_mini)
        id_kcl = _id(mini.get("ID_kcl")) if mini else ""
        batch = batch_by_id.get(id_kcl)
        entry_date = _date_iso(batch.get("TglMsk")) if batch else None

        if id_bsr:
            pen["_ids_bsr"].add(id_bsr)
        if id_mini:
            pen["_ids_mini"].add(id_mini)
        if id_kcl:
            pen["_ids_kcl"].add(id_kcl)

        marker = (id_bsr, id_mini, id_kcl, str(entry_date or ""))
        if not any(g["_marker"] == marker for g in pen["kelompok"]):
            pen["kelompok"].append({
                "_marker": marker,
                "tgl_masuk": entry_date,
                "fase": "besar",
            })

    # Kelompok Mini aktif
    for id_mini, m in mini_by_id.items():
        if not pm._flag(m.get("PosAyamMini")):
            continue
        label = f"Mini {str(m.get('Kelas') or m.get('Ket') or id_mini).strip().upper()}"
        pen = ensure_pen(label, "mini")
        if pen is None:
            continue
        id_kcl = _id(m.get("ID_kcl"))
        batch = batch_by_id.get(id_kcl)
        entry_date = _date_iso(batch.get("TglMsk")) if batch else None
        pen["_ids_mini"].add(id_mini)
        if id_kcl:
            pen["_ids_kcl"].add(id_kcl)
        marker = ("", id_mini, id_kcl, str(entry_date or ""))
        if not any(g["_marker"] == marker for g in pen["kelompok"]):
            pen["kelompok"].append({
                "_marker": marker,
                "tgl_masuk": entry_date,
                "fase": "mini",
            })

    # Kelompok Anak Ayam Kecil aktif
    for id_kcl, b in batch_by_id.items():
        if not pm._flag(b.get("PosAyamKcl")):
            continue
        label = f"Kecil {str(b.get('Kelas') or id_kcl).strip().upper()}"
        pen = ensure_pen(label, "kecil")
        if pen is None:
            continue
        entry_date = _date_iso(b.get("TglMsk"))
        pen["_ids_kcl"].add(id_kcl)
        marker = ("", "", id_kcl, str(entry_date or ""))
        if not any(g["_marker"] == marker for g in pen["kelompok"]):
            pen["kelompok"].append({
                "_marker": marker,
                "tgl_masuk": entry_date,
                "fase": "kecil",
            })

    # Indeks riwayat vaksin per ID_Bsr, ID_Mini, dan ID_Kcl.
    # Catatan: vaksin umur 8 hari & 40-an hari umumnya tercatat pada ID_Kcl/ID_Mini,
    # jadi diwariskan ke kandang besar yang berasal dari batch tersebut!
    vax_by_bsr: dict[str, list[dict[str, Any]]] = defaultdict(list)
    vax_by_mini: dict[str, list[dict[str, Any]]] = defaultdict(list)
    vax_by_kcl: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for v in vaccine_rows:
        tgl_iso = _date_iso(v.get("Tgl")) or ""
        vaksin_txt = str(v.get("Vaksin") or "").strip()
        per_txt = str(v.get("PerVaksin") or "").strip()
        if not vaksin_txt:
            continue
        rec = {
            "tanggal": tgl_iso,
            "vaksin": vaksin_txt,
            "per_vaksin": per_txt,
        }
        b_id = _id(v.get("ID_Bsr"))
        m_id = _id(v.get("ID_Mini"))
        k_id = _id(v.get("ID_Kcl"))
        if b_id:
            vax_by_bsr[b_id].append(rec)
        if m_id:
            vax_by_mini[m_id].append(rec)
        if k_id:
            vax_by_kcl[k_id].append(rec)

    result: list[dict[str, Any]] = []
    for pen in pens.values():
        seen = pen.pop("_seen_vaccines")
        ids_bsr = pen.pop("_ids_bsr")
        ids_mini = pen.pop("_ids_mini")
        ids_kcl = pen.pop("_ids_kcl")

        def _add_rec(rec: dict[str, Any]) -> None:
            sig = (rec["tanggal"], rec["vaksin"].casefold(), rec["per_vaksin"].casefold())
            if sig in seen:
                return
            seen.add(sig)
            pen["riwayat_vaksin"].append(rec)

        for bid in ids_bsr:
            for rec in vax_by_bsr.get(bid, ()):
                _add_rec(rec)
        for mid in ids_mini:
            for rec in vax_by_mini.get(mid, ()):
                _add_rec(rec)
        for kid in ids_kcl:
            for rec in vax_by_kcl.get(kid, ()):
                _add_rec(rec)

        # Bersihkan marker internal
        groups = []
        seen_groups = set()
        for g in pen["kelompok"]:
            marker = g.pop("_marker", None)
            if marker in seen_groups:
                continue
            seen_groups.add(marker)
            groups.append(g)
        pen["kelompok"] = groups
        pen["riwayat_vaksin"].sort(key=lambda item: item.get("tanggal") or "", reverse=True)
        result.append(pen)

    result.sort(key=lambda item: item["kandang"].casefold())
    return {"data": result}


def _status_text(sisa_hari: int) -> str:
    if sisa_hari < 0:
        return f"Terlambat {abs(sisa_hari)} hari"
    if sisa_hari == 0:
        return "Hari ini"
    if sisa_hari == 1:
        return "Besok"
    return f"Dalam {sisa_hari} hari"


def _format_target_label(nama: str, sources: dict[str, str]) -> str:
    src = sources.get(nama, "").strip()
    return f"{nama} · {src}" if src else nama


def evaluasi_vaksin_kandang(
    session: Session,
    today: date | None = None,
    *,
    max_overdue_days: int = MAX_OVERDUE_DAYS,
    upcoming_days: int = UPCOMING_DAYS,
) -> dict[str, Any]:
    """Evaluasi kepatuhan jadwal vaksin seluruh kandang terhadap ``standard_vaksin``."""
    hari_ini = today or date.today()
    standar_rows = baca_standar(session)
    aturan = parse_aturan_vaksin(standar_rows)
    kandang_list = kumpulkan_data_monitoring(session)["data"]

    pengingat: list[dict[str, Any]] = []
    peringatan_scan: list[dict[str, Any]] = []
    terlewat_lama_count = 0

    for pen in kandang_list:
        nama_kandang = pen["kandang"]
        entries = sorted(
            (d for g in pen["kelompok"] if (d := _to_date(g.get("tgl_masuk"))) is not None),
            reverse=True,
        )
        if not entries:
            continue
        tgl_masuk = entries[0]
        umur_hari = (hari_ini - tgl_masuk).days
        if umur_hari < 0:
            continue

        # Parse riwayat vaksin sekali per kandang
        parsed_history: list[tuple[date, str]] = []
        for rec in pen["riwayat_vaksin"]:
            tgl_v = _to_date(rec.get("tanggal"))
            if tgl_v is None or tgl_v < tgl_masuk:
                continue
            combined = f"{rec.get('vaksin') or ''} {rec.get('per_vaksin') or ''}".strip()
            if combined:
                parsed_history.append((tgl_v, combined))
        parsed_history.sort(key=lambda x: x[0])

        for rule in aturan:
            targets: list[str] = rule["target_vaksin"]
            sources: dict[str, str] = rule.get("sources") or {}
            due_date: date | None = None
            patokan_teks = ""
            check_since: date = tgl_masuk

            if rule["tipe"] == "umur":
                target_age = rule["umur_hari"]
                due_date = tgl_masuk + timedelta(days=target_age)
                check_since = tgl_masuk + timedelta(days=max(0, target_age - AGE_MATCH_TOLERANCE_EARLY))
                prefix = "perkiraan " if rule.get("perkiraan_umur") else ""
                patokan_teks = f"{prefix}umur {target_age} hari"

            elif rule["tipe"] == "setelah_vaksin":
                anchor_name = rule["anchor_vaksin"]
                anchor_age = rule.get("anchor_umur_hari")
                jeda = rule["jeda_hari"]

                # Cari tanggal vaksin acuan di riwayat
                anchor_dates = [
                    d for d, txt in parsed_history if cocok_nama_vaksin(anchor_name, txt)
                ]
                if not anchor_dates:
                    # Vaksin acuan belum tercatat -> aturan berbasis setelah_vaksin belum terpicu
                    continue

                if anchor_age is not None:
                    low = tgl_masuk + timedelta(days=max(0, anchor_age - ANCHOR_WINDOW_BEFORE))
                    high = tgl_masuk + timedelta(days=anchor_age + ANCHOR_WINDOW_AFTER)
                    in_window = [d for d in anchor_dates if low <= d <= high]
                    anchor_date = in_window[-1] if in_window else anchor_dates[-1]
                else:
                    anchor_date = anchor_dates[-1]

                due_date = anchor_date + timedelta(days=jeda)
                # Toleransi: vaksin target dianggap sudah dilakukan jika tercatat >= tanggal vaksin acuan
                check_since = anchor_date
                umur_saat_acuan = (anchor_date - tgl_masuk).days
                patokan_teks = f"{jeda} hari setelah {anchor_name} (umur {umur_saat_acuan} hari, tgl {anchor_date:%d-%m-%Y})"
            else:
                continue

            # Cek target mana saja yang belum tercatat
            belum_nama: list[str] = []
            belum_label: list[str] = []
            for tv in targets:
                sudah = any(
                    d >= check_since and cocok_nama_vaksin(tv, txt)
                    for d, txt in parsed_history
                )
                if not sudah:
                    belum_nama.append(tv)
                    belum_label.append(_format_target_label(tv, sources))

            if not belum_nama:
                continue

            sisa_hari = (due_date - hari_ini).days
            # Filter anti-ratusan-hari: jangan tampilkan jadwal yang terlalu lama lewat
            if sisa_hari < -max_overdue_days:
                terlewat_lama_count += 1
                continue
            # Jangan tampilkan jadwal yang masih terlalu jauh di masa depan
            if sisa_hari > upcoming_days:
                continue

            judul = " + ".join(belum_nama)
            status = _status_text(sisa_hari)
            stable_id = f"{_kunci(nama_kandang)}|{_kunci(judul)}|{due_date.isoformat()}"
            entry_reminder = {
                "id": stable_id,
                "kandang": nama_kandang,
                "fase": pen.get("fase", "besar"),
                "judul": judul,
                "status": status,
                "tanggal_jadwal": due_date.isoformat(),
                "umur_hari": umur_hari,
                "sisa_hari": sisa_hari,
                "belum": belum_label,
                "patokan": patokan_teks,
                "tipe_aturan": rule["tipe"],
                "sources": {k: v for k, v in sources.items() if k in belum_nama},
            }
            pengingat.append(entry_reminder)

            # Untuk Scan Kejanggalan: hanya masukkan yang terlambat (1..30 hari) atau jatuh tempo hari ini
            if sisa_hari <= 0:
                risk = "tinggi" if sisa_hari <= -7 else "sedang"
                peringatan_scan.append({
                    "id": f"vaksin-{stable_id}",
                    "type": "vaksin_terlambat" if sisa_hari < 0 else "vaksin_jatuh_tempo",
                    "title": (
                        f"Vaksin {judul} terlambat {abs(sisa_hari)} hari"
                        if sisa_hari < 0
                        else f"Vaksin {judul} jatuh tempo hari ini"
                    ),
                    "kandang": nama_kandang,
                    "tanggal": due_date.isoformat(),
                    "actual": abs(sisa_hari) if sisa_hari < 0 else 0,
                    "average": 0,
                    "unit": "hari terlambat" if sisa_hari < 0 else "hari",
                    "change_percent": None,
                    "risk": risk,
                    "direction": "terlambat" if sisa_hari < 0 else "hari_ini",
                    "baseline_days": 0,
                    "description": (
                        f"Kandang {nama_kandang} (umur {umur_hari} hari): belum tercatat "
                        f"{', '.join(belum_label)}. Patokan jadwal: {patokan_teks} "
                        f"(jadwal {due_date:%d-%m-%Y})."
                    ),
                    "analysis": (
                        f"Jadwal dihitung otomatis dari tabel standar vaksin ({patokan_teks}). "
                        "Pastikan apakah vaksinasi sudah dilakukan tetapi belum diinput, "
                        "atau memang perlu segera dijadwalkan."
                    ),
                    "recommendations": [
                        f"Periksa catatan lapangan untuk vaksin {', '.join(belum_nama)} di kandang {nama_kandang}.",
                        "Jika sudah dilakukan dengan nama berbeda, seragamkan penulisan di riwayat vaksin.",
                        "Jika belum dilakukan, koordinasikan jadwal vaksinasi dengan petugas kesehatan hewan.",
                    ],
                    "scope": "Per kandang berdasarkan aturan standard_vaksin dan riwayat vaksin (termasuk warisan batch kecil/mini).",
                })

    pengingat.sort(key=lambda item: (item["sisa_hari"], item["kandang"].casefold()))
    peringatan_scan.sort(key=lambda item: (item["risk"] != "tinggi", item["tanggal"], item["kandang"].casefold()))

    return {
        "aturan": aturan,
        "pengingat": pengingat,
        "peringatan_scan": peringatan_scan,
        "terlewat_lama_count": terlewat_lama_count,
        "max_overdue_days": max_overdue_days,
        "upcoming_days": upcoming_days,
        "standar_rows": standar_rows,
        "kandang_data": kandang_list,
    }


def bahan_vaksin(session: Session, kandang: str = "") -> dict:
    hari_ini = date.today()
    evaluasi = evaluasi_vaksin_kandang(session, today=hari_ini)
    standar = evaluasi["standar_rows"]
    catatan = session.execute(sa_select(Ayamvaksin.__table__)).all()
    cari = _kunci(kandang)
    batas = 60 if cari else 8

    hasil, tanpa_masuk = [], []
    for k in _kelompok(session):
        if cari and cari != _kunci(k["kandang"]):
            continue
        if not k["masuk"]:
            tanpa_masuk.append(k["kandang"])
            continue
        riwayat = []
        for r in catatan:
            tgl = _to_date(r.Tgl)
            nama = str(r.Vaksin or "").strip()
            if not nama or not tgl or not k["masuk"] <= tgl <= hari_ini:
                continue
            if any(k[f] and _id(getattr(r, f)) == k[f] for f in ("ID_Bsr", "ID_Mini", "ID_Kcl")):
                riwayat.append((tgl, f"{tgl.isoformat()} (umur {(tgl - k['masuk']).days} hari): {nama}"))
        riwayat.sort()
        hasil.append({
            "kandang": k["kandang"],
            "tanggal_masuk": k["masuk"].isoformat(),
            "umur_hari": (hari_ini - k["masuk"]).days,
            "riwayat_vaksin": [teks for _, teks in riwayat[-batas:]],
            "riwayat_lebih_lama_tidak_ditampilkan": max(0, len(riwayat) - batas),
        })
    return {
        "hari_ini": hari_ini.isoformat(),
        "standar_vaksin": standar or "tabel standard_vaksin masih kosong",
        "aturan_terbaca": evaluasi["aturan"],
        "pengingat_aktif": evaluasi["pengingat"],
        "terlewat_lama_disaring": evaluasi["terlewat_lama_count"],
        "kandang": hasil,
        "tanpa_tanggal_masuk": tanpa_masuk,
    }
