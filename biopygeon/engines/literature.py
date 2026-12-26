"""Deterministic multi-source scientific literature engine with PubMed abstracts, pagination, PRISMA & SHA-256 audit."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import time
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import requests

from biopygeon import __version__
from biopygeon.config import get_s2_key, get_user_email
from biopygeon.logger import logger

USER_AGENT = f"Biopygeon/{__version__} (https://github.com/krsdntr/biopygeon)"
CSV_COLUMNS = [
    "title",
    "authors",
    "journal",
    "year",
    "citations",
    "is_oa",
    "doi",
    "doi_url",
    "source",
    "screening_status",
    "exclusion_reason",
    "abstract",
]
VALID_SCREENING = {"Pending", "Included", "Excluded"}


def _make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    return session


def _reconstruct_openalex_abstract(inverted_index: Optional[Dict[str, List[int]]]) -> str:
    if not inverted_index or not isinstance(inverted_index, dict):
        return ""
    try:
        max_idx = max(pos for positions in inverted_index.values() for pos in positions)
        words = [""] * (max_idx + 1)
        for word, positions in inverted_index.items():
            for pos in positions:
                if 0 <= pos <= max_idx:
                    words[pos] = word
        return " ".join(w for w in words if w).strip()
    except Exception:
        return ""


def normalize_doi(raw_doi: Any) -> str:
    text = str(raw_doi or "").strip()
    if not text or text.lower() in {"nan", "none", "null"}:
        return ""
    text = re.sub(r"^https?://(dx\.)?doi\.org/", "", text, flags=re.IGNORECASE)
    return text.strip().lower()


def normalize_title(raw_title: Any) -> str:
    text = str(raw_title or "").lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or val == "":
            return default
        return int(float(str(val).strip()))
    except (ValueError, TypeError):
        return default


def _normalize_screening_status(val: Any) -> str:
    s = str(val or "").strip().capitalize()
    return s if s in VALID_SCREENING else "Pending"


def search_openalex(
    query: str,
    max_results: int = 25,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    oa_only: bool = False,
    email: Optional[str] = None,
    timeout: int = 20,
) -> List[Dict[str, Any]]:
    """Query OpenAlex works API with pagination (up to 500 records, zero API key required)."""
    url = "https://api.openalex.org/works"
    target = max(1, min(500, int(max_results)))
    filters: List[str] = []
    if year_from and year_to:
        filters.append(f"publication_year:{year_from}-{year_to}")
    elif year_from:
        filters.append(f"publication_year:>{int(year_from) - 1}")
    elif year_to:
        filters.append(f"publication_year:<{int(year_to) + 1}")
    if oa_only:
        filters.append("is_oa:true")

    polite_email = (email if email is not None else get_user_email()).strip()
    session = _make_session()
    results: List[Dict[str, Any]] = []
    page = 1

    while len(results) < target:
        per_page = min(100, target - len(results))
        params: Dict[str, Any] = {
            "search": query,
            "per-page": per_page,
            "page": page,
        }
        if filters:
            params["filter"] = ",".join(filters)
        if polite_email:
            params["mailto"] = polite_email

        resp = session.get(url, params=params, timeout=timeout)
        resp.raise_for_status()
        works = resp.json().get("results") or []
        if not works:
            break

        for work in works:
            title = str(work.get("title") or "").strip()
            if not title:
                continue
            authors = [
                a.get("author", {}).get("display_name", "")
                for a in (work.get("authorships") or [])
                if a.get("author", {}).get("display_name")
            ]
            primary_loc = work.get("primary_location") or {}
            source_obj = primary_loc.get("source") or {}
            journal = str(source_obj.get("display_name") or "Unknown").strip()
            doi = normalize_doi(work.get("doi"))
            is_oa_flag = bool((work.get("open_access") or {}).get("is_oa", False))
            abstract = _reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
            landing = str(primary_loc.get("landing_page_url") or "")

            results.append(
                {
                    "title": title,
                    "authors": ", ".join(authors) if authors else "Unknown",
                    "journal": journal,
                    "year": _parse_int(work.get("publication_year"), 0),
                    "citations": _parse_int(work.get("cited_by_count"), 0),
                    "is_oa": "Yes" if is_oa_flag else "No",
                    "doi": doi,
                    "doi_url": f"https://doi.org/{doi}" if doi else landing,
                    "source": "OpenAlex",
                    "screening_status": "Pending",
                    "exclusion_reason": "",
                    "abstract": abstract,
                }
            )
            if len(results) >= target:
                break

        if len(works) < per_page:
            break
        page += 1
    return results


def _fetch_pubmed_abstracts(
    session: requests.Session,
    pmids: Sequence[str],
    polite_email: str,
    timeout: int = 20,
) -> Dict[str, str]:
    """Fetch PubMed abstracts in XML batches via NCBI E-utilities efetch."""
    abstracts: Dict[str, str] = {}
    for start in range(0, len(pmids), 100):
        chunk = pmids[start : start + 100]
        params: Dict[str, Any] = {
            "db": "pubmed",
            "id": ",".join(chunk),
            "retmode": "xml",
            "tool": "biopygeon",
        }
        if polite_email:
            params["email"] = polite_email
        try:
            resp = session.get(
                "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
                params=params,
                timeout=timeout,
            )
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
            for article in root.findall(".//PubmedArticle"):
                pmid_el = article.find(".//MedlineCitation/PMID")
                if pmid_el is None or not (pmid_el.text or "").strip():
                    continue
                pmid = pmid_el.text.strip()
                parts: List[str] = []
                for abs_el in article.findall(".//Article/Abstract/AbstractText"):
                    text = "".join(abs_el.itertext()).strip()
                    if not text:
                        continue
                    label = abs_el.attrib.get("Label", "").strip()
                    parts.append(f"{label}: {text}" if label else text)
                if parts:
                    abstracts[pmid] = " ".join(parts)
        except Exception as exc:
            logger.warning("PubMed efetch abstract batch failed: %s", exc)
    return abstracts


def search_pubmed(
    query: str,
    max_results: int = 25,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    oa_only: bool = False,
    email: Optional[str] = None,
    fetch_abstracts: bool = True,
    timeout: int = 20,
) -> List[Dict[str, Any]]:
    """Query NCBI PubMed via E-utilities (esearch + esummary + efetch XML abstracts), up to 500 records."""
    polite_email = (email if email is not None else get_user_email()).strip()
    target = max(1, min(500, int(max_results)))
    term = query
    if year_from or year_to:
        y1 = int(year_from) if year_from else 1900
        y2 = int(year_to) if year_to else datetime.now(timezone.utc).year
        term = f"({term}) AND ({y1}[PDAT] : {y2}[PDAT])"
    if oa_only:
        term = f'({term}) AND "open access"[filter]'

    session = _make_session()
    esearch_params: Dict[str, Any] = {
        "db": "pubmed",
        "term": term,
        "retmax": target,
        "retmode": "json",
        "tool": "biopygeon",
    }
    if polite_email:
        esearch_params["email"] = polite_email

    r_search = session.get(
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        params=esearch_params,
        timeout=timeout,
    )
    r_search.raise_for_status()
    id_list = r_search.json().get("esearchresult", {}).get("idlist", [])
    if not id_list:
        return []

    abstracts = _fetch_pubmed_abstracts(session, id_list, polite_email, timeout=timeout) if fetch_abstracts else {}

    results: List[Dict[str, Any]] = []
    for start in range(0, len(id_list), 100):
        chunk = id_list[start : start + 100]
        esum_params: Dict[str, Any] = {
            "db": "pubmed",
            "id": ",".join(chunk),
            "retmode": "json",
            "tool": "biopygeon",
        }
        if polite_email:
            esum_params["email"] = polite_email

        r_sum = session.get(
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
            params=esum_params,
            timeout=timeout,
        )
        r_sum.raise_for_status()
        summary_root = r_sum.json().get("result", {})

        for pmid in chunk:
            rec = summary_root.get(str(pmid))
            if not isinstance(rec, dict):
                continue
            title = str(rec.get("title") or "").strip().rstrip(".")
            if not title:
                continue
            authors = [a.get("name", "") for a in (rec.get("authors") or []) if a.get("name")]
            journal = str(rec.get("fulljournalname") or rec.get("source") or "Unknown").strip()
            pubdate = str(rec.get("pubdate") or "")
            yr_match = re.search(r"(\d{4})", pubdate)
            year = int(yr_match.group(1)) if yr_match else 0

            doi = ""
            has_pmc = False
            for aid in rec.get("articleids") or []:
                idtype = str(aid.get("idtype") or "").lower()
                if idtype == "doi":
                    doi = normalize_doi(aid.get("value"))
                elif idtype == "pmc" and aid.get("value"):
                    has_pmc = True

            results.append(
                {
                    "title": title,
                    "authors": ", ".join(authors) if authors else "Unknown",
                    "journal": journal,
                    "year": year,
                    "citations": 0,
                    "is_oa": "Yes" if has_pmc else "No",
                    "doi": doi,
                    "doi_url": f"https://doi.org/{doi}" if doi else f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                    "source": "PubMed",
                    "screening_status": "Pending",
                    "exclusion_reason": "",
                    "abstract": abstracts.get(str(pmid), ""),
                }
            )
    return results


def search_europepmc(
    query: str,
    max_results: int = 25,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    oa_only: bool = False,
    timeout: int = 20,
) -> List[Dict[str, Any]]:
    """Query Europe PMC REST API with cursor pagination (up to 500 records, zero API key required)."""
    q = query.strip()
    target = max(1, min(500, int(max_results)))
    if year_from or year_to:
        y1 = int(year_from) if year_from else 1900
        y2 = int(year_to) if year_to else datetime.now(timezone.utc).year
        q = f"({q}) AND (FIRST_PDATE:[{y1} TO {y2}])"
    if oa_only:
        q = f"({q}) AND (OPEN_ACCESS:y)"

    session = _make_session()
    results: List[Dict[str, Any]] = []
    cursor = "*"

    while len(results) < target:
        page_size = min(100, target - len(results))
        params: Dict[str, Any] = {
            "query": q,
            "format": "json",
            "resultType": "core",
            "pageSize": page_size,
            "cursorMark": cursor,
        }
        resp = session.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search", params=params, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
        items = (payload.get("resultList") or {}).get("result") or []
        if not items:
            break

        for rec in items:
            title = str(rec.get("title") or "").strip().rstrip(".")
            if not title:
                continue
            authors = str(rec.get("authorString") or "Unknown").strip().rstrip(".") or "Unknown"
            journal = str(
                rec.get("journalTitle")
                or (rec.get("journalInfo") or {}).get("journal", {}).get("title")
                or "Unknown"
            ).strip()
            year = _parse_int(rec.get("pubYear"), 0)
            citations = _parse_int(rec.get("citedByCount"), 0)
            is_oa_flag = str(rec.get("isOpenAccess") or "").strip().upper() == "Y"
            doi = normalize_doi(rec.get("doi"))
            pmid = str(rec.get("pmid") or "").strip()
            pmcid = str(rec.get("pmcid") or "").strip()
            if doi:
                doi_url = f"https://doi.org/{doi}"
            elif pmcid:
                doi_url = f"https://europepmc.org/article/PMC/{pmcid}"
            elif pmid:
                doi_url = f"https://europepmc.org/article/MED/{pmid}"
            else:
                doi_url = ""
            abstract = str(rec.get("abstractText") or "").strip()
            results.append(
                {
                    "title": title,
                    "authors": authors,
                    "journal": journal or "Unknown",
                    "year": year,
                    "citations": citations,
                    "is_oa": "Yes" if is_oa_flag else "No",
                    "doi": doi,
                    "doi_url": doi_url,
                    "source": "Europe PMC",
                    "screening_status": "Pending",
                    "exclusion_reason": "",
                    "abstract": abstract,
                }
            )
            if len(results) >= target:
                break

        next_cursor = payload.get("nextCursorMark")
        if not next_cursor or next_cursor == cursor or len(items) < page_size:
            break
        cursor = next_cursor
    return results


def search_semanticscholar(
    query: str,
    max_results: int = 25,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    oa_only: bool = False,
    api_key: Optional[str] = None,
    timeout: int = 20,
    retries: int = 1,
) -> List[Dict[str, Any]]:
    """Query Semantic Scholar Graph API (optional; handles rate-limits cleanly)."""
    key = (api_key if api_key is not None else get_s2_key()).strip()
    headers = {"x-api-key": key} if key else {}
    params: Dict[str, Any] = {
        "query": query,
        "limit": max(1, min(100, int(max_results))),
        "fields": "title,year,citationCount,isOpenAccess,authors,venue,externalIds,abstract",
    }
    if year_from and year_to:
        params["year"] = f"{year_from}-{year_to}"
    elif year_from:
        params["year"] = f"{year_from}-"
    elif year_to:
        params["year"] = f"-{year_to}"
    if oa_only:
        params["openAccessPdf"] = "true"

    session = _make_session()
    attempts = max(1, retries + 1)
    resp = None
    for attempt in range(attempts):
        resp = session.get(
            "https://api.semanticscholar.org/graph/v1/paper/search",
            params=params,
            headers=headers,
            timeout=timeout,
        )
        if resp.status_code == 429 and attempt < attempts - 1:
            time.sleep(1.2)
            continue
        break

    assert resp is not None
    if resp.status_code == 429:
        raise RuntimeError(
            "Rate-limited (HTTP 429) — add a free Semantic Scholar API key in Settings, "
            "or use OpenAlex / PubMed / Europe PMC."
        )
    resp.raise_for_status()
    data = resp.json()

    results: List[Dict[str, Any]] = []
    for paper in data.get("data", []):
        title = str(paper.get("title") or "").strip()
        if not title:
            continue
        authors = [a.get("name", "") for a in (paper.get("authors") or []) if a.get("name")]
        doi = normalize_doi((paper.get("externalIds") or {}).get("DOI"))
        is_oa_flag = bool(paper.get("isOpenAccess", False))
        results.append(
            {
                "title": title,
                "authors": ", ".join(authors) if authors else "Unknown",
                "journal": str(paper.get("venue") or "Unknown").strip() or "Unknown",
                "year": _parse_int(paper.get("year"), 0),
                "citations": _parse_int(paper.get("citationCount"), 0),
                "is_oa": "Yes" if is_oa_flag else "No",
                "doi": doi,
                "doi_url": f"https://doi.org/{doi}" if doi else "",
                "source": "Semantic Scholar",
                "screening_status": "Pending",
                "exclusion_reason": "",
                "abstract": str(paper.get("abstract") or "").strip(),
            }
        )
    return results


def deduplicate_records(records: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Deterministically deduplicate by normalized DOI first, then normalized title."""
    merged: List[Dict[str, Any]] = []
    doi_index: Dict[str, int] = {}
    title_index: Dict[str, int] = {}
    duplicates_removed = 0
    matched_by_doi = 0
    matched_by_title = 0

    for raw in records:
        doi = normalize_doi(raw.get("doi"))
        norm_title = normalize_title(raw.get("title"))
        if not norm_title and not doi:
            continue

        existing_idx: Optional[int] = None
        if doi and doi in doi_index:
            existing_idx = doi_index[doi]
            matched_by_doi += 1
        elif norm_title and norm_title in title_index:
            existing_idx = title_index[norm_title]
            matched_by_title += 1

        clean_rec = {
            "title": str(raw.get("title") or "").strip(),
            "authors": str(raw.get("authors") or "Unknown").strip() or "Unknown",
            "journal": str(raw.get("journal") or "Unknown").strip() or "Unknown",
            "year": _parse_int(raw.get("year"), 0),
            "citations": _parse_int(raw.get("citations"), 0),
            "is_oa": "Yes" if str(raw.get("is_oa") or "").strip().lower() in {"yes", "ya", "true", "1"} else "No",
            "doi": doi,
            "doi_url": str(raw.get("doi_url") or (f"https://doi.org/{doi}" if doi else "")).strip(),
            "source": str(raw.get("source") or "Unknown").strip(),
            "screening_status": _normalize_screening_status(raw.get("screening_status")),
            "exclusion_reason": str(raw.get("exclusion_reason") or "").strip(),
            "abstract": str(raw.get("abstract") or "").strip(),
        }

        if existing_idx is None:
            idx = len(merged)
            merged.append(clean_rec)
            if doi:
                doi_index[doi] = idx
            if norm_title:
                title_index[norm_title] = idx
        else:
            duplicates_removed += 1
            cur = merged[existing_idx]
            cur["citations"] = max(cur["citations"], clean_rec["citations"])
            if not cur["abstract"] and clean_rec["abstract"]:
                cur["abstract"] = clean_rec["abstract"]
            if cur["is_oa"] != "Yes" and clean_rec["is_oa"] == "Yes":
                cur["is_oa"] = "Yes"
            if not cur["doi"] and clean_rec["doi"]:
                cur["doi"] = clean_rec["doi"]
                cur["doi_url"] = clean_rec["doi_url"]
                doi_index[clean_rec["doi"]] = existing_idx
            if cur["journal"] == "Unknown" and clean_rec["journal"] != "Unknown":
                cur["journal"] = clean_rec["journal"]
            if cur["year"] == 0 and clean_rec["year"] > 0:
                cur["year"] = clean_rec["year"]
            existing_sources = [s.strip() for s in cur["source"].split("+") if s.strip()]
            if clean_rec["source"] and clean_rec["source"] not in existing_sources:
                existing_sources.append(clean_rec["source"])
                cur["source"] = " + ".join(sorted(existing_sources))

    merged.sort(key=lambda r: (-r["citations"], -r["year"], r["title"].lower()))
    stats = {
        "raw_total": len(records),
        "unique_total": len(merged),
        "duplicates_removed": duplicates_removed,
        "matched_by_doi": matched_by_doi,
        "matched_by_title": matched_by_title,
    }
    return merged, stats


