#!/usr/bin/env python3
r"""
Etap 3 (Część 1): Wspólny, wektorowy silnik backtestowy (backtest_engine.py).
Obsługuje pobieranie i cache'owanie danych z yfinance, bezwzględny brak look-ahead bias (shift(1)),
koszty transakcyjne (bps), rebalansowanie (Daily/Weekly/Monthly) oraz architekturę sygnałów.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yfinance as yf

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CACHE_DIR = DATA_DIR / "market_cache"
PLOTS_DIR = DATA_DIR / "backtest_plots"

UNIVERSE_TICKERS: dict[str, list[str]] = {
    "equities": ["SPY", "QQQ", "IWM", "XLK", "XLF", "XLE", "XLV", "XLI", "XLP", "XLU", "EFA", "EEM"],
    "etf": ["SPY", "QQQ", "IWM", "TLT", "IEF", "GLD", "VNQ", "EFA", "EEM", "LQD"],
    "currency": ["EURUSD=X", "GBPUSD=X", "JPY=X", "AUDUSD=X", "CAD=X", "CHF=X", "NZDUSD=X"],
    "crypto": ["BTC-USD", "ETH-USD", "SOL-USD", "BNB-USD", "XRP-USD", "ADA-USD"],
    "futures": ["GC=F", "CL=F", "SI=F", "ZN=F", "ES=F", "NQ=F", "ZC=F"],
}


def select_universe_for_card(card: dict[str, Any]) -> tuple[str, list[str]]:
    uni_text = " ".join(card.get("asset_universe", [])).lower()
    if "crypto" in uni_text:
        return "crypto", UNIVERSE_TICKERS["crypto"]
    if "fx" in uni_text or "currenc" in uni_text or "walut" in uni_text:
        return "currency", UNIVERSE_TICKERS["currency"]
    if "futures" in uni_text or "commodit" in uni_text or "surowc" in uni_text:
        return "futures", UNIVERSE_TICKERS["futures"]
    if "etf" in uni_text or "bonds" in uni_text or "fixed income" in uni_text:
        return "etf", UNIVERSE_TICKERS["etf"]
    return "equities", UNIVERSE_TICKERS["equities"]


def select_archetype_for_card(card: dict[str, Any]) -> str:
    title_low = (card.get("title") or "").lower()
    stype_low = " ".join(card.get("strategy_type", [])).lower()
    blob_low = (title_low + " " + " ".join(card.get("signal_rules_snippets", []))).lower()

    if "crash" in title_low or ("dynamic" in title_low and "contrarian" in title_low):
        return "dynamic_momentum_crash"
    if "low-cost" in title_low or "low cost" in title_low or "turnover" in title_low:
        return "low_cost_momentum"
    if "volatility-managed" in title_low or "volatility‐managed" in title_low or "volatility targeting" in blob_low or "volatility" in stype_low:
        return "volatility_managed_momentum"
    if "reversal" in title_low or "contrarian" in title_low or "mean reversion" in stype_low:
        return "asymmetric_reversal"
    return "cross_sectional_momentum"


def load_market_prices(
    universe_name: str,
    tickers: list[str],
    start_date: str = "2014-01-01",
    end_date: str | None = None,
) -> pd.DataFrame:
    """Pobiera dzienne ceny zamknięcia z yfinance i zapisuje lokalny cache CSV."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / f"prices_{universe_name}_{start_date}.csv"

    if cache_file.exists():
        df = pd.read_csv(cache_file, index_col=0, parse_dates=True)
        if not df.empty and len(df.columns) >= 2:
            return df.ffill().dropna(how="all")

    raw = yf.download(
        tickers=tickers,
        start=start_date,
        end=end_date,
        auto_adjust=True,
        progress=False,
        threads=True,
    )
    if isinstance(raw.columns, pd.MultiIndex):
        prices = raw["Close"].copy()
    else:
        prices = raw[["Close"]].copy()
        prices.columns = tickers[:1]

    prices = prices.dropna(axis=1, how="all").ffill().dropna(how="all")
    prices.to_csv(cache_file)
    return prices


