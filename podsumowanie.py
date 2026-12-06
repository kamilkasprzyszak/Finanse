#!/usr/bin/env python3
r"""
Program podsumowujący pobrane pliki PDF ze strategiami (liczba plików, foldery, rozkład według lat).
Można uruchomić bezpośrednio: .\podsumowanie.bat
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "strategies.db"
PDF_DIR = DATA_DIR / "pdfs"


def extract_year_from_filename(name: str) -> int | None:
    """Wyciąga rok (1990-2035) z nazwy pliku PDF, jeśli nie ma go w bazie."""
    # Format RRRR-MM-DD_...
    m_date = re.match(r"^((?:19|20)\d{2})-\d{2}-\d{2}_", name)
    if m_date:
        return int(m_date.group(1))
    # Format arxiv_YYMM.NNNNN_RRRR_... lub ssrn_ID_RRRR_...
    for m in re.finditer(r"_(19\d{2}|20[0-3]\d)_", name):
        return int(m.group(1))
    # Fallback z ID arXiv: arxiv_YYMM...
    m_arxiv = re.search(r"arxiv_(\d{2})\d{2}\.", name)
    if m_arxiv:
        yy = int(m_arxiv.group(1))
        return 2000 + yy if yy <= 40 else 1900 + yy
    return None


def extract_source_from_file(pdf_path: Path) -> str:
    name_low = pdf_path.name.lower()
    parent_low = pdf_path.parent.name.lower()
    if "arxiv" in name_low or parent_low == "arxiv":
        return "arxiv"
    return "ssrn"


def main() -> None:
    if not PDF_DIR.exists():
        console.print("[yellow]Brak folderu data/pdfs/ — nie pobrano jeszcze żadnych plików.[/yellow]")
        return

    # Wczytaj metadane z bazy SQLite (jeśli istnieje), mapując po nazwie pliku PDF
    db_info: dict[str, dict] = {}
    if DB_PATH.exists():
        try:
            conn = sqlite3.connect(DB_PATH)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT paper_id, source, year, published_date, page_count, pdf_path, is_latest FROM papers WHERE pdf_path IS NOT NULL"
            ).fetchall()
            for r in rows:
                p_name = Path(r["pdf_path"]).name
                db_info[p_name] = dict(r)
            conn.close()
        except Exception:
            pass

    # Skanowanie faktycznych plików PDF na dysku
    all_pdfs = sorted(PDF_DIR.rglob("*.pdf"))
    if not all_pdfs:
        console.print("[yellow]W katalogu data/pdfs/ nie ma jeszcze żadnych plików PDF.[/yellow]")
        return

    folder_counts: dict[str, int] = defaultdict(int)
    folder_bytes: dict[str, int] = defaultdict(int)

    # Statystyki roczne: year -> {'ssrn': int, 'arxiv': int, 'latest': int, 'pages': int}
    year_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"ssrn": 0, "arxiv": 0, "latest": 0, "pages": 0})

    total_bytes = 0
    total_pages = 0

    for pdf_file in all_pdfs:
        rel_folder = pdf_file.parent.name
        f_size = pdf_file.stat().st_size
        total_bytes += f_size
        folder_counts[rel_folder] += 1
        folder_bytes[rel_folder] += f_size

        meta = db_info.get(pdf_file.name, {})
        source = meta.get("source") or extract_source_from_file(pdf_file)
        year_val = meta.get("year") or extract_year_from_filename(pdf_file.name)
        year_key = str(year_val) if year_val else "Brak daty"
        pages = meta.get("page_count") or 0
        total_pages += pages

        is_in_latest = rel_folder.lower() == "najnowsze" or bool(meta.get("is_latest"))

        year_stats[year_key][source] += 1
        if is_in_latest:
            year_stats[year_key]["latest"] += 1
        year_stats[year_key]["pages"] += pages

    total_files = len(all_pdfs)
    total_mb = total_bytes / (1024 * 1024)

    console.print(
        Panel.fit(
            f"Łącznie pobranych plików PDF: [bold green]{total_files}[/bold green]  |  "
            f"Łączny rozmiar: [bold cyan]{total_mb:.1f} MB[/bold cyan]  |  "
            f"Łącznie stron: [bold yellow]{total_pages}[/bold yellow]",
            title="PODSUMOWANIE BAZY POBRANYCH STRATEGII",
            border_style="green",
        )
    )

    # 1. Tabela z podziałem na foldery
    folder_table = Table(title="Podział na foldery na dysku (data/pdfs/)", header_style="bold magenta")
    folder_table.add_column("Folder", style="cyan")
    folder_table.add_column("Liczba plików PDF", justify="right", style="bold green")
    folder_table.add_column("Rozmiar (MB)", justify="right")
    folder_table.add_column("Ścieżka", style="dim")

    for folder_name in ("najnowsze", "ssrn", "arxiv"):
        if folder_name in folder_counts or (PDF_DIR / folder_name).exists():
            cnt = folder_counts.get(folder_name, 0)
            mb = folder_bytes.get(folder_name, 0) / (1024 * 1024)
            folder_table.add_row(
                folder_name,
                str(cnt),
                f"{mb:.1f} MB",
                str(PDF_DIR / folder_name),
            )

    console.print(folder_table)

    # 2. Tabela z podziałem na lata publikacji (od najnowszego do najstarszego)
    year_table = Table(title="Pobrane pliki PDF według roku publikacji", header_style="bold cyan")
    year_table.add_column("Rok publikacji", justify="center", style="bold")
    year_table.add_column("SSRN", justify="right", style="yellow")
    year_table.add_column("arXiv", justify="right", style="cyan")
    year_table.add_column("W folderze 'najnowsze'", justify="right", style="magenta")
    year_table.add_column("RAZEM plików", justify="right", style="bold green")
    year_table.add_column("Stron łącznie", justify="right")
    year_table.add_column("Wykres", style="green")

    sorted_years = sorted(
        year_stats.keys(),
        key=lambda y: (0, -int(y)) if y.isdigit() else (1, 0),
    )

    max_in_year = max(( year_stats[y]["ssrn"] + year_stats[y]["arxiv"] ) for y in sorted_years) if sorted_years else 1

    for y in sorted_years:
        st = year_stats[y]
        tot_y = st["ssrn"] + st["arxiv"]
        bar_len = max(1, int((tot_y / max_in_year) * 20))
        bar = "█" * bar_len
        year_table.add_row(
            y,
            str(st["ssrn"]),
            str(st["arxiv"]),
            str(st["latest"]),
            str(tot_y),
            str(st["pages"] or "-"),
            f"{bar} ({tot_y})",
        )

    # Wiersz podsumowania na dole
    tot_ssrn = sum(v["ssrn"] for v in year_stats.values())
    tot_arxiv = sum(v["arxiv"] for v in year_stats.values())
    tot_latest = sum(v["latest"] for v in year_stats.values())
    year_table.add_section()
    year_table.add_row(
        "SUMA",
        f"[bold]{tot_ssrn}[/bold]",
        f"[bold]{tot_arxiv}[/bold]",
        f"[bold]{tot_latest}[/bold]",
        f"[bold green]{total_files}[/bold green]",
        f"[bold]{total_pages}[/bold]",
        "",
    )

    console.print(year_table)

    # 3. Top 5 najwyżej ocenionych strategii z rankingu (jeśli tabela strategy_cards istnieje)
    if DB_PATH.exists():
        try:
            conn = sqlite3.connect(DB_PATH)
            conn.row_factory = sqlite3.Row
            top_rows = conn.execute(
                """
                SELECT paper_id, rank_score, colab_score, year, published_date, asset_universe, strategy_type, title
                  FROM strategy_cards
                 ORDER BY rank_score DESC, colab_score DESC, year DESC
                 LIMIT 5
                """
            ).fetchall()
            conn.close()
            if top_rows:
                rank_table = Table(title="Top 5 strategii w automatycznym rankingu (0–100 pkt)", header_style="bold green")
                rank_table.add_column("#", justify="right", style="dim")
                rank_table.add_column("Ocena", justify="right", style="bold green")
                rank_table.add_column("Colab", justify="center", style="bold magenta")
                rank_table.add_column("ID", style="bold")
                rank_table.add_column("Rok", justify="center")
                rank_table.add_column("Rynek", style="yellow")
                rank_table.add_column("Tytuł")
                for idx, r in enumerate(top_rows, start=1):
                    rank_table.add_row(
                        str(idx),
                        f"{r['rank_score'] or 0}/100",
                        f"{r['colab_score']}/5",
                        r["paper_id"],
                        str(r["published_date"] or r["year"] or "-"),
                        (r["asset_universe"] or "")[:24],
                        r["title"][:55] + ("..." if len(r["title"]) > 55 else ""),
                    )
                console.print(rank_table)
        except Exception:
            pass


if __name__ == "__main__":
    main()
