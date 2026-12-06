#!/usr/bin/env python3
r"""
Interaktywna ściągawka pomocy w terminalu (wywoływana przez .\help.bat lub .\pomoc.bat).
"""

from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()


def main() -> None:
    console.print(
        Panel.fit(
            "[bold cyan]BAZA STRATEGII INWESTYCYJNYCH (SSRN + arXiv)[/bold cyan]\n"
            "Pełna ściągawka komend — wywołasz ją w każdej chwili wpisując: [bold green].\\help.bat[/bold green] lub [bold green].\\pomoc.bat[/bold green]",
            title="POMOC / HELP",
            border_style="cyan",
        )
    )

    # 1. Pobieranie (harvester.bat)
    t_harv = Table(
        title="1. POBIERANIE PRAC PDF (automatycznie parsuje i dodaje do rankingu)",
        header_style="bold green",
        show_lines=True,
    )
    t_harv.add_column("Komenda", style="bold yellow", ratio=5)
    t_harv.add_column("Co robi / Kiedy używać", style="white", ratio=5)

    t_harv.add_row(
        '.\\harvester.bat fetch -q "momentum strategy" -n 5',
        "Wyszukuje po haśle i pobiera po 5 PDF-ów z SSRN i arXiv naraz.",
    )
    t_harv.add_row(
        '.\\harvester.bat fetch -q "pairs trading" -n 10 --source ssrn',
        "Pobiera wyłącznie z SSRN (możesz też podać --source arxiv).",
    )
    t_harv.add_row(
        '.\\harvester.bat fetch -q "volatility" -n 10 --source ssrn --min-citations 20',
        "Pobiera z SSRN tylko sprawdzone prace mające min. 20 cytowań.",
    )
    t_harv.add_row(
        ".\\harvester.bat fetch-latest -n 5",
        "Pobiera NAJNOWSZE publikacje (2025–2026) do osobnego folderu data/pdfs/najnowsze/.",
    )
    t_harv.add_row(
        '.\\harvester.bat fetch-latest -q "crypto momentum" -n 5 --from-date 2026-01-01',
        "Pobiera najnowsze publikacje na konkretny temat od podanej daty.",
    )
    t_harv.add_row(
        ".\\harvester.bat fetch-id ssrn:3041227\n.\\harvester.bat fetch-id arxiv:2112.08534",
        "Pobiera konkretną pracę po samym numerze ID z linku SSRN lub arXiv.",
    )
    t_harv.add_row(
        ".\\harvester.bat import-inbox",
        "Importuje pliki PDF pobrane ręcznie w przeglądarce i wrzucone do folderu data/inbox/.",
    )
    t_harv.add_row(
        ".\\harvester.bat status\n.\\harvester.bat status --latest",
        "Pokazuje listę pobranych prac w bazie (całej lub tylko najnowszych).",
    )
    console.print(t_harv)

    # 2. Ranking i Karty Strategii (karty.bat)
    t_cards = Table(
        title="2. RANKING (0–100 PKT), WYSZUKIWARKA I KARTY STRATEGII",
        header_style="bold cyan",
        show_lines=True,
    )
    t_cards.add_column("Komenda", style="bold yellow", no_wrap=True)
    t_cards.add_column("Co robi / Kiedy używać", style="white")

    t_cards.add_row(
        ".\\karty.bat rank\n.\\karty.bat rank -n 15",
        "Pokazuje automatyczny ranking najlepszych strategii (ocena 0–100 pkt).",
    )
    t_cards.add_row(
        ".\\karty.bat rank --min-colab 5",
        "Pokazuje ranking tylko strategii najprostszych do testu w Google Colab (5/5).",
    )
    t_cards.add_row(
        ".\\karty.bat rank --universe equities --min-colab 4",
        "Filtruje ranking po rynku: equities (akcje), etf, currency (waluty), crypto, futures, options.",
    )
    t_cards.add_row(
        '.\\karty.bat search -q "dynamic momentum crash"\n.\\karty.bat search -q "low cost" --min-colab 5',
        "Wyszukuje strategie po słowach kluczowych, wzorach i opisie reguł.",
    )
    t_cards.add_row(
        ".\\karty.bat show ssrn:7523679\n.\\karty.bat show ssrn:3041227",
        "Wyświetla pełną Kartę Strategii (metryki, koszty, ostrzeżenia i wyciąg reguł sygnału).",
    )
    t_cards.add_row(
        ".\\karty.bat\n.\\karty.bat build --force",
        "Przetwarza nowe PDF-y na Karty Strategii (--force przelicza całą bazę od nowa).",
    )
    console.print(t_cards)

    # 3. Testowanie w Google Colab i Backtesty (colab.bat)
    t_colab = Table(
        title="3. TESTOWANIE W GOOGLE COLAB (.ipynb) I LOKALNY BACKTEST (colab.bat)",
        header_style="bold yellow",
        show_lines=True,
    )
    t_colab.add_column("Komenda", style="bold cyan", ratio=5)
    t_colab.add_column("Co robi / Kiedy używać", style="white", ratio=5)

    t_colab.add_row(
        ".\\turniej.bat --target 100 --open",
        "PEŁNY AUTOMAT: dociąga brakujące PDF-y do 100 sztuk z różnych tematów, testuje wszystkie i pakuje wszystkie 100 strategii do JEDNEGO pliku: Colab_TURNIEJ_WSZYSTKICH_STRATEGII.ipynb!",
    )
    t_colab.add_row(
        ".\\turniej.bat",
        "Uruchamia masowy turniej wszystkich obecnych strategii w bazie, wyłania zwycięzców i aktualizuje 1 plik zbiorczy pod Google Colab.",
    )
    t_colab.add_row(
        ".\\colab.bat\n.\\colab.bat test-top -n 5",
        "Testuje automatycznie Top 5 strategii z rankingu na danych rynkowych (yfinance) i tworzy dla nich pliki .ipynb pod Google Colab oraz wykresy .png.",
    )
    t_colab.add_row(
        ".\\colab.bat test ssrn:3041227\n.\\colab.bat test ssrn:2659431",
        "Uruchamia backtest dla jednej wybranej strategii + generuje jej notatnik Google Colab (.ipynb).",
    )
    t_colab.add_row(
        ".\\colab.bat generate ssrn:7523679\n.\\colab.bat generate-top -n 10",
        "Generuje same pliki notatników .ipynb do Google Colab (w folderze data/colab_notebooks/).",
    )
    t_colab.add_row(
        ".\\colab.bat results",
        "Wyświetla tabelę porównawczą wszystkich przetestowanych strategii (Sharpe, CAGR, MaxDD vs Benchmark).",
    )
    console.print(t_colab)

    # 4. Podsumowanie i struktura folderów
    t_sum = Table(
        title="4. STATYSTYKI BAZY I LOKALIZACJA PLIKÓW NA DYSKU",
        header_style="bold magenta",
        show_lines=True,
    )
    t_sum.add_column("Komenda / Ścieżka", style="bold green", no_wrap=True)
    t_sum.add_column("Opis", style="white")

    t_sum.add_row(
        ".\\podsumowanie.bat",
        "Raport zbiorczy: ile plików PDF jest na dysku, ile MB, z jakich lat + Top 5 strategii.",
    )
    t_sum.add_row(
        ".\\help.bat  (lub .\\pomoc.bat)",
        "Wyświetla tę ściągawkę w dowolnym momencie.",
    )
    t_sum.add_row(
        "data\\pdfs\\ssrn\\  oraz  data\\pdfs\\arxiv\\",
        "Foldery z pobranymi plikami PDF podzielone według źródła.",
    )
    t_sum.add_row(
        "data\\pdfs\\najnowsze\\",
        "Osobny folder na najnowsze publikacje (2025–2026) pobrane przez fetch-latest.",
    )
    t_sum.add_row(
        "data\\cards_md\\  oraz  data\\cards_json\\",
        "Wygenerowane Karty Strategii w czytelnej wersji Markdown (.md) oraz JSON (.json).",
    )
    t_sum.add_row(
        "data\\colab_notebooks\\",
        "Gotowe notatniki .ipynb do otwarcia i uruchomienia w Google Colab (Run all).",
    )
    t_sum.add_row(
        "data\\backtest_plots\\",
        "Wykresy krzywej kapitału (Equity Curve + Drawdown .png) z lokalnych backtestów.",
    )
    t_sum.add_row(
        "data\\inbox\\",
        "Folder zrzutu na pliki PDF pobrane ręcznie z przeglądarki (importowane przez import-inbox).",
    )
    console.print(t_sum)


if __name__ == "__main__":
    main()
