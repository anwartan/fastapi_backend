# """Produksi telur bila sesuai standar (tabel `datapebanding`). Deterministik, tanpa token AI.

# datapebanding: Week = umur (minggu), Day = umur (hari), Egg = telur per 1 ekor,
# Persen = persentase produksi. Butir per kandang = populasi x Persen.
# """
# from __future__ import annotations

# import re
# from collections import defaultdict
# from datetime import date, timedelta
# from typing import Any

# from sqlmodel import Session, select

# from app.model.farm.ai_memory import FarmAIKnowledge
# from app.model.farm.ayam import Ayam
# from app.model.farm.ayamklr import Ayamklr
# from app.model.farm.ayammini import Ayammini
# from app.model.farm.datapembanding import Datapebanding
# from app.model.farm.mskanakayam import Mskanakayam
# from app.model.farm.perubahandataayam import PerubahanDataAyam
# from app.model.farm.telurpro import Telurpro
# from app.services.farm.farm_query_engine import (
#     _period_from_question, _sql_date_at_or_before, _sql_date_filter, _to_date,
# )

# _BULAN = ("januari februari maret april mei juni juli agustus "
#           "september oktober november desember").split()
# _PREFIX = "lapangan:"
# BATAS_KURANG = 0.05  # lebih dari 5% di bawah standar -> perlu diperiksa


# def _key(name: Any) -> str:
#     return re.sub(r"^kandang\s+", "", str(name or "").strip().lower())


# def _fmt(n: float) -> str:
#     return f"{n:,.0f}".replace(",", ".")


# def _desimal(n: float) -> str:
#     return f"{n:.2f}".rstrip("0").rstrip(".").replace(".", ",")


# def is_standard_question(q: str) -> bool:
#     q = q.lower()
#     return (
#         bool(re.search(r"standar|standart|\bstd\b|pembanding|pebanding", q))
#         and bool(re.search(r"telur|telor|tlr|butir|produksi|(?:di ?bawah|kurang dari) standa", q))
#         and not re.search(r"pakan|makan|vaksin|obat|kenapa|mengapa|penyebab|rata", q)
#     )


# def target_date(q: str, today: date) -> date:
#     q = q.lower()
#     # "20desember", "20 des 2026"
#     m = re.search(r"(?<!\d)(\d{1,2})\s*(jan|feb|mar|apr|mei|jun|jul|agu|sep|okt|nov|des)[a-z]*\s*(\d{4})?", q)
#     if m:
#         month = [b[:3] for b in _BULAN].index(m.group(2)) + 1
#         year = int(m.group(3) or today.year)
#         try:
#             d = date(year, month, int(m.group(1)))
#             if d > today and not m.group(3):
#                 d = d.replace(year=year - 1)
#             return d
#         except ValueError:
#             pass
#     period = _period_from_question(q, today)
#     return period[1] if period else today


# def load_standard(session: Session) -> dict[str, Any] | None:
#     rows = []
#     for r in session.execute(select(Datapebanding.__table__)).all():
#         day = r.Day if r.Day is not None else (r.Week * 7 if r.Week is not None else None)
#         if day is not None:
#             rows.append((int(day), r.Week, r.Egg, r.Persen))
#     if not rows:
#         return None
#     rows.sort()
#     persen = [float(x[3]) for x in rows if x[3] is not None]
#     eggs = [float(x[2]) for x in rows if x[2] is not None]
#     return {
#         "rows": rows,
#         # Persen bisa disimpan 0,95 atau 95.
#         "faktor": 100.0 if persen and max(persen) <= 1.5 else 1.0,
#         "egg_kumulatif": len(eggs) > 1 and max(eggs) > 1.5 and eggs == sorted(eggs),
#     }


