#!/usr/bin/env python3
r"""
Etap C: Kumulacja jako ustrukturyzowane „Karty Strategii” (JSON + Markdown)
oraz wyszukiwarka pełnotekstowa i semantyczna (TF-IDF cosine + SQLite FTS5).
Aktualizuje status w strategies.db: parsed -> extracted.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

console = Console()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "strategies.db"
PARSED_MD_DIR = DATA_DIR / "parsed_md"
CARDS_JSON_DIR = DATA_DIR / "cards_json"
CARDS_MD_DIR = DATA_DIR / "cards_md"


def init_cards_storage() -> sqlite3.Connection:
    CARDS_JSON_DIR.mkdir(parents=True, exist_ok=True)
    CARDS_MD_DIR.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS strategy_cards (
            paper_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            source TEXT,
            year INTEGER,
            published_date TEXT,
            asset_universe TEXT,
            strategy_type TEXT,
            rebalance_frequency TEXT,
            sample_period TEXT,
            transaction_costs TEXT,
            reported_sharpe TEXT,
            reported_return TEXT,
            reported_mdd TEXT,
            signal_summary TEXT,
            bias_warnings TEXT,
            colab_score INTEGER,
            rank_score INTEGER DEFAULT 0,
            rank_notes TEXT,
            card_json_path TEXT,
            card_md_path TEXT,
            full_search_blob TEXT,
            updated_at TEXT
        )
        """
    )
    existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info(strategy_cards)").fetchall()}
    if "rank_score" not in existing_cols:
        conn.execute("ALTER TABLE strategy_cards ADD COLUMN rank_score INTEGER DEFAULT 0")
    if "rank_notes" not in existing_cols:
        conn.execute("ALTER TABLE strategy_cards ADD COLUMN rank_notes TEXT")
    conn.commit()
    return conn


