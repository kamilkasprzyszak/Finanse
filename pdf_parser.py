#!/usr/bin/env python3
r"""
Etap B: Parsowanie pobranych plików PDF do czystego formatu Markdown (z zachowaniem tabel i struktury)
przy użyciu PyMuPDF / pymupdf4llm oraz aktualizacja statusu w strategies.db (downloaded -> parsed).
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import fitz  # PyMuPDF
import pymupdf4llm
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn
from rich.table import Table

console = Console()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "strategies.db"
PARSED_MD_DIR = DATA_DIR / "parsed_md"


def ensure_db_schema() -> sqlite3.Connection:
    PARSED_MD_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(papers)").fetchall()}
    if "parsed_md_path" not in existing_cols:
        conn.execute("ALTER TABLE papers ADD COLUMN parsed_md_path TEXT")
    if "card_json_path" not in existing_cols:
        conn.execute("ALTER TABLE papers ADD COLUMN card_json_path TEXT")
    if "card_md_path" not in existing_cols:
        conn.execute("ALTER TABLE papers ADD COLUMN card_md_path TEXT")
    conn.commit()
    return conn


def safe_filename(paper_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", paper_id)


def convert_pdf_to_markdown(pdf_path: Path, max_pages: int = 80, deep_layout: bool = False) -> tuple[str, int]:
    """
    Konwertuje PDF na Markdown:
    - domyślnie błyskawiczny tryb PyMuPDF (fitz) (~0.05-0.2s na cały dokument PDF),
    - z flagą --deep-layout używa modelu układu pymupdf4llm.
    """
    doc = fitz.open(str(pdf_path))
    total_pages = len(doc)
    pages_to_parse = list(range(min(total_pages, max_pages)))

    if deep_layout:
        doc.close()
        try:
            md_text = pymupdf4llm.to_markdown(
                str(pdf_path),
                pages=pages_to_parse,
                show_progress=False,
            )
            if total_pages > max_pages:
                md_text += f"\n\n---\n*[Uwaga: Dokument ma {total_pages} stron. Sparsowano pierwsze {max_pages} stron.]*\n"
            return md_text, total_pages
        except Exception:
            doc = fitz.open(str(pdf_path))

    chunks: list[str] = []
    for idx in pages_to_parse:
        page_text = doc[idx].get_text("text")
        if page_text.strip():
            chunks.append(f"\n\n## Page {idx + 1}\n\n{page_text}")
    doc.close()
    if total_pages > max_pages:
        chunks.append(f"\n\n---\n*[Uwaga: Dokument ma {total_pages} stron. Sparsowano pierwsze {max_pages} stron.]*\n")
    return "\n".join(chunks), total_pages


def parse_pending_pdfs(conn: sqlite3.Connection, limit: int = 50, force: bool = False, max_pages: int = 60) -> int:
    if force:
        rows = conn.execute(
            "SELECT * FROM papers WHERE pdf_path IS NOT NULL ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM papers
             WHERE pdf_path IS NOT NULL
               AND (status = 'downloaded' OR parsed_md_path IS NULL)
             ORDER BY is_latest DESC, updated_at DESC
             LIMIT ?
            """,
            (limit,),
        ).fetchall()

    if not rows:
        console.print("[green]Wszystkie pobrane pliki PDF są już sparsowane do Markdown![/green]")
        return 0

    console.print(
        Panel.fit(
            f"Do sparsowania: [bold cyan]{len(rows)}[/bold cyan] plików PDF -> [bold green]data/parsed_md/[/bold green]",
            title="Etap B: Parsowanie PDF (pymupdf4llm)",
        )
    )

    parsed_count = 0
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Parsowanie PDF...", total=len(rows))
        for r in rows:
            paper_id = r["paper_id"]
            pdf_path = Path(r["pdf_path"])
            progress.update(task, description=f"[cyan]{paper_id}[/cyan] {r['title'][:45]}...")

            if not pdf_path.exists():
                conn.execute("DELETE FROM papers WHERE paper_id=?", (paper_id,))
                conn.commit()
                progress.advance(task)
                continue

            md_file = PARSED_MD_DIR / f"{safe_filename(paper_id)}.md"
            if md_file.exists() and not force and md_file.stat().st_size > 200:
                now = datetime.now(timezone.utc).isoformat()
                new_status = r["status"] if r["status"] in ("extracted", "backtested") else "parsed"
                conn.execute(
                    "UPDATE papers SET status=?, parsed_md_path=?, updated_at=? WHERE paper_id=?",
                    (new_status, str(md_file), now, paper_id),
                )
                conn.commit()
                parsed_count += 1
                progress.advance(task)
                continue

            t0 = time.perf_counter()
            md_content, total_pages = convert_pdf_to_markdown(pdf_path, max_pages=max_pages)
            elapsed = time.perf_counter() - t0

            header_meta = (
                f"---\n"
                f"paper_id: {paper_id}\n"
                f"title: \"{r['title'].replace('\"', '\\\"')}\"\n"
                f"source: {r['source']}\n"
                f"year: {r['year'] or ''}\n"
                f"published_date: {r['published_date'] or ''}\n"
                f"citations: {r['citations'] or 0}\n"
                f"pages: {total_pages}\n"
                f"pdf_path: \"{pdf_path}\"\n"
                f"---\n\n"
            )
            md_file.write_text(header_meta + md_content, encoding="utf-8")

            now = datetime.now(timezone.utc).isoformat()
            new_status = r["status"] if r["status"] in ("extracted", "backtested") else "parsed"
            conn.execute(
                "UPDATE papers SET status=?, parsed_md_path=?, page_count=?, updated_at=? WHERE paper_id=?",
                (new_status, str(md_file), total_pages, now, paper_id),
            )
            conn.commit()
            parsed_count += 1
            kb = md_file.stat().st_size / 1024
            console.print(
                f"  [green]✔[/green] [bold]{paper_id}[/bold] -> {md_file.name} ({kb:.1f} KB, {elapsed:.1f}s)"
            )
            progress.advance(task)

    return parsed_count


def main() -> None:
    parser = argparse.ArgumentParser(description="Etap B: Parsowanie PDF do czystego Markdown.")
    parser.add_argument("-n", "--limit", type=int, default=50, help="Maksymalna liczba PDF-ów do sparsowania")
    parser.add_argument("--max-pages", type=int, default=60, help="Maks. liczba stron z jednego PDF-a (domyślnie 60)")
    parser.add_argument("--force", action="store_true", help="Wymuś ponowne parsowanie")
    args = parser.parse_args()

    conn = ensure_db_schema()
    parse_pending_pdfs(conn, limit=args.limit, force=args.force, max_pages=args.max_pages)

    rows = conn.execute(
        "SELECT status, COUNT(*) as cnt FROM papers GROUP BY status ORDER BY cnt DESC"
    ).fetchall()
    t = Table(title="Statusy prac w strategies.db po Etapie B", header_style="bold magenta")
    t.add_column("Status", style="cyan")
    t.add_column("Liczba prac", justify="right", style="bold green")
    for r in rows:
        t.add_row(r["status"], str(r["cnt"]))
    console.print(t)


if __name__ == "__main__":
    main()