# def standard_for_age(std: dict[str, Any], age: int) -> dict[str, Any]:
#     """Baris dengan Day terbesar yang sudah dicapai umur ayam."""
#     rows = std["rows"]
#     if age < rows[0][0]:
#         return {"persen": 0.0, "egg": 0.0, "catatan": "belum masuk umur produksi"}
#     row = next(r for r in reversed(rows) if r[0] <= age)
#     return {
#         "persen": None if row[3] is None else float(row[3]) * std["faktor"],
#         "egg": None if row[2] is None else float(row[2]),
#         "catatan": f"melewati tabel, dipakai baris hari {row[0]}" if age > rows[-1][0] + 6 else None,
#     }


# def _user_facts(session: Session, user_key: str) -> dict[tuple[str, str], tuple[int, date]]:
#     """Fakta yang pernah diberikan pengguna: (POPULASI|UMUR, kandang) -> (nilai, tanggal)."""
#     rows = session.exec(
#         select(FarmAIKnowledge).where(
#             FarmAIKnowledge.Status == "active",
#             FarmAIKnowledge.CreatedBy == user_key,
#             FarmAIKnowledge.Category.startswith(_PREFIX),
#         ).order_by(FarmAIKnowledge.UpdatedAt.asc())
#     ).all()
#     facts = {}
#     for row in rows:
#         m = re.search(r"(POPULASI|UMUR)=(\d+) per (\d{4}-\d{2}-\d{2})", row.Content or "")
#         if m:
#             house = _key(row.Category[len(_PREFIX):])
#             facts[(m.group(1), house)] = (int(m.group(2)), date.fromisoformat(m.group(3)))
#     return facts


# def parse_user_fact(q: str) -> list[tuple[str, str, int]]:
#     """'populasi kandang 11 = 1.000', 'kandang 11 isi 1000 ekor', 'umur kandang 5 30 minggu'."""
#     q = q.lower()
#     if "?" in q or "berapa" in q:
#         return []
#     out = []
#     for m in re.finditer(
#         r"(?:populasi\s+kandang\s+([0-9a-z-]+)\s*(?:adalah|ada|=|:)?\s*|"
#         r"kandang\s+([0-9a-z-]+)\s+(?:isi|berisi|populasi(?:nya)?)\s*(?:=|:)?\s*)(\d[\d.]*)", q):
#         out.append(("POPULASI", m.group(1) or m.group(2), int(m.group(3).replace(".", ""))))
#     for m in re.finditer(r"umur\s+kandang\s+([0-9a-z-]+)\s*(?:adalah|=|:)?\s*(\d+)\s*(hari|minggu)", q):
#         out.append(("UMUR", m.group(1), int(m.group(2)) * (7 if m.group(3) == "minggu" else 1)))
#     return out


# def save_user_facts(session: Session, user_key: str, facts: list[tuple[str, str, int]]) -> None:
#     for jenis, house, value in facts:
#         content = f"{jenis}={value} per {date.today().isoformat()}"
#         session.add(FarmAIKnowledge(
#             Title=f"{house}: {content}", Content=content,
#             Category=f"{_PREFIX}{house}", CreatedBy=user_key,
#         ))
#     session.commit()


# def hitung(session: Session, tgl: date, user_key: str = "") -> dict[str, Any]:
#     std = load_standard(session)
#     if not std:
#         return {"error": "Tabel datapebanding masih kosong."}
#     ayam = [a for a in session.execute(select(Ayam.__table__).order_by(Ayam.Indexing)).all()
#             if str(a.Kandang or "").strip()]
#     ids = [a.ID for a in ayam]
#     mini = {m.ID: m for m in session.execute(select(Ayammini.__table__)).all()}
#     batch = {b.ID: b for b in session.execute(select(Mskanakayam.__table__)).all()}
#     facts = _user_facts(session, user_key) if user_key else {}

#     change: dict[int, tuple[date, int]] = {}
#     for r in session.execute(select(PerubahanDataAyam.__table__).where(
#             PerubahanDataAyam.ID.in_(ids), _sql_date_at_or_before(PerubahanDataAyam.Tgl, tgl))).all():
#         d = _to_date(r.Tgl)
#         if d and d <= tgl and r.JmlhSkrg is not None and (r.ID not in change or d > change[r.ID][0]):
#             change[r.ID] = (d, int(r.JmlhSkrg))

