# Quant Strategy Harvester — Potok Ekstrakcji Dokumentów PDF, SQLite FTS5 i Silnik Backtestowy

**Quant Strategy Harvester** to wieloetapowy, zautomatyzowany system CLI w języku **Python**, który pobiera publikacje naukowe w formacie PDF z zewnętrznych `REST API` (`OpenAlex`, `arXiv`, `SSRN`, `Semantic Scholar`), parsuje ich treść do czystego `Markdown` i ustrukturyzowanych obiektów `JSON`, indeksuje parametry w relacyjnej bazie **SQLite (z wyszukiwarką pełnotekstową FTS5)** oraz automatycznie przeprowadza testy portfelowe i generuje gotowe notatniki **Google Colab (`.ipynb`)**.

---

## Architektura systemu (1:1 z kodem w repozytorium)

1. **`paper_harvester.py` — Harvester API i walidacja plików PDF:**
   * Przeszukuje bazy `OpenAlex`, `arXiv` oraz `Semantic Scholar` według zapytań tematycznych, dat publikacji i minimalnej liczby cytowań.
   * Weryfikuje integralność pobranych plików binarnych PDF i zarządza statusem dokumentów w bazie `SQLite` (`strategies.db`).
2. **`pdf_parser.py` — Konwersja PDF → Czysty Markdown:**
   * Masowo przetwarza pobrane dokumenty PDF (`PyMuPDF` / `PyPDF`) do ustrukturyzowanego tekstu pod dalszą ekstrakcję reguł i metryk.
3. **`strategy_cards.py` — Ekstrakcja cech, Baza SQLite FTS5 i Ranking (0–100 pkt):**
   * Wyodrębnia z treści dokumentu uniwersum danych, częstotliwość rebalansowania, zakres lat próby badawczej, informacje o kosztach transakcyjnych (`bps`, *slippage*, *turnover*) oraz automatycznie flaguje ryzyka metodologiczne.
   * Tworzy ustrukturyzowane **Karty Analityczne** (`.json` i `.md` — przykłady w katalogu [`examples/`](./examples)) oraz udostępnia wyszukiwarkę pełnotekstową `SQLite FTS5` połączoną z rankingiem `TF-IDF` w interfejsie terminalowym (`Rich`).
4. **`backtest_engine.py`, `colab_generator.py`, `auto_turniej.py` — Wektorowy silnik testowy i generator `.ipynb`:**
   * Przeprowadza wektorowe symulacje portfelowe (`Pandas`, `NumPy`) z lokalnym cache'owaniem danych rynkowych CSV (`yfinance`), rygorystyczną blokadą błędu *look-ahead bias* (`weights.shift(1)`) oraz potrąceniem kosztów obrotu.
   * Generuje wykresy kapitału i obsunięć względem benchmarku (przykłady `.png` w [`examples/`](./examples)) oraz samodzielne notatniki `.ipynb` gotowe do uruchomienia w Google Colab.
5. **`podsumowanie.py` & `pomoc.py` — Raportowanie zbiorcze i dokumentacja CLI:**
   * Generuje w konsoli statystyki całej bazy dokumentów (podział na źródła, roczniki, rozmiar danych i najwyżej ocenione pozycje).

---

## Przykładowe wyniki działania programu (`examples/`)

* Ustrukturyzowana karta wyekstrahowana z dokumentu PDF: [`examples/ssrn_2659431.md`](./examples/ssrn_2659431.md) oraz [`examples/ssrn_2659431.json`](./examples/ssrn_2659431.json)
* Wygenerowany automatycznie wykres porównawczy z uwzględnieniem kosztów transakcyjnych:

![Przykładowy wykres symulacji](./examples/backtest_ssrn_2659431.png)

---

## Szybki start i obsługa z terminala
Pełna lista komend i przełączników znajduje się w pliku [`HELP.md`](./HELP.md).

```powershell
pip install -r requirements.txt

# 1. Pobranie, sparsowanie PDF i wygenerowanie kart analitycznych po haśle:
python paper_harvester.py fetch -q "volatility targeting" -n 5

# 2. Wyświetlenie rankingu (0-100 pkt) i wyszukiwanie pełnotekstowe FTS5:
python strategy_cards.py rank -n 10
python strategy_cards.py search -q "transaction costs turnover"

# 3. Raport zbiorczy bazy oraz generowanie testów i notatników Google Colab:
python podsumowanie.py
python colab_generator.py test-top -n 5
```

---

## Stack technologiczny
* **Język i analiza danych:** Python 3.11+, Pandas, NumPy, Matplotlib, yfinance
* **Baza danych i wyszukiwanie:** SQLite3 (`FTS5` Full-Text Search + podobieństwo kosinusowe `TF-IDF`)
* **Przetwarzanie dokumentów i CLI:** REST API (`requests`), PyMuPDF / PyPDF, Rich, argparse
