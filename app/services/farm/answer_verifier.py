"""Gerbang verifikasi ringan untuk mencegah jawaban angka tanpa data."""
from __future__ import annotations

import json
import re
from typing import Any

_DATA_INTENT = re.compile(
    r"\b(berapa|jumlah|total|rata.?rata|bandingkan|perbandingan|produksi|pakan|"
    r"konsumsi|mati|kematian|sakit|vaksin|persentase|persen|naik|turun|"
    r"analisis|analisa|kondisi|rekap|ranking|urutkan|"
    r"performa\w*|perfoma\w*|peforma\w*|preforma\w*|kinerja|evaluasi|"
    r"perkembangan|laporan|lapor|ringkas\w*|cek|semalam|kemarin)\b", re.I
)
_HOUSE_LABEL = re.compile(r"\b(?:kandang|kdg|kd|knd|house)\s*[-:#]?\s*\d+[a-z]?\b", re.I)
_NUMBER = re.compile(r"(?<![A-Za-z])\d+(?:[.,]\d+)?%?")
_FOLLOWUP_TRANSFORM = re.compile(
    r"\b(urutkan|susun|gabungkan|ringkas|buat tabel|ubah jadi|jelaskan sumber|"
    r"perinci|rincikan|yang tadi|jawaban tadi)\b", re.I
)


def _tool_error(text: str) -> bool:
    return (text or "").lstrip().upper().startswith(("ERROR", "GAGAL"))


def _contains_source_error(value: Any) -> bool:
    if isinstance(value, dict):
        status = str(value.get("status", "")).lower()
        if status in {"error", "failed", "gagal"} or value.get("error"):
            return True
        source_status = value.get("source_status")
        if isinstance(source_status, dict) and any(
            str(v).lower() in {"error", "failed", "gagal"} for v in source_status.values()
        ):
            return True
        return any(_contains_source_error(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_source_error(v) for v in value)
    return False


def _empty_payload(text: str) -> bool:
    raw = (text or "").strip()
    if not raw:
        return True
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return False
    if value in ([], None, ""):
        return True
    if isinstance(value, dict):
        status = str(value.get("status", "")).lower()
        if status in {"error", "failed", "gagal"}:
            return True
        for key in ("rows", "data", "items", "records"):
            if key in value and value[key] in ([], None, ""):
                return True
        if value.get("error"):
            return True
        if isinstance(value.get("hasil"), str) and any(
            phrase in value["hasil"].lower()
            for phrase in ("tidak ada kelompok", "tidak ditemukan", "data kosong", "tidak tersedia")
        ):
            return True
    return False


def assess_answer(question: str, answer: str, tool_results: list[dict[str, Any]]) -> dict[str, Any]:
    """Validasi deterministik; hasil parsial tetap dapat dipakai secara transparan."""
    data_tools = [x for x in tool_results
                  if x.get("name") not in {"simpan_pelajaran", "hapus_pelajaran", "ajari_sumber_pakan"}]
    successful = [x for x in data_tools
                  if not _tool_error(str(x.get("result", "")))
                  and not _empty_payload(str(x.get("result", "")))]
    failed = [x for x in data_tools
              if _tool_error(str(x.get("result", ""))) or _empty_payload(str(x.get("result", "")))]
    numeric_claims = _NUMBER.findall(_HOUSE_LABEL.sub("", answer or ""))
    issues: list[str] = []

    partial_source_error = False
    for item in successful:
        try:
            parsed = json.loads(str(item.get("result", "")))
        except (TypeError, ValueError):
            continue
        if _contains_source_error(parsed):
            partial_source_error = True
            break

    if (_DATA_INTENT.search(question or "")
            and not _FOLLOWUP_TRANSFORM.search(question or "")
            and not successful):
        if numeric_claims:
            issues.append("Jawaban memuat angka tetapi tidak ada hasil tools yang berhasil.")
        issues.append("Pertanyaan membutuhkan data Farm tetapi tidak ada sumber data terverifikasi.")

    # Kegagalan satu sumber tidak membatalkan hasil tool lain yang valid.
    # Jawaban parsial diperbolehkan, tetapi wajib menyebut keterbatasan datanya.
    if (failed or partial_source_error) and successful and not re.search(
        r"(tidak tersedia|gagal dibaca|belum dapat|tidak berhasil|data kosong|tidak bisa diverifikasi|parsial|sebagian data)",
        answer or "", re.I,
    ):
        issues.append("Ada sumber data yang gagal/kosong; jawaban harus menjelaskan keterbatasan tersebut.")
    if re.search(r"</?(?:html|table|script|div)\b", answer or "", re.I):
        issues.append("Jawaban mengandung HTML yang tidak boleh dikirim ke aplikasi.")
    if (answer or "").strip().startswith("{") and (answer or "").strip().endswith("}"):
        try:
            json.loads(answer)
            issues.append("Jawaban berupa JSON mentah, bukan penjelasan untuk pengguna.")
        except ValueError:
            pass
    return {"ok": not issues, "issues": issues,
            "successful_tools": len(successful), "failed_tools": len(failed),
            "partial_source_error": partial_source_error}


def safe_fallback(question: str, assessment: dict[str, Any]) -> str:
    details = " ".join(assessment.get("issues", []))
    return (
        "Saya belum bisa memberikan kesimpulan yang dapat dipastikan dari database. "
        "Ada bagian sumber data yang belum berhasil diverifikasi"
        + (f" ({details})" if details else "")
        + ". Saya tidak akan mengisi angka dengan perkiraan. Coba ulangi setelah koneksi "
          "database atau pembacaan tabel terkait berhasil."
    )