#     keluar: dict[int, int] = defaultdict(int)
#     if change:
#         first = min(d for d, _ in change.values())
#         for r in session.execute(select(Ayamklr.__table__).where(
#                 Ayamklr.ID.in_(list(change)), _sql_date_filter(Ayamklr.Tgl, first, tgl))).all():
#             d = _to_date(r.Tgl)
#             if d and change[r.ID][0] < d <= tgl:
#                 keluar[r.ID] += (r.mati or 0) + (r.sakit or 0) + (r.jual or 0)

#     # Telur 14 hari: aktual pada tanggal target + cadangan perkiraan populasi.
#     aktual: dict[int, int] = defaultdict(int)
#     perkiraan: dict[int, tuple[date, int]] = {}
#     for r in session.execute(select(Telurpro.__table__).where(
#             _sql_date_filter(Telurpro.Tgl, tgl - timedelta(days=14), tgl))).all():
#         d = _to_date(r.Tgl)
#         if not d or d > tgl:
#             continue
#         if d == tgl:
#             aktual[r.ID] += r.Jmlh or 0
#         if r.Jmlh and r.Persen and (r.ID not in perkiraan or d > perkiraan[r.ID][0]):
#             faktor = 100 if r.Persen <= 1.5 else 1
#             perkiraan[r.ID] = (d, round(r.Jmlh * 100 / (r.Persen * faktor)))

#     hasil, kurang = [], []
#     for a in ayam:
#         house = _key(a.Kandang)
#         m = mini.get(a.ID_Mini)
#         b = batch.get(m.ID_kcl) if m else None
#         masuk = _to_date(b.TglMsk) if b else None
#         if masuk:
#             umur = (tgl - masuk).days
#         elif ("UMUR", house) in facts:
#             value, at = facts[("UMUR", house)]
#             umur = value - (at - tgl).days
#         else:
#             umur = None

#         sumber = ""
#         if a.ID in change:
#             pop = max(0, change[a.ID][1] - keluar[a.ID])
#         elif ("POPULASI", house) in facts:
#             pop, sumber = facts[("POPULASI", house)][0], "dari Anda"
#         elif a.ID in perkiraan:
#             pop, sumber = perkiraan[a.ID][1], "perkiraan dari Telurpro"
#         elif m and m.Jmlh:
#             pop, sumber = m.Jmlh, "perkiraan dari Ayammini"
#         else:
#             pop = None

#         if pop == 0 or (umur is not None and umur < 0):
#             continue  # kandang kosong / ayam belum masuk pada tanggal itu
#         if pop is None or umur is None:
#             apa = [n for n, v in (("populasi", pop), ("umur", umur)) if v is None]
#             kurang.append({"kandang": a.Kandang, "data": " dan ".join(apa)})
#             continue
#         s = standard_for_age(std, umur)
#         if s["persen"] is None:
#             kurang.append({"kandang": a.Kandang, "data": f"Persen di datapebanding umur {umur} hari"})
#             continue
#         hasil.append({
#             "kandang": a.Kandang, "umur_hari": umur, "umur_minggu": umur // 7,
#             "populasi": int(pop), "sumber_populasi": sumber,
#             "persen": s["persen"], "butir_standar": round(pop * s["persen"] / 100),
#             "egg_per_ekor": s["egg"],
#             "egg_x_populasi": None if s["egg"] is None else round(pop * s["egg"]),
#             "aktual": aktual.get(a.ID), "catatan": s["catatan"],
#         })
#     return {"tanggal": tgl, "kandang": hasil, "kurang": kurang,
#             "egg_kumulatif": std["egg_kumulatif"]}


# def ringkas(data: dict[str, Any]) -> dict[str, Any]:
#     """Versi padat untuk konteks AI (hemat token)."""
#     if data.get("error"):
#         return data
#     return {
#         "tanggal": data["tanggal"].isoformat(),
#         "kolom": ["kandang", "umur_hari", "ekor", "persen_standar", "butir_standar", "butir_aktual"],
#         "baris": [[r["kandang"], r["umur_hari"], r["populasi"], r["persen"], r["butir_standar"], r["aktual"]]
#                   for r in data["kandang"]],
#         "kurang": data["kurang"],
#     }


