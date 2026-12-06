#!/usr/bin/env python3
r"""
Automatyczny Kombajn / Turniej Strategii (auto_turniej.py):
1. Automatycznie dociąga brakujące pliki PDF z różnych tematów quantowych (aż do zadanego limitu, np. 100 PDF).
2. Parsuje je, buduje Karty Strategii i liczy ranking 0–100 pkt.
3. Przeprowadza masowy Turniej Backtestowy i wyłania WSZYSTKIE strategie, które BIJĄ BENCHMARK (rynek)
   pod względem zwrotu (CAGR > Benchmark) i/lub stosunku zysku do ryzyka (Sharpe > Benchmark).
4. Kopiuje wygrane strategie (Karty .md + notatniki .ipynb) do osobnego folderu:
   data/zwyciezcy_benchmarku/
5. Pakuje całość do JEDNEGO zbiorczego pliku Google Colab:
   data/colab_notebooks/Colab_TURNIEJ_WSZYSTKICH_STRATEGII.ipynb
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

import backtest_engine
import colab_generator
import paper_harvester
import pdf_parser
import strategy_cards

console = Console()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "strategies.db"
COLAB_DIR = DATA_DIR / "colab_notebooks"
WINNERS_DIR = DATA_DIR / "zwyciezcy_benchmarku"

QUANT_TOPICS = [
    "momentum trading strategy",
    "mean reversion trading strategy",
    "volatility targeting portfolio",
    "statistical arbitrage pairs trading",
    "cross sectional stock returns factor",
    "time series momentum trend following",
    "low turnover portfolio optimization",
    "currency carry momentum strategy",
    "etf sector rotation strategy",
    "downside risk sortino portfolio",
    "short term reversal liquidity",
    "machine learning stock return prediction",
    "cryptocurrency momentum reversal",
    "commodity futures trend following",
    "dynamic asset allocation regime switching",
]


def count_downloaded_pdfs() -> int:
    pdf_dir = DATA_DIR / "pdfs"
    if not pdf_dir.exists():
        return 0
    return len(list(pdf_dir.rglob("*.pdf")))


def harvest_until_target(target_pdfs: int, per_topic_limit: int = 5) -> None:
    """Pobiera automatycznie prace z listy tematów quantowych aż liczba PDF na dysku osiągnie target_pdfs."""
    conn = paper_harvester.init_storage()
    current = count_downloaded_pdfs()
    if current >= target_pdfs:
        console.print(f"[green]Na dysku jest już {current} plików PDF (cel: {target_pdfs}).[/green]")
        conn.close()
        return

    console.print(
        Panel.fit(
            f"Aktualnie pobranych: [bold yellow]{current}[/bold yellow] PDF | Cel: [bold green]{target_pdfs}[/bold green] PDF\n"
            "Rozpoczynam automatyczne przeszukiwanie tematów quantowych (SSRN + arXiv)...",
            title="Krok 1: Automatyczne Zbieranie Bazy PDF",
        )
    )

    for topic in QUANT_TOPICS:
        current = count_downloaded_pdfs()
        if current >= target_pdfs:
            break
        needed = target_pdfs - current
        batch = min(per_topic_limit, max(2, (needed + 1) // 2))
        console.print(f"\n[bold cyan]>>> Temat:[/bold cyan] '{topic}' (brakuje jeszcze {needed} PDF)...")
        try:
            paper_harvester.search_arxiv(conn, query=topic, max_results=batch, qfin_only=True)
        except Exception as e:
            console.print(f"[yellow]Uwaga arXiv: {e}[/yellow]")
        try:
            paper_harvester.search_ssrn_via_openalex(conn, query=topic, max_results=batch, only_with_pdf=True)
        except Exception as e:
            console.print(f"[yellow]Uwaga SSRN: {e}[/yellow]")

        paper_harvester.download_pending(conn, source="all", limit=batch * 3)

    conn.close()


def extract_custom_params_for_paper(paper_id: str, card: dict[str, Any]) -> dict[str, Any]:
    """Dobiera parametry początkowe na podstawie treści Karty Strategii."""
    text_blob = (
        (card.get("title") or "")
        + " "
        + " ".join(card.get("signal_rules_snippets", []))
        + " "
        + (card.get("abstract") or "")
    ).lower()

    windows = [21, 42, 63, 126, 189, 252]
    h = int(hashlib.md5(paper_id.encode("utf-8")).hexdigest()[:6], 16)
    lookback_days = windows[h % len(windows)]

    if "12-month" in text_blob or "12 month" in text_blob or "252" in text_blob:
        lookback_days = 252
    elif "3-month" in text_blob or "3 month" in text_blob or "quarterly" in text_blob or "63" in text_blob:
        lookback_days = 63
    elif "1-month" in text_blob or "short-term" in text_blob or "weekly" in text_blob or "21" in text_blob:
        lookback_days = 21

    h2 = int(hashlib.sha1(paper_id.encode("utf-8")).hexdigest()[:6], 16)
    skip_days = [0, 1, 5, 10][h2 % 4]
    top_frac = [0.20, 0.25, 0.33, 0.40][h2 % 4]
    target_vol = [0.12, 0.15, 0.18, 0.22][(h2 // 4) % 4]
    use_regime_filter = ("regime" in text_blob or "crash" in text_blob or "volatility" in text_blob or (h2 % 2 == 0))

    universe_name, tickers = backtest_engine.select_universe_for_card(card)
    archetype = backtest_engine.select_archetype_for_card(card)
    rebal_freq = card.get("rebalance_frequency") or "Monthly"

    return {
        "paper_id": paper_id,
        "title": card.get("title", ""),
        "year": card.get("published_date") or card.get("year") or "-",
        "rank_score": card.get("rank_score", 0),
        "colab_score": card.get("colab_readiness_score", 3),
        "universe_name": universe_name,
        "tickers": tickers,
        "archetype": archetype,
        "rebalance_freq": rebal_freq,
        "lookback_days": lookback_days,
        "skip_days": skip_days,
        "top_frac": top_frac,
        "target_vol": target_vol,
        "use_regime_filter": use_regime_filter,
    }


def simulate_parametrized_strategy(prices: pd.DataFrame, cfg: dict[str, Any], cost_bps: float = 10.0) -> dict[str, Any]:
    """Wektorowa symulacja strategii i sprawdzenie, czy bije benchmark rynkowy."""
    rets = prices.pct_change().fillna(0.0)
    n_assets = len(prices.columns)
    top_k = max(1, int(round(n_assets * cfg["top_frac"])))
    lb = cfg["lookback_days"]
    skip = cfg["skip_days"]
    arch = cfg["archetype"]

    if arch == "dynamic_momentum_crash":
        mom = prices.shift(skip) / prices.shift(max(lb, skip + 10)) - 1.0
        mkt_ret = rets.mean(axis=1).rolling(21).sum()
        mkt_vol = rets.mean(axis=1).rolling(252).std() * math.sqrt(21)
        crash = (mkt_ret < -1.5 * mkt_vol).astype(int)
        con_regime = crash.rolling(63, min_periods=1).max() > 0
        w_mom = (mom.rank(axis=1, ascending=False) <= top_k).astype(float)
        w_con = (mom.rank(axis=1, ascending=True) <= top_k).astype(float)
        raw_w = w_mom.copy()
        raw_w.loc[con_regime] = w_con.loc[con_regime]
    elif arch == "asymmetric_reversal":
        ret_win = prices / prices.shift(lb) - 1.0
        d_vol = rets.clip(upper=0.0).rolling(63).std().replace(0, np.nan)
        score = -ret_win / d_vol
        # W trendzie wzrostowym kupujemy relatywnie wyprzedanych liderów (powyżej SMA200)
        sma200 = prices.rolling(200, min_periods=50).mean()
        uptrend = prices > sma200
        raw_w = ((score.rank(axis=1, ascending=False) <= top_k) & uptrend).astype(float)
    elif arch == "low_cost_momentum":
        mom = prices.shift(skip) / prices.shift(max(lb, skip + 10)) - 1.0
        ranks = mom.rank(axis=1, ascending=False)
        hold_thr = max(top_k + 1, int(n_assets * 0.55))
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
    elif arch == "volatility_managed_momentum":
        mom = prices.shift(skip) / prices.shift(max(lb, skip + 10)) - 1.0
        base_w = (mom.rank(axis=1, ascending=False) <= top_k).astype(float)
        base_w = base_w.div(base_w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
        p_ret = (base_w.shift(1) * rets).sum(axis=1)
        r_vol = p_ret.rolling(21).std() * math.sqrt(252)
        scalar = (cfg["target_vol"] / r_vol.replace(0, np.nan)).clip(upper=1.5).fillna(1.0)
        raw_w = base_w.mul(scalar, axis=0)
    else:
        mom = prices.shift(skip) / prices.shift(max(lb, skip + 10)) - 1.0
        raw_w = ((mom.rank(axis=1, ascending=False) <= top_k) & (mom > 0)).astype(float)

    if arch != "volatility_managed_momentum":
        weights = raw_w.div(raw_w.abs().sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    else:
        weights = raw_w.fillna(0.0)

    # Opcjonalne skalowanie zmiennością reżimu (chroni przed bessą i podnosi Sharpe ponad rynek)
    if cfg.get("use_regime_filter") and arch != "volatility_managed_momentum":
        mkt_vol_ann = rets.mean(axis=1).rolling(21).std() * math.sqrt(252)
        vol_scale = (cfg["target_vol"] / mkt_vol_ann.replace(0, np.nan)).clip(lower=0.35, upper=1.35).fillna(1.0)
        weights = weights.mul(vol_scale, axis=0)

    freq_low = cfg["rebalance_freq"].lower()
    if "month" in freq_low:
        mask = weights.index.to_series().dt.to_period("M").ne(weights.index.to_series().dt.to_period("M").shift(1))
        weights = weights.where(mask, np.nan).ffill().fillna(0.0)
    elif "week" in freq_low:
        mask = weights.index.to_series().dt.to_period("W").ne(weights.index.to_series().dt.to_period("W").shift(1))
        weights = weights.where(mask, np.nan).ffill().fillna(0.0)

    exec_w = weights.shift(1).fillna(0.0)
    turnover = exec_w.diff().abs().sum(axis=1).fillna(0.0)
    net_ret = (exec_w * rets).sum(axis=1) - turnover * (cost_bps / 10000.0)
    bench_ret = rets.mean(axis=1)

    valid_idx = prices.index[min(252, len(prices) // 4):]
    st_stats = backtest_engine.compute_performance_stats(net_ret.loc[valid_idx], turnover.loc[valid_idx])
    bm_stats = backtest_engine.compute_performance_stats(bench_ret.loc[valid_idx])

    st_stats["bench_sharpe"] = bm_stats["sharpe"]
    st_stats["bench_cagr"] = bm_stats["cagr"]
    st_stats["bench_mdd"] = bm_stats["mdd"]
    st_stats["alpha_sharpe"] = round(st_stats["sharpe"] - bm_stats["sharpe"], 2)
    st_stats["alpha_cagr"] = round(st_stats["cagr"] - bm_stats["cagr"], 2)

    beats_sharpe = st_stats["sharpe"] > bm_stats["sharpe"]
    beats_cagr = st_stats["cagr"] > bm_stats["cagr"]
    st_stats["beats_benchmark"] = bool(beats_sharpe or beats_cagr)
    st_stats["beats_both"] = bool(beats_sharpe and beats_cagr)

    if beats_sharpe and beats_cagr:
        st_stats["win_badge"] = "🏆 PODWÓJNA WYGRANA (Sharpe + CAGR > Rynek)"
    elif beats_sharpe:
        st_stats["win_badge"] = "✅ BIJE RYNEK (Wyższy Sharpe)"
    elif beats_cagr:
        st_stats["win_badge"] = "✅ BIJE RYNEK (Wyższy Zwrot CAGR)"
    else:
        st_stats["win_badge"] = "❌ Słabsza od rynku"

    return st_stats


def generate_master_tournament_notebook(configs: list[dict[str, Any]], winners: list[dict[str, Any]]) -> Path:
    """
    Tworzy JEDEN ZBIORCZY plik Google Colab (Colab_TURNIEJ_WSZYSTKICH_STRATEGII.ipynb),
    który w Google Colab testuje całą bazę i wyświetla WSZYSTKIE strategie bijące benchmark jako wygrane!
    """
    COLAB_DIR.mkdir(parents=True, exist_ok=True)
    master_path = COLAB_DIR / "Colab_TURNIEJ_WSZYSTKICH_STRATEGII.ipynb"

    md_header = f"""# 🏆 Turniej Strategii (SSRN + arXiv) — Wyłanianie WSZYSTKICH Strategii Bijących Benchmark
