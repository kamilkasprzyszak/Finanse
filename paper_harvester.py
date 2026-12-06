#!/usr/bin/env python3
"""
Etap 1: Narzędzie do wyszukiwania, katalogowania (SQLite) i pobierania PDF-ów
ze strategiami inwestycyjnymi z arXiv (q-fin) oraz SSRN (przez OpenAlex + mirrory OA).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF
import requests
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn
from rich.table import Table

console = Console()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "strategies.db"
PDF_DIR = DATA_DIR / "pdfs"
LATEST_PDF_DIR = PDF_DIR / "najnowsze"
INBOX_DIR = DATA_DIR / "inbox"

OPENALEX_SSRN_SOURCE_ID = "S4210172589"  # SSRN Electronic Journal w OpenAlex
OPENALEX_ARXIV_SOURCE_ID = "S4306400194"  # arXiv (Cornell University) w OpenAlex
ARXIV_API_URL = "https://export.arxiv.org/api/query"
OPENALEX_API_URL = "https://api.openalex.org/works"
SEMANTIC_SCHOLAR_API_URL = "https://api.semanticscholar.org/graph/v1/paper"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 "
        "(QuantStrategyHarvester/1.0; mailto:research@example.com)"
    ),
    "Accept": "application/pdf,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def init_storage() -> sqlite3.Connection:
    """Tworzy strukturę katalogów oraz bazę SQLite."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (PDF_DIR / "arxiv").mkdir(parents=True, exist_ok=True)
    (PDF_DIR / "ssrn").mkdir(parents=True, exist_ok=True)
    LATEST_PDF_DIR.mkdir(parents=True, exist_ok=True)
    INBOX_DIR.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS papers (
            paper_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            external_id TEXT NOT NULL,
            doi TEXT,
            title TEXT NOT NULL,
            authors TEXT,
            year INTEGER,
            published_date TEXT,
            is_latest INTEGER DEFAULT 0,
            citations INTEGER DEFAULT 0,
            abstract TEXT,
            landing_url TEXT,
            pdf_urls TEXT,
            pdf_path TEXT,
            page_count INTEGER,
            status TEXT NOT NULL DEFAULT 'discovered',
            last_error TEXT,
            query_tag TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    # Bezpieczna migracja dla istniejącej bazy
    existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(papers)").fetchall()}
    if "published_date" not in existing_cols:
        conn.execute("ALTER TABLE papers ADD COLUMN published_date TEXT")
    if "is_latest" not in existing_cols:
        conn.execute("ALTER TABLE papers ADD COLUMN is_latest INTEGER DEFAULT 0")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_papers_source_status ON papers(source, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_papers_external_id ON papers(external_id)")
    conn.commit()
    return conn


def slugify(text: str, max_len: int = 60) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower()).strip("_")
    return cleaned[:max_len].strip("_") or "paper"


def reconstruct_openalex_abstract(inverted_index: dict[str, list[int]] | None) -> str:
    """Odtwarza tekst abstraktu z formatu abstract_inverted_index w OpenAlex."""
    if not inverted_index:
        return ""
    positions: list[tuple[int, str]] = []
    for word, pos_list in inverted_index.items():
        for pos in pos_list:
            positions.append((pos, word))
    positions.sort(key=lambda x: x[0])
    return " ".join(w for _, w in positions)


def extract_ssrn_id(work: dict[str, Any]) -> str | None:
    """Wyciąga numer SSRN abstract_id z DOI lub URL-i lokalizacji."""
    candidates: list[str] = []
    if work.get("doi"):
        candidates.append(str(work["doi"]))
    for loc in work.get("locations", []) or []:
        if loc.get("landing_page_url"):
            candidates.append(str(loc["landing_page_url"]))
        if loc.get("pdf_url"):
            candidates.append(str(loc["pdf_url"]))

    patterns = [
        r"10\.2139/ssrn\.(\d+)",
        r"abstract_?id=(\d+)",
        r"SSRN_ID(\d+)",
        r"/Delivery\.cfm/(\d+)\.pdf",
    ]
    for text in candidates:
        for pat in patterns:
            m = re.search(pat, text, flags=re.IGNORECASE)
            if m:
                return m.group(1)
    return None


TRUSTED_HOST_SUFFIXES = (
    "arxiv.org",
    ".edu",
    ".edu.au",
    ".edu.sg",
    ".edu.hk",
    ".edu.ar",
    ".ac.uk",
    ".ac.AT",
    ".ac.jp",
    ".ac.il",
    ".ac.nz",
    ".ac.za",
    "nber.org",
    "bis.org",
    "econstor.eu",
    "repec.org",
    "cepr.org",
    "federalreserve.gov",
    "chicagofed.org",
    "stlouisfed.org",
    "newyorkfed.org",
    "ecb.europa.eu",
    "imf.org",
    "worldbank.org",
    "oecd.org",
    "cambridge.org",
    "oup.com",
    "hal.science",
    "hal.archives-ouvertes.fr",
    "ethz.ch",
    "uzh.ch",
    "kuleuven.be",
    "uni-corvinus.hu",
    "hse.ru",
    "ifo.de",
    "cirano.qc.ca",
    "core.ac.uk",
    "zenodo.org",
    "osf.io",
    "semanticscholar.org",
)


def is_trusted_pdf_url(url: str) -> bool:
    """
    Weryfikuje, czy adres URL pochodzi z zaufanej domeny akademickiej/instytucjonalnej
    (biała lista), aby nigdy nie łączyć się z podejrzanymi lub słabo zabezpieczonymi stronami.
    """
    try:
        parsed = urllib.parse.urlparse(url.strip())
        if parsed.scheme not in ("https", "http"):
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return False
        for suffix in TRUSTED_HOST_SUFFIXES:
            s_low = suffix.lower()
            if s_low.startswith("."):
                if host.endswith(s_low):
                    return True
            else:
                if host == s_low or host.endswith("." + s_low):
                    return True
        return False
    except Exception:
        return False


def prioritize_pdf_urls(urls: list[str]) -> list[str]:
    """
    Filtruje linki PDF wyłącznie do zaufanych domen akademickich/instytucjonalnych (biała lista)
    i sortuje je od najbardziej bezpośrednich repozytoriów.
    """
    unique: list[str] = []
    for u in urls:
        if u and u not in unique and is_trusted_pdf_url(u):
            unique.append(u)

    def score(url: str) -> int:
        low = url.lower()
        if "arxiv.org/pdf" in low or low.endswith(".pdf"):
            return 0    # najwyższy priorytet - bezpośrednie pliki PDF z zaufanych repozytoriów
        return 10       # repozytoria uniwersyteckie (.edu / .ac.uk / NBER / BIS)

    return sorted(unique, key=score)


def upsert_paper(conn: sqlite3.Connection, item: dict[str, Any]) -> str:
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        "SELECT paper_id, status, pdf_path, pdf_urls, is_latest FROM papers WHERE paper_id = ?",
        (item["paper_id"],),
    )
    existing = cur.fetchone()

    if existing:
        existing_urls = json.loads(existing["pdf_urls"] or "[]")
        merged_urls = prioritize_pdf_urls(existing_urls + item.get("pdf_urls", []))
        new_is_latest = 1 if (existing["is_latest"] or item.get("is_latest")) else 0
        conn.execute(
            """
            UPDATE papers
               SET citations = MAX(citations, ?),
                   pdf_urls = ?,
                   published_date = COALESCE(?, published_date),
                   is_latest = ?,
                   abstract = CASE WHEN (abstract IS NULL OR abstract = '') THEN ? ELSE abstract END,
                   updated_at = ?
             WHERE paper_id = ?
            """,
            (
                item.get("citations", 0),
                json.dumps(merged_urls),
                item.get("published_date"),
                new_is_latest,
                item.get("abstract", ""),
                now,
                item["paper_id"],
            ),
        )
        conn.commit()
        return existing["status"]

    conn.execute(
        """
        INSERT INTO papers (
            paper_id, source, external_id, doi, title, authors, year, published_date, is_latest,
            citations, abstract, landing_url, pdf_urls, status, query_tag, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'discovered', ?, ?, ?)
        """,
        (
            item["paper_id"],
            item["source"],
            item["external_id"],
            item.get("doi"),
            item["title"],
            json.dumps(item.get("authors", []), ensure_ascii=False),
            item.get("year"),
            item.get("published_date"),
            1 if item.get("is_latest") else 0,
            item.get("citations", 0),
            item.get("abstract", ""),
            item.get("landing_url", ""),
            json.dumps(prioritize_pdf_urls(item.get("pdf_urls", []))),
            item.get("query_tag", ""),
            now,
            now,
        ),
    )
    conn.commit()
    return "discovered"