def compute_prisma_counts(
    records: Sequence[Dict[str, Any]],
    raw_total: Optional[int] = None,
    duplicates_removed: int = 0,
) -> Dict[str, Any]:
    """Summarize PRISMA 2020-aligned screening counts from active corpus."""
    included = 0
    excluded = 0
    pending = 0
    reasons: Counter[str] = Counter()

    for rec in records:
        status = _normalize_screening_status(rec.get("screening_status"))
        if status == "Included":
            included += 1
        elif status == "Excluded":
            excluded += 1
            reason = str(rec.get("exclusion_reason") or "").strip() or "Unspecified"
            reasons[reason] += 1
        else:
            pending += 1

    screened = len(records)
    identified = raw_total if raw_total is not None else screened + duplicates_removed
    return {
        "identified": identified,
        "duplicates_removed": duplicates_removed,
        "screened": screened,
        "included": included,
        "excluded": excluded,
        "pending": pending,
        "exclusion_reasons": dict(reasons.most_common()),
    }


def search_literature(
    query: str,
    sources: Sequence[str] = ("openalex", "pubmed", "europepmc"),
    max_results: int = 25,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    oa_only: bool = False,
    email: Optional[str] = None,
    s2_key: Optional[str] = None,
    s2_retries: int = 1,
) -> Dict[str, Any]:
    """Run multi-source literature search, deduplicate deterministically, and return records + stats."""
    q = query.strip()
    if not q:
        raise ValueError("Search query cannot be empty.")

    selected = [s.strip().lower() for s in sources if s.strip()]
    if not selected:
        selected = ["openalex", "pubmed", "europepmc"]

    raw_records: List[Dict[str, Any]] = []
    source_counts: Dict[str, int] = {}
    errors: Dict[str, str] = {}

    for src in selected:
        try:
            if src == "openalex":
                recs = search_openalex(
                    q, max_results=max_results, year_from=year_from, year_to=year_to, oa_only=oa_only, email=email
                )
            elif src == "pubmed":
                recs = search_pubmed(
                    q, max_results=max_results, year_from=year_from, year_to=year_to, oa_only=oa_only, email=email
                )
            elif src in {"europepmc", "epmc", "europe_pmc"}:
                src = "europepmc"
                recs = search_europepmc(
                    q, max_results=max_results, year_from=year_from, year_to=year_to, oa_only=oa_only
                )
            elif src in {"s2", "semanticscholar", "semantic_scholar"}:
                src = "semanticscholar"
                recs = search_semanticscholar(
                    q,
                    max_results=max_results,
                    year_from=year_from,
                    year_to=year_to,
                    oa_only=oa_only,
                    api_key=s2_key,
                    retries=s2_retries,
                )
            else:
                errors[src] = f"Unsupported source: {src}"
                continue
            source_counts[src] = len(recs)
            raw_records.extend(recs)
        except Exception as exc:
            logger.warning("Literature source '%s' failed: %s", src, exc)
            errors[src] = str(exc)
            source_counts[src] = 0

    deduped, dedup_stats = deduplicate_records(raw_records)
    return {
        "records": deduped,
        "stats": {
            **dedup_stats,
            "source_counts": source_counts,
            "errors": errors,
        },
    }


