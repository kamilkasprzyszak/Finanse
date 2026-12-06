#!/usr/bin/env python3
r"""
Etap 3 (Część 2): Generator gotowych notatników Google Colab (.ipynb)
oraz lokalny runner backtestów aktualizujący bazę strategies.db (status -> backtested).
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import backtest_engine

console = Console()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "strategies.db"
CARDS_JSON_DIR = DATA_DIR / "cards_json"
COLAB_DIR = DATA_DIR / "colab_notebooks"


def init_colab_db() -> sqlite3.Connection:
    COLAB_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS backtest_results (
            paper_id TEXT PRIMARY KEY,
            title TEXT,
            archetype TEXT,
            universe_name TEXT,
            rebalance_freq TEXT,
            period TEXT,
            bt_sharpe REAL,
            bt_cagr REAL,
            bt_vol REAL,
            bt_sortino REAL,
            bt_mdd REAL,
            bt_calmar REAL,
            bt_turnover REAL,
            bench_sharpe REAL,
            bench_cagr REAL,
            bench_mdd REAL,
            reported_sharpe TEXT,
            ipynb_path TEXT,
            plot_path TEXT,
            updated_at TEXT
        )
        """
    )

    existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(papers)").fetchall()}
    if "colab_ipynb_path" not in existing_cols:
        conn.execute("ALTER TABLE papers ADD COLUMN colab_ipynb_path TEXT")
    conn.commit()
    return conn