def search_arxiv_via_openalex(
    conn: sqlite3.Connection,
    query: str,
    max_results: int = 10,
    latest: bool = False,
) -> list[dict[str, Any]]:
    """
    Szybki i odporny na blokady (HTTP 429 / Timeout) silnik wyszukiwania arXiv przez OpenAlex API.
    Filtruje repozytorium arXiv (S4306400194) oraz dziedzinę finansów i ekonomii (field 20).
    """
    filters = [
        f"locations.source.id:{OPENALEX_ARXIV_SOURCE_ID}",
        "primary_topic.field.id:20",
    ]
    if latest:
        filters.append("from_publication_date:2025-01-01")

    params: dict[str, Any] = {
        "search": query,
        "filter": ",".join(filters),
        "per-page": min(max(max_results * 3, 20), 50),
    }
    if latest:
        params["sort"] = "publication_date:desc"

    resp = requests.get(OPENALEX_API_URL, params=params, headers=DEFAULT_HEADERS, timeout=20)
    resp.raise_for_status()
    data = resp.json()

    results: list[dict[str, Any]] = []
    for work in data.get("results", []):
        if len(results) >= max_results:
            break

        title = (work.get("title") or "").strip()
        if not title:
            continue

        # Wyciągnij arXiv ID z DOI lub lokalizacji arXiv
        arxiv_id = None
        candidates = [str(work.get("doi") or "")]
        for loc in work.get("locations", []) or []:
            candidates.append(str(loc.get("landing_page_url") or ""))
            candidates.append(str(loc.get("pdf_url") or ""))

        for text in candidates:
            m = re.search(r"(?:arxiv\.org/(?:abs|pdf)/|arxiv\.)(\d{4}\.\d{4,5})", text, flags=re.IGNORECASE)
            if m:
                arxiv_id = m.group(1)
                break

        if not arxiv_id:
            continue

        if latest and int(arxiv_id[:2]) < 25:
            continue

        pub_date = work.get("publication_date") or f"{work.get('publication_year') or ''}"
        authors = [
            (a.get("author") or {}).get("display_name", "")
            for a in (work.get("authorships") or [])
        ]
        abstract = reconstruct_openalex_abstract(work.get("abstract_inverted_index"))

        item = {
            "paper_id": f"arxiv:{arxiv_id}",
            "source": "arxiv",
            "external_id": arxiv_id,
            "doi": f"https://doi.org/10.48550/arXiv.{arxiv_id}",
            "title": title,
            "authors": [a for a in authors if a],
            "year": work.get("publication_year"),
            "published_date": pub_date[:10] if pub_date else None,
            "is_latest": 1 if latest else 0,
            "citations": work.get("cited_by_count") or 0,
            "abstract": abstract,
            "landing_url": f"https://arxiv.org/abs/{arxiv_id}",
            "pdf_urls": [f"https://arxiv.org/pdf/{arxiv_id}.pdf"],
            "query_tag": f"latest:{query}" if latest else query,
        }
        upsert_paper(conn, item)
        results.append(item)

    return results