def safe_filename(paper_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", paper_id)


def detect_asset_universe(text: str) -> list[str]:
    low = text.lower()
    mapping = [
        ("US / Global Equities (Akcje)", [r"\bequities\b", r"\bstock returns\b", r"\bcrsp\b", r"\bs&p 500\b", r"\bnasdaq\b", r"\bcross-section of stock"]),
        ("ETFs (Fundusze ETF)", [r"\betf\b", r"\betfs\b", r"\bexchange-traded fund"]),
        ("FX / Currencies (Waluty)", [r"\bcurrency\b", r"\bcurrencies\b", r"\bforeign exchange\b", r"\bfx\b", r"\bexchange rate"]),
        ("Crypto (Kryptowaluty)", [r"\bcrypto\b", r"\bbitcoin\b", r"\bethereum\b", r"\bblockchain\b", r"\bbinance\b"]),
        ("Futures / Commodities (Surowce i Futures)", [r"\bfutures\b", r"\bcommodit", r"\bcrude oil\b", r"\bgold\b"]),
        ("Options / Volatility (Opcje i Zmienność)", [r"\boptions\b", r"\bvix\b", r"\bimplied volatility\b", r"\bvariance swap"]),
        ("Fixed Income / Bonds (Obligacje)", [r"\btreasury\b", r"\bbonds\b", r"\byield curve\b", r"\bfixed income\b"]),
        ("Energy / Power Markets (Rynki Energii)", [r"\belectricity\b", r"\bbess\b", r"\benergy market\b", r"\bintraday electricity\b"]),
        ("Prediction / Auction Markets", [r"\bprediction market", r"\bpolymarket\b", r"\bauction\b"]),
    ]
    found: list[str] = []
    for label, patterns in mapping:
        score = sum(len(re.findall(p, low)) for p in patterns)
        if score >= 3:
            found.append((score, label))
    found.sort(reverse=True)
    return [label for _, label in found[:3]] or ["Multi-Asset / Equities"]


def detect_strategy_type(text: str) -> list[str]:
    low = text.lower()
    mapping = [
        ("Momentum / Trend Following", [r"\bmomentum\b", r"\btrend[- ]following\b", r"\bwinners minus losers\b", r"\bwml\b", r"\btsmom\b"]),
        ("Mean Reversion / Contrarian", [r"\bcontrarian\b", r"\bmean[- ]reversion\b", r"\breversal\b", r"\bshort-term reversal\b"]),
        ("Statistical Arbitrage / Pairs Trading", [r"\barbitrage\b", r"\bpairs trading\b", r"\bcointegration\b", r"\bstat[- ]arb\b"]),
        ("Machine Learning / Deep Learning / RL", [r"\bdeep learning\b", r"\breinforcement learning\b", r"\bneural network", r"\blstm\b", r"\btransformer\b", r"\bandom forest\b", r"\bxgboost\b"]),
        ("Factor Investing / Smart Beta", [r"\bfama[- ]french\b", r"\bfactor model\b", r"\bvalue and momentum\b", r"\bidiosyncratic\b", r"\bbook-to-market\b"]),
        ("Volatility / Risk Targeting", [r"\bvolatility targeting\b", r"\bvolatility scaling\b", r"\brisk parity\b", r"\bdownside risk\b", r"\bstop-loss\b"]),
        ("Optimal Execution / Market Microstructure", [r"\boptimal execution\b", r"\bprice impact\b", r"\border book\b", r"\bmarket making\b", r"\bclosing auction"]),
    ]
    found: list[tuple[int, str]] = []
    for label, patterns in mapping:
        score = sum(len(re.findall(p, low)) for p in patterns)
        if score >= 2:
            found.append((score, label))
    found.sort(reverse=True)
    return [label for _, label in found[:3]] or ["Quantitative Trading Strategy"]


def detect_rebalance_frequency(text: str) -> str:
    low = text.lower()
    counts = {
        "Intraday / High-Frequency": len(re.findall(r"\bintraday\b|\bhigh-frequency\b|\bminute-by-minute\b|\bmillisecond|\b15-minute\b|\bhourly\b", low)),
        "Daily (Dzienne)": len(re.findall(r"\bdaily returns\b|\bdaily rebalanc|\bdaily trading\b|\bday-ahead\b", low)),
        "Weekly (Tygodniowe)": len(re.findall(r"\bweekly returns\b|\bweekly rebalanc|\bweekly momentum\b|\bsame-weekday\b", low)),
        "Monthly (Miesięczne)": len(re.findall(r"\bmonthly returns\b|\bmonthly rebalanc|\beach month\b|\bholding period of \d+ month", low)),
    }
    best_freq, best_cnt = max(counts.items(), key=lambda x: x[1])
    return best_freq if best_cnt > 0 else "Daily / Monthly (Do weryfikacji w tekście)"


def detect_sample_period(text: str) -> str:
    # Szukamy wzorców typu "from 1926 to 2015", "sample period 2000-2022", "between 1990 and 2020"
    patterns = [
        r"(?:sample|period|data|from|between)\s+(?:covers\s+|is\s+|from\s+)?((?:January|February|March|April|May|June|July|August|September|October|November|December)?\s*(?:19\d{2}|20[0-2]\d)\s*(?:to|through|and|–|-|—)\s*(?:January|February|March|April|May|June|July|August|September|October|November|December)?\s*(?:19\d{2}|20[0-2]\d))",
        r"\b(19[6-9]\d|20[0-2]\d)\s*(?:–|-|to)\s*(19[7-9]\d|20[0-2]\d)\b",
    ]
    for pat in patterns:
        for m in re.finditer(pat, text, flags=re.IGNORECASE):
            span_txt = re.sub(r"\s+", " ", m.group(0)).strip()
            years = [int(y) for y in re.findall(r"\b(19\d{2}|20[0-2]\d)\b", span_txt)]
            if len(years) == 2 and 1920 <= years[0] < years[1] <= 2026 and (years[1] - years[0]) >= 2:
                return f"{years[0]}–{years[1]}"
    return "Nie wykryto jednoznacznie"


def detect_transaction_costs(text: str) -> str:
    matches: list[str] = []
    for m in re.finditer(
        r"([^.\n]{0,70}\b(?:transaction cost|trading cost|slippage|basis points|\bbps\b|commission|turnover)[^.\n]{0,90})",
        text,
        flags=re.IGNORECASE,
    ):
        snippet = re.sub(r"\s+", " ", m.group(1)).strip()
        if len(snippet) > 25 and snippet not in matches:
            matches.append(snippet)
        if len(matches) >= 2:
            break
    if matches:
        return " | ".join(matches)
    return "Brak wyraźnej wzmianki o kosztach transakcyjnych (UWAGA: ryzyko zawyżonych wyników!)"


def detect_reported_metrics(text: str) -> dict[str, str]:
    sharpe_vals: list[float] = []
    for m in re.finditer(r"sharpe\s+ratio[^0-9\n-]{0,35}(-?\d+\.\d{1,3})", text, flags=re.IGNORECASE):
        try:
            val = float(m.group(1))
            if 0.1 <= val <= 8.0:
                sharpe_vals.append(val)
        except ValueError:
            pass

    ret_vals: list[str] = []
    for m in re.finditer(
        r"(?:annual(?:ized)?\s+return|average\s+return|cagr|excess\s+return)[^0-9\n]{0,35}(\d{1,2}\.\d{1,2}\s*%)",
        text,
        flags=re.IGNORECASE,
    ):
        ret_vals.append(m.group(1).strip())

    mdd_vals: list[str] = []
    for m in re.finditer(
        r"(?:maximum\s+drawdown|max\s+drawdown)[^0-9\n]{0,35}(-?\d{1,2}\.\d{1,2}\s*%)",
        text,
        flags=re.IGNORECASE,
    ):
        mdd_vals.append(m.group(1).strip())

    return {
        "sharpe": f"max {max(sharpe_vals):.2f} (wzmianki: {', '.join(f'{v:.2f}' for v in sharpe_vals[:4])})" if sharpe_vals else "Brak w tekście (sprawdź tabele)",
        "return": ", ".join(dict.fromkeys(ret_vals[:4])) if ret_vals else "Brak w tekście (sprawdź tabele)",
        "mdd": ", ".join(dict.fromkeys(mdd_vals[:3])) if mdd_vals else "Brak w tekście (sprawdź tabele)",
    }


def extract_signal_and_methodology_snippets(text: str, abstract: str) -> list[str]:
    """Wyciąga najważniejsze akapity opisujące konstrukcję sygnału, portfela i reguł handlu."""
    paragraphs = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n", text)]
    scored: list[tuple[int, int, str]] = []

    keywords = [
        r"\bwe construct\b",
        r"\btrading strategy\b",
        r"\bsignal\b",
        r"\bportfolio\b",
        r"\blong\b.*\bshort\b",
        r"\bdecile\b|\bquintile\b",
        r"\bweight",
        r"\brebalanc",
        r"\bposition\b",
        r"\bthreshold\b",
        r"\bstop-loss\b",
        r"\blookback\b|\bformation period\b|\bholding period\b",
    ]

    for idx, p in enumerate(paragraphs):
        if len(p) < 120 or len(p) > 1200:
            continue
        if p.startswith("---") or "intentionally omitted" in p or "Start of picture text" in p:
            continue
        score = sum(2 for kw in keywords if re.search(kw, p, flags=re.IGNORECASE))
        if "=" in p or "∑" in p or "t-1" in p.lower() or "r_{" in p.lower():
            score += 2
        if score >= 4:
            scored.append((score, -idx, p))

    scored.sort(reverse=True)
    selected = [p for _, _, p in scored[:5]]
    if not selected and abstract:
        selected = [abstract]
    return selected


def compute_bias_warnings(sample_period: str, tx_costs: str, text: str) -> list[str]:
    warnings: list[str] = []
    if "Brak wyraźnej wzmianki" in tx_costs:
        warnings.append("Brak jawnego modelu kosztów transakcyjnych/slippage w tekście.")
    m_end = re.search(r"–(19\d{2}|20[0-2]\d)$", sample_period)
    if m_end and int(m_end.group(1)) <= 2015:
        warnings.append(f"Próba badawcza kończy się w {m_end.group(1)} r. — konieczny test out-of-sample na latach 2016–2026.")
    if not re.search(r"out-of-sample|walk-forward|cross-validation", text, flags=re.IGNORECASE):
        warnings.append("Brak wyraźnej sekcji Out-of-Sample / Walk-Forward — ryzyko overfittingu in-sample.")
    if not warnings:
        warnings.append("Uwzględniono koszty transakcyjne oraz walidację out-of-sample.")
    return warnings


def compute_colab_score(universe: list[str], freq: str, stype: list[str]) -> tuple[int, str]:
    uni_str = " ".join(universe).lower()
    st_str = " ".join(stype).lower()
    if "intraday" in freq.lower() or "execution" in st_str or "energy" in uni_str or "auction" in uni_str:
        return 2, "2/5 (Wymaga specjalistycznych danych intraday / orderbook / aukcyjnych)"
    if "options" in uni_str:
        return 3, "3/5 (Wymaga historycznych łańcuchów opcji / powierzchni zmienności)"
    if "machine learning" in st_str:
        return 4, "4/5 (Gotowe pod GPU w Google Colab; wymaga treningu modelu na danych cenowych)"
    return 5, "5/5 (Idealne pod Google Colab — wystarczą dzienne/miesięczne dane OHLCV z yfinance / ccxt)"


def compute_strategy_rank_score(
    colab_score: int,
    metrics: dict[str, str],
    tx_costs: str,
    warnings: list[str],
    snippets: list[str],
    citations: int,
    year: int | None,
) -> tuple[int, str]:
    """
    Oblicza automatyczny Ranking Strategii (0–100 pkt) całkowicie lokalnie (bez LLM):
    - Wykonalność w Google Colab (do 35 pkt)
    - Konkretność wyciągniętych reguł sygnału (do 25 pkt)
    - Wiarygodność (koszty transakcyjne, świeżość próby, out-of-sample) (do 20 pkt)
    - Deklarowane wyniki (Sharpe / CAGR) i cytowania (do 20 pkt)
    """
    score = 0
    reasons: list[str] = []

    # 1. Colab readiness (max 35 pkt)
    colab_pts = colab_score * 7
    score += colab_pts
    if colab_score >= 4:
        reasons.append(f"Colab {colab_score}/5 (+{colab_pts})")

    # 2. Jasność reguł sygnału (max 25 pkt)
    rule_pts = min(len(snippets) * 5, 25)
    score += rule_pts
    if rule_pts >= 15:
        reasons.append(f"Jasne reguły (+{rule_pts})")

    # 3. Wiarygodność / Koszty transakcyjne (max 20 pkt)
    cred_pts = 0
    if "Brak wyraźnej wzmianki" not in tx_costs:
        cred_pts += 10
        reasons.append("Uwzgl. koszty (+10)")
    if not any("Overfitting" in w or "Brak wyraźnej sekcji Out-of-Sample" in w for w in warnings):
        cred_pts += 5
    if not any("kończy się w" in w for w in warnings):
        cred_pts += 5
    score += cred_pts

    # 4. Wyniki (Sharpe / Return) + Cytowania / Świeżość (max 20 pkt)
    perf_pts = 0
    m_sh = re.search(r"max\s+(\d+\.\d+)", metrics.get("sharpe", ""))
    if m_sh:
        sh_val = float(m_sh.group(1))
        perf_pts += min(int(sh_val * 5), 10)
        reasons.append(f"Sharpe {sh_val:.2f}")
    elif metrics.get("return") and "Brak" not in metrics.get("return", ""):
        perf_pts += 6
        reasons.append(f"Zwrot: {metrics['return'][:14]}")

    if citations >= 50:
        perf_pts += 10
    elif citations >= 10:
        perf_pts += 7
    elif (year or 0) >= 2025:
        perf_pts += 6  # premia za najnowszą pracę 2025-2026
    score += min(perf_pts, 20)

    return min(score, 100), ", ".join(reasons[:3])


def optional_llm_enrichment(title: str, abstract: str, snippets: list[str]) -> str | None:
    """Jeśli w środowisku ustawiono GEMINI_API_KEY, generuje zwięzły opis reguł przez Gemini API."""
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return None
    prompt = (
        f"Przeanalizuj poniższą pracę quantową i wypisz po polsku w 5 krótkich punktach:\n"
        f"1. Dokładny wzór/regułę sygnału wejścia\n"
        f"2. Regułę wyjścia / rebalansowania\n"
        f"3. Uniwersum danych potrzebnych w Google Colab\n\n"
        f"Tytuł: {title}\nAbstrakt: {abstract}\nFragmenty metodologii:\n" + "\n---\n".join(snippets[:4])
    )
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
        resp = requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=20,
        )
        if resp.status_code == 200:
            candidates = resp.json().get("candidates", [])
            if candidates:
                return candidates[0]["content"]["parts"][0]["text"]
    except Exception:
        pass
    return None


