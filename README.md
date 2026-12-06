<<<<<<< HEAD
# Potok Przetwarzania Dokumentów Analitycznych i Danych (Python ETL & SQLite FTS5)

Zautomatyzowany, wieloetapowy pipeline w języku **Python** służący do masowego pozyskiwania publikacji analitycznych w formacie PDF z zewnętrznych `REST API` (OpenAlex, arXiv, SSRN), konwersji dokumentów do ustrukturyzowanego formatu `Markdown` oraz `JSON`, indeksowania w relacyjnej bazie **SQLite (z wyszukiwarką pełnotekstową FTS5)** i automatycznego generowania raportów oraz notatników testowych `.ipynb` (Google Colab).

---

## Architektura i przepływ danych (1:1 z plikami w repozytorium)

1. **`paper_harvester.py` — Pobieranie i walidacja źródeł (API Integration):**
   * Odpytuje API `OpenAlex`, `arXiv` oraz `Semantic Scholar`, filtrując publikacje po słowach kluczowych, dacie wydania i liczbie cytowań.
   * Weryfikuje nagłówki pobranych plików binarnych PDF i rejestruje metadane oraz status przetwarzania w bazie `SQLite` (`strategies.db`).
2. **`pdf_parser.py` — Konwersja PDF → Czysty Markdown:**
   * Masowo parsuje pobrane dokumenty PDF, oczyszczając układ stron pod dalszą ekstrakcję parametrów.
3. **`strategy_cards.py` — Ekstrakcja cech, SQLite FTS5 i Ranking (0–100 pkt):**
   * Wyodrębnia z tekstu klasę aktywów, częstotliwość rebalansowania, badany okres historyczny, wzmianki o kosztach transakcyjnych (`bps`, *slippage*, *turnover*) oraz ostrzeżenia o potencjalnych błędach metodologicznych.
   * Zapisuje ustrukturyzowane **Karty Analityczne** (`.json` i `.md` — przykłady w folderze [`examples/`](./examples)) oraz udostępnia wyszukiwarkę `SQLite FTS5` + podobieństwo kosinusowe `TF-IDF` w terminalu (`Rich`).
4. **`backtest_engine.py`, `colab_generator.py`, `auto_turniej.py` — Silnik symulacyjny i generator notatników:**
   * Wektorowy moduł symulacji archetypów portfelowych (`Pandas`, `NumPy`) z lokalnym cache'em danych CSV (`yfinance`), rygorystyczną ochroną przed błędem *look-ahead bias* (`weights.shift(1)`) oraz uwzględnieniem kosztów obrotu.
   * Automatycznie generuje wykresy porównawcze względem benchmarku (przykłady `.png` w [`examples/`](./examples)) oraz gotowe do uruchomienia w chmurze notatniki `.ipynb`.
5. **[`pinescript/quant_iv_nwe_bands.pine`](./pinescript/quant_iv_nwe_bands.pine) — Dodatkowy moduł wizualizacji zmienności (Pine Script v5):**
   * Nieprzemalowujący (*non-repainting / causal end-point*) wskaźnik estymatora Nadaraya-Watson skalowany zmiennością implikowaną (`VIX`, `VXN`, `DVOL`) z uwzględnieniem struktury terminowej (`VIX9D/VIX3M`) i braku *look-ahead bias*.

---

## Przykładowe wyjścia potoku (`examples/`)
* Przykładowa wyekstrahowana karta dokumentu: [`examples/ssrn_2659431.md`](./examples/ssrn_2659431.md) oraz [`examples/ssrn_2659431.json`](./examples/ssrn_2659431.json)
* Przykładowy wykres symulacji z kosztami transakcyjnymi:

![Przykładowy wykres backtestu](./examples/backtest_ssrn_2659431.png)

---

## Szybki start i komendy CLI
Pełna ściągawka wszystkich poleceń znajduje się w pliku [`HELP.md`](./HELP.md).

```powershell
pip install -r requirements.txt

# Pobranie, sparsowanie i ocena nowych dokumentów po haśle:
python paper_harvester.py fetch -q "volatility targeting" -n 5

# Wyświetlenie rankingu i wyszukiwanie pełnotekstowe w bazie SQLite:
python strategy_cards.py rank -n 10
python strategy_cards.py search -q "low cost turnover"

# Wygenerowanie podsumowania bazy i notatników Google Colab:
python podsumowanie.py
python colab_generator.py test-top -n 5
```

---

## Stack technologiczny
* **Język i przetwarzanie danych:** Python 3.11+, Pandas, NumPy, Matplotlib
* **Baza danych i wyszukiwanie:** SQLite3 (`FTS5` Full-Text Search + `TF-IDF`)
* **Ekstrakcja dokumentów i API:** REST API (`requests`), PyMuPDF / PyPDF, CLI (`Rich`, `argparse`)
=======
# Finance, Algorithmic Trading & Risk Frameworks

Repozytorium stanowi skonsolidowane portfolio moich projektów, skryptów oraz narzędzi analitycznych poświęconych inżynierii finansowej, handlowi ilościowemu (Quantitative Trading) oraz systemowemu zarządzaniu kapitałem. 

Głównym celem projektu jest połączenie matematyki finansowej, analizy danych rynkowych oraz programowania w celu poszukiwania powtarzalnych przewag statystycznych i automatyzacji procesów decyzyjnych.


## 💻 Stack Technologiczny

* **Języki programowania:** Python, Pine Script (v5/v6), MQL5, Bash
* **Analiza danych & Statystyka:** Pandas, NumPy, Statsmodels, SciPy
* **Komunikacja & Narzędzia:** REST API, WebSockets, Git

---

## 📈 Metodologia Pracy

Wszystkie zawarte tutaj projekty łączy wspólny mianownik: **podejście oparte na danych (Data-Driven)**. Każda koncepcja rynkowa przechodzi przez rygorystyczny proces walidacji statystycznej. Nadrzędną zasadą jest ochrona kapitału, dlatego warstwa zarządzania ryzykiem jest technicznie niezależna i nadrzędna nad modułami egzekucyjnymi.
---

*Disclaimer: Materiały zawarte w tym repozytorium mają charakter wyłącznie badawczo-edukacyjny i nie stanowią rekomendacji inwestycyjnych w rozumieniu przepisów prawa.*
>>>>>>> c1c84a9e4c93272566713382fa01600689f4d67d