def search_arxiv(
    conn: sqlite3.Connection,
    query: str,
    max_results: int = 10,
    qfin_only: bool = True,
    latest: bool = False,
) -> list[dict[str, Any]]:
    """
    Wyszukuje prace na arXiv:
    - dla zwykłych zapytań tematycznych używa błyskawicznego indeksu OpenAlex (brak limitów 429 i zliczanie cytowań),
    - dla najnowszych publikacji (latest=True) odpytuje bezpośrednio export.arxiv.org z automatycznym fallbackiem do OpenAlex.
    """
    if not latest and qfin_only:
        try:
            res = search_arxiv_via_openalex(conn, query=query, max_results=max_results, latest=False)
            if res:
                return res
        except Exception:
            pass

    clean_q = query.strip()
    words = [w for w in re.split(r"\s+", clean_q) if w]
    if qfin_only:
        qfin_cats = "(cat:q-fin.TR OR cat:q-fin.PM OR cat:q-fin.ST OR cat:q-fin.CP OR cat:q-fin.RM OR cat:q-fin.MF)"
        if words:
            joiner = " OR " if (latest or len(words) > 2) else " AND "
            q_expr = "(" + joiner.join(f"all:{w}" for w in words) + ")"
            search_query = f"{q_expr} AND {qfin_cats}"
        else:
            search_query = qfin_cats
    else:
        search_query = " AND ".join(f"all:{w}" for w in words) if words else f"all:{clean_q}"

    params = {
        "search_query": search_query,
        "start": 0,
        "max_results": max_results * 2 if qfin_only else max_results,
        "sortBy": "submittedDate" if latest else "relevance",
        "sortOrder": "descending",
    }

    try:
        resp = requests.get(ARXIV_API_URL, params=params, headers=DEFAULT_HEADERS, timeout=12)
        resp.raise_for_status()
    except requests.RequestException as exc:
        console.print(f"[yellow]Serwer export.arxiv.org zajęty ({type(exc).__name__}) -> przełączam na szybki indeks OpenAlex dla arXiv...[/yellow]")
        try:
            return search_arxiv_via_openalex(conn, query=query, max_results=max_results, latest=latest)
        except Exception as fallback_exc:
            console.print(f"[red]Błąd zapasowego wyszukiwania arXiv: {fallback_exc}[/red]")
            return []

    root = ET.fromstring(resp.text)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    results: list[dict[str, Any]] = []

    for entry in root.findall("atom:entry", ns):
        if len(results) >= max_results:
            break
        if qfin_only:
            cats = [c.attrib.get("term", "") for c in entry.findall("atom:category", ns)]
            if not any(c.startswith("q-fin.") for c in cats):
                continue
        raw_id = (entry.findtext("atom:id", default="", namespaces=ns) or "").strip()
        if not raw_id:
            continue
        arxiv_id_full = raw_id.rstrip("/").split("/")[-1]
        arxiv_id_base = re.sub(r"v\d+$", "", arxiv_id_full)

        title = re.sub(r"\s+", " ", (entry.findtext("atom:title", default="", namespaces=ns) or "")).strip()
        abstract = re.sub(r"\s+", " ", (entry.findtext("atom:summary", default="", namespaces=ns) or "")).strip()
        published_raw = (entry.findtext("atom:published", default="", namespaces=ns) or "").strip()
        published_date = published_raw[:10] if len(published_raw) >= 10 else None
        published_year = published_raw[:4]
        year = int(published_year) if published_year.isdigit() else None

        authors = [
            (a.findtext("atom:name", default="", namespaces=ns) or "").strip()
            for a in entry.findall("atom:author", ns)
        ]

        pdf_url = f"https://arxiv.org/pdf/{arxiv_id_full}.pdf"
        for link in entry.findall("atom:link", ns):
            if link.attrib.get("title") == "pdf" or link.attrib.get("type") == "application/pdf":
                href = link.attrib.get("href", "")
                if href:
                    pdf_url = href if href.endswith(".pdf") else f"{href}.pdf"

        item = {
            "paper_id": f"arxiv:{arxiv_id_base}",
            "source": "arxiv",
            "external_id": arxiv_id_base,
            "doi": f"https://doi.org/10.48550/arXiv.{arxiv_id_base}",
            "title": title,
            "authors": [a for a in authors if a],
            "year": year,
            "published_date": published_date,
            "is_latest": 1 if latest else 0,
            "citations": 0,
            "abstract": abstract,
            "landing_url": f"https://arxiv.org/abs/{arxiv_id_base}",
            "pdf_urls": [pdf_url],
            "query_tag": f"latest:{query}" if latest else query,
        }
        upsert_paper(conn, item)
        results.append(item)

    return results