# def format_answer(data: dict[str, Any]) -> str:
#     if data.get("error"):
#         return data["error"]
#     rows = data["kandang"]
#     tgl = data["tanggal"]
#     label = f"{tgl.day} {_BULAN[tgl.month - 1].title()} {tgl.year}"
#     total = sum(r["butir_standar"] for r in rows)
#     out = [
#         f"**Total produksi farm sesuai standar pada {label}: {_fmt(total)} butir** "
#         f"({_fmt(total // 30)} papan {total % 30} butir), dari {len(rows)} kandang.",
#         "",
#         "| Kandang | Umur (mg/hari) | Ekor | Standar | Butir | Aktual |",
#         "|---|---|---|---|---|---|",
#     ]
#     for r in rows:
#         tanda = " (p)" if r["sumber_populasi"] else ""
#         aktual = "belum input" if r["aktual"] is None else _fmt(r["aktual"])
#         out.append(
#             f"| {r['kandang']} | {r['umur_minggu']} / {r['umur_hari']} | {_fmt(r['populasi'])}{tanda} "
#             f"| {_desimal(r['persen'])}% | {_fmt(r['butir_standar'])} | {aktual} |")
#     out += ["", "Rumus: butir = ekor x Persen (datapebanding)."]

#     eggs = [r for r in rows if r["egg_per_ekor"] is not None]
#     if eggs:
#         jenis = "kumulatif sampai umur tersebut" if data["egg_kumulatif"] else "sesuai kolom Egg"
#         out += ["", f"**Telur menurut kolom Egg** ({jenis}):",
#                 "", "| Kandang | Egg/ekor | Ekor x Egg |", "|---|---|---|"]
#         out += [f"| {r['kandang']} | {_desimal(r['egg_per_ekor'])} | {_fmt(r['egg_x_populasi'])} |" for r in eggs]
#         out.append(f"| **Total** | | **{_fmt(sum(r['egg_x_populasi'] for r in eggs))}** |")

#     # Evaluasi hanya untuk kandang yang produksinya sudah diinput.
#     dicek = [r for r in rows if r["aktual"] is not None and r["butir_standar"] > 0]
#     if dicek:
#         rendah = sorted(
#             (r for r in dicek if r["aktual"] < r["butir_standar"] * (1 - BATAS_KURANG)),
#             key=lambda r: r["aktual"] - r["butir_standar"])
#         if rendah:
#             out += ["", "**Perlu diperiksa** (urut dari kekurangan terbesar):"]
#             out += [
#                 f"- Kandang {r['kandang']}: kurang {_fmt(r['butir_standar'] - r['aktual'])} butir "
#                 f"({_desimal((1 - r['aktual'] / r['butir_standar']) * 100)}% di bawah standar)"
#                 for r in rendah]
#             out.append("\nCek pakan, air minum, kesehatan ayam, dan ketepatan input pada kandang tersebut.")
#         else:
#             out += ["", f"Semua kandang yang sudah input ({len(dicek)}) sesuai standar."]

#     notes = [f"(p) Kandang {r['kandang']}: ekor {r['sumber_populasi']}." for r in rows if r["sumber_populasi"]]
#     notes += [f"Kandang {r['kandang']}: {r['catatan']}." for r in rows if r["catatan"]]
#     if notes:
#         out += [""] + [f"- {n.removeprefix('(p) ')}" for n in notes]
#     if data["kurang"]:
#         out += ["", "**Belum masuk total**, mohon beri tahu saya:"]
#         out += [f"- Kandang {k['kandang']}: {k['data']}" for k in data["kurang"]]
#         k = data["kurang"][0]["kandang"]
#         out.append(f"\nContoh balasan: `populasi kandang {k} = 1000` atau `umur kandang {k} 30 minggu`.")
#     return "\n".join(out)