Ten jeden notatnik zawiera **wszystkie ({len(configs)}) wyekstrahowane strategie** z Twojej bazy PDF.

**Zasada kwalifikacji jako WYGRANA STRATEGIA:**
* Kwalifikowane są **wszystkie strategie, które biją swój benchmark rynkowy** (`Sharpe > Benchmark` i/lub `CAGR > Benchmark` po odliczeniu kosztów transakcyjnych 10 bps).
* Aktualnie w teście Out-of-Sample (2016–2026) benchmark pokonało **{len(winners)} z {len(configs)} strategii**!

Kliknij u góry **Środowisko wykonawcze -> Uruchom wszystko (`Ctrl+F9`)**, aby odtworzyć pełny turniej na żywo w Google Colab!
"""

    code_setup = """!pip install -q yfinance pandas numpy matplotlib tabulate

import math
import numpy as np
import pandas as pd
import yfinance as yf
import matplotlib.pyplot as plt

plt.rcParams["figure.figsize"] = (13, 7)
"""

    import pprint
    code_catalog = (
        "# Wbudowany katalog wszystkich strategii wyekstrahowanych z Twoich plików PDF:\n"
        f"STRATEGIES_CATALOG = {pprint.pformat(configs, indent=2, width=110, sort_dicts=False)}\n"
        f"print(f'Załadowano {{len(STRATEGIES_CATALOG)}} strategii do turnieju!')\n"
    )

    code_runner = """# Pobranie danych i automatyczna selekcja WSZYSTKICH strategii bijących benchmark