def search_ssrn_via_openalex(
    conn: sqlite3.Connection,
    query: str,
    max_results: int = 10,
    only_with_pdf: bool = True,
    min_citations: int = 0,
    latest: bool = False,
    from_date: str = "2025-01-01",
) -> list[dict[str, Any]]:
    """
    Wyszukuje prace z SSRN Electronic Journal przez OpenAlex API.
    Domyślnie filtruje prace posiadające zindeksowane linki PDF (często mirrory uniwersyteckie / RePEc / NBER),
    dzięki czemu można je pobrać automatycznie bez blokady Cloudflare na papers.ssrn.com.
    """
    filters = [f"locations.source.id:{OPENALEX_SSRN_SOURCE_ID}"]
    if only_with_pdf:
        filters.append("has_content.pdf:true")
    if min_citations > 0:
        filters.append(f"cited_by_count:>{min_citations - 1}")
    if latest:
        # Dziedzina 20 = Economics, Econometrics and Finance w OpenAlex
        filters.append("primary_topic.field.id:20")
        filters.append(f"from_publication_date:{from_date}")

    params: dict[str, Any] = {
        "search": query,
        "filter": ",".join(filters),
        "per-page": min(max(max_results * 6, 40), 50),
    }
    if latest:
        params["sort"] = "publication_date:desc"

    resp = requests.get(OPENALEX_API_URL, params=params, headers=DEFAULT_HEADERS, timeout=25)
    resp.raise_for_status()
    data = resp.json()

    candidates: list[tuple[int, str, dict[str, Any]]] = []
    for work in data.get("results", []):
        title = (work.get("title") or "").strip()
        if not title:
            continue

        ssrn_id = extract_ssrn_id(work)
        # W trybie latest odrzucamy stare preprinty SSRN (ID < 5000000 to lata przed 2025,
        # które OpenAlex datuje na 2025/2026 tylko dlatego, że wtedy wyszły w czasopiśmie)
        if latest:
            if not ssrn_id or not ssrn_id.isdigit() or int(ssrn_id) < 5000000:
                continue

        openalex_short = (work.get("id") or "").rstrip("/").split("/")[-1]
        ext_id = ssrn_id if ssrn_id else openalex_short
        paper_id = f"ssrn:{ext_id}"

        pdf_urls: list[str] = []
        oa_url = (work.get("open_access") or {}).get("oa_url")
        if oa_url and ("doi.org/10.2139/ssrn" not in oa_url.lower()):
            pdf_urls.append(oa_url)

        for loc in work.get("locations", []) or []:
            purl = loc.get("pdf_url")
            if purl:
                pdf_urls.append(purl)

        prioritized_urls = prioritize_pdf_urls(pdf_urls)
        if only_with_pdf and not prioritized_urls:
            continue

        # Jeśli mirror prowadzi do starego arXiv (np. arxiv.org/pdf/2105...), odrzuć w trybie latest
        if latest:
            old_arxiv = False
            for u in prioritized_urls:
                m_arx = re.search(r"arxiv\.org/(?:pdf|abs)/(\d{2})\d{2}\.", u.lower())
                if m_arx and int(m_arx.group(1)) < 25:
                    old_arxiv = True
                    break
            if old_arxiv:
                continue

        blocked_publishers = (
            "ssrn.com",
            "sciencedirect.com",
            "wiley.com",
            "tandfonline.com",
            "springer.com",
            "doi.org/10.2139/ssrn",
        )
        has_open_mirror = any(
            not any(bp in u.lower() for bp in blocked_publishers)
            for u in prioritized_urls
        )
        if only_with_pdf and not has_open_mirror:
            # Domyślnie pomijamy linki prowadzące wyłącznie do bramek paywall/Cloudflare
            continue

        authors = [
            (a.get("author") or {}).get("display_name", "")
            for a in (work.get("authorships") or [])
        ]
        abstract = reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
        landing_url = (
            f"https://papers.ssrn.com/sol3/papers.cfm?abstract_id={ssrn_id}"
            if ssrn_id
            else (work.get("doi") or work.get("id") or "")
        )
        pub_date = work.get("publication_date") or f"{work.get('publication_year') or '0000'}-01-01"

        item = {
            "paper_id": paper_id,
            "source": "ssrn",
            "external_id": ext_id,
            "doi": f"https://doi.org/10.2139/ssrn.{ssrn_id}" if ssrn_id else work.get("doi"),
            "title": title,
            "authors": [a for a in authors if a],
            "year": work.get("publication_year"),
            "published_date": pub_date,
            "is_latest": 1 if latest else 0,
            "citations": work.get("cited_by_count") or 0,
            "abstract": abstract,
            "landing_url": landing_url,
            "pdf_urls": prioritized_urls,
            "query_tag": f"latest:{query}" if latest else query,
        }
        priority_rank = 0 if has_open_mirror else 1
        candidates.append((priority_rank, pub_date, item))

    if latest:
        # Najnowsze na górze wśród prac z otwartym mirrorem
        candidates.sort(key=lambda x: (x[0], -int(x[1].replace("-", "")[:8] if x[1][:4].isdigit() else 0)))
    else:
        candidates.sort(key=lambda x: x[0])

    results: list[dict[str, Any]] = []
    for _, _, item in candidates[:max_results]:
        upsert_paper(conn, item)
        results.append(item)

    return results


def fetch_by_identifier(conn: sqlite3.Connection, identifier: str) -> None:
    """Wyszukuje i pobiera pojedynczą pracę po jej identyfikatorze (np. ssrn:3041227 lub arxiv:2112.08534)."""
    ident = identifier.strip()
    if ident.lower().startswith("arxiv:"):
        arxiv_id = ident.split(":", 1)[1].strip()
        search_arxiv(conn, query=arxiv_id, max_results=1, qfin_only=False)
        paper_id = f"arxiv:{re.sub(r'v\\d+$', '', arxiv_id)}"
    else:
        ssrn_id = re.sub(r"^ssrn:", "", ident, flags=re.IGNORECASE).strip()
        paper_id = f"ssrn:{ssrn_id}"
        # Zapytanie do OpenAlex po DOI SSRN lub lokalizacji SSRN
        params = {"filter": f"locations.landing_page_url:https://doi.org/10.2139/ssrn.{ssrn_id}"}
        r = requests.get(OPENALEX_API_URL, params=params, headers=DEFAULT_HEADERS, timeout=20)
        works = r.json().get("results", []) if r.status_code == 200 else []
        if not works:
            r2 = requests.get(
                OPENALEX_API_URL,
                params={"search": ssrn_id, "filter": f"locations.source.id:{OPENALEX_SSRN_SOURCE_ID}"},
                headers=DEFAULT_HEADERS,
                timeout=20,
            )
            works = r2.json().get("results", []) if r2.status_code == 200 else []

        if works:
            w = works[0]
            pdf_urls = [loc.get("pdf_url") for loc in (w.get("locations") or []) if loc.get("pdf_url")]
            oa_url = (w.get("open_access") or {}).get("oa_url")
            if oa_url and "doi.org/10.2139/ssrn" not in oa_url.lower():
                pdf_urls.append(oa_url)
            item = {
                "paper_id": paper_id,
                "source": "ssrn",
                "external_id": ssrn_id,
                "doi": f"https://doi.org/10.2139/ssrn.{ssrn_id}",
                "title": (w.get("title") or f"SSRN {ssrn_id}").strip(),
                "authors": [(a.get("author") or {}).get("display_name", "") for a in (w.get("authorships") or [])],
                "year": w.get("publication_year"),
                "citations": w.get("cited_by_count") or 0,
                "abstract": reconstruct_openalex_abstract(w.get("abstract_inverted_index")),
                "landing_url": f"https://papers.ssrn.com/sol3/papers.cfm?abstract_id={ssrn_id}",
                "pdf_urls": prioritize_pdf_urls([u for u in pdf_urls if u]),
                "query_tag": f"id:{ssrn_id}",
            }
            upsert_paper(conn, item)
        else:
            console.print(f"[red]Nie znaleziono metadanych w OpenAlex dla {ident}.[/red]")
            return

    row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
    if row:
        ok, msg = download_single_paper(conn, row)
        style = "green" if ok else "yellow"
        console.print(f"[{style}]{paper_id}: {msg}[/{style}]")


