# Instrukcja i Ściągawka Komend (HELP)

W każdej chwili możesz wyświetlić tę ściągawkę w terminalu wpisując:
```powershell
.\help.bat
```
lub:
```powershell
.\pomoc.bat
```

---

## 1. Pobieranie prac PDF (`.\harvester.bat`)
*(Każde pobranie automatycznie parsuje nowe pliki PDF, tworzy dla nich Karty Strategii i aktualizuje ranking 0–100 pkt)*

| Komenda | Co robi |
|---|---|
| `.\harvester.bat fetch -q "momentum strategy" -n 5` | Szuka po haśle i pobiera po 5 prac z SSRN i arXiv naraz |
| `.\harvester.bat fetch -q "pairs trading" -n 10 --source ssrn` | Pobiera wyłącznie z SSRN (`--source arxiv` dla samego arXiv) |
| `.\harvester.bat fetch -q "volatility" -n 10 --source ssrn --min-citations 20` | Pobiera z SSRN tylko prace mające min. 20 cytowań |
| `.\harvester.bat fetch-latest -n 5` | Pobiera **najnowsze publikacje (2025–2026)** do `data/pdfs/najnowsze/` |
| `.\harvester.bat fetch-latest -q "crypto momentum" -n 5 --from-date 2026-01-01` | Pobiera najnowsze publikacje na dany temat od wskazanej daty |
| `.\harvester.bat fetch-id ssrn:3041227` | Pobiera pojedynczą pracę po jej numerze SSRN ID |
| `.\harvester.bat fetch-id arxiv:2112.08534` | Pobiera pojedynczą pracę po jej numerze arXiv ID |
| `.\harvester.bat import-inbox` | Importuje PDF-y wrzucone ręcznie do folderu `data/inbox/` |
| `.\harvester.bat status` | Wyświetla listę ostatnio pobranych prac w bazie |
| `.\harvester.bat status --latest` | Wyświetla listę prac z folderu najnowszych publikacji |

---

## 2. Ranking (0–100 pkt), Wyszukiwarka i Karty Strategii (`.\karty.bat`)

| Komenda | Co robi |
|---|---|
| `.\karty.bat rank` | Pokazuje automatyczny ranking najlepszych strategii (0–100 pkt) |
| `.\karty.bat rank -n 15` | Pokazuje Top 15 strategii w rankingu |
| `.\karty.bat rank --min-colab 5` | Pokazuje tylko strategie najprostsze do przetestowania w Google Colab (5/5) |
| `.\karty.bat rank --universe equities --min-colab 4` | Filtruje ranking po rynku (`equities`, `etf`, `currency`, `crypto`, `futures`, `options`) |
| `.\karty.bat search -q "dynamic momentum crash"` | Wyszukuje strategie po słowach kluczowych i opisie reguł |
| `.\karty.bat search -q "low cost" --min-colab 5` | Wyszukuje strategie z filtrem gotowości pod Colab |
| `.\karty.bat show ssrn:7523679` | Wyświetla pełną Kartę Strategii w terminalu (metryki, koszty, reguły sygnału) |
| `.\karty.bat` | Doparsowuje nowe PDF-y i generuje brakujące Karty Strategii |
| `.\karty.bat build --force` | Przelicza wszystkie Karty Strategii i cały ranking od nowa |

---

## 3. Testowanie w Google Colab (`.ipynb`) i Lokalny Backtest (`.\colab.bat`)

| Komenda | Co robi |
|---|---|
| `.\turniej.bat --target 100 --open` | **PEŁNY AUTOMAT:** sam dociąga brakujące PDF-y do 100 sztuk z 15 tematów quantowych, parsuje je, testuje wszystkie i pakuje do **1 zbiorczego pliku Google Colab** (`Colab_TURNIEJ_WSZYSTKICH_STRATEGII.ipynb`) |
| `.\turniej.bat` | Uruchamia masowy turniej wszystkich obecnych strategii w bazie, wyłania zwycięzców i aktualizuje zbiorczy plik Colab |
| `.\colab.bat` (lub `.\colab.bat test-top -n 5`) | Uruchamia backtest dla **Top 5 strategii z rankingu**, zapisuje wykresy `.png` i generuje notatniki `.ipynb` pod Google Colab |
| `.\colab.bat test ssrn:3041227` | Uruchamia lokalny backtest dla wybranej strategii + tworzy jej plik `.ipynb` oraz wykres `.png` |
| `.\colab.bat generate ssrn:7523679` | Generuje sam notatnik Google Colab `.ipynb` w `data/colab_notebooks/` |
| `.\colab.bat generate-top -n 10` | Generuje notatniki `.ipynb` dla 10 najwyżej ocenionych strategii z bazy |
| `.\colab.bat results` | Wyświetla tabelę porównawczą wszystkich przetestowanych strategii (Sharpe, CAGR, MaxDD vs Benchmark) |

---

## 4. Raport Zbiorczy i Struktura Katalogów (`.\podsumowanie.bat`)

```powershell
.\podsumowanie.bat
```
Pokazuje:
1. Łączną liczbę pobranych plików PDF, rozmiar w MB i łączną liczbę stron.
2. Podział plików na foldery (`najnowsze`, `ssrn`, `arxiv`).
3. Tabelę roczników (od najnowszego do najstarszego).
4. Top 5 najwyżej ocenionych strategii z rankingu.

### Gdzie leżą pliki na dysku:
* `data/pdfs/ssrn/` — pobrane PDF-y z SSRN
* `data/pdfs/arxiv/` — pobrane PDF-y z arXiv
* `data/pdfs/najnowsze/` — najnowsze publikacje (2025–2026) z datą w nazwie pliku
* `data/inbox/` — folder do wrzucania PDF-ów pobranych ręcznie w przeglądarce
* `data/cards_md/` — wygenerowane, czytelne Karty Strategii (`.md`)
* `data/cards_json/` — ustrukturyzowane dane strategii (`.json`)
* `data/strategies.db` — główna baza SQLite
