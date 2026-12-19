"""External research for Farm AI.

Uses Tavily when FARM_TAVILY_API_KEY is configured and PubMed E-utilities for
scientific literature. Requests are bounded by short timeouts and failures are
reported without breaking the normal Farm chat path.
"""
from __future__ import annotations

import logging
import os
import re
import xml.etree.ElementTree as ET
from typing import Any

import requests

logger = logging.getLogger("farm_ai.research")

TAVILY_URL = "https://api.tavily.com/search"
PUBMED_BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"

# Only search external sources for topics where external references add value.
_EXTERNAL_TERMS = re.compile(
    r"\b(flu|flu burung|avian influenza|h5n1|newcastle|tetelo|gumboro|marek|"
    r"penyakit|virus|bakteri|vaksin|obat|antibiotik|gejala|diagnosa|diagnosis|"
    r"pengobatan|biosekuriti|nutrisi|pakan|manajemen kandang|jurnal|penelitian|"
    r"referensi|standar|benchmark|standar luar|dokter hewan|veteriner|wabah|"
    r"parasit|coccidiosis|koksidiosis|salmonella|egg drop|ibd|pilek|ngorok|"
    r"bersin|batuk|sesak|kematian mendadak|produksi telur turun)\b",
    re.IGNORECASE,
)

TRUSTED_DOMAINS = [
    "woah.org", "fao.org", "who.int", "pertanian.go.id", "ditjenpkh.pertanian.go.id",
    "msdvetmanual.com", "merckvetmanual.com", "pubmed.ncbi.nlm.nih.gov",
    "pmc.ncbi.nlm.nih.gov", "sciencedirect.com", "springer.com", "nature.com",
    "frontiersin.org", "wiley.com", "elsevier.com", "academic.oup.com",
]


def _clean(value: Any, limit: int = 1800) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()[:limit]


def needs_external_research(question: str) -> bool:
    """Research when useful; do not web-search simple Farm history/count questions."""
    q = re.sub(r"\s+", " ", question or "").strip().lower()
    if not q:
        return False
    operational_history = any(term in q for term in (
        "kandang", "riwayat", "berapa", "jumlah", "catatan", "terakhir",
        "sudah diberikan", "sudah dilakukan", "hari ini", "kemarin",
        "per kandang", "bandingkan", "data farm", "data kandang",
    ))
    explicit_research_intent = any(term in q for term in (
        "referensi", "jurnal", "penelitian", "standar", "benchmark", "usda",
        "aviagen", "rekomendasi", "dosis", "cara mengobati", "pengobatan",
        "diagnosis", "diagnosa", "penyakit", "gejala", "virus", "bakteri",
        "penyebab", "wabah", "veteriner", "dokter hewan", "nutrisi",
        "standar pakan", "jadwal vaksin", "rekomendasi vaksin", "jenis vaksin yang cocok",
        "vaksin apa untuk", "vaksin apa yang cocok", "obat apa untuk", "obat apa yang cocok",
    ))
    if operational_history and not explicit_research_intent:
        return False
    return bool(_EXTERNAL_TERMS.search(q) or explicit_research_intent)


def _needs_research(question: str) -> bool:
    return needs_external_research(question)


def _tavily_search(question: str) -> list[dict[str, Any]]:
    api_key = os.getenv("FARM_TAVILY_API_KEY", "").strip()
    if not api_key:
        return []
    timeout = float(os.getenv("FARM_RESEARCH_TIMEOUT", "12"))
    payload = {
        "api_key": api_key,
        "query": question,
        "search_depth": os.getenv("FARM_TAVILY_SEARCH_DEPTH", "advanced"),
        "topic": "general",
        "max_results": int(os.getenv("FARM_TAVILY_MAX_RESULTS", "6")),
        "include_domains": TRUSTED_DOMAINS,
        "include_answer": False,
    }
    response = requests.post(TAVILY_URL, json=payload, timeout=(4, timeout))
    response.raise_for_status()
    results = response.json().get("results") or []
    output = []
    for item in results:
        url = _clean(item.get("url"), 1000)
        title = _clean(item.get("title"), 300)
        content = _clean(item.get("content"), 1800)
        if not url or not title or not content:
            continue
        output.append({
            "id": f"S{len(output) + 1}",
            "title": title,
            "url": url,
            "snippet": content,
            "domain": _clean(item.get("url", "").split("/")[2] if "://" in item.get("url", "") else "", 120),
            "published_date": _clean(item.get("published_date"), 40) or None,
            "source_type": "web_reference",
        })
    return output