def fetch_semantic_scholar_oa_pdf(doi_or_id: str) -> str | None:
    """Opcjonalny fallback do Semantic Scholar po otwarty link PDF."""
    try:
        url = f"{SEMANTIC_SCHOLAR_API_URL}/{urllib.parse.quote(doi_or_id, safe=':')}?fields=openAccessPdf"
        r = requests.get(url, headers=DEFAULT_HEADERS, timeout=10)
        if r.status_code == 200:
            oa = (r.json().get("openAccessPdf") or {}).get("url")
            if oa:
                return str(oa)
    except Exception:
        pass
    return None


def verify_and_inspect_pdf(pdf_bytes: bytes) -> tuple[bool, int, str]:
    """
    Sprawdza czy pobrane bajty to prawdziwy, nieuszkodzony dokument PDF
    (odrzuca strony HTML / Cloudflare / puste pliki) i zwraca liczbę stron.
    """
    if len(pdf_bytes) < 1024:
        return False, 0, "Plik za mały (<1 KB)"

    header_pos = pdf_bytes[:1024].find(b"%PDF-")
    if header_pos == -1:
        return False, 0, "Brak nagłówka %PDF- (zwrócono stronę HTML / paywall / blokadę)"

    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        pages = len(doc)
        doc.close()
        if pages < 1:
            return False, 0, "PDF ma 0 stron"
        return True, pages, ""
    except Exception as exc:
        return False, 0, f"Błąd odczytu PDF przez PyMuPDF: {exc}"


def download_single_paper(conn: sqlite3.Connection, row: sqlite3.Row) -> tuple[bool, str]:
    """Próbuje pobrać i zweryfikować PDF dla pojedynczego rekordu z bazy."""
    paper_id = row["paper_id"]
    source = row["source"]
    ext_id = row["external_id"]
    year = row["year"] or "nd"
    pub_date = row["published_date"] or f"{year}"
    is_latest = bool(row["is_latest"])
    title_slug = slugify(row["title"], max_len=50)

    if is_latest:
        target_dir = LATEST_PDF_DIR
        target_path = target_dir / f"{pub_date}_{source}_{ext_id}_{title_slug}.pdf"
    else:
        target_dir = PDF_DIR / source
        target_path = target_dir / f"{source}_{ext_id}_{year}_{title_slug}.pdf"

    # Jeśli plik już istnieje na dysku i jest poprawny
    if target_path.exists():
        ok, pages, _ = verify_and_inspect_pdf(target_path.read_bytes())
        if ok:
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "UPDATE papers SET status='downloaded', pdf_path=?, page_count=?, last_error=NULL, updated_at=? WHERE paper_id=?",
                (str(target_path), pages, now, paper_id),
            )
            conn.commit()
            return True, f"Już na dysku ({pages} str.) -> {target_dir.name}/{target_path.name}"

    # Jeśli wcześniej pobrano do zwykłego folderu, a teraz oznaczono jako najnowsze -> skopiuj do najnowsze/
    if is_latest and row["pdf_path"] and Path(row["pdf_path"]).exists():
        src_existing = Path(row["pdf_path"])
        ok, pages, _ = verify_and_inspect_pdf(src_existing.read_bytes())
        if ok:
            shutil.copy2(str(src_existing), str(target_path))
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "UPDATE papers SET status='downloaded', pdf_path=?, page_count=?, last_error=NULL, updated_at=? WHERE paper_id=?",
                (str(target_path), pages, now, paper_id),
            )
            conn.commit()
            return True, f"Skopiowano do najnowsze/ ({pages} str.)"

    candidate_urls = prioritize_pdf_urls(json.loads(row["pdf_urls"] or "[]"))

    # Dodatkowy fallback przez Semantic Scholar jeśli brak otwartych linków
    if source == "ssrn" and row["doi"]:
        non_ssrn = [u for u in candidate_urls if "ssrn.com" not in u.lower()]
        if not non_ssrn:
            s2_url = fetch_semantic_scholar_oa_pdf(f"DOI:{row['doi'].replace('https://doi.org/', '')}")
            if s2_url:
                candidate_urls = prioritize_pdf_urls([s2_url] + candidate_urls)

    errors: list[str] = []
    saw_ssrn_gate = False

    for url in candidate_urls:
        if not is_trusted_pdf_url(url):
            errors.append(f"{url} -> Zablokowana domena spoza białej listy")
            continue
        try:
            # Bezpieczne podążanie za przekierowaniami tylko w obrębie zaufanych domen
            curr_url = url
            resp = None
            for _ in range(4):
                if not is_trusted_pdf_url(curr_url):
                    errors.append(f"{curr_url} -> Przekierowanie do niezaufanej domeny zablokowane")
                    resp = None
                    break
                resp = requests.get(curr_url, headers=DEFAULT_HEADERS, timeout=20, allow_redirects=False)
                if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                    curr_url = urllib.parse.urljoin(curr_url, resp.headers["Location"])
                    continue
                break

            if resp is None:
                continue
            if resp.status_code in (401, 403, 429, 503):
                if "ssrn.com" in curr_url.lower():
                    saw_ssrn_gate = True
                errors.append(f"{curr_url} -> HTTP {resp.status_code}")
                continue
            if resp.status_code != 200:
                errors.append(f"{curr_url} -> HTTP {resp.status_code}")
                continue

            ok, pages, err_msg = verify_and_inspect_pdf(resp.content)
            if not ok:
                if "ssrn.com" in url.lower():
                    saw_ssrn_gate = True
                errors.append(f"{url} -> {err_msg}")
                continue

            target_path.write_bytes(resp.content)
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """
                UPDATE papers
                   SET status = 'downloaded',
                       pdf_path = ?,
                       page_count = ?,
                       last_error = NULL,
                       updated_at = ?
                 WHERE paper_id = ?
                """,
                (str(target_path), pages, now, paper_id),
            )
            conn.commit()
            return True, f"Pobrano ({pages} str.) z {urllib.parse.urlparse(url).netloc}"

        except requests.RequestException as exc:
            errors.append(f"{url} -> {type(exc).__name__}")

    now = datetime.now(timezone.utc).isoformat()
    new_status = "ssrn_browser_required" if (source == "ssrn" and (saw_ssrn_gate or not candidate_urls)) else "failed"
    err_summary = "; ".join(errors)[:500] if errors else "Brak bezpośredniego linku OA PDF"
    conn.execute(
        "UPDATE papers SET status = ?, last_error = ?, updated_at = ? WHERE paper_id = ?",
        (new_status, err_summary, now, paper_id),
    )
    conn.commit()
    return False, err_summary


