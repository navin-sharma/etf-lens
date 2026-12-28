#!/usr/bin/env python3
"""Criteria-driven UCITS SIX/SWX ETF discovery & snapshot manager."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yfinance as yf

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

DEFAULT_CRITERIA: dict[str, Any] = {
    "venue": {"suffix": ".SW", "exchanges": ["EBS", "SWX", "SIX"]},
    "exclusions": {"name_patterns": ["hedged", "2x", "3x", "inverse", "short", "leveraged", "daily"]},
    "sleeves": [
        {
            "name": "US Core",
            "target_weight": 0.60,
            "queries": ["S&P 500 UCITS ETF SW", "US Equity UCITS ETF SW", "S&P 500 Swap UCITS"],
            "include_patterns": ["s&p 500", "usa", "us ", "sp500"],
            "top_n": 1,
        },
        {
            "name": "Developed ex-US",
            "target_weight": 0.20,
            "queries": ["MSCI World ex USA UCITS ETF SW", "World ex-USA UCITS ETF", "Europe Pacific UCITS SW"],
            "include_patterns": ["ex-usa", "ex usa", "world ex", "ex-us", "msci world"],
            "top_n": 1,
        },
        {
            "name": "Emerging Markets",
            "target_weight": 0.10,
            "queries": ["MSCI EM IMI UCITS ETF SW", "Emerging Markets UCITS ETF SW"],
            "include_patterns": ["emerging", "em imi", "msci em"],
            "top_n": 1,
        },
        {
            "name": "Swiss Home Bias",
            "target_weight": 0.10,
            "queries": ["Core SPI ETF SW", "SMI ETF SW", "Swiss Performance Index ETF"],
            "include_patterns": ["spi", "smi", "swiss"],
            "top_n": 1,
        },
    ],
}

CSV_FIELDS = [
    "snapshot_id",
    "updated_utc",
    "sleeve",
    "ticker",
    "yf_ticker",
    "name",
    "exchange",
    "currency",
    "last_close",
    "fx_to_chf",
    "price_chf",
    "target_weight",
    "target_chf",
    "est_shares",
]


def load_criteria() -> dict[str, Any]:
    if not CRITERIA_PATH.exists():
        print(f"[warn] {CRITERIA_PATH.name} not found; using built-in default criteria.")
        return DEFAULT_CRITERIA
    try:
        data = json.loads(CRITERIA_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("sleeves"):
            return data
    except Exception as exc:
        print(f"[warn] Failed to read {CRITERIA_PATH.name}: {exc}; using defaults.")
    return DEFAULT_CRITERIA


SEARCH_CACHE_PATH = HISTORY_DIR / ".search_cache.json"
SEARCH_CACHE_TTL_SEC = 86400

def _load_search_cache() -> dict[str, Any]:
    if not SEARCH_CACHE_PATH.exists():
        return {}
    try:
        data = json.loads(SEARCH_CACHE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def _save_search_cache(cache: dict[str, Any]) -> None:
    try:
        SEARCH_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        SEARCH_CACHE_PATH.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    except Exception:
        pass

def yahoo_search(query: str, quotes_count: int = 15) -> list[dict[str, Any]]:
    cache = _load_search_cache()
    key = f"{query}::{quotes_count}"
    cached = cache.get(key)
    if isinstance(cached, dict) and (time.time() - float(cached.get("ts", 0))) < SEARCH_CACHE_TTL_SEC:
        return cached.get("quotes") or []

    encoded = urllib.parse.quote(query)
    urls = [
        f"https://query1.finance.yahoo.com/v1/finance/search?q={encoded}&quotesCount={quotes_count}&newsCount=0",
        f"https://query2.finance.yahoo.com/v1/finance/search?q={encoded}&quotesCount={quotes_count}&newsCount=0",
    ]
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
        "Accept": "application/json",
    }
    for attempt in range(3):
        url = urls[attempt % len(urls)]
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                quotes = payload.get("quotes") or []
                cache[key] = {"ts": time.time(), "quotes": quotes}
                _save_search_cache(cache)
                return quotes
        except urllib.error.HTTPError as exc:
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            wait = float(retry_after) if (retry_after and retry_after.isdigit()) else (2.5 * (2 ** attempt))
            print(f"[debug] search attempt={attempt} failed for '{query}': HTTP {exc.code}; sleeping {wait:.1f}s")
            if exc.code == 429 and attempt == 2:
                break
            time.sleep(wait)
        except Exception as exc:
            print(f"[debug] search attempt={attempt} failed for '{query}': {exc}")
            time.sleep(1.5 * (attempt + 1))
    return cached.get("quotes") if isinstance(cached, dict) else []


def is_eligible(quote: dict[str, Any], suffix: str, exchanges: set[str], exclude_patterns: list[str]) -> bool:
    symbol = str(quote.get("symbol") or "").upper()
    qtype = str(quote.get("quoteType") or "").upper()
    exchange = str(quote.get("exchange") or "").upper()
    name = str(quote.get("longname") or quote.get("shortname") or "").lower()

    if not symbol.endswith(suffix.upper()):
        if exchange not in exchanges:
            return False
    if qtype and qtype not in {"ETF", "MUTUALFUND"}:
        return False
    if any(pat in name for pat in exclude_patterns):
        return False
    return True


def fetch_fx_to_chf(currency: str, cache: dict[str, float]) -> float:
    ccy = (currency or "CHF").upper()
    if ccy == "CHF":
        return 1.0
    if ccy in cache:
        return cache[ccy]
    pair = f"{ccy}CHF=X"
    try:
        hist = yf.Ticker(pair).history(period="5d")
        if not hist.empty:
            rate = float(hist["Close"].dropna().iloc[-1])
            if rate > 0:
                cache[ccy] = rate
                return rate
    except Exception as exc:
        print(f"[warn] FX lookup failed for {pair}: {exc}")
    cache[ccy] = 1.0
    return 1.0


def fetch_price_and_currency(yf_ticker: str) -> tuple[float | None, str]:
    try:
        t = yf.Ticker(yf_ticker)
        hist = t.history(period="5d")
        price = float(hist["Close"].dropna().iloc[-1]) if not hist.empty else None
        ccy = "CHF"
        try:
            fi = getattr(t, "fast_info", None)
            if fi and getattr(fi, "currency", None):
                ccy = str(fi.currency).upper()
        except Exception:
            pass
        return price, ccy
    except Exception as exc:
        print(f"[warn] Price lookup failed for {yf_ticker}: {exc}")
        return None, "CHF"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def ensure_dirs() -> None:
    for d in (SNAPSHOTS_DIR, PUBLIC_SNAPSHOTS_DIR, PUBLIC_LATEST_CSV.parent):
        d.mkdir(parents=True, exist_ok=True)


def load_index() -> list[dict[str, Any]]:
    if not INDEX_JSON.exists():
        return []
    try:
        data = json.loads(INDEX_JSON.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_index(entries: list[dict[str, Any]]) -> None:
    text = json.dumps(entries, indent=2) + "\n"
    INDEX_JSON.write_text(text, encoding="utf-8")
    PUBLIC_INDEX_JSON.write_text(text, encoding="utf-8")


def write_snapshot(rows: list[dict[str, Any]], snapshot_id: str, event: str) -> None:
    ensure_dirs()
    snap_name = f"scan_{snapshot_id}.csv"
    snap_path = SNAPSHOTS_DIR / snap_name
    pub_snap_path = PUBLIC_SNAPSHOTS_DIR / snap_name

    with snap_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    shutil.copy2(snap_path, pub_snap_path)
    shutil.copy2(snap_path, LATEST_CSV)
    shutil.copy2(snap_path, PUBLIC_LATEST_CSV)

    index = load_index()
    index.insert(
        0,
        {
            "snapshot_id": snapshot_id,
            "event": event,
            "row_count": len(rows),
            "sha256": sha256_file(snap_path),
            "file": f"history/snapshots/{snap_name}",
            "public_file": f"history/snapshots/{snap_name}",
        },
    )
    save_index(index)
    print(f"[ok] Wrote snapshot {snapshot_id} ({len(rows)} rows) to {snap_path.relative_to(ROOT)}")


def restore_snapshot(snapshot_id: str) -> None:
    ensure_dirs()
    snap_path = SNAPSHOTS_DIR / f"scan_{snapshot_id}.csv"
    if not snap_path.exists():
        raise FileNotFoundError(f"Snapshot not found: {snap_path}")

    shutil.copy2(snap_path, LATEST_CSV)
    shutil.copy2(snap_path, PUBLIC_LATEST_CSV)
    pub_snap_path = PUBLIC_SNAPSHOTS_DIR / snap_path.name
    if not pub_snap_path.exists():
        shutil.copy2(snap_path, pub_snap_path)

    with snap_path.open("r", encoding="utf-8") as f:
        row_count = max(0, sum(1 for _ in f) - 1)

    index = load_index()
    index.insert(
        0,
        {
            "snapshot_id": snapshot_id,
            "event": "restore",
            "row_count": row_count,
            "sha256": sha256_file(snap_path),
            "file": f"history/snapshots/{snap_path.name}",
            "public_file": f"history/snapshots/{snap_path.name}",
        },
    )
    save_index(index)
    print(f"[ok] Restored snapshot {snapshot_id} ({row_count} rows)")


def normalize_sleeves(criteria: dict[str, Any]) -> list[dict[str, Any]]:
    raw = criteria.get("sleeves", [])
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        out = []
        for k, v in raw.items():
            if isinstance(v, dict):
                item = dict(v)
                item.setdefault("name", k)
                out.append(item)
        return out
    return DEFAULT_CRITERIA["sleeves"]


def run_scan(portfolio_chf: float) -> None:
    criteria = load_criteria()
    venue = criteria.get("venue") or {}
    suffix = str(venue.get("suffix") or ".SW")
    exchanges = {str(x).upper() for x in (venue.get("exchanges") or ["EBS", "SWX", "SIX"])}
    excl_cfg = criteria.get("exclusions") or {}
    exclude_patterns = [str(p).lower() for p in (excl_cfg.get("name_patterns") or [])]

    sleeves = normalize_sleeves(criteria)
    now = datetime.now(timezone.utc)
    snapshot_id = now.strftime("%Y%m%dT%H%M%SZ")
    updated_utc = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    fx_cache: dict[str, float] = {}
    selected_rows: list[dict[str, Any]] = []
    seen_symbols: set[str] = set()

    for sleeve in sleeves:
        sleeve_name = str(sleeve.get("name") or sleeve.get("label") or "Sleeve")
        weight = float(sleeve.get("target_weight") or sleeve.get("weight") or 0.0)
        if weight > 1.0:
            weight = weight / 100.0
        top_n = max(1, int(sleeve.get("top_n") or 1))
        queries = sleeve.get("queries") or [f"{sleeve_name} UCITS ETF SW"]
        include_patterns = [str(p).lower() for p in (sleeve.get("include_patterns") or [])]

        candidates: list[dict[str, Any]] = []
        for q in queries:
            hits = yahoo_search(str(q))
            for h in hits:
                sym = str(h.get("symbol") or "").upper()
                if not sym or sym in seen_symbols:
                    continue
                if not is_eligible(h, suffix, exchanges, exclude_patterns):
                    continue
                name_l = str(h.get("longname") or h.get("shortname") or "").lower()
                if include_patterns and not any(p in name_l for p in include_patterns):
                    continue
                candidates.append(h)

        # If include_patterns were too strict, retry without them
        if not candidates:
            for q in queries:
                hits = yahoo_search(str(q))
                for h in hits:
                    sym = str(h.get("symbol") or "").upper()
                    if not sym or sym in seen_symbols:
                        continue
                    if is_eligible(h, suffix, exchanges, exclude_patterns):
                        candidates.append(h)

        print(f"[info] Sleeve '{sleeve_name}': {len(candidates)} eligible candidates")
        picked = candidates[:top_n]
        if not picked:
            continue

        per_weight = weight / len(picked)
        for h in picked:
            yf_ticker = str(h.get("symbol") or "").upper()
            seen_symbols.add(yf_ticker)
            base_ticker = yf_ticker.replace(suffix.upper(), "")
            name = str(h.get("longname") or h.get("shortname") or base_ticker)
            exchange = str(h.get("exchange") or "SWX")

            last_close, currency = fetch_price_and_currency(yf_ticker)
            fx_to_chf = fetch_fx_to_chf(currency, fx_cache)
            price_chf = (last_close * fx_to_chf) if (last_close is not None) else None
            target_chf = portfolio_chf * per_weight
            est_shares = (target_chf / price_chf) if (price_chf and price_chf > 0) else None

            selected_rows.append(
                {
                    "snapshot_id": snapshot_id,
                    "updated_utc": updated_utc,
                    "sleeve": sleeve_name,
                    "ticker": base_ticker,
                    "yf_ticker": yf_ticker,
                    "name": name,
                    "exchange": exchange,
                    "currency": currency,
                    "last_close": f"{last_close:.4f}" if last_close is not None else "",
                    "fx_to_chf": f"{fx_to_chf:.6f}",
                    "price_chf": f"{price_chf:.4f}" if price_chf is not None else "",
                    "target_weight": f"{per_weight:.4f}",
                    "target_chf": f"{target_chf:.2f}",
                    "est_shares": f"{est_shares:.4f}" if est_shares is not None else "",
                }
            )

    if not selected_rows:
        if LATEST_CSV.exists():
            print("[warn] Live discovery returned 0 eligible ETFs; keeping existing etf_scan_latest.csv.")
            return
        raise RuntimeError("Criteria-based discovery returned 0 eligible ETFs and no existing CSV was found.")

    write_snapshot(selected_rows, snapshot_id=snapshot_id, event="scan")


def main() -> None:
    parser = argparse.ArgumentParser(description="ETF Lens criteria-based scanner")
    parser.add_argument("--portfolio-chf", type=float, default=50000.0)
    parser.add_argument("--restore", type=str, default="")
    args = parser.parse_args()

    if args.restore:
        restore_snapshot(args.restore.strip())
    else:
        run_scan(portfolio_chf=args.portfolio_chf)


if __name__ == "__main__":
    main()