def safe_filename(paper_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", paper_id)


def load_card_json(conn: sqlite3.Connection, paper_id_query: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT paper_id, card_json_path FROM strategy_cards WHERE paper_id = ? OR paper_id LIKE ?",
        (paper_id_query, f"%{paper_id_query}%"),
    ).fetchone()
    if not row or not row["card_json_path"]:
        return None
    p = Path(row["card_json_path"])
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def build_signal_code_for_colab(archetype: str) -> str:
    """Zwraca czytelny kod Pythona definiujący sygnał w wygenerowanym notatniku Google Colab."""
    if archetype == "dynamic_momentum_crash":
        return '''def generate_signals(prices: pd.DataFrame) -> pd.DataFrame:
    """
    Archetyp: Dynamic Momentum & Contrarian Crash Filter (np. Dobrynskaya SSRN 3041227)
    - W normalnych warunkach kupuje zwycięzców Momentum (12-1M).
    - Gdy rynek spadnie o > 1.5 odchylenia standardowego w 1 miesiąc (krach),
      przełącza portfel na Contrarian (najmocniej przecenione aktywa) na 3 miesiące (63 sesje).
    """
    rets = prices.pct_change()
    n_assets = len(prices.columns)
    top_k = max(1, n_assets // 3)

    mom_12_1 = prices.shift(21) / prices.shift(252) - 1.0
    mkt_ret_21d = rets.mean(axis=1).rolling(21).sum()
    mkt_vol_21d = rets.mean(axis=1).rolling(252).std() * np.sqrt(21)

    crash_trigger = (mkt_ret_21d < -1.5 * mkt_vol_21d).astype(int)
    contrarian_regime = crash_trigger.rolling(63, min_periods=1).max() > 0

    ranks_mom = mom_12_1.rank(axis=1, ascending=False)
    ranks_con = mom_12_1.rank(axis=1, ascending=True)

    w_mom = (ranks_mom <= top_k).astype(float)
    w_con = (ranks_con <= top_k).astype(float)

    raw_w = w_mom.copy()
    raw_w.loc[contrarian_regime] = w_con.loc[contrarian_regime]
    return raw_w.div(raw_w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
'''
    if archetype == "asymmetric_reversal":
        return '''def generate_signals(prices: pd.DataFrame) -> pd.DataFrame:
    """
    Archetyp: Asymmetric Reversal / Short-Term Mean Reversion (np. SSRN 7523679)
    - Kupuje aktywa po silnym krótkoterminowym spadku (21 dni), ważone odwrotnością zmienności spadkowej.
    """
    rets = prices.pct_change()
    n_assets = len(prices.columns)
    top_k = max(1, n_assets // 3)

    ret_21d = prices / prices.shift(21) - 1.0
    downside_vol = rets.clip(upper=0.0).rolling(63).std().replace(0, np.nan)
    rev_score = -ret_21d / downside_vol

    ranks = rev_score.rank(axis=1, ascending=False)
    raw_w = (ranks <= top_k).astype(float)
    return raw_w.div(raw_w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
'''
    if archetype == "low_cost_momentum":
        return '''def generate_signals(prices: pd.DataFrame) -> pd.DataFrame:
    """
    Archetyp: Low-Cost Momentum z buforem obrotu (np. SSRN 1006165)
    - Wchodzi w Top 1/3 najsilniejszych aktywów, ale nie sprzedaje ich dopóki nie spadną poniżej połowy stawki.
    - Drastycznie redukuje koszty transakcyjne i obrót (turnover).
    """
    n_assets = len(prices.columns)
    top_k = max(1, n_assets // 3)
    hold_thr = max(top_k + 1, n_assets // 2)

    mom_score = prices.shift(5) / prices.shift(180) - 1.0
    ranks = mom_score.rank(axis=1, ascending=False)

    w_arr = np.zeros_like(ranks.values, dtype=float)
    r_vals = ranks.values
    for t in range(1, len(r_vals)):
        for j in range(n_assets):
            if np.isnan(r_vals[t, j]):
                w_arr[t, j] = 0.0
            elif r_vals[t, j] <= top_k:
                w_arr[t, j] = 1.0
            elif w_arr[t - 1, j] > 0 and r_vals[t, j] <= hold_thr:
                w_arr[t, j] = 1.0
    raw_w = pd.DataFrame(w_arr, index=prices.index, columns=prices.columns)
    return raw_w.div(raw_w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
'''
    if archetype == "volatility_managed_momentum":
        return '''def generate_signals(prices: pd.DataFrame) -> pd.DataFrame:
    """
    Archetyp: Volatility-Managed Portfolio / Risk Targeting (np. Moreira & Muir SSRN 2659431)
    - Skaluje ekspozycję portfela Momentum odwrotnie proporcjonalnie do zrealizowanej zmienności 21-dniowej.
    """
    rets = prices.pct_change()
    n_assets = len(prices.columns)
    top_k = max(1, n_assets // 3)

    mom_score = prices.shift(5) / prices.shift(126) - 1.0
    ranks = mom_score.rank(axis=1, ascending=False)
    base_w = (ranks <= top_k).astype(float)
    base_w = base_w.div(base_w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)

    port_ret_proxy = (base_w.shift(1) * rets).sum(axis=1)
    realized_vol = port_ret_proxy.rolling(21).std() * np.sqrt(252)
    vol_scalar = (0.12 / realized_vol.replace(0, np.nan)).clip(upper=1.5).fillna(1.0)
    return base_w.mul(vol_scalar, axis=0).fillna(0.0)
'''
    return '''def generate_signals(prices: pd.DataFrame) -> pd.DataFrame:
    """
    Archetyp: Cross-Sectional & Time-Series Momentum (6M lookback z filtrem dodatniego trendu)
    """
    n_assets = len(prices.columns)
    top_k = max(1, n_assets // 3)

    mom_score = prices.shift(5) / prices.shift(126) - 1.0
    ranks = mom_score.rank(axis=1, ascending=False)
    raw_w = ((ranks <= top_k) & (mom_score > 0)).astype(float)
    return raw_w.div(raw_w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
'''


def generate_colab_notebook(conn: sqlite3.Connection, card: dict[str, Any]) -> Path:
    """Generuje gotowy do uruchomienia plik .ipynb dla Google Colab."""
    paper_id = card["paper_id"]
    universe_name, tickers = backtest_engine.select_universe_for_card(card)
    archetype = backtest_engine.select_archetype_for_card(card)
    rebal_freq = card.get("rebalance_frequency") or "Monthly"

    snippets_md = "\n\n".join(f"> {s}" for s in card.get("signal_rules_snippets", [])[:4])
    warnings_md = "\n".join(f"- ⚠️ {w}" for w in card.get("bias_and_risk_warnings", []))
    metrics = card.get("reported_metrics", {})

    md_intro = f"""# 🚀 Test Strategii w Google Colab: {card['title']}

| Parametr | Wartość z Karty Strategii |
|---|---|
| **ID Pracy** | `{paper_id}` |
| **Ocena w Rankingu** | **{card.get('rank_score', 0)}/100 pkt** (Colab: **{card.get('colab_readiness_score', 5)}/5**) |
| **Uniwersum aktywów** | {', '.join(card.get('asset_universe', []))} |
| **Typ strategii / Archetyp** | {', '.join(card.get('strategy_type', []))} (`{archetype}`) |
| **Częstotliwość rebalansowania** | {rebal_freq} |
| **Okres próby w publikacji** | {card.get('sample_period', '-')} |
| **Deklarowany Sharpe / Zwrot** | Sharpe: `{metrics.get('sharpe', '-')}` / Zwrot: `{metrics.get('return', '-')}` |

### ⚠️ Uwagi o ryzyku i kosztach z pracy:
{warnings_md}

### 📖 Wyciąg z reguł sygnału z artykułu:
{snippets_md}
"""

    code_install = """# 1. Instalacja i import bibliotek (w Google Colab wszystko działa od ręki)
!pip install -q yfinance pandas numpy matplotlib tabulate

import math
import numpy as np
import pandas as pd
import yfinance as yf
import matplotlib.pyplot as plt

plt.rcParams["figure.figsize"] = (12, 7)
"""

    code_config = f"""# 2. Konfiguracja parametrów backtestu (możesz dowolnie edytować!)
PAPER_ID = {json.dumps(paper_id)}
UNIVERSE_NAME = {json.dumps(universe_name)}
TICKERS = {json.dumps(tickers)}
START_DATE = "2015-01-01"
REBALANCE_FREQ = {json.dumps(rebal_freq)}  # "Monthly", "Weekly" lub "Daily"
COST_BPS = 10.0  # Koszt transakcyjny w punktach bazowych (10 bps = 0.10% za obrót)

print(f"Pobieranie danych dla uniwersum {{UNIVERSE_NAME}}: {{TICKERS}}...")
raw_data = yf.download(TICKERS, start=START_DATE, auto_adjust=True, progress=False)
prices = raw_data["Close"].dropna(axis=1, how="all").ffill().dropna(how="all")
print(f"Pobrano {{len(prices)}} sesji dla {{len(prices.columns)}} instrumentów.")
prices.tail()
"""

    code_signal = (
        "# 3. Definicja sygnału strategii (możesz modyfikować wzór poniżej)\n"
        + build_signal_code_for_colab(archetype)
    )

    code_backtest = """# 4. Wektorowy Backtest (z przesunięciem shift(1) przeciwko look-ahead bias i kosztami)
rets = prices.pct_change().fillna(0.0)
raw_weights = generate_signals(prices)

# Rebalansowanie zgodnie z wybranym interwałem
freq_low = REBALANCE_FREQ.lower()
if "month" in freq_low:
    mask = raw_weights.index.to_series().dt.to_period("M").ne(raw_weights.index.to_series().dt.to_period("M").shift(1))
    weights = raw_weights.where(mask, np.nan).ffill().fillna(0.0)
elif "week" in freq_low:
    mask = raw_weights.index.to_series().dt.to_period("W").ne(raw_weights.index.to_series().dt.to_period("W").shift(1))
    weights = raw_weights.where(mask, np.nan).ffill().fillna(0.0)
else:
    weights = raw_weights.fillna(0.0)

# Bezwzględny brak look-ahead bias: wagi z końca dnia t-1 zarabiają w dniu t
exec_weights = weights.shift(1).fillna(0.0)
turnover = exec_weights.diff().abs().sum(axis=1).fillna(0.0)
cost_rate = COST_BPS / 10000.0

strat_ret = (exec_weights * rets).sum(axis=1) - turnover * cost_rate
bench_ret = rets.mean(axis=1)

# Odcięcie pierwszych 252 sesji na rozgrzewkę wskaźników
valid_idx = prices.index[252:]
strat_ret = strat_ret.loc[valid_idx]
bench_ret = bench_ret.loc[valid_idx]
turnover = turnover.loc[valid_idx]

def calc_metrics(r, turn=None):
    eq = (1.0 + r).cumprod()
    yrs = max(len(r) / 252.0, 0.1)
    cagr = (eq.iloc[-1] ** (1.0 / yrs) - 1.0) * 100
    vol = r.std() * np.sqrt(252) * 100
    sharpe = (r.mean() * 252) / (r.std() * np.sqrt(252)) if r.std() > 0 else 0.0
    dd = (eq / eq.cummax() - 1.0) * 100
    mdd = dd.min()
    ann_turn = (turn.mean() * 252 * 100) if turn is not None else 0.0
    return {"CAGR (%)": round(cagr, 2), "Vol (%)": round(vol, 2), "Sharpe": round(sharpe, 2), "Max DD (%)": round(mdd, 2), "Roczna rotacja (%)": round(ann_turn, 1)}

summary_df = pd.DataFrame([
    calc_metrics(strat_ret, turnover),
    calc_metrics(bench_ret),
], index=[f"Strategia ({PAPER_ID})", f"Benchmark Równy ({UNIVERSE_NAME})"])

print("=== WYNIKI BACKTESTU OUT-OF-SAMPLE (Z KOSZTAMI) ===")
display(summary_df)

# Wykres Krzywej Kapitału i Obsunięcia (Drawdown)
eq_s = (1.0 + strat_ret).cumprod()
eq_b = (1.0 + bench_ret).cumprod()
dd_s = (eq_s / eq_s.cummax() - 1.0) * 100

fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 7), gridspec_kw={"height_ratios": [3, 1]}, sharex=True)
ax1.plot(eq_s.index, eq_s.values, label=f"Strategia ({PAPER_ID})", color="#10b981", linewidth=2)
ax1.plot(eq_b.index, eq_b.values, label=f"Benchmark ({UNIVERSE_NAME})", color="#64748b", linestyle="--")
ax1.set_title(f"Krzywa Kapitału (Equity Curve) — {PAPER_ID}", fontweight="bold")
ax1.set_ylabel("Kapitał (1.0 = start)")
ax1.legend()
ax1.grid(True, alpha=0.3)

ax2.fill_between(dd_s.index, dd_s.values, 0, color="#ef4444", alpha=0.35)
ax2.set_ylabel("Drawdown (%)")
ax2.grid(True, alpha=0.3)
plt.tight_layout()
plt.show()
"""

    def make_cell(cell_type: str, source_str: str) -> dict[str, Any]:
        lines = [line + "\n" for line in source_str.splitlines()]
        if lines:
            lines[-1] = lines[-1].rstrip("\n")
        cell: dict[str, Any] = {
            "cell_type": cell_type,
            "metadata": {},
            "source": lines,
        }
        if cell_type == "code":
            cell["execution_count"] = None
            cell["outputs"] = []
        return cell

    notebook = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "colab": {
                "name": f"Backtest_{safe_filename(paper_id)}.ipynb",
                "provenance": [],
            },
            "kernelspec": {
                "display_name": "Python 3",
                "language": "python",
                "name": "python3",
            },
        },
        "cells": [
            make_cell("markdown", md_intro),
            make_cell("code", code_install),
            make_cell("code", code_config),
            make_cell("code", code_signal),
            make_cell("code", code_backtest),
        ],
    }

    ipynb_path = COLAB_DIR / f"Colab_{safe_filename(paper_id)}_{card.get('year') or 'nd'}.ipynb"
    ipynb_path.write_text(json.dumps(notebook, indent=2, ensure_ascii=False), encoding="utf-8")

    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE papers SET colab_ipynb_path = ?, updated_at = ? WHERE paper_id = ?",
        (str(ipynb_path), now, paper_id),
    )
    conn.commit()
    return ipynb_path