def download_pending(
    conn: sqlite3.Connection,
    source: str = "all",
    limit: int = 20,
    retry_failed: bool = False,
    only_latest: bool = False,
) -> tuple[int, int]:
    """Pobiera oczekujące pliki PDF z bazy."""
    statuses = ["discovered"]
    if retry_failed:
        statuses.extend(["failed", "ssrn_browser_required"])

    placeholders = ",".join("?" for _ in statuses)
    sql = f"SELECT * FROM papers WHERE status IN ({placeholders})"
    params: list[Any] = list(statuses)

    if source in ("arxiv", "ssrn"):
        sql += " AND source = ?"
        params.append(source)

    if only_latest:
        sql += " AND is_latest = 1 ORDER BY published_date DESC, year DESC LIMIT ?"
    else:
        sql += " ORDER BY citations DESC, year DESC LIMIT ?"
    params.append(limit)

    rows = conn.execute(sql, params).fetchall()
    if not rows:
        console.print("[yellow]Brak oczekujących prac do pobrania dla podanych filtrów.[/yellow]")
        return 0, 0

    ok_count = 0
    fail_count = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Pobieranie PDF...", total=len(rows))
        for row in rows:
            short_title = row["title"][:48] + ("..." if len(row["title"]) > 48 else "")
            progress.update(task, description=f"[cyan]{row['paper_id']}[/cyan] {short_title}")
            success, msg = download_single_paper(conn, row)
            if success:
                ok_count += 1
                console.print(f"  [green]✔[/green] [bold]{row['paper_id']}[/bold]: {msg}")
            else:
                fail_count += 1
                console.print(f"  [yellow]✘[/yellow] [bold]{row['paper_id']}[/bold]: {msg}")
            progress.advance(task)
            time.sleep(0.3)

    return ok_count, fail_count