def records_to_csv(records: Iterable[Dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for rec in records:
        row = {k: rec.get(k, "") for k in CSV_COLUMNS}
        row["screening_status"] = _normalize_screening_status(row.get("screening_status"))
        writer.writerow(row)
    return buf.getvalue()


def _bibtex_key(rec: Dict[str, Any], idx: int) -> str:
    authors = str(rec.get("authors") or "anon")
    first_author = authors.split(",")[0].strip().split(" ")[-1]
    slug = re.sub(r"[^a-zA-Z0-9]", "", first_author).lower() or "ref"
    year = _parse_int(rec.get("year"), 0)
    year_str = str(year) if year > 0 else "nd"
    first_word = re.sub(r"[^a-zA-Z0-9]", "", (str(rec.get("title") or "").split() or ["paper"])[0]).lower()
    return f"{slug}{year_str}_{first_word}{idx}"


def _escape_bib(val: Any) -> str:
    text = str(val or "").replace("\n", " ").replace("\r", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text.replace("{", "\\{").replace("}", "\\}")


def records_to_bibtex(records: Sequence[Dict[str, Any]]) -> str:
    entries: List[str] = []
    for idx, rec in enumerate(records, start=1):
        key = _bibtex_key(rec, idx)
        authors_raw = str(rec.get("authors") or "Unknown")
        bib_authors = " and ".join(a.strip() for a in authors_raw.split(",") if a.strip()) or "Unknown"
        fields = [
            f"  title = {{{_escape_bib(rec.get('title'))}}}",
            f"  author = {{{_escape_bib(bib_authors)}}}",
            f"  journal = {{{_escape_bib(rec.get('journal'))}}}",
        ]
        year = _parse_int(rec.get("year"), 0)
        if year > 0:
            fields.append(f"  year = {{{year}}}")
        doi = normalize_doi(rec.get("doi"))
        if doi:
            fields.append(f"  doi = {{{doi}}}")
        doi_url = str(rec.get("doi_url") or "").strip()
        if doi_url:
            fields.append(f"  url = {{{doi_url}}}")
        entries.append(f"@article{{{key},\n" + ",\n".join(fields) + "\n}")
    return "\n\n".join(entries) + ("\n" if entries else "")


def build_audit_manifest(
    query: str,
    params: Dict[str, Any],
    records: Sequence[Dict[str, Any]],
    csv_text: str,
    bib_text: str,
    stats: Dict[str, Any],
) -> Dict[str, Any]:
    canonical_records = json.dumps(list(records), ensure_ascii=False, sort_keys=True)
    prisma = compute_prisma_counts(
        records,
        raw_total=stats.get("raw_total", len(records)),
        duplicates_removed=stats.get("duplicates_removed", 0),
    )
    return {
        "schema": "biopygeon-audit-v2.1",
        "biopygeon_version": __version__,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "query": query,
        "parameters": params,
        "counts": {
            "raw_total": stats.get("raw_total", len(records)),
            "unique_total": stats.get("unique_total", len(records)),
            "duplicates_removed": stats.get("duplicates_removed", 0),
            "matched_by_doi": stats.get("matched_by_doi", 0),
            "matched_by_title": stats.get("matched_by_title", 0),
            "source_counts": stats.get("source_counts", {}),
        },
        "prisma": prisma,
        "errors": stats.get("errors", {}),
        "checksums_sha256": {
            "records_json": sha256_text(canonical_records),
            "corpus_csv": sha256_text(csv_text),
            "references_bib": sha256_text(bib_text),
        },
    }


def save_run_bundle(
    output_dir: str | Path,
    csv_text: str,
    bib_text: str,
    manifest: Dict[str, Any],
    html_report: str,
) -> Dict[str, str]:
    """Persist a complete reproducible literature run bundle to disk."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {
        "folder": str(out.resolve()),
        "corpus_csv": str((out / "corpus.csv").resolve()),
        "references_bib": str((out / "references.bib").resolve()),
        "audit_manifest_json": str((out / "audit_manifest.json").resolve()),
        "bibliometric_report_html": str((out / "bibliometric_report.html").resolve()),
    }
    Path(paths["corpus_csv"]).write_text(csv_text, encoding="utf-8")
    Path(paths["references_bib"]).write_text(bib_text, encoding="utf-8")
    Path(paths["audit_manifest_json"]).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    Path(paths["bibliometric_report_html"]).write_text(html_report, encoding="utf-8")
    return paths