def run_and_record_backtest(conn: sqlite3.Connection, card: dict[str, Any], cost_bps: float = 10.0) -> dict[str, Any]:
    ipynb_path = generate_colab_notebook(conn, card)
    res = backtest_engine.run_vectorized_backtest(card, cost_bps=cost_bps, save_plot=True)

    now = datetime.now(timezone.utc).isoformat()
    st = res["strategy"]
    bm = res["benchmark"]
    rep_sharpe = (card.get("reported_metrics") or {}).get("sharpe", "-")

    conn.execute(
        """
        INSERT OR REPLACE INTO backtest_results (
            paper_id, title, archetype, universe_name, rebalance_freq, period,
            bt_sharpe, bt_cagr, bt_vol, bt_sortino, bt_mdd, bt_calmar, bt_turnover,
            bench_sharpe, bench_cagr, bench_mdd, reported_sharpe, ipynb_path, plot_path, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            card["paper_id"],
            card["title"],
            res["archetype"],
            res["universe_name"],
            res["rebalance_freq"],
            res["period"],
            st["sharpe"],
            st["cagr"],
            st["vol"],
            st["sortino"],
            st["mdd"],
            st["calmar"],
            st["turnover"],
            bm["sharpe"],
            bm["cagr"],
            bm["mdd"],
            rep_sharpe,
            str(ipynb_path),
            res["plot_path"],
            now,
        ),
    )
    conn.execute(
        "UPDATE papers SET status = 'backtested', colab_ipynb_path = ?, updated_at = ? WHERE paper_id = ?",
        (str(ipynb_path), now, card["paper_id"]),
    )
    conn.commit()
    res["ipynb_path"] = str(ipynb_path)
    return res


def show_backtest_results(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT * FROM backtest_results ORDER BY bt_sharpe DESC, bt_cagr DESC"
    ).fetchall()
    if not rows:
        console.print("[yellow]Brak wykonanych backtestów w bazie. Użyj: .\\colab.bat test-top -n 5[/yellow]")
        return

    t = Table(
        title=f"Wyniki przetestowanych strategii (Out-of-Sample 2016–2026 z kosztami 10 bps)",
        header_style="bold green",
        show_lines=True,
    )
    t.add_column("#", justify="right", style="dim")
    t.add_column("ID", style="bold cyan", no_wrap=True)
    t.add_column("Archetyp / Rynek", style="yellow")
    t.add_column("Sharpe (Test)", justify="right", style="bold green")
    t.add_column("Sharpe (Benchmark)", justify="right")
    t.add_column("CAGR %", justify="right", style="bold")
    t.add_column("Max DD %", justify="right", style="red")
    t.add_column("Notatnik Google Colab (.ipynb)", style="magenta")
    t.add_column("Tytuł")

    for idx, r in enumerate(rows, start=1):
        diff_sh = r["bt_sharpe"] - r["bench_sharpe"]
        sh_style = f"[bold green]{r['bt_sharpe']:.2f}[/bold green] ({diff_sh:+.2f})" if diff_sh >= 0 else f"[yellow]{r['bt_sharpe']:.2f}[/yellow] ({diff_sh:+.2f})"
        t.add_row(
            str(idx),
            r["paper_id"],
            f"{r['archetype']}\n[{r['universe_name']}]",
            sh_style,
            f"{r['bench_sharpe']:.2f}",
            f"{r['bt_cagr']:.1f}%",
            f"{r['bt_mdd']:.1f}%",
            Path(r["ipynb_path"]).name if r["ipynb_path"] else "-",
            r["title"][:42] + ("..." if len(r["title"]) > 42 else ""),
        )

    console.print(t)
    console.print(
        f"[bold cyan]Notatniki Google Colab (.ipynb):[/bold cyan] {COLAB_DIR}\n"
        f"[bold cyan]Wykresy Krzywej Kapitału (.png):[/bold cyan] {backtest_engine.PLOTS_DIR}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Etap 3: Generator Google Colab (.ipynb) i Backtester.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("generate", help="Wygeneruj notatnik Google Colab (.ipynb) dla wybranej strategii")
    p_gen.add_argument("paper_id", help="ID strategii (np. ssrn:3041227)")

    p_gentop = sub.add_parser("generate-top", help="Wygeneruj notatniki Google Colab (.ipynb) dla Top N strategii z rankingu")
    p_gentop.add_argument("-n", "--limit", type=int, default=5)

    p_test = sub.add_parser("test", help="Uruchom backtest lokalnie + wygeneruj notatnik Colab (.ipynb) i wykres (.png)")
    p_test.add_argument("paper_id", help="ID strategii (np. ssrn:3041227)")
    p_test.add_argument("--cost-bps", type=float, default=10.0, help="Koszty transakcyjne w bps (domyślnie 10)")

    p_testtop = sub.add_parser("test-top", help="Przetestuj automatycznie Top N strategii z rankingu i stwórz dla nich pliki .ipynb")
    p_testtop.add_argument("-n", "--limit", type=int, default=5, help="Liczba najlepszych strategii z rankingu (domyślnie 5)")
    p_testtop.add_argument("--cost-bps", type=float, default=10.0)

    sub.add_parser("results", help="Pokaż tabelę porównawczą wszystkich przetestowanych strategii")
    sub.add_parser("open", help="Otwórz folder z plikami .ipynb oraz stronę Google Colab w przeglądarce")

    args = parser.parse_args()
    conn = init_colab_db()

    if args.cmd == "open":
        import os
        import webbrowser
        COLAB_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(COLAB_DIR))
        webbrowser.open("https://colab.research.google.com/")
        console.print(
            Panel.fit(
                f"1. Otworzyłem na ekranie folder: [bold green]{COLAB_DIR}[/bold green]\n"
                "2. Otworzyłem w przeglądarce stronę: [bold cyan]https://colab.research.google.com/[/bold cyan]\n"
                "3. W oknie Google Colab kliknij zakładkę [bold yellow]'Prześlij' (Upload)[/bold yellow] i przeciągnij tam wybrany plik [bold].ipynb[/bold] z otwartego folderu!",
                title="Jak wrzucić strategię do Google Colab",
            )
        )
        return

    if args.cmd == "generate":
        card = load_card_json(conn, args.paper_id)
        if not card:
            console.print(f"[red]Nie znaleziono Karty Strategii dla {args.paper_id}[/red]")
            return
        ipynb = generate_colab_notebook(conn, card)
        console.print(f"[green]✔ Wygenerowano notatnik Google Colab:[/green] [bold]{ipynb}[/bold]")

    elif args.cmd == "generate-top":
        rows = conn.execute(
            "SELECT paper_id FROM strategy_cards ORDER BY rank_score DESC, colab_score DESC LIMIT ?",
            (args.limit,),
        ).fetchall()
        for r in rows:
            card = load_card_json(conn, r["paper_id"])
            if card:
                ipynb = generate_colab_notebook(conn, card)
                console.print(f"  [green]✔[/green] [bold]{r['paper_id']}[/bold] -> {ipynb.name}")

    elif args.cmd == "test":
        card = load_card_json(conn, args.paper_id)
        if not card:
            console.print(f"[red]Nie znaleziono Karty Strategii dla {args.paper_id}[/red]")
            return
        console.print(Panel.fit(f"Testowanie strategii [bold cyan]{card['paper_id']}[/bold cyan]: {card['title']}", title="Backtest + Generator Colab"))
        res = run_and_record_backtest(conn, card, cost_bps=args.cost_bps)
        console.print(
            f"[green]✔ Gotowe![/green] Sharpe Strategii: [bold green]{res['strategy']['sharpe']:.2f}[/bold green] "
            f"(Benchmark: {res['benchmark']['sharpe']:.2f}) | CAGR: [bold]{res['strategy']['cagr']:.1f}%[/bold] | "
            f"MaxDD: [red]{res['strategy']['mdd']:.1f}%[/red]\n"
            f"  📓 Notatnik Colab: [bold]{res['ipynb_path']}[/bold]\n"
            f"  📈 Wykres PNG:     [bold]{res['plot_path']}[/bold]"
        )

    elif args.cmd == "test-top":
        rows = conn.execute(
            "SELECT paper_id FROM strategy_cards WHERE colab_score >= 4 ORDER BY rank_score DESC, colab_score DESC LIMIT ?",
            (args.limit,),
        ).fetchall()
        console.print(
            Panel.fit(
                f"Automatyczny Backtest + Generowanie Notatników Google Colab dla [bold green]Top {len(rows)}[/bold green] strategii z rankingu",
                title="Etap 3: Testowanie w Google Colab & Lokalny Backtest",
            )
        )
        for r in rows:
            card = load_card_json(conn, r["paper_id"])
            if not card:
                continue
            res = run_and_record_backtest(conn, card, cost_bps=args.cost_bps)
            console.print(
                f"  [green]✔[/green] [bold]{card['paper_id']}[/bold] ({res['archetype']}) -> "
                f"Sharpe: [bold green]{res['strategy']['sharpe']:.2f}[/bold green] vs Bench: {res['benchmark']['sharpe']:.2f} | "
                f"CAGR: {res['strategy']['cagr']:.1f}% | Plik: [magenta]{Path(res['ipynb_path']).name}[/magenta]"
            )
        show_backtest_results(conn)

    elif args.cmd == "results":
        show_backtest_results(conn)


if __name__ == "__main__":
    main()