def _pubmed_search(question: str) -> list[dict[str, Any]]:
    timeout = float(os.getenv("FARM_RESEARCH_TIMEOUT", "12"))
    # Limit PubMed to poultry/veterinary literature and recent, relevant records.
    query = f'({question}) AND (poultry OR chicken OR avian OR veterinary)'
    search = requests.get(
        f"{PUBMED_BASE}/esearch.fcgi",
        params={"db": "pubmed", "term": query, "retmax": 4, "sort": "relevance", "retmode": "json"},
        timeout=(4, timeout),
        headers={"User-Agent": "FarmAI-Research/1.0 (veterinary literature lookup)"},
    )
    search.raise_for_status()
    ids = (search.json().get("esearchresult") or {}).get("idlist") or []
    if not ids:
        return []
    fetch = requests.get(
        f"{PUBMED_BASE}/efetch.fcgi",
        params={"db": "pubmed", "id": ",".join(ids), "retmode": "xml"},
        timeout=(4, timeout),
        headers={"User-Agent": "FarmAI-Research/1.0 (veterinary literature lookup)"},
    )
    fetch.raise_for_status()
    root = ET.fromstring(fetch.text)
    output = []
    for article in root.findall(".//PubmedArticle"):
        pmid = _clean(article.findtext(".//PMID"), 30)
        title = _clean("".join(article.find(".//ArticleTitle").itertext()) if article.find(".//ArticleTitle") is not None else "", 350)
        abstract_parts = []
        for node in article.findall(".//Abstract/AbstractText"):
            label = node.attrib.get("Label")
            text = _clean("".join(node.itertext()), 800)
            if text:
                abstract_parts.append(f"{label}: {text}" if label else text)
        abstract = _clean(" ".join(abstract_parts), 1800)
        year = _clean(article.findtext(".//PubDate/Year") or article.findtext(".//PubDate/MedlineDate"), 30)
        journal = _clean(article.findtext(".//Journal/Title"), 180)
        if not pmid or not title:
            continue
        output.append({
            "id": f"S{len(output) + 1}",
            "title": title,
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "snippet": abstract or "Abstrak tidak tersedia pada hasil PubMed ini.",
            "domain": "pubmed.ncbi.nlm.nih.gov",
            "published_date": year or None,
            "source_type": "pubmed_record",
            "journal": journal or None,
            "pmid": pmid,
        })
    return output


def research_farm_question(question: str) -> dict[str, Any]:
    if not _needs_research(question):
        return {"status": "not_needed", "sources": [], "errors": []}

    sources: list[dict[str, Any]] = []
    errors: list[str] = []
    # Search independently: a Tavily outage must not block PubMed and vice versa.
    try:
        sources.extend(_tavily_search(question))
    except Exception as exc:
        logger.warning("Tavily Farm research failed: %s", exc)
        errors.append(f"Tavily: {type(exc).__name__}")
    try:
        sources.extend(_pubmed_search(question))
    except Exception as exc:
        logger.warning("PubMed Farm research failed: %s", exc)
        errors.append(f"PubMed: {type(exc).__name__}")

    # Deduplicate URLs and renumber IDs after merging.
    deduped = []
    seen = set()
    for source in sources:
        url = source.get("url")
        if url and url not in seen:
            seen.add(url)
            source["id"] = f"S{len(deduped) + 1}"
            deduped.append(source)
    status = "ok" if deduped else ("unavailable" if errors else "no_results")
    return {"status": status, "sources": deduped[:10], "errors": errors}


def format_research_context(result: dict[str, Any]) -> str:
    if result.get("status") == "not_needed":
        return "Tidak diperlukan untuk pertanyaan ini; gunakan database Farm untuk pertanyaan operasional."
    sources = result.get("sources") or []
    if not sources:
        errors = ", ".join(result.get("errors") or []) or "Tidak ada hasil relevan."
        return f"Pencarian eksternal tidak menghasilkan sumber yang dapat diverifikasi. Status: {result.get('status')}. Detail: {errors}"
    chunks = [f"Status riset: {result.get('status')}. Jumlah sumber: {len(sources)}."]
    for source in sources:
        chunks.append(
            f"[{source['id']}] {source.get('title')} | tipe={source.get('source_type')} | "
            f"jurnal={source.get('journal') or '-'} | tanggal={source.get('published_date') or 'tidak tersedia'} | "
            f"URL={source.get('url')}\nRingkasan/abstrak: {source.get('snippet')}"
        )
    return "\n\n".join(chunks)
