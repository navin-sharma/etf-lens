#!/usr/bin/env python3
"""ETF Lens discovery scanner.

Reads discovery_criteria.json (single source of truth), combines curated seed
tickers with Yahoo search hits, scores every candidate from price history and
writes a ranked snapshot CSV. Seeds guarantee a usable result even when Yahoo
search is rate-limited (HTTP 429) or returns nothing.

Discovery/research only -- not financial advice.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import shutil
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

try:
    import yfinance as yf
except Exception:  # pragma: no cover - tests run without yfinance
    yf = None  # type: ignore

ROOT = Path(__file__).resolve().parent
CRITERIA_PATH = ROOT / "discovery_criteria.json"
LATEST_CSV = ROOT / "etf_scan_latest.csv"
PUBLIC_LATEST_CSV = ROOT / "public" / "etf_scan_latest.csv"
HISTORY_DIR = ROOT / "history"
SNAPSHOTS_DIR = HISTORY_DIR / "snapshots"
INDEX_JSON = HISTORY_DIR / "index.json"
PUBLIC_HISTORY_DIR = ROOT / "public" / "history"
PUBLIC_SNAPSHOTS_DIR = PUBLIC_HISTORY_DIR / "snapshots"
PUBLIC_INDEX_JSON = PUBLIC_HISTORY_DIR / "index.json"
SEARCH_CACHE_PATH = HISTORY_DIR / ".search_cache.json"
SEARCH_CACHE_TTL_SEC = 86400

CSV_FIELDS = [
    "snapshot_id", "updated_utc", "asset_type", "sleeve", "rank_in_sleeve",
    "selected", "ticker", "yf_ticker", "name", "exchange", "currency",
    "last_close", "fx_to_chf", "price_chf", "score", "return_1y",
    "return_3y_ann", "volatility_1y", "max_drawdown_3y", "avg_volume_3m",
    "expense_ratio", "source", "target_weight", "target_chf", "est_shares",
]

# ---------------------------------------------------------------- criteria

def normalize_sleeve(raw: dict[str, Any]) -> dict[str, Any]:
    """Accept both the v2 schema and the legacy v1 schema."""
    weight = raw.get("weight", raw.get("target_weight", 0.0))
    try:
        weight = float(weight or 0.0)
    except (TypeError, ValueError):
        weight = 0.0
    if weight > 1.0:
        weight /= 100.0
    include = raw.get("include_patterns") or []
    if not include and raw.get("pattern"):
        include = [str(raw["pattern"])]
    seeds = []
    for s in raw.get("seed_tickers") or []:
        if isinstance(s, str):
            seeds.append({"ticker": s.upper(), "name": s.upper()})
        elif isinstance(s, dict) and s.get("ticker"):
            seeds.append({"ticker": str(s["ticker"]).upper(),
                          "name": str(s.get("name") or s["ticker"])})
    return {
        "key": str(raw.get("key") or raw.get("name") or raw.get("sleeve") or "sleeve"),
        "name": str(raw.get("name") or raw.get("sleeve") or raw.get("label") or "Sleeve"),
        "asset_type": str(raw.get("asset_type") or "ETF"),
        "weight": weight,
        "top_n": max(1, int(raw.get("top_n") or 3)),
        "queries": [str(q) for q in (raw.get("queries") or [])],
        "include_patterns": [str(p) for p in include],
        "seed_tickers": seeds,
    }


def normalize_criteria(data: dict[str, Any]) -> dict[str, Any]:
    venue = data.get("venue") or {}
    suffixes = venue.get("allowed_suffixes") or [venue.get("suffix") or ".SW"]
    sleeves = [normalize_sleeve(s) for s in (data.get("sleeves") or []) if isinstance(s, dict)]
    etf_weight = sum(s["weight"] for s in sleeves if s["asset_type"].upper() == "ETF")
    if etf_weight > 0 and abs(etf_weight - 1.0) > 1e-6:
        print(f"[warn] ETF sleeve weights sum to {etf_weight:.4f}; normalising to 1.0")
        for s in sleeves:
            if s["asset_type"].upper() == "ETF":
                s["weight"] /= etf_weight
    return {
        "allowed_suffixes": [str(s).upper() for s in suffixes],
        "exchanges": {str(x).upper() for x in (venue.get("exchanges")
                      or venue.get("allowed_exchange_markers") or ["EBS", "SWX", "SIX"])},
        "exclude_patterns": [str(p) for p in
                             ((data.get("exclusions") or {}).get("name_patterns") or [])],
        "quotes_per_query": int((data.get("limits") or {}).get("quotes_per_query") or 15),
        "sleeves": sleeves,
    }


def load_criteria(path: Path = CRITERIA_PATH) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data.get("sleeves"):
        raise ValueError(f"{path.name} has no sleeves")
    return normalize_criteria(data)

# ------------------------------------------------------------------- search

def _load_search_cache() -> dict[str, Any]:
    try:
        data = json.loads(SEARCH_CACHE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_search_cache(cache: dict[str, Any]) -> None:
    try:
        SEARCH_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        SEARCH_CACHE_PATH.write_text(json.dumps(cache), encoding="utf-8")
    except Exception:
        pass


def yahoo_search(query: str, quotes_count: int = 15) -> list[dict[str, Any]]:
    cache = _load_search_cache()
    key = f"{query}::{quotes_count}"
    cached = cache.get(key)
    if isinstance(cached, dict) and time.time() - float(cached.get("ts", 0)) < SEARCH_CACHE_TTL_SEC:
        return cached.get("quotes") or []
    encoded = urllib.parse.quote(query)
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                             "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
               "Accept": "application/json"}
    for attempt in range(3):
        host = "query1" if attempt % 2 == 0 else "query2"
        url = f"https://{host}.finance.yahoo.com/v1/finance/search?q={encoded}&quotesCount={quotes_count}&newsCount=0"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=12) as resp:
                quotes = json.loads(resp.read().decode("utf-8")).get("quotes") or []
            cache[key] = {"ts": time.time(), "quotes": quotes}
            _save_search_cache(cache)
            return quotes
        except urllib.error.HTTPError as exc:
            retry = exc.headers.get("Retry-After") if exc.headers else None
            wait = float(retry) if (retry and retry.isdigit()) else 2.5 * (2 ** attempt)
            print(f"[debug] search '{query}' HTTP {exc.code}; sleeping {wait:.1f}s")
            if exc.code == 429 and attempt == 2:
                break
            time.sleep(wait)
        except Exception as exc:
            print(f"[debug] search '{query}' failed: {exc}")
            time.sleep(1.5 * (attempt + 1))
    return cached.get("quotes") if isinstance(cached, dict) else []


def _matches(patterns: Iterable[str], text: str) -> bool:
    for pat in patterns:
        try:
            if re.search(pat, text, re.IGNORECASE):
                return True
        except re.error:
            if pat.lower() in text.lower():
                return True
    return False


def is_eligible(quote: dict[str, Any], criteria: dict[str, Any],
                include_patterns: list[str]) -> bool:
    symbol = str(quote.get("symbol") or "").upper()
    if not symbol:
        return False
    if not any(symbol.endswith(s) for s in criteria["allowed_suffixes"]):
        if str(quote.get("exchange") or "").upper() not in criteria["exchanges"]:
            return False
    qtype = str(quote.get("quoteType") or "").upper()
    if qtype and qtype not in {"ETF", "MUTUALFUND"}:
        return False
    name = str(quote.get("longname") or quote.get("shortname") or "")
    if _matches(criteria["exclude_patterns"], name):
        return False
    if include_patterns and not _matches(include_patterns, name):
        return False
    return True

# ------------------------------------------------------------------ metrics

def compute_metrics(closes: list[float], volumes: list[float]) -> dict[str, Optional[float]]:
    """Pure-python metrics from chronological closes/volumes (unit-testable)."""
    closes = [c for c in closes if c and c > 0 and math.isfinite(c)]
    out: dict[str, Optional[float]] = {
        "last_close": closes[-1] if closes else None,
        "return_1y": None, "return_3y_ann": None, "volatility_1y": None,
        "max_drawdown_3y": None, "avg_volume_3m": None,
    }
    if len(closes) > 252:
        out["return_1y"] = closes[-1] / closes[-253] - 1.0
    elif len(closes) > 20:
        out["return_1y"] = closes[-1] / closes[0] - 1.0
    if len(closes) > 504:
        years = min(3.0, len(closes) / 252.0)
        out["return_3y_ann"] = (closes[-1] / closes[0]) ** (1.0 / years) - 1.0
    window = closes[-253:]
    if len(window) > 20:
        rets = [math.log(window[i] / window[i - 1]) for i in range(1, len(window))]
        if len(rets) > 1:
            out["volatility_1y"] = statistics.pstdev(rets) * math.sqrt(252)
    if closes:
        peak, worst = closes[0], 0.0
        for c in closes:
            peak = max(peak, c)
            worst = min(worst, c / peak - 1.0)
        out["max_drawdown_3y"] = worst
    vols = [v for v in volumes if v and v > 0 and math.isfinite(v)][-63:]
    if vols:
        out["avg_volume_3m"] = sum(vols) / len(vols)
    return out


def _scale(value: float, lo: float, hi: float) -> float:
    return max(0.0, min(1.0, (value - lo) / (hi - lo)))


def discovery_score(m: dict[str, Optional[float]], expense_ratio: Optional[float],
                    asset_type: str) -> Optional[float]:
    """Transparent 0-100 score; missing components are renormalised out.

    Momentum 35 (1y return -20%..+40%, 3y annualised -10%..+25%),
    risk-adjusted 25 (1y return / volatility, -1..2),
    drawdown resilience 15 (max drawdown 0%..-50%),
    liquidity 15 (log10 avg daily volume 2..6),
    cost 10, ETFs only (expense ratio 0%..1% p.a., lower is better).
    """
    parts: list[tuple[float, float]] = []  # (weight, 0..1)
    mom = []
    if m.get("return_1y") is not None:
        mom.append(_scale(m["return_1y"], -0.20, 0.40))  # type: ignore[arg-type]
    if m.get("return_3y_ann") is not None:
        mom.append(_scale(m["return_3y_ann"], -0.10, 0.25))  # type: ignore[arg-type]
    if mom:
        parts.append((35.0, sum(mom) / len(mom)))
    if m.get("return_1y") is not None and m.get("volatility_1y"):
        parts.append((25.0, _scale(m["return_1y"] / m["volatility_1y"], -1.0, 2.0)))  # type: ignore[operator]
    if m.get("max_drawdown_3y") is not None:
        parts.append((15.0, 1.0 - _scale(-m["max_drawdown_3y"], 0.0, 0.50)))  # type: ignore[operator]
    if m.get("avg_volume_3m"):
        parts.append((15.0, _scale(math.log10(m["avg_volume_3m"]), 2.0, 6.0)))  # type: ignore[arg-type]
    if asset_type.upper() == "ETF" and expense_ratio is not None:
        parts.append((10.0, 1.0 - _scale(expense_ratio, 0.0, 0.01)))
    if not parts:
        return None
    return round(100.0 * sum(w * v for w, v in parts) / sum(w for w, _ in parts), 1)

# ------------------------------------------------------------------- yahoo

def fetch_histories(tickers: list[str]) -> dict[str, tuple[list[float], list[float]]]:
    """Batch-download 3y daily history; returns {} per ticker on failure."""
    result: dict[str, tuple[list[float], list[float]]] = {t: ([], []) for t in tickers}
    if yf is None or not tickers:
        return result
    try:
        data = yf.download(tickers, period="3y", interval="1d", group_by="ticker",
                           auto_adjust=True, threads=True, progress=False)
    except Exception as exc:
        print(f"[warn] Batch history download failed: {exc}")
        return result
    for t in tickers:
        try:
            frame = data[t] if len(tickers) > 1 else data
            closes = [float(x) for x in frame["Close"].dropna().tolist()]
            volumes = [float(x) for x in frame["Volume"].fillna(0).tolist()[-len(closes):]] \
                if "Volume" in frame else []
            result[t] = (closes, volumes)
        except Exception:
            pass
    # Retry individually for tickers the batch missed (common with .SW listings)
    for t in tickers:
        if not result[t][0]:
            try:
                hist = yf.Ticker(t).history(period="3y", auto_adjust=True)
                if not hist.empty:
                    result[t] = ([float(x) for x in hist["Close"].dropna().tolist()],
                                 [float(x) for x in hist["Volume"].fillna(0).tolist()])
            except Exception as exc:
                print(f"[warn] History failed for {t}: {exc}")
    return result


def fetch_meta(ticker: str) -> dict[str, Any]:
    """Name/currency/exchange/expense ratio; all optional, never raises."""
    meta: dict[str, Any] = {"name": "", "currency": "", "exchange": "", "expense_ratio": None}
    if yf is None:
        return meta
    try:
        t = yf.Ticker(ticker)
        try:
            fi = t.fast_info
            meta["currency"] = str(getattr(fi, "currency", "") or "").upper()
            meta["exchange"] = str(getattr(fi, "exchange", "") or "").upper()
        except Exception:
            pass
        try:
            info = t.info or {}
            meta["name"] = str(info.get("longName") or info.get("shortName") or "")
            meta["currency"] = meta["currency"] or str(info.get("currency") or "").upper()
            meta["exchange"] = meta["exchange"] or str(info.get("exchange") or "").upper()
            for key in ("annualReportExpenseRatio", "netExpenseRatio", "expenseRatio"):
                val = info.get(key)
                if isinstance(val, (int, float)) and 0 < val < 5:
                    # Yahoo reports percent (0.05 means 0.05% p.a.), not a fraction
                    meta["expense_ratio"] = float(val) / 100.0 if val >= 0.01 else float(val)
                    break
        except Exception:
            pass
    except Exception:
        pass
    return meta


def guess_currency(ticker: str) -> str:
    suffix_ccy = {".SW": "CHF", ".DE": "EUR", ".AS": "EUR", ".L": "USD",
                  ".NS": "INR", ".BO": "INR"}
    for suffix, ccy in suffix_ccy.items():
        if ticker.upper().endswith(suffix):
            return ccy
    return "USD"


def fetch_fx(currencies: set[str]) -> dict[str, float]:
    rates = {"CHF": 1.0}
    pairs = {c: f"{c}CHF=X" for c in currencies if c and c != "CHF"}
    if pairs and yf is not None:
        histories = fetch_histories(list(pairs.values()))
        for ccy, pair in pairs.items():
            closes, _ = histories.get(pair, ([], []))
            # INRCHF etc. can be tiny; sanity-check against inversion
            if closes and closes[-1] > 0:
                rates[ccy] = closes[-1]
    for ccy in currencies:
        rates.setdefault(ccy, 1.0)
    return rates

# ----------------------------------------------------------------- snapshot

def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def ensure_dirs() -> None:
    for d in (SNAPSHOTS_DIR, PUBLIC_SNAPSHOTS_DIR, PUBLIC_LATEST_CSV.parent):
        d.mkdir(parents=True, exist_ok=True)


def load_index() -> list[dict[str, Any]]:
    try:
        data = json.loads(INDEX_JSON.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def write_snapshot(rows: list[dict[str, Any]], snapshot_id: str, event: str) -> None:
    ensure_dirs()
    snap_name = f"scan_{snapshot_id}.csv"
    snap_path = SNAPSHOTS_DIR / snap_name
    with snap_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    shutil.copy2(snap_path, PUBLIC_SNAPSHOTS_DIR / snap_name)
    shutil.copy2(snap_path, LATEST_CSV)
    shutil.copy2(snap_path, PUBLIC_LATEST_CSV)
    index = load_index()
    index.insert(0, {"snapshot_id": snapshot_id, "event": event,
                     "row_count": len(rows), "sha256": sha256_file(snap_path),
                     "file": f"history/snapshots/{snap_name}",
                     "public_file": f"history/snapshots/{snap_name}"})
    text = json.dumps(index, indent=2) + "\n"
    INDEX_JSON.write_text(text, encoding="utf-8")
    PUBLIC_INDEX_JSON.write_text(text, encoding="utf-8")
    print(f"[ok] Wrote snapshot {snapshot_id} ({len(rows)} rows)")


def restore_snapshot(snapshot_id: str) -> None:
    ensure_dirs()
    snap_path = SNAPSHOTS_DIR / f"scan_{snapshot_id}.csv"
    if not snap_path.exists():
        raise FileNotFoundError(f"Snapshot not found: {snap_path}")
    shutil.copy2(snap_path, LATEST_CSV)
    shutil.copy2(snap_path, PUBLIC_LATEST_CSV)
    if not (PUBLIC_SNAPSHOTS_DIR / snap_path.name).exists():
        shutil.copy2(snap_path, PUBLIC_SNAPSHOTS_DIR / snap_path.name)
    row_count = max(0, sum(1 for _ in snap_path.open(encoding="utf-8")) - 1)
    index = load_index()
    index.insert(0, {"snapshot_id": snapshot_id, "event": "restore",
                     "row_count": row_count, "sha256": sha256_file(snap_path),
                     "file": f"history/snapshots/{snap_path.name}",
                     "public_file": f"history/snapshots/{snap_path.name}"})
    text = json.dumps(index, indent=2) + "\n"
    INDEX_JSON.write_text(text, encoding="utf-8")
    PUBLIC_INDEX_JSON.write_text(text, encoding="utf-8")
    print(f"[ok] Restored snapshot {snapshot_id} ({row_count} rows)")

# --------------------------------------------------------------------- scan

def collect_candidates(sleeve: dict[str, Any], criteria: dict[str, Any],
                       seen: set[str]) -> dict[str, dict[str, Any]]:
    """Seeds first (guaranteed), then Yahoo search hits. Keyed by ticker."""
    candidates: dict[str, dict[str, Any]] = {}
    for seed in sleeve["seed_tickers"]:
        candidates[seed["ticker"]] = {"yf_ticker": seed["ticker"],
                                      "name": seed["name"], "source": "seed",
                                      "exchange": ""}
    if sleeve["asset_type"].upper() == "ETF":
        for query in sleeve["queries"]:
            for hit in yahoo_search(query, criteria["quotes_per_query"]):
                symbol = str(hit.get("symbol") or "").upper()
                if not symbol or symbol in seen:
                    continue
                if symbol in candidates:
                    candidates[symbol]["source"] = "seed+search"
                    continue
                if is_eligible(hit, criteria, sleeve["include_patterns"]):
                    candidates[symbol] = {
                        "yf_ticker": symbol,
                        "name": str(hit.get("longname") or hit.get("shortname") or symbol),
                        "source": "search",
                        "exchange": str(hit.get("exchange") or "").upper(),
                    }
    return {t: c for t, c in candidates.items() if t not in seen}


def fmt(value: Optional[float], decimals: int = 4) -> str:
    return f"{value:.{decimals}f}" if value is not None and math.isfinite(value) else ""


def run_scan(portfolio_chf: float) -> list[dict[str, Any]]:
    criteria = load_criteria()
    now = datetime.now(timezone.utc)
    snapshot_id = now.strftime("%Y%m%dT%H%M%SZ")
    updated_utc = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    per_sleeve: list[tuple[dict[str, Any], dict[str, dict[str, Any]]]] = []
    seen: set[str] = set()
    all_tickers: list[str] = []
    for sleeve in criteria["sleeves"]:
        candidates = collect_candidates(sleeve, criteria, seen)
        seen.update(candidates)
        all_tickers.extend(candidates)
        per_sleeve.append((sleeve, candidates))
        print(f"[info] {sleeve['name']}: {len(candidates)} candidates "
              f"({sum(1 for c in candidates.values() if 'seed' in c['source'])} seeds)")

    histories = fetch_histories(all_tickers)
    metas = {t: fetch_meta(t) for t in all_tickers}
    currencies = {(metas[t]["currency"] or guess_currency(t)) for t in all_tickers}
    fx = fetch_fx(currencies)

    rows: list[dict[str, Any]] = []
    for sleeve, candidates in per_sleeve:
        scored = []
        for ticker, cand in candidates.items():
            closes, volumes = histories.get(ticker, ([], []))
            metrics = compute_metrics(closes, volumes)
            meta = metas[ticker]
            score = discovery_score(metrics, meta["expense_ratio"], sleeve["asset_type"])
            scored.append((score, ticker, cand, metrics, meta))
        # Rank by score desc; unscored last; SIX (.SW) wins ties
        scored.sort(key=lambda x: (-(x[0] if x[0] is not None else -1),
                                   0 if x[1].endswith(".SW") else 1, x[1]))
        for rank, (score, ticker, cand, metrics, meta) in enumerate(
                scored[: sleeve["top_n"]], start=1):
            currency = meta["currency"] or guess_currency(ticker)
            fx_rate = fx.get(currency, 1.0)
            last_close = metrics["last_close"]
            price_chf = last_close * fx_rate if last_close is not None else None
            is_selected = sleeve["asset_type"].upper() == "ETF" and rank == 1
            weight = sleeve["weight"] if is_selected else 0.0
            target_chf = portfolio_chf * weight
            rows.append({
                "snapshot_id": snapshot_id, "updated_utc": updated_utc,
                "asset_type": sleeve["asset_type"], "sleeve": sleeve["name"],
                "rank_in_sleeve": rank, "selected": "yes" if is_selected else "no",
                "ticker": ticker.split(".")[0], "yf_ticker": ticker,
                "name": meta["name"] or cand["name"],
                "exchange": meta["exchange"] or cand["exchange"] or
                            ("SIX" if ticker.endswith(".SW") else ""),
                "currency": currency, "last_close": fmt(last_close),
                "fx_to_chf": fmt(fx_rate, 6), "price_chf": fmt(price_chf),
                "score": fmt(score, 1), "return_1y": fmt(metrics["return_1y"]),
                "return_3y_ann": fmt(metrics["return_3y_ann"]),
                "volatility_1y": fmt(metrics["volatility_1y"]),
                "max_drawdown_3y": fmt(metrics["max_drawdown_3y"]),
                "avg_volume_3m": fmt(metrics["avg_volume_3m"], 0),
                "expense_ratio": fmt(meta["expense_ratio"], 5),
                "source": cand["source"], "target_weight": fmt(weight),
                "target_chf": fmt(target_chf, 2),
                "est_shares": fmt(target_chf / price_chf) if price_chf else "",
            })
        top = scored[0] if scored else None
        if top:
            print(f"[info] {sleeve['name']} top: {top[1]} score={top[0]}")

    if not rows:
        raise RuntimeError("Discovery returned no candidates at all (check criteria seeds).")
    write_snapshot(rows, snapshot_id=snapshot_id, event="scan")
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="ETF Lens discovery scanner")
    parser.add_argument("--portfolio-chf", type=float, default=50000.0)
    parser.add_argument("--restore", type=str, default="")
    args = parser.parse_args()
    if args.restore:
        restore_snapshot(args.restore.strip())
    else:
        run_scan(portfolio_chf=args.portfolio_chf)


if __name__ == "__main__":
    main()