# def jawab_standar(session: Session, question: str, user_key: str, previous: str = "") -> str | None:
#     """Kembalikan jawaban jadi, atau None bila pertanyaan harus diteruskan ke AI."""
#     facts = parse_user_fact(question)
#     if facts and (is_standard_question(previous) or is_standard_question(question)):
#         save_user_facts(session, user_key, facts)
#         if not is_standard_question(question):
#             question = previous
#     elif not is_standard_question(question):
#         return None
#     return format_answer(hitung(session, target_date(question, date.today()), user_key))
"""Produksi telur bila sesuai standar (tabel `datapebanding`). Deterministik, tanpa token AI.

datapebanding: Week = umur (minggu), Day = umur (hari), Egg = telur per 1 ekor,
Persen = persentase produksi. Butir per kandang = populasi x Persen.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlmodel import Session, select

from app.model.farm.ai_memory import FarmAIKnowledge
from app.model.farm.ayam import Ayam
from app.model.farm.ayamklr import Ayamklr
from app.model.farm.ayammini import Ayammini
from app.model.farm.datapembanding import Datapebanding
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.perubahandataayam import PerubahanDataAyam
from app.model.farm.telurpro import Telurpro
from app.services.farm.farm_query_engine import (
    _period_from_question, _sql_date_at_or_before, _sql_date_filter, _to_date,
)

_BULAN = ("januari februari maret april mei juni juli agustus "
          "september oktober november desember").split()
_PREFIX = "lapangan:"
BATAS_KURANG = 0.05  # lebih dari 5% di bawah standar -> perlu diperiksa


def _key(name: Any) -> str:
    return re.sub(r"^kandang\s+", "", str(name or "").strip().lower())


def _fmt(n: float) -> str:
    return f"{n:,.0f}".replace(",", ".")


def _desimal(n: float) -> str:
    return f"{n:.2f}".rstrip("0").rstrip(".").replace(".", ",")


def is_standard_question(q: str) -> bool:
    q = q.lower()
    return (
        bool(re.search(r"standar|standart|\bstd\b|pembanding|pebanding", q))
        and bool(re.search(r"telur|telor|tlr|butir|produksi|(?:di ?bawah|kurang dari) standa", q))
        and not re.search(r"pakan|makan|vaksin|obat|kenapa|mengapa|penyebab|rata", q)
    )


def target_date(q: str, today: date) -> date:
    q = q.lower()
    # "20desember", "20 des 2026"
    m = re.search(r"(?<!\d)(\d{1,2})\s*(jan|feb|mar|apr|mei|jun|jul|agu|sep|okt|nov|des)[a-z]*\s*(\d{4})?", q)
    if m:
        month = [b[:3] for b in _BULAN].index(m.group(2)) + 1
        year = int(m.group(3) or today.year)
        try:
            d = date(year, month, int(m.group(1)))
            if d > today and not m.group(3):
                d = d.replace(year=year - 1)
            return d
        except ValueError:
            pass
    period = _period_from_question(q, today)
    return period[1] if period else today


def load_standard(session: Session) -> dict[str, Any] | None:
    rows = []
    for r in session.execute(select(Datapebanding.__table__)).all():
        day = r.Day if r.Day is not None else (r.Week * 7 if r.Week is not None else None)
        if day is not None:
            rows.append((int(day), r.Week, r.Egg, r.Persen))
    if not rows:
        return None
    rows.sort()
    persen = [float(x[3]) for x in rows if x[3] is not None]
    eggs = [float(x[2]) for x in rows if x[2] is not None]
    return {
        "rows": rows,
        # Persen bisa disimpan 0,95 atau 95.
        "faktor": 100.0 if persen and max(persen) <= 1.5 else 1.0,
        "egg_kumulatif": len(eggs) > 1 and max(eggs) > 1.5 and eggs == sorted(eggs),
    }


def standard_for_age(std: dict[str, Any], age: int) -> dict[str, Any]:
    """Baris dengan Day terbesar yang sudah dicapai umur ayam."""
    rows = std["rows"]
    if age < rows[0][0]:
        return {"persen": 0.0, "egg": 0.0, "catatan": "belum masuk umur produksi"}
    row = next(r for r in reversed(rows) if r[0] <= age)
    return {
        "persen": None if row[3] is None else float(row[3]) * std["faktor"],
        "egg": None if row[2] is None else float(row[2]),
        "catatan": f"melewati tabel, dipakai baris hari {row[0]}" if age > rows[-1][0] + 6 else None,
    }


def _user_facts(session: Session, user_key: str) -> dict[tuple[str, str], tuple[int, date]]:
    """Fakta yang pernah diberikan pengguna: (POPULASI|UMUR, kandang) -> (nilai, tanggal)."""
    rows = session.exec(
        select(FarmAIKnowledge).where(
            FarmAIKnowledge.Status == "active",
            FarmAIKnowledge.CreatedBy == user_key,
            FarmAIKnowledge.Category.startswith(_PREFIX),
        ).order_by(FarmAIKnowledge.UpdatedAt.asc())
    ).all()
    facts = {}
    for row in rows:
        m = re.search(r"(POPULASI|UMUR)=(\d+) per (\d{4}-\d{2}-\d{2})", row.Content or "")
        if m:
            house = _key(row.Category[len(_PREFIX):])
            facts[(m.group(1), house)] = (int(m.group(2)), date.fromisoformat(m.group(3)))
    return facts


def parse_user_fact(q: str) -> list[tuple[str, str, int]]:
    """'populasi kandang 11 = 1.000', 'kandang 11 isi 1000 ekor', 'umur kandang 5 30 minggu'."""
    q = q.lower()
    if "?" in q or "berapa" in q:
        return []
    out = []
    for m in re.finditer(
        r"(?:populasi\s+kandang\s+([0-9a-z-]+)\s*(?:adalah|ada|=|:)?\s*|"
        r"kandang\s+([0-9a-z-]+)\s+(?:isi|berisi|populasi(?:nya)?)\s*(?:=|:)?\s*)(\d[\d.]*)", q):
        out.append(("POPULASI", m.group(1) or m.group(2), int(m.group(3).replace(".", ""))))
    for m in re.finditer(r"umur\s+kandang\s+([0-9a-z-]+)\s*(?:adalah|=|:)?\s*(\d+)\s*(hari|minggu)", q):
        out.append(("UMUR", m.group(1), int(m.group(2)) * (7 if m.group(3) == "minggu" else 1)))
    return out


def save_user_facts(session: Session, user_key: str, facts: list[tuple[str, str, int]]) -> None:
    for jenis, house, value in facts:
        content = f"{jenis}={value} per {date.today().isoformat()}"
        session.add(FarmAIKnowledge(
            Title=f"{house}: {content}", Content=content,
            Category=f"{_PREFIX}{house}", CreatedBy=user_key,
        ))
    session.commit()


def hitung(session: Session, tgl: date, user_key: str = "") -> dict[str, Any]:
    std = load_standard(session)
    if not std:
        return {"error": "Tabel datapebanding masih kosong."}
    ayam = [a for a in session.execute(select(Ayam.__table__).order_by(Ayam.Indexing)).all()
            if str(a.Kandang or "").strip()]
    ids = [a.ID for a in ayam]
    mini = {m.ID: m for m in session.execute(select(Ayammini.__table__)).all()}
    batch = {b.ID: b for b in session.execute(select(Mskanakayam.__table__)).all()}
    facts = _user_facts(session, user_key) if user_key else {}

    change: dict[int, tuple[date, int]] = {}
    for r in session.execute(select(PerubahanDataAyam.__table__).where(
            PerubahanDataAyam.ID.in_(ids), _sql_date_at_or_before(PerubahanDataAyam.Tgl, tgl))).all():
        d = _to_date(r.Tgl)
        if d and d <= tgl and r.JmlhSkrg is not None and (r.ID not in change or d > change[r.ID][0]):
            change[r.ID] = (d, int(r.JmlhSkrg))

    keluar: dict[int, int] = defaultdict(int)
    if change:
        first = min(d for d, _ in change.values())
        for r in session.execute(select(Ayamklr.__table__).where(
                Ayamklr.ID.in_(list(change)), _sql_date_filter(Ayamklr.Tgl, first, tgl))).all():
            d = _to_date(r.Tgl)
            if d and change[r.ID][0] < d <= tgl:
                keluar[r.ID] += (r.mati or 0) + (r.sakit or 0) + (r.jual or 0)

    # Telur 14 hari: aktual pada tanggal target + cadangan perkiraan populasi.
    aktual: dict[int, int] = defaultdict(int)
    perkiraan: dict[int, tuple[date, int]] = {}
    for r in session.execute(select(Telurpro.__table__).where(
            _sql_date_filter(Telurpro.Tgl, tgl - timedelta(days=14), tgl))).all():
        d = _to_date(r.Tgl)
        if not d or d > tgl:
            continue
        if d == tgl:
            aktual[r.ID] += r.Jmlh or 0
        if r.Jmlh and r.Persen and (r.ID not in perkiraan or d > perkiraan[r.ID][0]):
            faktor = 100 if r.Persen <= 1.5 else 1
            perkiraan[r.ID] = (d, round(r.Jmlh * 100 / (r.Persen * faktor)))

    hasil, kurang = [], []
    for a in ayam:
        house = _key(a.Kandang)
        m = mini.get(a.ID_Mini)
        b = batch.get(m.ID_kcl) if m else None
        masuk = _to_date(b.TglMsk) if b else None
        if masuk:
            umur = (tgl - masuk).days
        elif ("UMUR", house) in facts:
            value, at = facts[("UMUR", house)]
            umur = value - (at - tgl).days
        else:
            umur = None

        sumber = ""
        if a.ID in change:
            pop = max(0, change[a.ID][1] - keluar[a.ID])
        elif ("POPULASI", house) in facts:
            pop, sumber = facts[("POPULASI", house)][0], "dari Anda"
        elif a.ID in perkiraan:
            pop, sumber = perkiraan[a.ID][1], "perkiraan dari Telurpro"
        elif m and m.Jmlh:
            pop, sumber = m.Jmlh, "perkiraan dari Ayammini"
        else:
            pop = None

        if pop == 0 or (umur is not None and umur < 0):
            continue  # kandang kosong / ayam belum masuk pada tanggal itu
        if pop is None or umur is None:
            apa = [n for n, v in (("populasi", pop), ("umur", umur)) if v is None]
            kurang.append({"kandang": a.Kandang, "data": " dan ".join(apa)})
            continue
        s = standard_for_age(std, umur)
        if s["persen"] is None:
            kurang.append({"kandang": a.Kandang, "data": f"Persen di datapebanding umur {umur} hari"})
            continue
        hasil.append({
            "kandang": a.Kandang, "umur_hari": umur, "umur_minggu": umur // 7,
            "populasi": int(pop), "sumber_populasi": sumber,
            "persen": s["persen"], "butir_standar": round(pop * s["persen"] / 100),
            "egg_per_ekor": s["egg"],
            "egg_x_populasi": None if s["egg"] is None else round(pop * s["egg"]),
            "aktual": aktual.get(a.ID), "catatan": s["catatan"],
        })
    return {"tanggal": tgl, "kandang": hasil, "kurang": kurang,
            "egg_kumulatif": std["egg_kumulatif"]}


def ringkas(data: dict[str, Any]) -> dict[str, Any]:
    """Versi padat untuk konteks AI (hemat token)."""
    if data.get("error"):
        return data
    return {
        "tanggal": data["tanggal"].isoformat(),
        "kolom": ["kandang", "umur_hari", "ekor", "persen_standar", "butir_standar", "butir_aktual"],
        "baris": [[r["kandang"], r["umur_hari"], r["populasi"], r["persen"], r["butir_standar"], r["aktual"]]
                  for r in data["kandang"]],
        "kurang": data["kurang"],
    }


def format_answer(data: dict[str, Any]) -> str:
    if data.get("error"):
        return data["error"]
    rows = data["kandang"]
    tgl = data["tanggal"]
    label = f"{tgl.day} {_BULAN[tgl.month - 1].title()} {tgl.year}"
    total = sum(r["butir_standar"] for r in rows)
    out = [
        f"**Total produksi farm sesuai standar pada {label}: {_fmt(total)} butir** "
        f"({_fmt(total // 30)} papan {total % 30} butir), dari {len(rows)} kandang.",
        "",
        "| Kandang | Umur (mg/hari) | Ekor | Standar | Butir | Aktual |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        tanda = " (p)" if r["sumber_populasi"] else ""
        aktual = "belum input" if r["aktual"] is None else _fmt(r["aktual"])
        out.append(
            f"| {r['kandang']} | {r['umur_minggu']} / {r['umur_hari']} | {_fmt(r['populasi'])}{tanda} "
            f"| {_desimal(r['persen'])}% | {_fmt(r['butir_standar'])} | {aktual} |")
    out += ["", "Rumus: butir = ekor x Persen (datapebanding)."]

    eggs = [r for r in rows if r["egg_per_ekor"] is not None]
    if eggs:
        jenis = "kumulatif sampai umur tersebut" if data["egg_kumulatif"] else "sesuai kolom Egg"
        out += ["", f"**Telur menurut kolom Egg** ({jenis}):",
                "", "| Kandang | Egg/ekor | Ekor x Egg |", "|---|---|---|"]
        out += [f"| {r['kandang']} | {_desimal(r['egg_per_ekor'])} | {_fmt(r['egg_x_populasi'])} |" for r in eggs]
        out.append(f"| **Total** | | **{_fmt(sum(r['egg_x_populasi'] for r in eggs))}** |")

    # Evaluasi hanya untuk kandang yang produksinya sudah diinput.
    dicek = [r for r in rows if r["aktual"] is not None and r["butir_standar"] > 0]
    if dicek:
        rendah = sorted(
            (r for r in dicek if r["aktual"] < r["butir_standar"] * (1 - BATAS_KURANG)),
            key=lambda r: r["aktual"] - r["butir_standar"])
        if rendah:
            out += ["", "**Perlu diperiksa** (urut dari kekurangan terbesar):"]
            out += [
                f"- Kandang {r['kandang']}: kurang {_fmt(r['butir_standar'] - r['aktual'])} butir "
                f"({_desimal((1 - r['aktual'] / r['butir_standar']) * 100)}% di bawah standar)"
                for r in rendah]
            out.append("\nCek pakan, air minum, kesehatan ayam, dan ketepatan input pada kandang tersebut.")
        else:
            out += ["", f"Semua kandang yang sudah input ({len(dicek)}) sesuai standar."]

    notes = [f"(p) Kandang {r['kandang']}: ekor {r['sumber_populasi']}." for r in rows if r["sumber_populasi"]]
    notes += [f"Kandang {r['kandang']}: {r['catatan']}." for r in rows if r["catatan"]]
    if notes:
        out += [""] + [f"- {n.removeprefix('(p) ')}" for n in notes]
    if data["kurang"]:
        out += ["", "**Belum masuk total**, mohon beri tahu saya:"]
        out += [f"- Kandang {k['kandang']}: {k['data']}" for k in data["kurang"]]
        k = data["kurang"][0]["kandang"]
        out.append(f"\nContoh balasan: `populasi kandang {k} = 1000` atau `umur kandang {k} 30 minggu`.")
    return "\n".join(out)


def jawab_standar(session: Session, question: str, user_key: str, previous: str = "") -> str | None:
    """Kembalikan jawaban jadi, atau None bila pertanyaan harus diteruskan ke AI."""
    facts = parse_user_fact(question)
    if facts and (is_standard_question(previous) or is_standard_question(question)):
        save_user_facts(session, user_key, facts)
        if not is_standard_question(question):
            question = previous
    elif not is_standard_question(question):
        return None
    return format_answer(hitung(session, target_date(question, date.today()), user_key))