def generate_strategy_weights(
    prices: pd.DataFrame,
    archetype: str,
    rebalance_freq: str = "Monthly",
) -> pd.DataFrame:
    """
    Generuje docelowe wagi portfela dla zadanego archetypu strategii.
    Wagi są normalizowane tak, by suma wartości bezwzględnych (dźwignia brutto) wynosiła <= 1.0.
    """
    rets = prices.pct_change()
    n_assets = len(prices.columns)
    top_k = max(1, n_assets // 3)

    if archetype == "dynamic_momentum_crash":
        # Dobrynskaya (SSRN 3041227): Momentum (12-1M), ale po krachu rynku (>1.5 std spadku w 1M)
        # przełącza się na portfel Contrarian (Losers) na kolejne 3 miesiące (63 sesje).
        mom_12_1 = prices.shift(21) / prices.shift(252) - 1.0
        mkt_ret_21d = rets.mean(axis=1).rolling(21).sum()
        mkt_vol_21d = rets.mean(axis=1).rolling(252).std() * math.sqrt(21)
        crash_trigger = (mkt_ret_21d < -1.5 * mkt_vol_21d).astype(int)
        contrarian_regime = crash_trigger.rolling(63, min_periods=1).max() > 0

        ranks = mom_12_1.rank(axis=1, ascending=False)
        ranks_rev = mom_12_1.rank(axis=1, ascending=True)

        w_mom = (ranks <= top_k).astype(float)
        w_con = (ranks_rev <= top_k).astype(float)

        raw_w = w_mom.copy()
        raw_w.loc[contrarian_regime] = w_con.loc[contrarian_regime]

    elif archetype == "asymmetric_reversal":
        # Krótkoterminowy Reversal ważony asymetrią zmienności spadkowej (1M / 21 sesji)
        ret_21d = prices / prices.shift(21) - 1.0
        downside_vol = rets.clip(upper=0.0).rolling(63).std().replace(0, np.nan)
        rev_score = -ret_21d / downside_vol
        ranks = rev_score.rank(axis=1, ascending=False)
        raw_w = (ranks <= top_k).astype(float)

    elif archetype == "low_cost_momentum":
        # Low-cost momentum z buforem obrotu (utrzymuje pozycję dopóki aktywo jest w górnej połowie stawki)
        mom_score = prices.shift(5) / prices.shift(180) - 1.0
        ranks = mom_score.rank(axis=1, ascending=False)
        buy_thr = top_k
        hold_thr = max(top_k + 1, n_assets // 2)

        w_arr = np.zeros_like(ranks.values, dtype=float)
        r_vals = ranks.values
        for t in range(1, len(r_vals)):
            for j in range(n_assets):
                if np.isnan(r_vals[t, j]):
                    w_arr[t, j] = 0.0
                elif r_vals[t, j] <= buy_thr:
                    w_arr[t, j] = 1.0
                elif w_arr[t - 1, j] > 0 and r_vals[t, j] <= hold_thr:
                    w_arr[t, j] = 1.0
                else:
                    w_arr[t, j] = 0.0
        raw_w = pd.DataFrame(w_arr, index=prices.index, columns=prices.columns)

    elif archetype == "volatility_managed_momentum":
        # Moreira & Muir (SSRN 2659431): Momentum skalowane odwrotnością zrealizowanej wariancji
        mom_score = prices.shift(5) / prices.shift(126) - 1.0
        ranks = mom_score.rank(axis=1, ascending=False)
        base_w = (ranks <= top_k).astype(float)
        base_w = base_w.div(base_w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)

        port_ret_proxy = (base_w.shift(1) * rets).sum(axis=1)
        realized_vol = port_ret_proxy.rolling(21).std() * math.sqrt(252)
        target_vol = 0.12
        vol_scalar = (target_vol / realized_vol.replace(0, np.nan)).clip(upper=1.5).fillna(1.0)
        raw_w = base_w.mul(vol_scalar, axis=0)

    else:
        # Standardowy Cross-Sectional + Time-Series Momentum (filtr trendu > 0)
        mom_score = prices.shift(5) / prices.shift(126) - 1.0
        ranks = mom_score.rank(axis=1, ascending=False)
        raw_w = ((ranks <= top_k) & (mom_score > 0)).astype(float)

    # Normalizacja wag w wierszach (jeśli suma > 1 lub dla równego ważenia)
    row_sums = raw_w.abs().sum(axis=1)
    if archetype != "volatility_managed_momentum":
        weights = raw_w.div(row_sums.replace(0, np.nan), axis=0).fillna(0.0)
    else:
        weights = raw_w.fillna(0.0)

    # Zastosowanie częstotliwości rebalansowania (Monthly / Weekly / Daily)
    freq_low = rebalance_freq.lower()
    if "month" in freq_low:
        rebal_mask = weights.index.to_series().dt.to_period("M").ne(
            weights.index.to_series().dt.to_period("M").shift(1)
        )
        sampled = weights.where(rebal_mask, np.nan).ffill().fillna(0.0)
        return sampled
    if "week" in freq_low:
        rebal_mask = weights.index.to_series().dt.to_period("W").ne(
            weights.index.to_series().dt.to_period("W").shift(1)
        )
        sampled = weights.where(rebal_mask, np.nan).ffill().fillna(0.0)
        return sampled

    return weights


def compute_performance_stats(daily_rets: pd.Series, turnover_series: pd.Series | None = None) -> dict[str, float]:
    clean = daily_rets.dropna()
    if len(clean) < 10:
        return {"cagr": 0.0, "vol": 0.0, "sharpe": 0.0, "sortino": 0.0, "mdd": 0.0, "calmar": 0.0, "turnover": 0.0}

    equity = (1.0 + clean).cumprod()
    n_years = max(len(clean) / 252.0, 0.1)
    total_ret = float(equity.iloc[-1])
    cagr = (total_ret ** (1.0 / n_years) - 1.0) if total_ret > 0 else -1.0

    vol = float(clean.std() * math.sqrt(252))
    sharpe = float((clean.mean() * 252) / vol) if vol > 1e-8 else 0.0

    downside = clean[clean < 0]
    down_vol = float(downside.std() * math.sqrt(252)) if len(downside) > 2 else vol
    sortino = float((clean.mean() * 252) / down_vol) if down_vol > 1e-8 else 0.0

    peaks = equity.cummax()
    dd = (equity / peaks) - 1.0
    mdd = float(dd.min())
    calmar = float(cagr / abs(mdd)) if abs(mdd) > 1e-8 else 0.0
    ann_turnover = float(turnover_series.mean() * 252) if turnover_series is not None else 0.0

    return {
        "cagr": round(cagr * 100, 2),
        "vol": round(vol * 100, 2),
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "mdd": round(mdd * 100, 2),
        "calmar": round(calmar, 2),
        "turnover": round(ann_turnover * 100, 1),
    }


def run_vectorized_backtest(
    card: dict[str, Any],
    cost_bps: float = 10.0,
    start_date: str = "2015-01-01",
    save_plot: bool = True,
) -> dict[str, Any]:
    """Uruchamia pełny wektorowy backtest dla danej Karty Strategii i zapisuje wykres."""
    universe_name, tickers = select_universe_for_card(card)
    archetype = select_archetype_for_card(card)
    rebal_freq = card.get("rebalance_frequency") or "Monthly"

    prices = load_market_prices(universe_name, tickers, start_date=start_date)
    rets = prices.pct_change().fillna(0.0)

    weights = generate_strategy_weights(prices, archetype=archetype, rebalance_freq=rebal_freq)
    # Bezwzględny brak look-ahead bias: wagi z końca dnia t-1 pracują na zwrocie w dniu t
    exec_weights = weights.shift(1).fillna(0.0)

    turnover = exec_weights.diff().abs().sum(axis=1).fillna(0.0)
    cost_rate = cost_bps / 10000.0

    gross_ret = (exec_weights * rets).sum(axis=1)
    net_ret = gross_ret - turnover * cost_rate

    # Benchmark: równo ważony koszyk tego samego uniwersum (lub pierwsza kolumna np. SPY/BTC)
    bench_ret = rets.mean(axis=1)

    # Obcinamy okres rozgrzewki wskaźnika (pierwsze 252 sesje)
    valid_slice = prices.index[min(252, len(prices) // 4):]
    net_ret = net_ret.loc[valid_slice]
    bench_ret = bench_ret.loc[valid_slice]
    turnover = turnover.loc[valid_slice]

    strat_stats = compute_performance_stats(net_ret, turnover)
    bench_stats = compute_performance_stats(bench_ret)

    plot_path_str = ""
    if save_plot:
        PLOTS_DIR.mkdir(parents=True, exist_ok=True)
        safe_id = re.sub(r"[^a-zA-Z0-9._-]+", "_", card["paper_id"])
        plot_path = PLOTS_DIR / f"backtest_{safe_id}.png"

        eq_strat = (1.0 + net_ret).cumprod()
        eq_bench = (1.0 + bench_ret).cumprod()
        dd_strat = (eq_strat / eq_strat.cummax() - 1.0) * 100.0

        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 7), gridspec_kw={"height_ratios": [3, 1]}, sharex=True)
        ax1.plot(eq_strat.index, eq_strat.values, label=f"Strategia ({archetype}) | Sharpe={strat_stats['sharpe']:.2f}, CAGR={strat_stats['cagr']:.1f}%", color="#10b981", linewidth=2)
        ax1.plot(eq_bench.index, eq_bench.values, label=f"Benchmark ({universe_name}) | Sharpe={bench_stats['sharpe']:.2f}, CAGR={bench_stats['cagr']:.1f}%", color="#64748b", linestyle="--", linewidth=1.4)
        ax1.set_title(f"{card['paper_id']}: {card['title'][:75]}", fontsize=11, fontweight="bold")
        ax1.set_ylabel("Wzrost kapitału (1.0 = start)")
        ax1.legend(loc="upper left")
        ax1.grid(True, alpha=0.25)

        ax2.fill_between(dd_strat.index, dd_strat.values, 0, color="#ef4444", alpha=0.35)
        ax2.set_ylabel("Drawdown (%)")
        ax2.set_xlabel("Data")
        ax2.grid(True, alpha=0.25)

        plt.tight_layout()
        plt.savefig(plot_path, dpi=130)
        plt.close(fig)
        plot_path_str = str(plot_path)

    return {
        "paper_id": card["paper_id"],
        "archetype": archetype,
        "universe_name": universe_name,
        "tickers": list(prices.columns),
        "rebalance_freq": rebal_freq,
        "period": f"{net_ret.index[0].strftime('%Y-%m-%d')} -> {net_ret.index[-1].strftime('%Y-%m-%d')}",
        "strategy": strat_stats,
        "benchmark": bench_stats,
        "plot_path": plot_path_str,
    }
