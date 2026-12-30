"""Standar vaksin & evaluator jadwal (deterministik, tanpa token AI).

Membaca aturan teks bebas langsung dari tabel ``standard_vaksin`` setiap kali
dipanggil, sehingga perubahan isi tabel langsung berlaku pada Vaksin Monitor,
Scan Kejanggalan, maupun konteks AI.

Relasi identitas & umur ayam:
    mskanakayam.ID (ID_Kcl)  <-- ayammini.ID_kcl
    ayammini.ID    (ID_Mini) <-- ayam.ID_Mini
    Umur ayam      = hari_ini - mskanakayam.TglMsk

Pencocokan riwayat vaksin (per silsilah, TIDAK dicampur antar batch berbeda):
    ayamvaksin.ID_Kcl  = mskanakayam.ID
    OR ayamvaksin.ID_Mini = ayammini.ID
    OR ayamvaksin.ID_Bsr  = ayam.ID
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import MetaData, Table, select as sa_select
from sqlmodel import Session

from app.model.farm.ayam import Ayam
from app.model.farm.ayammini import Ayammini
from app.model.farm.ayamvaksin import Ayamvaksin
from app.model.farm.datakandang import Datakandang
from app.model.farm.mskanakayam import Mskanakayam
from app.model.farm.telurpro import Telurpro
from app.services.farm import pakan_muda as pm
from app.services.farm.farm_query_engine import _to_date

MAX_OVERDUE_DAYS = 14
UPCOMING_DAYS = 14
AGE_MATCH_TOLERANCE_EARLY = 30
ANCHOR_WINDOW_BEFORE = 7
ANCHOR_WINDOW_AFTER = 25
HISTORY_GRACE_BEFORE_ENTRY = 3
_WIB_TZ = timezone(timedelta(hours=7))


def _today_wib() -> date:
    return datetime.now(_WIB_TZ).date()


def _sort_key_id(val: Any) -> tuple[int, int, str]:
    s = _id(val)
    if not s:
        return (1, 0, "")
    return (0, int(s), s) if s.isdigit() else (0, 10**12, s)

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

_LIVE_TOKENS = {"live", "aktif"}
_KILL_TOKENS = {"kill", "killed", "inaktif", "inactivated", "mati"}
_PATHOGEN_CANON = {
    "nd": "nd",
    "ai": "ai",
    "ib": "ib",
    "eds": "eds",
    "ilt": "ilt",
    "cacar": "fowlpox",
    "pox": "fowlpox",
    "fowpox": "fowlpox",
    "fowlpox": "fowlpox",
    "coryza": "coryza",
    "coriza": "coryza",
    "korisa": "coryza",
    "koriza": "coryza",
    "snot": "coryza",
    "gumboro": "gumboro",
    "gemboro": "gumboro",
    "gomboro": "gumboro",
    "gamboro": "gumboro",
    "gumbro": "gumboro",
    "gembora": "gumboro",
    "ibd": "gumboro",
    "ae": "ae",
    "reovirus": "reovirus",
    "marek": "marek",
}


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


def _extract_dose_tag(text: str) -> str | None:
    """Ekstrak penanda urutan/pengulangan vaksin: *1..*N -> 'n:<N>', *u/*r -> 'u'."""
    raw = str(text or "").lower()
    m_star_num = re.search(r"\*\s*(\d{1,2})\b", raw)
    if m_star_num:
        n = int(m_star_num.group(1))
        if n >= 1:
            return f"n:{n}"
    if re.search(r"\*\s*[ur]\b", raw) or re.search(r"\b(?:berulang|ulang(?:an)?|revaksin(?:asi)?|booster|repeat)\b", raw):
        return "u"
    m_ord = re.search(r"\b(?:dosis\s*|ke\s*-?\s*)(\d{1,2})\b", raw)
    if m_ord:
        n = int(m_ord.group(1))
        if n >= 1:
            return f"n:{n}"
    if re.search(r"\bpertama\b", raw):
        return "n:1"
    if re.search(r"\bkedua\b", raw):
        return "n:2"
    if re.search(r"\bketiga\b", raw):
        return "n:3"
    return None


def _record_matches_order(target: str, record_text: str, required_count: int) -> bool:
    """Cek apakah catatan ayamvaksin menyebut nomor urutan secara eksplisit,
    misalnya 'gumboro 1' / 'gumboro-1' / 'gumboro ke-2' / 'gumboro 2'."""
    if not cocok_nama_vaksin(target, record_text):
        return False
    base_tokens = _norm_tokens(target)
    if not base_tokens:
        return False
    raw = str(record_text or "").lower()
    # 1) Penanda eksplisit (*2, ke-2, dosis 2, kedua, dst.)
    if _extract_dose_tag(raw) == f"n:{required_count}":
        return True
    # 2) Angka langsung setelah nama vaksin di ayamvaksin (mis. 'gumboro 1', 'gumboro 2')
    r_tokens = _norm_tokens(record_text)
    target_str = str(required_count)
    if target_str not in r_tokens:
        return False
    base_set = set(base_tokens)
    for i, tok in enumerate(r_tokens):
        if tok == target_str and i > 0 and r_tokens[i - 1] in base_set:
            return True
    return False


def _extract_repeat_interval_days(text: str) -> int | None:
    """Ekstrak interval pengulangan (*u) untuk hari, minggu, bulan, maupun tahun sesuai isi DB."""
    raw = _normalize_duration_text(str(text or "").lower())
    # 1) Dengan angka: 'setiap 30 hari', 'tiap 1 bulan', 'per 2 minggu', 'setiap 1 tahun', 'diulang tiap 6 bulan'
    m = re.search(
        r"\b(?:diulang|ulang(?:i|an)?\s+)?(?:setiap|tiap|per|every)\s*(\d{1,3})\s*(hari|days?|minggu|mgg|weeks?|bulan|bln|months?|tahun|thn|years?)\b",
        raw,
    )
    if m:
        days = _unit_to_days(int(m.group(1)), m.group(2))
        return days if 1 <= days <= 3650 else None
    # 2) Tanpa angka: 'setiap bulan', 'tiap tahun', 'per minggu', 'setiap hari'
    m_bare = re.search(
        r"\b(?:diulang|ulang(?:i|an)?\s+)?(?:setiap|tiap|per|every)\s*(hari|day|minggu|mgg|week|bulan|bln|month|tahun|thn|year)\b",
        raw,
    )
    if m_bare:
        return _unit_to_days(1, m_bare.group(1))
    # 3) Kata sifat periodik: 'harian', 'mingguan', 'bulanan', 'tahunan'
    if re.search(r"\btahunan\b", raw):
        return 365
    if re.search(r"\bbulanan\b", raw):
        return 30
    if re.search(r"\bmingguan\b", raw):
        return 7
    if re.search(r"\bharian\b", raw):
        return 1
    return None


def _dose_label(tag: str | None, interval_days: int | None = None) -> str:
    if tag and tag.startswith("n:"):
        return f"Ke-{tag[2:]}"
    if tag == "u":
        if interval_days:
            if interval_days % 365 == 0:
                return f"Ulang tiap {interval_days // 365} tahun"
            if interval_days % 30 == 0:
                return f"Ulang tiap {interval_days // 30} bulan"
            if interval_days % 7 == 0:
                return f"Ulang tiap {interval_days // 7} minggu"
            return f"Ulang tiap {interval_days} hari"
        return "Berulang"
    return ""


def _norm_tokens(text: str) -> list[str]:
    """Tokenisasi nama vaksin yang konsisten (mis. 'IB-120' -> ['ib', '120'])."""
    cleaned = str(text or "").lower()
    cleaned = re.sub(r"\*\s*(?:\d{1,2}|[ur])\b", " ", cleaned)
    cleaned = re.sub(r"\b(?:dosis\s*|ke\s*-?\s*)\d{1,2}\b", " ", cleaned)
    cleaned = re.sub(r"\b(?:pertama|kedua|ketiga)\b", " ", cleaned)
    cleaned = re.sub(r"\bla\s+sota\b", "lasota", cleaned)
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned)
    cleaned = re.sub(r"([a-z]+)(\d+)", r"\1 \2", cleaned)
    cleaned = re.sub(r"(\d+)([a-z]+)", r"\1 \2", cleaned)
    return [t for t in cleaned.split() if t]


def _strip_outer_parens(text: str) -> str:
    """Hilangkan tanda kurung pembungkus berlebih namun pertahankan penanda dosis di luar kurung."""
    s = str(text or "").strip()
    m_wrap = re.match(r"^\(([^()]+)\)\s*(\*\s*(?:\d{1,2}|[ur]))?$", s, flags=re.IGNORECASE)
    if m_wrap:
        inner = m_wrap.group(1).strip()
        tag = re.sub(r"\s+", "", m_wrap.group(2) or "")
        return f"{inner} {tag}".strip()
    return s.replace("(", " ").replace(")", " ")


def _clean_vaccine_name(raw: str) -> str:
    """Rapikan nama vaksin hasil potongan regex."""
    text = str(raw or "").strip()
    text = re.split(r"(?i)(?:[.;,]\s*)?\b(?:source|sumber)\b", text)[0]
    text = re.sub(r"\([^)]*PT\.?[^)]*\)", "", text, flags=re.IGNORECASE)
    text = re.sub(r"(?i)^(?:baru\s+|lalu\s+|kemudian\s+)?(?:di\s+)?(?:vaksin(?:asi)?|vaccine)\s+", "", text)
    text = re.sub(r"(?i)\s+(?:pada\s+|di\s+)?(?:umur\s+|usia\s+)?\d{1,3}\s*(?:-?\s*an\s*)?(?:hari|days?|minggu|mgg|weeks?|bulan|bln|months?)\b.*$", "", text)
    text = re.sub(r"(?i)\s+(?:diulang\s+|ulang(?:i|an)?\s+)?(?:setiap|tiap|per|every)\s*(?:\d{1,3}\s*)?(?:hari|days?|minggu|mgg|weeks?|bulan|bln|months?|tahun|thn|years?)\b.*$", "", text)
    text = re.sub(r"(?i)\s+(?:setiap|tiap|every)\s*$", "", text)
    text = re.sub(r"(?i)\s+(?:artinya|ket(?:erangan)?|note|catatan)\b.*$", "", text)
    text = _strip_outer_parens(text)
    text = text.strip(" \t\r\n.,;:-/")
    return re.sub(r"\s+", " ", text)


def _extract_trailing_star_tag(raw: str) -> str:
    """Ambil penanda dosis di akhir ekspresi (mis. '(IB 120 - IB Varian) *1' -> '*1')."""
    s = str(raw or "").strip()
    m = re.search(r"(\*\s*(?:\d{1,2}|[ur]))\s*$", s, flags=re.IGNORECASE)
    if not m:
        return ""
    return re.sub(r"\s+", "", m.group(1)).lower()


def _split_target_vaccines(raw: str) -> list[str]:
    """Pisahkan kombinasi vaksin seperti '(IB 120 - IB Varian) *1' menjadi daftar."""
    raw_clean = str(raw or "").strip()
    trailing_tag = _extract_trailing_star_tag(raw_clean)
    cleaned = _clean_vaccine_name(raw_clean)
    if not cleaned:
        return []
    parts = re.split(r"\s+(?:[-+/&]|dan|and)\s+|\s*[,;/+]\s*", cleaned, flags=re.IGNORECASE)
    hasil: list[str] = []
    seen: set[str] = set()
    for part in parts:
        name = _clean_vaccine_name(part)
        if not name or len(name) < 2:
            continue
        if trailing_tag and _extract_dose_tag(name) is None:
            name = f"{name} {trailing_tag}"
        key = name.casefold()
        if key in _NOISE_WORDS or key in seen:
            continue
        seen.add(key)
        hasil.append(name)
    return hasil if hasil else ([cleaned] if len(cleaned) >= 2 else [])


def _parse_targets_with_mode(raw: str) -> tuple[list[str], str]:
    """Pisahkan target vaksin; kembalikan (daftar_target, 'any'|'all').

    Jika ada kata 'atau'/'or', salah satu target yang sudah tercatat memenuhi aturan.
    """
    cleaned = _clean_vaccine_name(raw)
    if not cleaned:
        return [], "all"
    if re.search(r"\s+(?:atau|or)\s+", cleaned, flags=re.IGNORECASE):
        alt_parts = re.split(r"\s+(?:atau|or)\s+", cleaned, flags=re.IGNORECASE)
        hasil: list[str] = []
        seen: set[str] = set()
        for alt in alt_parts:
            name = _clean_vaccine_name(alt)
            if not name or len(name) < 2:
                continue
            key = name.casefold()
            if key in _NOISE_WORDS or key in seen:
                continue
            seen.add(key)
            hasil.append(name)
        if len(hasil) >= 2:
            return hasil, "any"
    return _split_target_vaccines(raw), "all"


def _extract_sources(text: str, target_vaccines: list[str]) -> dict[str, str]:
    """Ekstrak pasangan nama vaksin -> produsen PT. dari teks bebas."""
    sources: dict[str, str] = {}
    if not text:
        return sources

    source_block_match = re.search(r"(?i)\b(?:source|sumber)\b[\s:.-]*(.+)", text)
    search_area = source_block_match.group(1) if source_block_match else text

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
        for tv in target_vaccines:
            tv_norm = " ".join(_norm_tokens(tv))
            if tv_norm and (tv_norm == left_norm or tv_norm in left_norm or left_norm in tv_norm):
                sources[tv] = company_fmt
                break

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

    if len(target_vaccines) == 1 and target_vaccines[0] not in sources:
        all_pt = re.findall(r"(?i)\bPT\.?\s*([A-Za-z0-9][A-Za-z0-9.\-]*)", search_area)
        if len(set(p.lower() for p in all_pt)) == 1 and all_pt:
            sources[target_vaccines[0]] = f"PT. {all_pt[0].strip(' .,-')}"

    return sources


def cocok_nama_vaksin(target: str, record_text: str) -> bool:
    """Cocokkan nama vaksin standar dengan catatan lapangan secara akurat.

    Contoh cocok:
    - 'ND AI Kill' <-> 'ND-AI Kill', 'ND+AI Kill', 'NDAI Kill', 'ND AI'
      (TIDAK cocok 'ND AI Live')
    - 'ND LS Live' <-> 'ND-LS Live', 'NDLS Live', 'ND Lasota Live', 'ND La Sota', 'ND LS'
      (TIDAK cocok 'ND LS Kill')
    - 'IB 120' <-> 'IB120', 'IB-120', 'IB 120 - IB Varian' (TIDAK cocok 'IB Varian' saja)
    - 'IB Varian' <-> 'IB-Varian', 'IB Var', 'IB Variant'
    """
    t_tokens = _norm_tokens(target)
    r_tokens = _norm_tokens(record_text)
    if not t_tokens or not r_tokens:
        return False



    t_set = set(t_tokens)
    r_set = set(r_tokens)

    # Cegah salah cocok antara vaksin tipe Kill dan Live
    target_wants_kill = bool(t_set & _KILL_TOKENS)
    target_wants_live = bool(t_set & _LIVE_TOKENS)
    record_is_kill = bool(r_set & _KILL_TOKENS)
    record_is_live = bool(r_set & _LIVE_TOKENS)

    if target_wants_kill and record_is_live and not record_is_kill:
        return False
    if target_wants_live and record_is_kill and not record_is_live:
        return False

    def _canon_pathogens(tokens: list[str]) -> set[str]:
        found: set[str] = set()
        tset = set(tokens)
        for tok in tset:
            if tok in _PATHOGEN_CANON:
                found.add(_PATHOGEN_CANON[tok])
        if "ndls" in tset:
            found.add("nd")
        if "ndai" in tset:
            found.update({"nd", "ai"})
        if "ibvar" in tset or "ibvarian" in tset or "ib120" in tset:
            found.add("ib")
        return found

    def _match_single_segment(seg_text: str) -> bool:
        seg_tokens = _norm_tokens(seg_text)
        if not seg_tokens:
            return False
        seg_set = set(seg_tokens)
        seg_kill = bool(seg_set & _KILL_TOKENS)
        seg_live = bool(seg_set & _LIVE_TOKENS)
        if target_wants_kill and seg_live and not seg_kill:
            return False
        if target_wants_live and seg_kill and not seg_live:
            return False

        t_path = _canon_pathogens(t_tokens)
        s_path = _canon_pathogens(seg_tokens)
        # Cegah vaksin tunggal (mis. 'AI Kill') cocok ke kombinasi berbeda (mis. 'ND AI Kill'),
        # dan 'ND EDS IB' cocok ke 'ND EDS IB Coryza'.
        if t_path and s_path and (s_path - t_path):
            return False

        t_joined = "".join(t_tokens)
        s_joined = "".join(seg_tokens)
        if len(t_joined) >= 4 and t_joined in s_joined:
            return True

        expanded = set(seg_set)
        if "lasota" in seg_set or "ls" in seg_set:
            expanded.update({"lasota", "ls"})
        if "ndls" in seg_set:
            expanded.update({"nd", "ls"})
        if "ndai" in seg_set:
            expanded.update({"nd", "ai"})
        if "variant" in seg_set or "varian" in seg_set or "var" in seg_set:
            expanded.update({"variant", "varian", "var"})
        if "ibvar" in seg_set or "ibvarian" in seg_set:
            expanded.update({"ib", "varian", "variant", "var"})
        if "ib120" in seg_set:
            expanded.update({"ib", "120"})
        gumboro_alias = {"gumboro", "gemboro", "gomboro", "gamboro", "gumbro", "gembora", "ibd"}
        if seg_set & gumboro_alias:
            expanded.update(gumboro_alias)
        coryza_alias = {"coryza", "coriza", "korisa", "koriza", "snot"}
        if seg_set & coryza_alias:
            expanded.update(coryza_alias)
        pox_alias = {"fowlpox", "fowpox", "pox", "cacar"}
        if seg_set & pox_alias:
            expanded.update(pox_alias)
        if seg_set & _KILL_TOKENS:
            expanded.update(_KILL_TOKENS)
        if seg_set & _LIVE_TOKENS:
            expanded.update(_LIVE_TOKENS)

        norm_t_tokens = []
        for tok in t_tokens:
            if tok in gumboro_alias:
                norm_t_tokens.append("gumboro")
            elif tok in coryza_alias:
                norm_t_tokens.append("coryza")
            elif tok in pox_alias:
                norm_t_tokens.append("fowlpox")
            else:
                norm_t_tokens.append(tok)

        if all(tok in expanded for tok in norm_t_tokens):
            return True

        ignorable = {"live", "kill", "killed", "inaktif", "inactivated", "vaksin", "vaccine"}
        core_tokens = [tok for tok in norm_t_tokens if tok not in ignorable]
        if len(core_tokens) >= 2 and all(tok in expanded for tok in core_tokens):
            return True
        return False

    # Jika catatan berisi beberapa vaksin yang dipisah koma/plus/'dan'/strip berspasi,
    # cek per segmen terlebih dahulu agar 'IB 120 - IB Varian' cocok untuk 'IB 120' maupun 'IB Varian',
    # sementara 'ND AI Kill' tetap dianggap satu vaksin kombinasi tunggal.
    if _match_single_segment(record_text):
        return True
    segments = [
        seg.strip()
        for seg in re.split(r"\s+(?:[-+/&]|dan|and|atau|or)\s+|\s*[,;/+]\s*", str(record_text or ""), flags=re.IGNORECASE)
        if seg.strip()
    ]
    if len(segments) > 1:
        for seg in segments:
            if _match_single_segment(seg):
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


def _unit_to_days(angka: int, satuan: str) -> int:
    s = (satuan or "").strip().lower()
    if s.startswith(("thn", "tahun", "year")):
        return angka * 365
    if s.startswith(("bln", "bulan", "month")):
        return angka * 30
    if s.startswith(("mgg", "minggu", "week")):
        return angka * 7
    return angka


def _normalize_duration_text(text: str) -> str:
    """Normalisasi 'setahun'/'sebulan'/'seminggu'/'sehari' dan bentuk tanpa angka."""
    out = re.sub(r"(?i)\bsetahun\b", "1 tahun", text)
    out = re.sub(r"(?i)\bsebulan\b", "1 bulan", out)
    out = re.sub(r"(?i)\bseminggu\b", "1 minggu", out)
    out = re.sub(r"(?i)\bsehari\b", "1 hari", out)
    return out


def parse_aturan_vaksin(standar_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ubah baris teks bebas di ``standard_vaksin`` menjadi aturan terstruktur."""
    aturan: list[dict[str, Any]] = []
    seen_keys: set[tuple] = set()

    def _tambah(rule: dict[str, Any]) -> None:
        key = (
            rule["tipe"],
            tuple(sorted(t.casefold() for t in rule["target_vaksin"])),
            rule.get("mode_target", "all"),
            rule.get("umur_hari"),
            (rule.get("anchor_vaksin") or "").casefold(),
            rule.get("jeda_hari"),
            rule.get("produksi_min_persen"),
            rule.get("produksi_max_persen"),
        )
        if key in seen_keys:
            return
        seen_keys.add(key)
        aturan.append(rule)

    for idx, row in enumerate(standar_rows, start=1):
        full_text = _normalize_duration_text(_row_text(row))
        if not full_text:
            continue
        nomor = row.get("nomor", row.get("Nomor", idx))

        # --- POLA PRODUKSI: "setelah persen produksi mulai dari 25%-40% vaksin ..." ---
        # Ini bukan jadwal umur dan bukan relasi setelah vaksin lain.
        m_prod = re.search(
            r"(?i)(?:setelah\s+)?(?:persen(?:tase)?\s+)?produksi\s+(?:mulai\s+)?(?:dari\s+)?(\d{1,3})\s*%\s*(?:-|sampai(?:\s+dengan)?|s\s*d)\s*(\d{1,3})\s*%\s*(?:baru\s+)?vaksin(?:asi)?\s+(.+)$",
            full_text,
        )
        if m_prod:
            min_pct = float(m_prod.group(1))
            max_pct = float(m_prod.group(2))
            targets, mode_target = _parse_targets_with_mode(m_prod.group(3))
            if 0 <= min_pct <= max_pct <= 100 and targets:
                _tambah({
                    "nomor": nomor,
                    "tipe": "produksi",
                    "produksi_min_persen": min_pct,
                    "produksi_max_persen": max_pct,
                    "target_vaksin": targets,
                    "mode_target": mode_target,
                    "sources": _extract_sources(full_text, targets),
                    "teks_asli": full_text,
                    "anchor_vaksin": None,
                    "jeda_hari": None,
                    "umur_hari": None,
                })
                continue

        # --- POLA 1: "5 days / 1 bulan setelah Vaksin ND LS Live di 40 an day baru vaksin IB 120 - IB Varian..." ---
        m_rel = re.search(
            r"(?i)(\d{1,3})\s*(hari|days?|minggu|mgg|weeks?|bulan|bln|months?)\s*(?:setelah|sesudah|after)\s+"
            r"(?:vaksin(?:asi)?\s+)?([A-Za-z0-9(][A-Za-z0-9\s\-/+*()]{1,55}?)"
            r"(?:\s+(?:di|pada)\s+(?:umur\s+|usia\s+)?(\d{1,3})\s*(?:-?\s*an\s*)?(hari|days?|minggu|mgg|weeks?|bulan|bln|months?)?)?"
            r"(?:\s+(?:baru|lalu|kemudian|maka)\s+(?:(?:di\s+)?vaksin(?:asi)?\s+)?|\s*(?:->|:|,|;|\s+vaksin(?:asi)?\s+))"
            r"([A-Za-z0-9(][^.\n;]{2,110})",
            full_text,
        )
        if m_rel:
            jeda = _unit_to_days(int(m_rel.group(1)), m_rel.group(2))
            anchor_raw = _clean_vaccine_name(m_rel.group(3))
            anchor_age = _unit_to_days(int(m_rel.group(4)), m_rel.group(5) or "hari") if m_rel.group(4) else None
            targets, mode_target = _parse_targets_with_mode(m_rel.group(6))
            if 0 < jeda <= 365 and anchor_raw and targets:
                sources = _extract_sources(full_text, targets)
                if anchor_age is not None and 0 < anchor_age <= 730:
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
                    "mode_target": mode_target,
                    "sources": sources,
                    "teks_asli": full_text,
                    "turunan_acuan": False,
                })
                continue

        # --- POLA 1B: "setelah vaksin X, Y hari/minggu/bulan kemudian vaksin Z" ---
        m_rel_alt = re.search(
            r"(?i)(?:setelah|sesudah|after)\s+(?:vaksin(?:asi)?\s+)?([A-Za-z0-9(][A-Za-z0-9\s\-/+*()]{1,55}?)"
            r"(?:\s+(?:di|pada)\s+(?:umur\s+|usia\s+)?(\d{1,3})\s*(?:-?\s*an\s*)?(hari|days?|minggu|mgg|weeks?|bulan|bln|months?)?)?"
            r"[,;\s]+(\d{1,3})\s*(hari|days?|minggu|mgg|weeks?|bulan|bln|months?)\s*(?:kemudian|setelahnya|later)?"
            r"(?:\s+(?:baru|lalu|kemudian|maka)\s+(?:(?:di\s+)?vaksin(?:asi)?\s+)?|\s*(?:->|:|,|;|\s+vaksin(?:asi)?\s+))"
            r"([A-Za-z0-9(][^.\n;]{2,110})",
            full_text,
        )
        if m_rel_alt:
            anchor_raw = _clean_vaccine_name(m_rel_alt.group(1))
            anchor_age = _unit_to_days(int(m_rel_alt.group(2)), m_rel_alt.group(3) or "hari") if m_rel_alt.group(2) else None
            jeda = _unit_to_days(int(m_rel_alt.group(4)), m_rel_alt.group(5))
            targets, mode_target = _parse_targets_with_mode(m_rel_alt.group(6))
            if 0 < jeda <= 365 and anchor_raw and targets:
                sources = _extract_sources(full_text, targets)
                if anchor_age is not None and 0 < anchor_age <= 730:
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
                    "mode_target": mode_target,
                    "sources": sources,
                    "teks_asli": full_text,
                    "turunan_acuan": False,
                })
                continue

        # --- POLA 1C: "setelah vaksin X baru vaksin Y" (tanpa angka jeda hari) ---
        m_rel_no_days = re.search(
            r"(?i)(?:setelah|sesudah|after)\s+(?:vaksin(?:asi)?\s+)?([A-Za-z0-9(][A-Za-z0-9\s\-/+*()]{1,55}?)"
            r"(?:\s+(?:di|pada)\s+(?:umur\s+|usia\s+)?(\d{1,3})\s*(?:-?\s*an\s*)?(hari|days?|minggu|mgg|weeks?|bulan|bln|months?)?)?"
            r"\s+(?:baru|lalu|kemudian|maka)\s+(?:(?:di\s+)?vaksin(?:asi)?\s+)?([A-Za-z0-9(][^.\n;]{2,110})",
            full_text,
        )
        if m_rel_no_days:
            anchor_raw = _clean_vaccine_name(m_rel_no_days.group(1))
            anchor_age = _unit_to_days(int(m_rel_no_days.group(2)), m_rel_no_days.group(3) or "hari") if m_rel_no_days.group(2) else None
            targets, mode_target = _parse_targets_with_mode(m_rel_no_days.group(4))
            if anchor_raw and targets:
                _tambah({
                    "nomor": nomor,
                    "tipe": "setelah_vaksin",
                    "umur_hari": anchor_age,
                    "perkiraan_umur": bool(re.search(r"(?i)\d{1,3}\s*-?\s*an\s*(?:hari|days?)", full_text)),
                    "anchor_vaksin": anchor_raw,
                    "anchor_umur_hari": anchor_age,
                    "jeda_hari": 0,
                    "target_vaksin": targets,
                    "mode_target": mode_target,
                    "sources": _extract_sources(full_text, targets),
                    "teks_asli": full_text,
                    "turunan_acuan": False,
                })
                continue

        # Jangan pernah salah tafsir kalimat "X hari setelah ..." sebagai aturan umur X hari
        if re.search(r"(?i)\b(?:setelah|sesudah|after)\b", full_text):
            continue

        # --- POLA 2A: rentang umur eksplisit, mis. "42-45 day Vaksin ..." ---
        # Simpan awal rentang sebagai tanggal mulai due; status tidak boleh aktif
        # sebelum batas bawah rentang tercapai.
        m_age_range = re.search(
            r"(?i)(?:umur\s+|usia\s+|hari\s+ke[-\s]*)?(\d{1,3})\s*-\s*(\d{1,3})\s*(hari|days?|minggu|mgg|weeks?|bulan|bln|months?)\s*(?:vaksin(?:asi)?|vaccine|:|-)?\s*([A-Za-z0-9][^.\n;]{2,80})",
            full_text,
        )
        if m_age_range:
            umur_awal = _unit_to_days(int(m_age_range.group(1)), m_age_range.group(3))
            umur_akhir = _unit_to_days(int(m_age_range.group(2)), m_age_range.group(3))
            targets, mode_target = _parse_targets_with_mode(m_age_range.group(4))
            if 0 <= umur_awal <= umur_akhir <= 730 and targets:
                _tambah({
                    "nomor": nomor,
                    "tipe": "umur",
                    "umur_hari": umur_awal,
                    "umur_hari_akhir": umur_akhir,
                    "perkiraan_umur": False,
                    "anchor_vaksin": None,
                    "anchor_umur_hari": None,
                    "jeda_hari": None,
                    "target_vaksin": targets,
                    "mode_target": mode_target,
                    "sources": _extract_sources(full_text, targets),
                    "teks_asli": full_text,
                    "turunan_acuan": False,
                })
                continue

        # --- POLA 2: Berbasis umur langsung (hari, minggu, bulan) ---
        age_patterns = (
            r"(?i)(?:umur\s+|usia\s+|hari\s+ke[-\s]*|day\s*)?(\d{1,3})\s*(?:-?\s*an\s*)?(hari|days?|minggu|mgg|weeks?|bulan|bln|months?)\s*(?:vaksin(?:asi)?|vaccine|:|-)?\s*([A-Za-z0-9][^.\n;]{2,80})",
            r"(?i)(?:day|hari\s+ke)[-\s]*(\d{1,3})\s*(?:vaksin(?:asi)?|vaccine|:|-)?\s*([A-Za-z0-9][^.\n;]{2,80})",
            r"(?i)(?:vaksin(?:asi)?\s+)?([A-Za-z0-9][A-Za-z0-9\s\-/+]{1,45}?)\s+(?:pada\s+|di\s+)?(?:umur\s+|usia\s+|hari\s+ke[-\s]*|day\s*)(\d{1,3})\s*(?:-?\s*an\s*)?(hari|days?|minggu|mgg|weeks?|bulan|bln|months?)",
        )
        for pat_idx, pat in enumerate(age_patterns):
            m_age = re.search(pat, full_text)
            if not m_age:
                continue
            if pat_idx == 0:
                umur = _unit_to_days(int(m_age.group(1)), m_age.group(2))
                target_raw = m_age.group(3)
            elif pat_idx == 1:
                umur = int(m_age.group(1))
                target_raw = m_age.group(2)
            else:
                target_raw = m_age.group(1)
                umur = _unit_to_days(int(m_age.group(2)), m_age.group(3))
            if not (0 <= umur <= 730):
                continue
            targets, mode_target = _parse_targets_with_mode(target_raw)
            if not targets:
                continue
            _tambah({
                "nomor": nomor,
                "tipe": "umur",
                "umur_hari": umur,
                "perkiraan_umur": bool(re.search(r"(?i)\d{1,3}\s*-?\s*an\s*(?:hari|days?)", full_text)),
                "anchor_vaksin": None,
                "anchor_umur_hari": None,
                "jeda_hari": None,
                "target_vaksin": targets,
                "mode_target": mode_target,
                "sources": _extract_sources(full_text, targets),
                "teks_asli": full_text,
                "turunan_acuan": False,
            })
            break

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


def _build_lineages(session: Session) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Bangun silsilah exact: mskanakayam.ID -> ayammini.ID_kcl -> ayam.ID_Mini -> ayamvaksin.

    Setiap silsilah (lineage) berdiri sendiri sehingga umur dan riwayat vaksin
    TIDAK pernah tercampur antar batch berbeda yang kebetulan satu nama kandang.
    """
    ayam_rows = session.execute(sa_select(Ayam.__table__)).mappings().all()
    mini_rows = session.execute(sa_select(Ayammini.__table__)).mappings().all()
    batch_rows = session.execute(sa_select(Mskanakayam.__table__)).mappings().all()
    master_rows = session.execute(sa_select(Datakandang.__table__)).mappings().all()
    vaccine_rows = session.execute(sa_select(Ayamvaksin.__table__)).mappings().all()

    mini_by_id = {_id(r.get("ID")): r for r in mini_rows if _id(r.get("ID"))}
    batch_by_id = {_id(r.get("ID")): r for r in batch_rows if _id(r.get("ID"))}

    # Indeks riwayat vaksin per masing-masing jalur ID: ID_Bsr, ID_Mini, ID_Kcl
    vax_by_bsr: dict[str, list[dict[str, Any]]] = defaultdict(list)
    vax_by_mini: dict[str, list[dict[str, Any]]] = defaultdict(list)
    vax_by_kcl: dict[str, list[dict[str, Any]]] = defaultdict(list)

    # Urutkan sumber berdasarkan ID_Kcl lalu tanggal agar seluruh riwayat
    # batch anak ayam terbaca deterministik (bukan urutan fisik tabel MariaDB).
    vaccine_rows.sort(key=lambda row: (
        _id(row.get("ID_Kcl")),
        _date_iso(row.get("Tgl")) or "",
        _id(row.get("ID_Mini")),
        _id(row.get("ID_Bsr")),
    ))

    for v in vaccine_rows:
        tgl_iso = _date_iso(v.get("Tgl")) or ""
        vaksin_txt = str(v.get("Vaksin") or "").strip()
        per_txt = str(v.get("PerVaksin") or "").strip()
        ket_txt = str(v.get("KetUmum") or "").strip()
        if not (vaksin_txt or per_txt or ket_txt):
            continue
        b_id = _id(v.get("ID_Bsr"))
        m_id = _id(v.get("ID_Mini"))
        k_id = _id(v.get("ID_Kcl"))
        rec = {
            "tanggal": tgl_iso,
            "vaksin": vaksin_txt,
            "per_vaksin": per_txt,
            "ket_umum": ket_txt,
            "id_kcl": k_id,
            "id_mini": m_id,
            "id_bsr": b_id,
        }
        if b_id:
            vax_by_bsr[b_id].append(rec)
        if m_id:
            vax_by_mini[m_id].append(rec)
        if k_id:
            vax_by_kcl[k_id].append(rec)

    def _collect_lineage_history(id_bsr: str, id_mini: str, id_kcl: str) -> list[dict[str, Any]]:
        """Ambil seluruh riwayat vaksin untuk satu silsilah exact.

        Utamakan semua baris dengan ID_Kcl yang cocok; selain itu ikut sertakan
        baris dengan ID_Mini/ID_Bsr milik silsilah ini apabila kolom ID_Kcl-nya
        kosong/0 (sehingga tidak pernah mencampur vaksin batch ID_Kcl lain,
        namun vaksin fase mini/besar yang hanya mengisi ID_Mini/ID_Bsr tetap
        terbaca dan tidak memicu status terlambat palsu).
        """
        candidates: list[dict[str, Any]] = []
        if id_kcl:
            candidates.extend(vax_by_kcl.get(id_kcl, ()))
        if id_mini:
            for rec in vax_by_mini.get(id_mini, ()):
                if not rec.get("id_kcl") or (id_kcl and rec.get("id_kcl") == id_kcl):
                    candidates.append(rec)
        if id_bsr:
            for rec in vax_by_bsr.get(id_bsr, ()):
                if not rec.get("id_kcl") or (id_kcl and rec.get("id_kcl") == id_kcl):
                    candidates.append(rec)

        seen: set[tuple[str, str, str, str]] = set()
        out: list[dict[str, Any]] = []
        for rec in candidates:
            sig = (
                rec["tanggal"],
                rec["vaksin"].casefold(),
                rec["per_vaksin"].casefold(),
                rec["ket_umum"].casefold(),
            )
            if sig in seen:
                continue
            seen.add(sig)
            out.append(rec)
        out.sort(key=lambda item: item.get("tanggal") or "", reverse=True)
        return out

    lineages: list[dict[str, Any]] = []
    # Agregasi untuk kompatibilitas field response `data` per kandang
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
            }
        return pens[key]

    for master in master_rows:
        ensure_pen(master.get("Kandang"), "besar")

    def register_lineage(
        kandang: str,
        fase: str,
        id_bsr: str,
        id_mini: str,
        id_kcl: str,
    ) -> None:
        batch = batch_by_id.get(id_kcl)
        tgl_masuk = _date_iso(batch.get("TglMsk")) if batch else None
        riwayat = _collect_lineage_history(id_bsr, id_mini, id_kcl)

        lineages.append({
            "kandang": kandang,
            "fase": fase,
            "id_bsr": id_bsr,
            "id_mini": id_mini,
            "id_kcl": id_kcl,
            "tgl_masuk": tgl_masuk,
            "riwayat_vaksin": riwayat,
        })

        pen = ensure_pen(kandang, fase)
        if pen is None:
            return
        pen["kelompok"].append({
            "tgl_masuk": tgl_masuk,
            "fase": fase,
            "id_bsr": id_bsr or None,
            "id_mini": id_mini or None,
            "id_kcl": id_kcl or None,
        })
        seen_v = pen["_seen_vaccines"]
        for rec in riwayat:
            sig = (rec["tanggal"], rec["vaksin"].casefold(), rec["per_vaksin"].casefold())
            if sig in seen_v:
                continue
            seen_v.add(sig)
            pen["riwayat_vaksin"].append({
                "tanggal": rec["tanggal"],
                "vaksin": rec["vaksin"],
                "per_vaksin": rec["per_vaksin"],
            })

    # 1. Kandang besar: ayam.ID -> ayam.ID_Mini -> ayammini.ID_kcl -> mskanakayam.ID
    for bird in ayam_rows:
        nama = str(bird.get("Kandang") or "").strip()
        if not nama:
            continue
        id_bsr = _id(bird.get("ID"))
        id_mini = _id(bird.get("ID_Mini"))
        mini = mini_by_id.get(id_mini)
        id_kcl = _id(mini.get("ID_kcl")) if mini else ""
        register_lineage(nama, "besar", id_bsr, id_mini, id_kcl)

    # 2. Kelompok Mini aktif: ayammini.ID -> ayammini.ID_kcl -> mskanakayam.ID
    for id_mini, m in mini_by_id.items():
        if not pm._flag(m.get("PosAyamMini")):
            continue
        label = f"Mini {str(m.get('Kelas') or m.get('Ket') or id_mini).strip().upper()}"
        id_kcl = _id(m.get("ID_kcl"))
        register_lineage(label, "mini", "", id_mini, id_kcl)

    # 3. Kelompok Anak Ayam Kecil aktif: mskanakayam.ID
    for id_kcl, b in batch_by_id.items():
        if not pm._flag(b.get("PosAyamKcl")):
            continue
        label = f"Kecil {str(b.get('Kelas') or id_kcl).strip().upper()}"
        register_lineage(label, "kecil", "", "", id_kcl)

    # Urutkan seluruh silsilah berdasarkan ID_Kcl (lalu ID_Mini, ID_Bsr) agar
    # evaluasi ayam besar selalu berurutan dari semua ID_Kcl.
    lineages.sort(key=lambda item: (
        _sort_key_id(item.get("id_kcl")),
        _sort_key_id(item.get("id_mini")),
        _sort_key_id(item.get("id_bsr")),
    ))

    kandang_data: list[dict[str, Any]] = []
    for pen in pens.values():
        pen.pop("_seen_vaccines", None)
        pen["kelompok"].sort(key=lambda item: (
            _sort_key_id(item.get("id_kcl")),
            _sort_key_id(item.get("id_mini")),
            _sort_key_id(item.get("id_bsr")),
        ))
        pen["riwayat_vaksin"].sort(key=lambda item: item.get("tanggal") or "", reverse=True)
        kandang_data.append(pen)
    kandang_data.sort(key=lambda item: item["kandang"].casefold())

    return lineages, kandang_data


def kumpulkan_data_monitoring(session: Session) -> dict[str, Any]:
    """Kumpulkan data kandang (termasuk Mini & Kecil aktif) beserta riwayat vaksin warisan silsilah."""
    _, kandang_data = _build_lineages(session)
    return {"data": kandang_data}


def _status_text(sisa_hari: int) -> str:
    if sisa_hari < 0:
        return f"Terlambat {abs(sisa_hari)} hari"
    if sisa_hari == 0:
        return "Hari ini"
    if sisa_hari == 1:
        return "Besok"
    return f"Dalam {sisa_hari} hari"


def _format_target_label(nama: str, sources: dict[str, str], interval_days: int | None = None) -> str:
    dose = _dose_label(_extract_dose_tag(nama), interval_days=interval_days)
    base = f"{nama} ({dose})" if dose else nama
    src = sources.get(nama, "").strip()
    return f"{base} · {src}" if src else base


def evaluasi_vaksin_kandang(
    session: Session,
    today: date | None = None,
    *,
    max_overdue_days: int = MAX_OVERDUE_DAYS,
    upcoming_days: int = UPCOMING_DAYS,
) -> dict[str, Any]:
    """Evaluasi kepatuhan jadwal vaksin per silsilah (ID_Kcl -> ID_Mini -> ID_Bsr)."""
    hari_ini = today or _today_wib()
    standar_rows = baca_standar(session)
    aturan = parse_aturan_vaksin(standar_rows)
    lineages, kandang_data = _build_lineages(session)

    # Telurpro menyimpan Persen dan Tgl; ambil tanggal pertama produksi melewati
    # ambang minimum. Jika data sudah melewati batas atas, vaksin tetap perlu
    # diproses (jangan sampai jendela 25%-40% terlewat hanya karena scan terlambat).
    produksi_by_bsr: dict[str, list[dict[str, Any]]] = defaultdict(list)
    try:
        for r in session.execute(sa_select(Telurpro.__table__)).mappings().all():
            b_id = _id(r.get("ID"))
            tgl_p = _to_date(r.get("Tgl"))
            persen_val = r.get("Persen")
            if not b_id or tgl_p is None or persen_val is None:
                continue
            produksi_by_bsr[b_id].append({"tanggal": tgl_p, "persen": float(persen_val)})
        for rows in produksi_by_bsr.values():
            rows.sort(key=lambda x: x["tanggal"])
    except Exception:
        # Kegagalan membaca data produksi tidak boleh mengubah aturan menjadi
        # aturan umur atau membuat pengingat palsu. Rule produksi akan dilewati.
        produksi_by_bsr = defaultdict(list)

    pengingat: list[dict[str, Any]] = []
    peringatan_scan: list[dict[str, Any]] = []
    terlewat_lama_count = 0
    seen_reminder_ids: set[str] = set()

    for lin in lineages:
        nama_kandang = lin["kandang"]
        tgl_masuk = _to_date(lin.get("tgl_masuk"))
        if tgl_masuk is None:
            continue
        umur_hari = (hari_ini - tgl_masuk).days
        if umur_hari < 0:
            continue

        # Parse riwayat vaksin milik silsilah ini saja (dari ID_Kcl, ID_Mini, ID_Bsr)
        parsed_history: list[tuple[date, str]] = []
        for rec in lin["riwayat_vaksin"]:
            tgl_v = _to_date(rec.get("tanggal"))
            if tgl_v is None:
                continue
            # Baris yang ID_Kcl-nya cocok exact milik batch ini selalu dihitung
            # sebagai sumber utama ayamvaksin (jangan dibuang karena beda tanggal masuk).
            same_kcl = bool(lin.get("id_kcl")) and rec.get("id_kcl") == lin.get("id_kcl")
            if not same_kcl and tgl_v < tgl_masuk - timedelta(days=HISTORY_GRACE_BEFORE_ENTRY):
                continue
            combined = " ".join(
                part for part in (
                    rec.get("vaksin") or "",
                    rec.get("per_vaksin") or "",
                    rec.get("ket_umum") or "",
                )
                if part.strip()
            )
            if combined:
                parsed_history.append((tgl_v, combined))
        parsed_history.sort(key=lambda x: x[0])

        id_tag = "/".join(x for x in (
            f"Kcl:{lin['id_kcl']}" if lin.get("id_kcl") else "",
            f"Mini:{lin['id_mini']}" if lin.get("id_mini") else "",
            f"Bsr:{lin['id_bsr']}" if lin.get("id_bsr") else "",
        ) if x)

        for rule in aturan:
            targets: list[str] = rule["target_vaksin"]
            sources: dict[str, str] = rule.get("sources") or {}

            # BATAS KELOMPOK: standar produksi dan vaksin EDS/EDS-Coryza
            # bukan pengingat untuk anak ayam pada fase Kecil. Persentase
            # Telurpro adalah produksi layer, bukan indikator umur Kecil A.
            # Tanpa pembatas ini, produksi kandang besar dapat memicu nomor 14
            # pada semua lineage, dan AI Kill umur awal memicu EDS pada Kecil A.
            fase_lineage = str(lin.get("fase") or "").strip().casefold()
            target_text = " ".join(targets).casefold()
            if fase_lineage == "kecil" and ("eds" in target_text):
                continue
            if rule.get("tipe") == "produksi" and fase_lineage != "besar":
                continue

            due_date: date | None = None
            patokan_teks = ""
            sumber_tanggal = ""
            check_since: date = tgl_masuk

            if rule["tipe"] == "produksi":
                id_bsr_lin = lin.get("id_bsr") or ""
                if not id_bsr_lin:
                    continue
                ambang = float(rule.get("produksi_min_persen", 25))
                pemicu = next(
                    (r for r in produksi_by_bsr.get(id_bsr_lin, ()) if r["persen"] >= ambang),
                    None,
                )
                if pemicu is None:
                    # Kandang ini belum mencapai produksi minimal: rule produksi belum aktif.
                    continue
                due_date = pemicu["tanggal"]
                check_since = due_date - timedelta(days=3)
                sumber_tanggal = "telurpro_persen"
                patokan_teks = (
                    f"jadwal hitung dari produksi kandang mencapai {pemicu['persen']:g}% "
                    f"(ambang {ambang:g}%; tgl {due_date:%d-%m-%Y}); belum ada di ayamvaksin"
                )

            elif rule["tipe"] == "umur":
                target_age = rule["umur_hari"]
                due_date = tgl_masuk + timedelta(days=target_age)
                if target_age <= 60:
                    # Termasuk aturan 1 bulan (30 hari): cek seluruh riwayat batch sejak masuk
                    check_since = tgl_masuk - timedelta(days=HISTORY_GRACE_BEFORE_ENTRY)
                else:
                    check_since = max(
                        tgl_masuk - timedelta(days=HISTORY_GRACE_BEFORE_ENTRY),
                        tgl_masuk + timedelta(days=max(0, target_age - AGE_MATCH_TOLERANCE_EARLY)),
                    )
                prefix = "perkiraan " if rule.get("perkiraan_umur") else ""
                umur_akhir = rule.get("umur_hari_akhir")
                rentang_label = (
                    f"-{umur_akhir} hari" if umur_akhir is not None and umur_akhir != target_age else ""
                )
                sumber_tanggal = "tgl_masuk_tambah_umur"
                patokan_teks = (
                    f"jadwal hitung {prefix}umur {target_age}{rentang_label} "
                    f"dari TglMsk {tgl_masuk:%d-%m-%Y}; belum tercatat di ayamvaksin"
                )

            elif rule["tipe"] == "setelah_vaksin":
                anchor_name = rule["anchor_vaksin"]
                anchor_age = rule.get("anchor_umur_hari")
                jeda = rule["jeda_hari"]

                anchor_parts = _split_target_vaccines(anchor_name)
                anchor_order = _extract_dose_tag(anchor_name)

                def _anchor_hit_dates(req_n: int | None = None) -> list[date]:
                    # Utamakan kecocokan langsung nama acuan utuh
                    if req_n is not None:
                        direct = {
                            d for d, txt in parsed_history
                            if _record_matches_order(anchor_name, txt, req_n)
                        }
                    else:
                        direct = {
                            d for d, txt in parsed_history
                            if cocok_nama_vaksin(anchor_name, txt)
                        }
                    if direct or len(anchor_parts) <= 1:
                        return sorted(direct)
                    # Untuk acuan kombinasi (mis. 'IB 120 - IB Varian *1'), cocokkan tanggal
                    # yang memiliki seluruh komponennya tercatat pada hari yang sama.
                    by_date: dict[date, list[str]] = defaultdict(list)
                    for d, txt in parsed_history:
                        by_date[d].append(txt)
                    combo_dates = []
                    for d, txts in by_date.items():
                        if all(
                            any(
                                _record_matches_order(ap, t, req_n)
                                if req_n is not None
                                else cocok_nama_vaksin(ap, t)
                                for t in txts
                            )
                            for ap in anchor_parts
                        ):
                            combo_dates.append(d)
                    return sorted(combo_dates)

                if anchor_order and anchor_order.startswith("n:"):
                    req_anchor = int(anchor_order[2:])
                    explicit_dates = _anchor_hit_dates(req_anchor)
                    all_anchor_dates = _anchor_hit_dates(None)
                    if explicit_dates:
                        anchor_dates = explicit_dates
                    elif len(all_anchor_dates) >= req_anchor:
                        # Gunakan tepat tanggal pemberian ke-N (mis. ke-2 = index 1)
                        anchor_dates = [all_anchor_dates[req_anchor - 1]]
                    else:
                        # Belum pernah melakukan vaksin acuan ke-N (mis. ke-2 belum dilakukan)
                        continue
                else:
                    anchor_dates = _anchor_hit_dates(None)
                if not anchor_dates:
                    continue

                # PENTING: jika anchor adalah dosis bernomor (contoh *2),
                # validasi terhadap jadwal umur dosis tersebut. Ini mencegah
                # riwayat dua catatan generik membuat kelompok umur 27 hari
                # melompat ke nomor 9 sebelum jadwal ND LS Live *2 (42-45 hari).
                if anchor_order and anchor_order.startswith("n:"):
                    anchor_required = int(anchor_order[2:])
                    prerequisite_rules = [
                        ar for ar in aturan
                        if ar.get("tipe") == "umur"
                        and any(
                            _extract_dose_tag(at) == f"n:{anchor_required}"
                            and cocok_nama_vaksin(anchor_name, at)
                            for at in ar.get("target_vaksin", [])
                        )
                    ]
                    if prerequisite_rules:
                        prerequisite_ages = [
                            int(ar["umur_hari"]) for ar in prerequisite_rules
                            if ar.get("umur_hari") is not None
                        ]
                        if not prerequisite_ages:
                            continue
                        prerequisite_age = min(prerequisite_ages)
                        # Dosis acuan belum mungkin sah sebelum rentang umur
                        # programnya. Toleransi 7 hari hanya untuk variasi input.
                        if umur_hari < max(0, prerequisite_age - ANCHOR_WINDOW_BEFORE):
                            continue
                        prerequisite_date = tgl_masuk + timedelta(days=prerequisite_age)
                        anchor_dates = [
                            d for d in anchor_dates
                            if prerequisite_date - timedelta(days=ANCHOR_WINDOW_BEFORE)
                            <= d <= prerequisite_date + timedelta(days=ANCHOR_WINDOW_AFTER)
                        ]
                        if not anchor_dates:
                            continue

                if anchor_age is not None:
                    # Jangan pernah picu aturan umur 40-an pada kandang yang masih jauh lebih muda
                    if umur_hari < max(0, anchor_age - ANCHOR_WINDOW_BEFORE):
                        continue
                    target_anchor = tgl_masuk + timedelta(days=anchor_age)
                    low = target_anchor - timedelta(days=ANCHOR_WINDOW_BEFORE)
                    high = target_anchor + timedelta(days=ANCHOR_WINDOW_AFTER)
                    in_window = [d for d in anchor_dates if low <= d <= high]
                    if not in_window:
                        continue
                    # Pilih dosis terdekat dengan umur acuan agar booster berikutnya tidak memicu ulang
                    anchor_date = min(in_window, key=lambda d: abs((d - target_anchor).days))
                else:
                    anchor_date = anchor_dates[-1]

                due_date = anchor_date + timedelta(days=jeda)
                # Toleransi 3 hari sebelum tanggal acuan bila urutan input lapangan terbalik
                check_since = anchor_date - timedelta(days=3)
                umur_saat_acuan = (anchor_date - tgl_masuk).days
                sumber_tanggal = "ayamvaksin_acuan_tambah_jeda"
                patokan_teks = (
                    f"{jeda} hari setelah {anchor_name} tercatat di ayamvaksin "
                    f"(umur {umur_saat_acuan} hari, tgl acuan {anchor_date:%d-%m-%Y})"
                )
            else:
                continue

            repeat_interval = _extract_repeat_interval_days(rule.get("teks_asli") or "")
            belum_nama: list[str] = []
            belum_label: list[str] = []
            cocok_per_target: dict[str, list[str]] = {}
            effective_due = due_date
            for tv in targets:
                dose_tag = _extract_dose_tag(tv)
                matching_dates = sorted({
                    d for d, txt in parsed_history if cocok_nama_vaksin(tv, txt)
                })
                cocok_per_target[tv] = [d.isoformat() for d in matching_dates]
                if dose_tag and dose_tag.startswith("n:"):
                    # *1 sampai *N: cocok bila catatan menyebut angka urutannya (mis. 'gumboro 1'/'gumboro 2')
                    # ATAU sudah tercatat minimal N tanggal berbeda di ayamvaksin.
                    required_count = int(dose_tag[2:])
                    # Jangan menyimpulkan dosis *N* selesai hanya karena ada N
                    # catatan dengan nama vaksin serupa. Catatan generik bisa
                    # merupakan dosis terdahulu (*1/*2), atau pengulangan batch.
                    # Dosis target dianggap selesai jika nomor dosis tertulis
                    # eksplisit, atau ada catatan pada/setelah tanggal jadwal
                    # dosis ini (toleransi input 3 hari lebih awal).
                    dose_due_since = due_date - timedelta(days=3)
                    sudah = (
                        any(_record_matches_order(tv, txt, required_count) for _, txt in parsed_history)
                        or len(matching_dates) >= required_count
                        or any(d >= dose_due_since for d in matching_dates)
                    )
                elif dose_tag == "u":
                    # *U/*R adalah program berulang, bukan dosis yang harus diberikan
                    # pada hari yang sama dengan vaksin acuan (jeda 0 hari).
                    # Jika belum ada riwayat vaksin berulang, dosis pertama program
                    # dijadwalkan setelah interval pengulangan dari tanggal acuan.
                    # Jika sudah ada riwayat, jadwal berikutnya dihitung dari dosis
                    # berulang terakhir yang benar-benar tercatat.
                    if repeat_interval:
                        basis_date = matching_dates[-1] if matching_dates else due_date
                        next_due = basis_date + timedelta(days=repeat_interval)
                        effective_due = next_due
                        sisa_repeat = (next_due - hari_ini).days
                        sudah = sisa_repeat > upcoming_days
                        if not matching_dates:
                            patokan_teks = (
                                f"{repeat_interval} hari setelah {anchor_name} "
                                f"(tgl {anchor_date:%d-%m-%Y}); jadwal awal program berulang"
                            ) if rule["tipe"] == "setelah_vaksin" else (
                                f"umur {rule['umur_hari']} hari + interval pengulangan "
                                f"{repeat_interval} hari"
                            )
                        elif rule["tipe"] == "setelah_vaksin":
                            patokan_teks = (
                                f"{repeat_interval} hari setelah {tv} terakhir "
                                f"(tgl {matching_dates[-1]:%d-%m-%Y})"
                            )
                    elif matching_dates:
                        # Tanpa interval eksplisit, riwayat hanya dianggap memenuhi
                        # siklus berjalan jika dosisnya masih dalam jendela 14 hari.
                        recurring_since = due_date - timedelta(days=14)
                        sudah = any(d >= recurring_since for d in matching_dates)
                    else:
                        sudah = False
                else:
                    sudah = any(d >= check_since for d in matching_dates)
                    if not sudah and rule.get("turunan_acuan"):
                        sudah = bool(matching_dates)
                if not sudah:
                    belum_nama.append(tv)
                    belum_label.append(_format_target_label(tv, sources, interval_days=repeat_interval))
            due_date = effective_due

            mode_target = rule.get("mode_target", "all")
            if mode_target == "any":
                # Salah satu alternatif sudah dilakukan -> aturan terpenuhi
                if len(belum_nama) < len(targets):
                    continue
                judul = " atau ".join(belum_nama)
            else:
                if not belum_nama:
                    continue
                judul = " + ".join(belum_nama)

            sisa_hari = (due_date - hari_ini).days
            if sisa_hari < -max_overdue_days:
                terlewat_lama_count += 1
                continue
            if sisa_hari > upcoming_days:
                continue
            status = _status_text(sisa_hari)
            batch_key = lin.get("id_kcl") or lin.get("id_mini") or lin.get("id_bsr") or "0"
            stable_id = f"{_kunci(nama_kandang)}|{batch_key}|{_kunci(judul)}|{due_date.isoformat()}"
            if stable_id in seen_reminder_ids:
                continue
            seen_reminder_ids.add(stable_id)

            pengingat.append({
                "id": stable_id,
                "kandang": nama_kandang,
                "fase": lin.get("fase", "besar"),
                "judul": judul,
                "status": status,
                "tanggal_jadwal": due_date.isoformat(),
                "umur_hari": umur_hari,
                "sisa_hari": sisa_hari,
                "belum": belum_label,
                "patokan": patokan_teks,
                "id_kcl": lin.get("id_kcl") or None,
                "silsilah": id_tag,
                "tipe_aturan": rule["tipe"],
                "sumber_tanggal": sumber_tanggal,
                "cek_ayamvaksin": {
                    "tanggal_cocok_target": {k: v for k, v in cocok_per_target.items() if k in belum_nama},
                    "vaksin_terakhir_batch": parsed_history[-1][0].isoformat() if parsed_history else None,
                    "jumlah_riwayat_batch": len(parsed_history),
                },
                "sources": {k: v for k, v in sources.items() if k in belum_nama},
            })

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
                        f"Kandang {nama_kandang} (umur {umur_hari} hari, {id_tag}): belum tercatat "
                        f"{', '.join(belum_label)}. Patokan jadwal: {patokan_teks} "
                        f"(jadwal {due_date:%d-%m-%Y})."
                    ),
                    "analysis": (
                        f"Jadwal dihitung otomatis per silsilah ({id_tag}) dari tabel standar vaksin "
                        f"({patokan_teks}). Pastikan apakah vaksinasi sudah dilakukan dengan nama berbeda "
                        "atau perlu segera dijadwalkan."
                    ),
                    "recommendations": [
                        f"Periksa catatan lapangan untuk vaksin {', '.join(belum_nama)} di kandang {nama_kandang}.",
                        "Pastikan ID_Kcl, ID_Mini, atau ID_Bsr pada input vaksin sudah sesuai silsilah kelompok ini.",
                        "Jika belum dilakukan, koordinasikan jadwal vaksinasi dengan petugas kesehatan hewan.",
                    ],
                    "scope": "Per silsilah batch (mskanakayam -> ayammini -> ayam) dan ayamvaksin.",
                })

    pengingat.sort(key=lambda item: (item["sisa_hari"], _sort_key_id(item.get("id_kcl")), item["kandang"].casefold()))
    peringatan_scan.sort(key=lambda item: (item["risk"] != "tinggi", item["tanggal"], item["kandang"].casefold()))

    return {
        "aturan": aturan,
        "pengingat": pengingat,
        "peringatan_scan": peringatan_scan,
        "terlewat_lama_count": terlewat_lama_count,
        "max_overdue_days": max_overdue_days,
        "upcoming_days": upcoming_days,
        "standar_rows": standar_rows,
        "kandang_data": kandang_data,
    }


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


def bahan_vaksin(session: Session, kandang: str = "") -> dict:
    hari_ini = _today_wib()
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