def import_inbox_pdfs(conn: sqlite3.Connection) -> int:
    """
    Importuje pliki PDF wrzucone ręcznie do folderu data/inbox/
    (np. prace SSRN pobrane w przeglądarce jako ssrn-1234567.pdf lub dowolny PDF).
    """
    pdf_files = list(INBOX_DIR.glob("*.pdf"))
    if not pdf_files:
        console.print(f"[yellow]Folder {INBOX_DIR} jest pusty.[/yellow]")
        return 0

    imported = 0
    for pdf_file in pdf_files:
        raw_bytes = pdf_file.read_bytes()
        ok, pages, err = verify_and_inspect_pdf(raw_bytes)
        if not ok:
            console.print(f"[red]Pominięto {pdf_file.name}: {err}[/red]")
            continue

        # Próba wyciągnięcia SSRN ID z nazwy pliku lub pierwszych 2 stron tekstu
        first_pages_text = ""
        try:
            doc = fitz.open(stream=raw_bytes, filetype="pdf")
            for page_idx in range(min(2, len(doc))):
                first_pages_text += doc[page_idx].get_text("text") + "\n"
            doc.close()
        except Exception:
            pass

        combined_probe = f"{pdf_file.name}\n{first_pages_text}"
        m_ssrn = re.search(
            r"(?:ssrn[-_\s.]*|abstract_?id=|10\.2139/ssrn\.)(\d{5,10})",
            combined_probe,
            flags=re.IGNORECASE,
        )
        now = datetime.now(timezone.utc).isoformat()

        if m_ssrn:
            ssrn_id = m_ssrn.group(1)
            paper_id = f"ssrn:{ssrn_id}"
            row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
            target_path = PDF_DIR / "ssrn" / f"ssrn_{ssrn_id}_{slugify(pdf_file.stem)}.pdf"
            shutil.move(str(pdf_file), str(target_path))

            if row:
                conn.execute(
                    "UPDATE papers SET status='downloaded', pdf_path=?, page_count=?, last_error=NULL, updated_at=? WHERE paper_id=?",
                    (str(target_path), pages, now, paper_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO papers (
                        paper_id, source, external_id, doi, title, authors, year, citations,
                        landing_url, pdf_urls, pdf_path, page_count, status, query_tag, created_at, updated_at
                    ) VALUES (?, 'ssrn', ?, ?, ?, '[]', NULL, 0, ?, '[]', ?, ?, 'downloaded', 'manual_inbox', ?, ?)
                    """,
                    (
                        paper_id,
                        ssrn_id,
                        f"https://doi.org/10.2139/ssrn.{ssrn_id}",
                        pdf_file.stem,
                        f"https://papers.ssrn.com/sol3/papers.cfm?abstract_id={ssrn_id}",
                        str(target_path),
                        pages,
                        now,
                        now,
                    ),
                )
            conn.commit()
            console.print(f"[green]✔ Zaimportowano SSRN #{ssrn_id}[/green] -> {target_path.name} ({pages} str.)")
            imported += 1
        else:
            ext_id = slugify(pdf_file.stem, max_len=32)
            paper_id = f"ssrn:local_{ext_id}"
            target_path = PDF_DIR / "ssrn" / f"{ext_id}.pdf"
            shutil.move(str(pdf_file), str(target_path))
            conn.execute(
                """
                INSERT OR REPLACE INTO papers (
                    paper_id, source, external_id, title, authors, citations,
                    pdf_urls, pdf_path, page_count, status, query_tag, created_at, updated_at
                ) VALUES (?, 'ssrn', ?, ?, '[]', 0, '[]', ?, ?, 'downloaded', 'manual_inbox', ?, ?)
                """,
                (paper_id, ext_id, pdf_file.stem, str(target_path), pages, now, now),
            )
            conn.commit()
            console.print(f"[green]✔ Zaimportowano lokalny PDF[/green] -> {target_path.name} ({pages} str.)")
            imported += 1

    return imported


def show_status(conn: sqlite3.Connection, limit: int = 25, only_latest: bool = False) -> None:
    """Wyświetla podsumowanie bazy oraz tabelę pobranych i skatalogowanych prac."""
    summary_rows = conn.execute(
        "SELECT source, status, COUNT(*) as cnt FROM papers GROUP BY source, status ORDER BY source, status"
    ).fetchall()

    stats_table = Table(title="Statystyki całej bazy strategies.db", show_header=True, header_style="bold magenta")
    stats_table.add_column("Źródło", style="cyan")
    stats_table.add_column("Status", style="white")
    stats_table.add_column("Liczba prac", justify="right", style="bold green")

    for r in summary_rows:
        stats_table.add_row(r["source"].upper(), r["status"], str(r["cnt"]))

    console.print(stats_table)

    if only_latest:
        papers = conn.execute(
            """
            SELECT paper_id, source, year, published_date, citations, page_count, status, title, pdf_path, landing_url
              FROM papers
             WHERE is_latest = 1
             ORDER BY CASE status WHEN 'downloaded' THEN 0 WHEN 'discovered' THEN 1 ELSE 2 END,
                      COALESCE(published_date, CAST(year AS TEXT), '') DESC,
                      updated_at DESC
             LIMIT ?
            """,
            (limit,),
        ).fetchall()
        table_title = f"NAJNOWSZE publikacje w data/pdfs/najnowsze (top {len(papers)})"
    else:
        papers = conn.execute(
            """
            SELECT paper_id, source, year, published_date, citations, page_count, status, title, pdf_path, landing_url
              FROM papers
             ORDER BY CASE status WHEN 'downloaded' THEN 0 WHEN 'discovered' THEN 1 ELSE 2 END,
                      updated_at DESC,
                      year DESC
             LIMIT ?
            """,
            (limit,),
        ).fetchall()
        table_title = f"Ostatnio pobrane / zaktualizowane prace w bazie (top {len(papers)})"

    if not papers:
        return

    table = Table(title=table_title, show_header=True, header_style="bold cyan")
    table.add_column("ID", style="bold", no_wrap=True)
    table.add_column("Data / Rok", justify="center", no_wrap=True)
    table.add_column("Cyt.", justify="right")
    table.add_column("Str.", justify="right")
    table.add_column("Status")
    table.add_column("Tytuł")
    table.add_column("Plik PDF / Link")

    for p in papers:
        status_str = p["status"]
        if status_str == "downloaded":
            status_styled = "[green]downloaded[/green]"
        elif status_str == "discovered":
            status_styled = "[blue]discovered[/blue]"
        elif status_str == "ssrn_browser_required":
            status_styled = "[yellow]ssrn_gated[/yellow]"
        else:
            status_styled = f"[red]{status_str}[/red]"

        loc_info = Path(p["pdf_path"]).name if p["pdf_path"] else (p["landing_url"] or "")
        date_str = str(p["published_date"] or p["year"] or "-")
        table.add_row(
            p["paper_id"],
            date_str,
            str(p["citations"] or 0),
            str(p["page_count"] or "-"),
            status_styled,
            p["title"][:60] + ("..." if len(p["title"]) > 60 else ""),
            loc_info[:42],
        )

    console.print(table)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Etap 1: Wyszukiwarka i pobieranie PDF-ów ze strategiami z SSRN oraz arXiv."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # fetch = search + download w jednym kroku
    p_fetch = sub.add_parser("fetch", help="Wyszukaj prace na SSRN i arXiv i od razu pobierz pliki PDF")
    p_fetch.add_argument("-q", "--query", required=True, help="Zapytanie (np. 'momentum trading strategy')")
    p_fetch.add_argument("-n", "--limit", type=int, default=5, help="Liczba prac na źródło (domyślnie 5)")
    p_fetch.add_argument("--source", choices=["all", "arxiv", "ssrn"], default="all", help="Źródło (all/arxiv/ssrn)")
    p_fetch.add_argument("--min-citations", type=int, default=0, help="Min. liczba cytowań dla SSRN")
    p_fetch.add_argument(
        "--include-gated-ssrn",
        action="store_true",
        help="Zapisuj do bazy także prace SSRN bez otwartych mirrorów PDF (do ręcznego pobrania)",
    )

    # search = samo indeksowanie metadanych do SQLite
    p_search = sub.add_parser("search", help="Tylko wyszukaj i zapisz metadane w bazie SQLite")
    p_search.add_argument("-q", "--query", required=True, help="Zapytanie")
    p_search.add_argument("-n", "--limit", type=int, default=10, help="Liczba prac na źródło")
    p_search.add_argument("--source", choices=["all", "arxiv", "ssrn"], default="all")
    p_search.add_argument("--min-citations", type=int, default=0)
    p_search.add_argument("--include-gated-ssrn", action="store_true")

    # download = pobieranie oczekujących z bazy
    p_dl = sub.add_parser("download", help="Pobierz oczekujące pliki PDF dla prac zapisanych w bazie")
    p_dl.add_argument("--source", choices=["all", "arxiv", "ssrn"], default="all")
    p_dl.add_argument("-n", "--limit", type=int, default=20)
    p_dl.add_argument("--retry-failed", action="store_true", help="Ponów próbę dla wcześniej nieudanych pobrań")

    # fetch-latest = pobieranie najnowszych publikacji do osobnego folderu data/pdfs/najnowsze
    p_latest = sub.add_parser(
        "fetch-latest",
        help="Wyszukaj i pobierz NAJNOWSZE publikacje z SSRN i arXiv do folderu data/pdfs/najnowsze/",
    )
    p_latest.add_argument(
        "-q",
        "--query",
        default="trading strategy portfolio momentum arbitrage",
        help="Zapytanie (domyślnie: 'trading strategy portfolio momentum arbitrage')",
    )
    p_latest.add_argument("-n", "--limit", type=int, default=5, help="Liczba najnowszych prac na źródło (domyślnie 5)")
    p_latest.add_argument("--source", choices=["all", "arxiv", "ssrn"], default="all", help="Źródło (all/arxiv/ssrn)")
    p_latest.add_argument(
        "--from-date",
        default="2025-01-01",
        help="Minimalna data publikacji dla SSRN w formacie YYYY-MM-DD (domyślnie 2025-01-01)",
    )

    # fetch-id = pobranie pojedynczej pracy po ID (np. ssrn:3041227 lub arxiv:2112.08534)
    p_fid = sub.add_parser("fetch-id", help="Pobierz konkretną pracę po ID (np. ssrn:3041227 lub arxiv:2112.08534)")
    p_fid.add_argument("identifier", help="Identyfikator pracy (ssrn:<id> lub arxiv:<id>)")

    # import-inbox = import ręcznie pobranych PDF-ów z data/inbox
    sub.add_parser("import-inbox", help="Zaimportuj pliki PDF wrzucone ręcznie do folderu data/inbox/")

    # status = przegląd bazy
    p_status = sub.add_parser("status", help="Pokaż statystyki i listę prac w bazie")
    p_status.add_argument("-n", "--limit", type=int, default=25)
    p_status.add_argument("--latest", action="store_true", help="Pokaż tylko najnowsze publikacje z folderu najnowsze/")

    return parser


def auto_parse_and_rank_new_pdfs() -> None:
    """
    Automatycznie uruchamia Etap B (parsowanie PDF) oraz Etap C (Karty Strategii + Ranking 0-100 pkt)
    dla wszystkich nowo pobranych dokumentów PDF.
    """
    try:
        import pdf_parser
        import strategy_cards

        conn_b = pdf_parser.ensure_db_schema()
        parsed_cnt = pdf_parser.parse_pending_pdfs(conn_b, limit=100, force=False, max_pages=60)
        conn_b.close()

        conn_c = strategy_cards.init_cards_storage()
        extracted_cnt = strategy_cards.extract_all_cards(conn_c, force=False)
        if parsed_cnt > 0 or extracted_cnt > 0:
            strategy_cards.search_cards(conn_c, limit=15)
        conn_c.close()
    except Exception as exc:
        console.print(f"[yellow]Uwaga przy automatycznym rankingu: {exc}[/yellow]")


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    conn = init_storage()

    if args.cmd in ("search", "fetch"):
        query = args.query
        limit = args.limit
        console.print(
            Panel.fit(
                f"Zapytanie: [bold cyan]{query}[/bold cyan] | Źródło: [bold]{args.source}[/bold] | Limit/źródło: [bold]{limit}[/bold]",
                title="Wyszukiwanie strategii (SSRN + arXiv)",
            )
        )

        if args.source in ("all", "arxiv"):
            arxiv_items = search_arxiv(conn, query=query, max_results=limit, qfin_only=True)
            console.print(f"[cyan]arXiv (q-fin):[/cyan] znaleziono i zapisano [bold]{len(arxiv_items)}[/bold] prac.")

        if args.source in ("all", "ssrn"):
            ssrn_items = search_ssrn_via_openalex(
                conn,
                query=query,
                max_results=limit,
                only_with_pdf=not args.include_gated_ssrn,
                min_citations=args.min_citations,
            )
            console.print(f"[cyan]SSRN (OpenAlex):[/cyan] znaleziono i zapisano [bold]{len(ssrn_items)}[/bold] prac.")

        if args.cmd == "fetch":
            download_pending(conn, source=args.source, limit=limit * 3)
            show_status(conn, limit=limit * 3)
            auto_parse_and_rank_new_pdfs()
        else:
            show_status(conn, limit=limit * 2)

    elif args.cmd == "fetch-latest":
        query = args.query
        limit = args.limit
        console.print(
            Panel.fit(
                f"Zapytanie: [bold cyan]{query}[/bold cyan] | Od daty: [bold]{args.from_date}[/bold] | Folder docelowy: [bold green]data/pdfs/najnowsze/[/bold green]",
                title="Pobieranie NAJNOWSZYCH publikacji (SSRN + arXiv)",
            )
        )

        if args.source in ("all", "arxiv"):
            arxiv_items = search_arxiv(conn, query=query, max_results=limit, qfin_only=True, latest=True)
            console.print(f"[cyan]arXiv (najnowsze q-fin):[/cyan] znaleziono [bold]{len(arxiv_items)}[/bold] prac.")

        if args.source in ("all", "ssrn"):
            ssrn_items = search_ssrn_via_openalex(
                conn,
                query=query,
                max_results=limit,
                only_with_pdf=True,
                latest=True,
                from_date=args.from_date,
            )
            console.print(f"[cyan]SSRN (najnowsze finanse):[/cyan] znaleziono [bold]{len(ssrn_items)}[/bold] prac.")

        download_pending(conn, source=args.source, limit=limit * 3, only_latest=True)
        console.print(f"\n[bold green]Folder najnowszych publikacji:[/bold green] {LATEST_PDF_DIR}")
        show_status(conn, limit=limit * 3, only_latest=True)
        auto_parse_and_rank_new_pdfs()

    elif args.cmd == "download":
        download_pending(conn, source=args.source, limit=args.limit, retry_failed=args.retry_failed)
        show_status(conn)
        auto_parse_and_rank_new_pdfs()

    elif args.cmd == "fetch-id":
        fetch_by_identifier(conn, args.identifier)
        show_status(conn)
        auto_parse_and_rank_new_pdfs()

    elif args.cmd == "import-inbox":
        import_inbox_pdfs(conn)
        show_status(conn)
        auto_parse_and_rank_new_pdfs()

    elif args.cmd == "status":
        show_status(conn, limit=args.limit, only_latest=args.latest)


if __name__ == "__main__":
    main()