def build_strategy_card(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    paper_id = row["paper_id"]
    md_path = Path(row["parsed_md_path"])
    raw_md = md_path.read_text(encoding="utf-8", errors="ignore")

    # Odrzucamy frontmatter YAML przy analizie treści
    body_md = re.sub(r"^---\n.*?\n---\n", "", raw_md, flags=re.DOTALL)
    full_text = f"{row['title']}\n{row['abstract'] or ''}\n{body_md}"

    universe = detect_asset_universe(full_text)
    stype = detect_strategy_type(full_text)
    freq = detect_rebalance_frequency(full_text)
    sample_period = detect_sample_period(full_text)
    tx_costs = detect_transaction_costs(full_text)
    metrics = detect_reported_metrics(full_text)
    snippets = extract_signal_and_methodology_snippets(body_md, row["abstract"] or "")
    warnings = compute_bias_warnings(sample_period, tx_costs, full_text)
    colab_score, colab_desc = compute_colab_score(universe, freq, stype)
    rank_score, rank_notes = compute_strategy_rank_score(
        colab_score=colab_score,
        metrics=metrics,
        tx_costs=tx_costs,
        warnings=warnings,
        snippets=snippets,
        citations=row["citations"] or 0,
        year=row["year"],
    )
    llm_summary = optional_llm_enrichment(row["title"], row["abstract"] or "", snippets)

    card_data = {
        "paper_id": paper_id,
        "title": row["title"],
        "source": row["source"],
        "year": row["year"],
        "published_date": row["published_date"] or str(row["year"] or ""),
        "citations": row["citations"] or 0,
        "doi": row["doi"],
        "landing_url": row["landing_url"],
        "pdf_path": row["pdf_path"],
        "asset_universe": universe,
        "strategy_type": stype,
        "rebalance_frequency": freq,
        "sample_period": sample_period,
        "transaction_costs": tx_costs,
        "reported_metrics": metrics,
        "signal_rules_snippets": snippets,
        "llm_synthesized_rules": llm_summary,
        "bias_and_risk_warnings": warnings,
        "colab_readiness_score": colab_score,
        "colab_readiness_note": colab_desc,
        "rank_score": rank_score,
        "rank_notes": rank_notes,
        "abstract": row["abstract"] or "",
    }

    fname = safe_filename(paper_id)
    json_path = CARDS_JSON_DIR / f"{fname}.json"
    md_card_path = CARDS_MD_DIR / f"{fname}.md"

    json_path.write_text(json.dumps(card_data, indent=2, ensure_ascii=False), encoding="utf-8")

    snippets_md = "\n\n".join(f"> {s}" for s in snippets) if snippets else "> Brak wyodrębnionych fragmentów."
    warnings_md = "\n".join(f"- ⚠️ {w}" for w in warnings)
    llm_section = f"\n## Synteza reguł (LLM)\n{llm_summary}\n" if llm_summary else ""

    card_md = f"""# Karta Strategii: {row['title']}

| Pole | Wartość |
|---|---|
| **ID Pracy** | `{paper_id}` |
| **Ocena Rankingowa (0–100)** | **{rank_score}/100 pkt** ({rank_notes}) |
| **Źródło / Rok** | {row['source'].upper()} / {row['published_date'] or row['year'] or '-'} (Cytowania: {row['citations'] or 0}) |
| **Uniwersum aktywów** | {', '.join(universe)} |
| **Typ strategii** | {', '.join(stype)} |
| **Częstotliwość rebalansowania** | {freq} |
| **Okres próby badawczej** | {sample_period} |
| **Gotowość pod Google Colab** | **{colab_desc}** |
| **Plik PDF** | `{row['pdf_path']}` |

---

## 1. Deklarowane wyniki i założenia kosztowe
- **Sharpe Ratio:** {metrics['sharpe']}
- **Zwrot (CAGR / Annual Return):** {metrics['return']}
- **Max Drawdown:** {metrics['mdd']}
- **Koszty transakcyjne / obrót:** {tx_costs}

## 2. Kontrola ryzyka i potencjalnych błędów (Look-ahead / Overfitting)
{warnings_md}
{llm_section}
## 3. Reguły sygnału i konstrukcja portfela (wyciąg z pracy)
{snippets_md}

## 4. Abstrakt oryginalny
{row['abstract'] or 'Brak abstraktu w metadanych.'}
"""
    md_card_path.write_text(card_md, encoding="utf-8")

    now = datetime.now(timezone.utc).isoformat()
    search_blob = " ".join(
        [
            row["title"],
            " ".join(universe),
            " ".join(stype),
            freq,
            row["abstract"] or "",
            " ".join(snippets),
            tx_costs,
        ]
    )

    conn.execute(
        """
        INSERT OR REPLACE INTO strategy_cards (
            paper_id, title, source, year, published_date, asset_universe, strategy_type,
            rebalance_frequency, sample_period, transaction_costs, reported_sharpe,
            reported_return, reported_mdd, signal_summary, bias_warnings, colab_score,
            rank_score, rank_notes, card_json_path, card_md_path, full_search_blob, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            paper_id,
            row["title"],
            row["source"],
            row["year"],
            row["published_date"],
            ", ".join(universe),
            ", ".join(stype),
            freq,
            sample_period,
            tx_costs,
            metrics["sharpe"],
            metrics["return"],
            metrics["mdd"],
            "\n".join(snippets[:2]),
            "; ".join(warnings),
            colab_score,
            rank_score,
            rank_notes,
            str(json_path),
            str(md_card_path),
            search_blob,
            now,
        ),
    )

    new_status = row["status"] if row["status"] == "backtested" else "extracted"
    conn.execute(
        "UPDATE papers SET status=?, card_json_path=?, card_md_path=?, updated_at=? WHERE paper_id=?",
        (new_status, str(json_path), str(md_card_path), now, paper_id),
    )
    conn.commit()
    return card_data


def extract_all_cards(conn: sqlite3.Connection, force: bool = False) -> int:
    if force:
        rows = conn.execute("SELECT * FROM papers WHERE parsed_md_path IS NOT NULL").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM papers WHERE parsed_md_path IS NOT NULL AND (status = 'parsed' OR card_json_path IS NULL)"
        ).fetchall()

    if not rows:
        console.print("[green]Wszystkie sparsowane prace mają już wygenerowane Karty Strategii![/green]")
        return 0

    console.print(
        Panel.fit(
            f"Generowanie Kart Strategii dla [bold cyan]{len(rows)}[/bold cyan] prac -> [bold green]data/cards_md/[/bold green] & [bold green]data/cards_json/[/bold green]",
            title="Etap C: Ekstrakcja Kart Strategii",
        )
    )

    count = 0
    for r in rows:
        if not Path(r["parsed_md_path"]).exists():
            continue
        card = build_strategy_card(conn, r)
        count += 1
        console.print(
            f"  [green]✔[/green] [bold]{r['paper_id']}[/bold] | {', '.join(card['strategy_type'][:2])} | Colab: [bold cyan]{card['colab_readiness_score']}/5[/bold cyan]"
        )

    return count


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]{2,}", text.lower())


def search_cards(
    conn: sqlite3.Connection,
    query: str = "",
    min_colab: int = 1,
    universe_filter: str = "",
    limit: int = 20,
) -> None:
    """Wyszukiwarka i automatyczny ranking strategii (TF-IDF cosine + wielokryterialny scoring 0-100 pkt)."""
    rows = conn.execute(
        "SELECT * FROM strategy_cards WHERE colab_score >= ? ORDER BY rank_score DESC, colab_score DESC, year DESC",
        (min_colab,),
    ).fetchall()

    if universe_filter:
        uf_low = universe_filter.lower()
        rows = [r for r in rows if uf_low in (r["asset_universe"] or "").lower()]

    if not rows:
        console.print("[yellow]Brak Kart Strategii spełniających podane kryteria.[/yellow]")
        return

    if not query.strip():
        scored_rows = [(float(r["rank_score"] or 0), r) for r in rows]
        scored_rows.sort(key=lambda x: (x[0], x[1]["colab_score"], x[1]["year"] or 0), reverse=True)
        title_str = f"Automatyczny Ranking Strategii (Top {min(len(scored_rows), limit)} z {len(scored_rows)})"
    else:
        q_tokens = tokenize(query)
        docs_tokens = [tokenize(r["full_search_blob"] or "") for r in rows]
        n_docs = len(rows)

        df: Counter[str] = Counter()
        for dtoks in docs_tokens:
            for t in set(dtoks):
                df[t] += 1

        def tfidf_vec(tokens: list[str]) -> dict[str, float]:
            tf = Counter(tokens)
            vec: dict[str, float] = {}
            for term, cnt in tf.items():
                idf = math.log((n_docs + 1) / (df.get(term, 0) + 1)) + 1.0
                vec[term] = (1.0 + math.log(cnt)) * idf
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            return {k: v / norm for k, v in vec.items()}

        q_vec = tfidf_vec(q_tokens)
        scored_rows = []
        for r, dtoks in zip(rows, docs_tokens):
            d_vec = tfidf_vec(dtoks)
            sim = sum(q_val * d_vec.get(term, 0.0) for term, q_val in q_vec.items())
            if sim > 0.01:
                # Łączymy trafność tekstową z punktacją jakości strategii
                combined = sim * 100.0 + (r["rank_score"] or 0) * 0.35
                scored_rows.append((combined, r))

        scored_rows.sort(key=lambda x: x[0], reverse=True)
        title_str = f"Wyniki wyszukiwania i rankingu dla '{query}' ({min(len(scored_rows), limit)} z {len(scored_rows)})"

    if not scored_rows:
        console.print(f"[yellow]Nie znaleziono strategii pasujących do zapytania: '{query}'[/yellow]")
        return

    table = Table(title=title_str, header_style="bold cyan")
    table.add_column("#", justify="right", style="dim")
    table.add_column("Pkt", justify="right", style="bold green")
    table.add_column("Colab", justify="center", style="bold magenta")
    table.add_column("ID", style="bold", no_wrap=True)
    table.add_column("Rok", justify="center")
    table.add_column("Uniwersum", style="yellow")
    table.add_column("Typ Strategii", style="cyan")
    table.add_column("Dlaczego wysoko / Wyniki")
    table.add_column("Tytuł")

    for idx, (_, r) in enumerate(scored_rows[:limit], start=1):
        pts = r["rank_score"] or 0
        notes = r["rank_notes"] or r["reported_sharpe"] or "-"
        table.add_row(
            str(idx),
            f"{pts}/100",
            f"{r['colab_score']}/5",
            r["paper_id"],
            str(r["published_date"] or r["year"] or "-"),
            (r["asset_universe"] or "")[:24],
            (r["strategy_type"] or "")[:28],
            notes[:34],
            r["title"][:44] + ("..." if len(r["title"]) > 44 else ""),
        )

    console.print(table)


def show_single_card(conn: sqlite3.Connection, paper_id: str) -> None:
    row = conn.execute("SELECT * FROM strategy_cards WHERE paper_id = ?", (paper_id,)).fetchone()
    if not row:
        row = conn.execute(
            "SELECT * FROM strategy_cards WHERE paper_id LIKE ?",
            (f"%{paper_id}%",),
        ).fetchone()

    if not row or not row["card_md_path"] or not Path(row["card_md_path"]).exists():
        console.print(f"[red]Nie znaleziono Karty Strategii dla '{paper_id}'.[/red]")
        return

    md_text = Path(row["card_md_path"]).read_text(encoding="utf-8")
    console.print(Panel(Markdown(md_text), title=f"Karta Strategii: {row['paper_id']}", border_style="cyan"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Etap C: Karty Strategii, Wyszukiwarka i Automatyczny Ranking.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="Wygeneruj Karty Strategii (.md + .json) i oblicz ranking")
    p_build.add_argument("--force", action="store_true", help="Przebuduj wszystkie karty i oceny od nowa")

    p_rank = sub.add_parser("rank", help="Pokaż automatyczny ranking najlepszych strategii (0-100 pkt)")
    p_rank.add_argument("--min-colab", type=int, default=1, help="Minimalny wynik gotowości pod Google Colab (1-5)")
    p_rank.add_argument("--universe", default="", help="Filtr rynku (np. 'equities', 'crypto', 'currency', 'etf')")
    p_rank.add_argument("-n", "--limit", type=int, default=25)

    p_search = sub.add_parser("search", help="Wyszukaj strategie językiem naturalnym lub filtrami")
    p_search.add_argument("-q", "--query", default="", help="Zapytanie (np. 'momentum currency low cost')")
    p_search.add_argument("--min-colab", type=int, default=1, help="Minimalny wynik gotowości pod Google Colab (1-5)")
    p_search.add_argument("--universe", default="", help="Filtr rynku (np. 'equities', 'crypto', 'currency', 'etf')")
    p_search.add_argument("-n", "--limit", type=int, default=20)

    p_show = sub.add_parser("show", help="Wyświetl pełną Kartę Strategii dla podanego ID (np. ssrn:3041227)")
    p_show.add_argument("paper_id", help="ID pracy (np. ssrn:3041227 lub 3041227)")

    args = parser.parse_args()
    conn = init_cards_storage()

    if args.cmd == "build":
        extract_all_cards(conn, force=args.force)
        search_cards(conn, limit=25)
    elif args.cmd == "rank":
        search_cards(conn, query="", min_colab=args.min_colab, universe_filter=args.universe, limit=args.limit)
    elif args.cmd == "search":
        search_cards(conn, query=args.query, min_colab=args.min_colab, universe_filter=args.universe, limit=args.limit)
    elif args.cmd == "show":
        show_single_card(conn, args.paper_id)


if __name__ == "__main__":
    main()