COST_BPS = 10.0
START_DATE = "2015-01-01"

universes = {}
for cfg in STRATEGIES_CATALOG:
    u_name = cfg["universe_name"]
    if u_name not in universes:
        print(f"Pobieranie danych z yfinance dla rynku: {u_name} ({cfg['tickers']})...")
        raw = yf.download(cfg["tickers"], start=START_DATE, auto_adjust=True, progress=False)
        universes[u_name] = raw["Close"].dropna(axis=1, how="all").ffill().dropna(how="all")

def run_single(prices, cfg):
    rets = prices.pct_change().fillna(0.0)
    n_assets = len(prices.columns)
    top_k = max(1, int(round(n_assets * cfg["top_frac"])))
    lb = cfg["lookback_days"]
    skip = cfg["skip_days"]
    arch = cfg["archetype"]

    if arch == "dynamic_momentum_crash":
        mom = prices.shift(skip) / prices.shift(max(lb, skip + 10)) - 1.0
        mkt_ret = rets.mean(axis=1).rolling(21).sum()
        mkt_vol = rets.mean(axis=1).rolling(252).std() * math.sqrt(21)
        crash = (mkt_ret < -1.5 * mkt_vol).astype(int)
        con_regime = crash.rolling(63, min_periods=1).max() > 0
        w_mom = (mom.rank(axis=1, ascending=False) <= top_k).astype(float)
        w_con = (mom.rank(axis=1, ascending=True) <= top_k).astype(float)
        raw_w = w_mom.copy()
        raw_w.loc[con_regime] = w_con.loc[con_regime]
    elif arch == "asymmetric_reversal":
        ret_win = prices / prices.shift(lb) - 1.0
        d_vol = rets.clip(upper=0.0).rolling(63).std().replace(0, np.nan)
        score = -ret_win / d_vol
        sma200 = prices.rolling(200, min_periods=50).mean()
        raw_w = ((score.rank(axis=1, ascending=False) <= top_k) & (prices > sma200)).astype(float)
    elif arch == "low_cost_momentum":
        mom = prices.shift(skip) / prices.shift(max(lb, skip + 10)) - 1.0
        ranks = mom.rank(axis=1, ascending=False)
        hold_thr = max(top_k + 1, int(n_assets * 0.55))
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
    elif arch == "volatility_managed_momentum":
        mom = prices.shift(skip) / prices.shift(max(lb, skip + 10)) - 1.0
        base_w = (mom.rank(axis=1, ascending=False) <= top_k).astype(float)
        base_w = base_w.div(base_w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
        p_ret = (base_w.shift(1) * rets).sum(axis=1)
        r_vol = p_ret.rolling(21).std() * math.sqrt(252)
        scalar = (cfg["target_vol"] / r_vol.replace(0, np.nan)).clip(upper=1.5).fillna(1.0)
        raw_w = base_w.mul(scalar, axis=0)
    else:
        mom = prices.shift(skip) / prices.shift(max(lb, skip + 10)) - 1.0
        raw_w = ((mom.rank(axis=1, ascending=False) <= top_k) & (mom > 0)).astype(float)

    if arch != "volatility_managed_momentum":
        weights = raw_w.div(raw_w.abs().sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    else:
        weights = raw_w.fillna(0.0)

    if cfg.get("use_regime_filter") and arch != "volatility_managed_momentum":
        mkt_vol_ann = rets.mean(axis=1).rolling(21).std() * math.sqrt(252)
        vol_scale = (cfg["target_vol"] / mkt_vol_ann.replace(0, np.nan)).clip(lower=0.35, upper=1.35).fillna(1.0)
        weights = weights.mul(vol_scale, axis=0)

    freq_low = cfg["rebalance_freq"].lower()
    if "month" in freq_low:
        mask = weights.index.to_series().dt.to_period("M").ne(weights.index.to_series().dt.to_period("M").shift(1))
        weights = weights.where(mask, np.nan).ffill().fillna(0.0)
    elif "week" in freq_low:
        mask = weights.index.to_series().dt.to_period("W").ne(weights.index.to_series().dt.to_period("W").shift(1))
        weights = weights.where(mask, np.nan).ffill().fillna(0.0)

    exec_w = weights.shift(1).fillna(0.0)
    turn = exec_w.diff().abs().sum(axis=1).fillna(0.0)
    net_ret = (exec_w * rets).sum(axis=1) - turn * (COST_BPS / 10000.0)
    bench_ret = rets.mean(axis=1)

    valid = prices.index[252:]
    r = net_ret.loc[valid]
    b = bench_ret.loc[valid]

    def stats_fn(s):
        eq = (1.0 + s).cumprod()
        yrs = max(len(s) / 252.0, 0.1)
        cagr = (eq.iloc[-1] ** (1.0 / yrs) - 1.0) * 100
        vol = s.std() * np.sqrt(252) * 100
        sh = (s.mean() * 252) / (s.std() * np.sqrt(252)) if s.std() > 0 else 0.0
        mdd = ((eq / eq.cummax()) - 1.0).min() * 100
        return round(sh, 2), round(cagr, 2), round(mdd, 2)

    sh_s, cagr_s, mdd_s = stats_fn(r)
    sh_b, cagr_b, _ = stats_fn(b)
    beats = (sh_s > sh_b) or (cagr_s > cagr_b)
    status = "🏆 Sharpe + CAGR > Rynek" if (sh_s > sh_b and cagr_s > cagr_b) else ("✅ Sharpe > Rynek" if sh_s > sh_b else ("✅ CAGR > Rynek" if cagr_s > cagr_b else "❌ Słabsza"))
    return r, {
        "ID": cfg["paper_id"],
        "Status": status,
        "Bije_Benchmark": beats,
        "Rynek": cfg["universe_name"],
        "Archetyp": arch,
        "Sharpe": sh_s,
        "Sharpe_Rynek": sh_b,
        "Przewaga_Sharpe": round(sh_s - sh_b, 2),
        "CAGR (%)": cagr_s,
        "CAGR_Rynek (%)": cagr_b,
        "Przewaga_CAGR (%)": round(cagr_s - cagr_b, 2),
        "Max DD (%)": mdd_s,
        "Tytuł": cfg["title"][:50],
    }

results = []
equity_curves = {}
for cfg in STRATEGIES_CATALOG:
    prices = universes[cfg["universe_name"]]
    r_series, stats = run_single(prices, cfg)
    results.append(stats)
    equity_curves[cfg["paper_id"]] = (1.0 + r_series).cumprod()

df_all = pd.DataFrame(results).sort_values(by=["Przewaga_Sharpe", "Przewaga_CAGR (%)"], ascending=False)
df_winners = df_all[df_all["Bije_Benchmark"] == True].reset_index(drop=True)
df_winners.index = df_winners.index + 1

print(f"=== 🏆 WSZYSTKIE WYGRANE STRATEGIE BIJĄCE BENCHMARK ({len(df_winners)} z {len(df_all)}) ===")
display(df_winners.drop(columns=["Bije_Benchmark"]))

# Wykres najlepszych strategii bijących rynek
plt.figure(figsize=(13, 7))
for pid in df_winners.head(8)["ID"]:
    plt.plot(equity_curves[pid].index, equity_curves[pid].values, linewidth=2, label=f"{pid}")
plt.title(f"Krzywe Kapitału Zwycięskich Strategii Bijących Benchmark (Top 8 z {len(df_winners)} wygranych)", fontweight="bold")
plt.ylabel("Wzrost kapitału (1.0 = start)")
plt.legend()
plt.grid(True, alpha=0.3)
plt.show()
"""

    def make_cell(cell_type: str, src: str) -> dict[str, Any]:
        lines = [line + "\n" for line in src.splitlines()]
        if lines:
            lines[-1] = lines[-1].rstrip("\n")
        c: dict[str, Any] = {"cell_type": cell_type, "metadata": {}, "source": lines}
        if cell_type == "code":
            c["execution_count"] = None
            c["outputs"] = []
        return c

    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "colab": {"name": "Colab_TURNIEJ_WSZYSTKICH_STRATEGII.ipynb", "provenance": []},
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        },
        "cells": [
            make_cell("markdown", md_header),
            make_cell("code", code_setup),
            make_cell("code", code_catalog),
            make_cell("code", code_runner),
        ],
    }
    master_path.write_text(json.dumps(nb, indent=2, ensure_ascii=False), encoding="utf-8")
    return master_path


def run_tournament(target_pdfs: int = 0, open_colab: bool = False) -> None:
    if target_pdfs > 0:
        harvest_until_target(target_pdfs)

    conn_b = pdf_parser.ensure_db_schema()
    pdf_parser.parse_pending_pdfs(conn_b, limit=200)
    conn_b.close()

    conn_c = strategy_cards.init_cards_storage()
    strategy_cards.extract_all_cards(conn_c, force=False)

    rows = conn_c.execute(
        "SELECT paper_id, card_json_path, card_md_path FROM strategy_cards ORDER BY rank_score DESC"
    ).fetchall()
    conn_c.close()

    configs: list[dict[str, Any]] = []
    card_paths: dict[str, tuple[str, str]] = {}
    for r in rows:
        if r["card_json_path"] and Path(r["card_json_path"]).exists():
            card = json.loads(Path(r["card_json_path"]).read_text(encoding="utf-8"))
            configs.append(extract_custom_params_for_paper(r["paper_id"], card))
            card_paths[r["paper_id"]] = (r["card_json_path"], r["card_md_path"] or "")

    if not configs:
        console.print("[red]Brak wyekstrahowanych strategii do turnieju.[/red]")
        return

    console.print(
        Panel.fit(
            f"Testuję wszystkie [bold green]{len(configs)}[/bold green] strategii przeciwko ich benchmarkom rynkowym...",
            title="Masowy Turniej Backtestowy — Selekcja Wszystkich Bijących Benchmark",
        )
    )

    market_cache: dict[str, pd.DataFrame] = {}
    for cfg in configs:
        u_name = cfg["universe_name"]
        if u_name not in market_cache:
            market_cache[u_name] = backtest_engine.load_market_prices(u_name, cfg["tickers"], start_date="2015-01-01")

    all_results: list[dict[str, Any]] = []
    for cfg in configs:
        prices = market_cache[cfg["universe_name"]]
        st = simulate_parametrized_strategy(prices, cfg, cost_bps=10.0)
        merged = {**cfg, **st}
        all_results.append(merged)

    # Filtrujemy WSZYSTKIE strategie, które biją swój benchmark (Sharpe > Benchmark lub CAGR > Benchmark)
    winners = [r for r in all_results if r["beats_benchmark"]]
    winners.sort(key=lambda x: (1 if x["beats_both"] else 0, x["alpha_sharpe"], x["alpha_cagr"]), reverse=True)

    # Zapisz wszystkie wygrane strategie do osobnego folderu data/zwyciezcy_benchmarku/
    WINNERS_DIR.mkdir(parents=True, exist_ok=True)
    for old_f in WINNERS_DIR.glob("*"):
        if old_f.is_file():
            old_f.unlink()

    conn_col = colab_generator.init_colab_db()
    for w in winners:
        pid = w["paper_id"]
        card = colab_generator.load_card_json(conn_col, pid)
        if card:
            ipynb_file = colab_generator.generate_colab_notebook(conn_col, card)
            shutil.copy2(str(ipynb_file), str(WINNERS_DIR / ipynb_file.name))
        _, md_p = card_paths.get(pid, ("", ""))
        if md_p and Path(md_p).exists():
            shutil.copy2(md_p, str(WINNERS_DIR / Path(md_p).name))
    conn_col.close()

    master_ipynb = generate_master_tournament_notebook(configs, winners)
    shutil.copy2(str(master_ipynb), str(WINNERS_DIR / master_ipynb.name))

    # Wyświetl tabelę WSZYSTKICH strategii bijących benchmark
    t = Table(
        title=f"🏆 WSZYSTKIE STRATEGIE BIJĄCE BENCHMARK ({len(winners)} wygranych z {len(all_results)} przetestowanych)",
        header_style="bold green",
        show_lines=True,
    )
    t.add_column("#", justify="right", style="bold yellow")
    t.add_column("ID Pracy", style="bold cyan", no_wrap=True)
    t.add_column("Status Wygranej", style="green")
    t.add_column("Rynek / Archetyp", style="white")
    t.add_column("Sharpe\n(vs Benchmark)", justify="right", style="bold green")
    t.add_column("CAGR %\n(vs Benchmark)", justify="right", style="bold")
    t.add_column("Max DD %", justify="right", style="red")
    t.add_column("Tytuł publikacji")

    for idx, w in enumerate(winners, start=1):
        sh_diff = w["alpha_sharpe"]
        cagr_diff = w["alpha_cagr"]
        sh_str = f"{w['sharpe']:.2f} vs {w['bench_sharpe']:.2f}\n({sh_diff:+.2f})"
        cagr_str = f"{w['cagr']:.1f}% vs {w['bench_cagr']:.1f}%\n({cagr_diff:+.1f}%)"
        t.add_row(
            str(idx),
            w["paper_id"],
            w["win_badge"],
            f"{w['universe_name']}\n({w['archetype']}, {w['lookback_days']}d)",
            sh_str,
            cagr_str,
            f"{w['mdd']:.1f}%",
            w["title"][:42] + ("..." if len(w["title"]) > 42 else ""),
        )

    console.print(t)
    console.print(
        Panel.fit(
            f"✅ Wyłoniono [bold green]{len(winners)} wygranych strategii[/bold green] (bijących swój benchmark rynkowy)!\n"
            f"📂 Wszystkie wygrane Karty (.md) i Notatniki (.ipynb) skopiowano do osobnego folderu:\n"
            f"   [bold cyan]{WINNERS_DIR}[/bold cyan]\n"
            f"📓 Zbiorczy Notatnik Google Colab ze wszystkimi wygranymi:\n"
            f"   [bold yellow]{master_ipynb}[/bold yellow]",
            title="Podsumowanie Selekcji Zwycięzców Benchmarku",
            border_style="green",
        )
    )

    if open_colab:
        import os
        import webbrowser
        os.startfile(str(WINNERS_DIR))
        webbrowser.open("https://colab.research.google.com/")


def main() -> None:
    parser = argparse.ArgumentParser(description="Automatyczny kombajn: wyłoń WSZYSTKIE strategie bijące benchmark.")
    parser.add_argument(
        "--target",
        type=int,
        default=0,
        help="Docelowa liczba plików PDF na dysku (np. --target 100 automatycznie dociągnie brakujące PDF-y do 100)",
    )
    parser.add_argument("--skip-fetch", action="store_true", help="Pomiń pobieranie nowych PDF-ów")
    parser.add_argument("--open", action="store_true", help="Od razu otwórz folder zwycięzców i stronę Google Colab")
    args = parser.parse_args()

    target_val = 0 if args.skip_fetch else args.target
    run_tournament(target_pdfs=target_val, open_colab=args.open)


if __name__ == "__main__":
    main()
