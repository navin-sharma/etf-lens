import argparse
import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parent
HISTORY_DIR = ROOT / "history"
SNAPSHOTS_DIR = HISTORY_DIR / "snapshots"
PUBLIC_DIR = ROOT / "public"
PUBLIC_HISTORY_DIR = PUBLIC_DIR / "history"
PUBLIC_SNAPSHOTS_DIR = PUBLIC_HISTORY_DIR / "snapshots"
INDEX_PATH = HISTORY_DIR / "index.json"
PUBLIC_INDEX_PATH = PUBLIC_HISTORY_DIR / "index.json"
LATEST_CSV = ROOT / "etf_scan_latest.csv"
PUBLIC_LATEST_CSV = PUBLIC_DIR / "etf_scan_latest.csv"

DEFAULT_QUERIES = [
    "SPXS SIX UCITS ETF",
    "MSCI World ex USA UCITS ETF SIX",
    "MSCI EM IMI UCITS ETF SIX",
    "SPI ETF SIX CHF",
    "iShares Core SPI ETF",
    "Invesco S&P 500 UCITS ETF",
]

SLEEVE_RULES = [
    (re.compile(r"spi|swiss|ch\b", re.I), "Swiss Home Bias", 0.10),
    (re.compile(r"emerging|em imi|msci em", re.I), "Emerging Markets", 0.10),
    (re.compile(r"ex-usa|ex usa|ex-us|developed", re.I), "Developed Markets ex-US", 0.20),
    (re.compile(r"s&p 500|us large|usa", re.I), "US Large Cap (Swap / 0% WHT)", 0.60),
]


def utc_now_slug() -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    return now.isoformat(), now.strftime("%Y%m%dT%H%M%SZ")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_index() -> list[dict]:
    if INDEX_PATH.exists():
        try:
            data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def save_index(entries: list[dict]) -> None:
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    PUBLIC_SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(entries, indent=2)
    INDEX_PATH.write_text(payload, encoding="utf-8")
    PUBLIC_INDEX_PATH.write_text(payload, encoding="utf-8")


def sync_latest(csv_path: Path) -> None:
    PUBLIC_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(csv_path, LATEST_CSV)
    shutil.copyfile(csv_path, PUBLIC_LATEST_CSV)


def get_discovery_queries() -> list[str]:
    env_q = os.getenv("ETF_DISCOVERY_QUERIES", "").strip()
    if env_q:
        return [q.strip() for q in env_q.split("||") if q.strip()]
    cfg_file = ROOT / "discovery_queries.json"
    if cfg_file.exists():
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return [str(q).strip() for q in data if str(q).strip()]
        except Exception:
            pass
    return DEFAULT_QUERIES


def discover_six_etfs(queries: list[str], max_items: int = 12) -> list[dict]:
    discovered: dict[str, dict] = {}
    headers = {"User-Agent": "Mozilla/5.0 (ETF-Lens-Discovery/1.0)"}

    for q in queries:
        url = (
            f"https://query2.finance.yahoo.com/v1/finance/search"
            f"?q={quote(q)}&quotesCount=10&newsCount=0&listsCount=0"
        )
        try:
            req = Request(url, headers=headers)
            with urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue

        for item in payload.get("quotes", []):
            symbol = str(item.get("symbol", "")).strip()
            quote_type = str(item.get("quoteType", "")).upper()
            exchange = str(item.get("exchange", "")).upper()
            if quote_type != "ETF":
                continue
            if not (symbol.endswith(".SW") or "EBS" in exchange or "SWX" in exchange or "SIX" in exchange):
                continue
            if not symbol.endswith(".SW"):
                symbol = f"{symbol.split('.')[0]}.SW"

            if symbol not in discovered:
                discovered[symbol] = {
                    "yf_ticker": symbol,
                    "ticker": symbol.replace(".SW", ""),
                    "name": item.get("longname") or item.get("shortname") or symbol,
                    "exchange": exchange or "SIX",
                    "discovered_via": q,
                }
            if len(discovered) >= max_items:
                break
        if len(discovered) >= max_items:
            break

    return list(discovered.values())


def classify_sleeve(name: str, currency: str) -> tuple[str, float]:
    for pattern, sleeve, weight in SLEEVE_RULES:
        if pattern.search(name):
            return sleeve, weight
    return ("Swiss Home Bias", 0.10) if currency == "CHF" else ("Global UCITS Discovery", 0.10)


def fetch_usd_chf() -> float | None:
    try:
        hist = yf.Ticker("USDCHF=X").history(period="5d")
        if hist is not None and not hist.empty and "Close" in hist:
            s = hist["Close"].dropna()
            if not s.empty:
                return float(s.iloc[-1])
    except Exception:
        pass
    return None


def run_scan(portfolio_chf: float = 50000.0) -> dict:
    queries = get_discovery_queries()
    candidates = discover_six_etfs(queries)
    usd_chf = fetch_usd_chf()
    updated_utc, slug = utc_now_slug()

    raw_rows = []
    for cand in candidates:
        yf_ticker = cand["yf_ticker"]
        ticker_obj = yf.Ticker(yf_ticker)
        currency = "CHF" if cand["ticker"].startswith("CH") else "USD"
        last_close = None

        try:
            info = ticker_obj.fast_info or {}
            if info.get("currency"):
                currency = str(info["currency"]).upper()
            if info.get("lastPrice") is not None:
                last_close = float(info["lastPrice"])
        except Exception:
            pass

        if last_close is None:
            try:
                hist = ticker_obj.history(period="5d")
                if hist is not None and not hist.empty and "Close" in hist:
                    s = hist["Close"].dropna()
                    if not s.empty:
                        last_close = float(s.iloc[-1])
            except Exception:
                pass

        sleeve, raw_weight = classify_sleeve(cand["name"], currency)
        price_chf = (last_close * usd_chf) if (last_close is not None and currency == "USD" and usd_chf) else last_close

        raw_rows.append({
            "snapshot_id": slug,
            "ticker": cand["ticker"],
            "yf_ticker": yf_ticker,
            "name": cand["name"],
            "isin": "",
            "currency": currency,
            "sleeve": sleeve,
            "raw_weight": raw_weight,
            "last_close": round(last_close, 4) if last_close is not None else "",
            "usd_chf": round(usd_chf, 4) if (currency == "USD" and usd_chf is not None) else "",
            "price_chf": round(price_chf, 4) if price_chf is not None else "",
            "discovered_via": cand["discovered_via"],
            "updated_utc": updated_utc,
        })

    if not raw_rows:
        raise RuntimeError("Dynamic discovery returned 0 SIX/SWX ETFs; aborting snapshot write.")

    weight_sum = sum(r["raw_weight"] for r in raw_rows) or 1.0
    for r in raw_rows:
        norm_w = r["raw_weight"] / weight_sum
        target_chf = portfolio_chf * norm_w
        price_chf = float(r["price_chf"]) if r["price_chf"] != "" else 0.0
        r["target_weight"] = round(norm_w, 4)
        r["target_chf"] = round(target_chf, 2)
        r["est_shares"] = round(target_chf / price_chf, 4) if price_chf > 0 else ""
        del r["raw_weight"]

    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    PUBLIC_SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)

    snap_name = f"scan_{slug}.csv"
    snap_path = SNAPSHOTS_DIR / snap_name
    pd.DataFrame(raw_rows).to_csv(snap_path, index=False)
    shutil.copyfile(snap_path, PUBLIC_SNAPSHOTS_DIR / snap_name)
    sync_latest(snap_path)

    entry = {
        "snapshot_id": slug,
        "event": "scan",
        "created_utc": updated_utc,
        "file": f"history/snapshots/{snap_name}",
        "public_file": f"history/snapshots/{snap_name}",
        "sha256": sha256_file(snap_path),
        "row_count": len(raw_rows),
        "portfolio_chf": portfolio_chf,
        "queries_used": queries,
    }
    index = load_index()
    index.insert(0, entry)
    save_index(index)
    print(f"Saved snapshot {slug} ({len(raw_rows)} ETFs)")
    return entry


def restore_snapshot(snapshot_id: str) -> dict:
    snap_name = snapshot_id if snapshot_id.startswith("scan_") else f"scan_{snapshot_id}"
    if not snap_name.endswith(".csv"):
        snap_name = f"{snap_name}.csv"
    snap_path = SNAPSHOTS_DIR / snap_name
    if not snap_path.exists():
        raise FileNotFoundError(f"Snapshot not found: {snap_path}")

    sync_latest(snap_path)
    restored_utc, restore_slug = utc_now_slug()
    entry = {
        "snapshot_id": restore_slug,
        "restored_from": snap_name.removeprefix("scan_").removesuffix(".csv"),
        "event": "restore",
        "created_utc": restored_utc,
        "file": f"history/snapshots/{snap_name}",
        "public_file": f"history/snapshots/{snap_name}",
        "sha256": sha256_file(snap_path),
    }
    index = load_index()
    index.insert(0, entry)
    save_index(index)
    print(f"Restored latest CSV from {snap_name}")
    return entry


def main() -> None:
    parser = argparse.ArgumentParser(description="Dynamic SIX UCITS ETF discovery & snapshot history")
    parser.add_argument("--portfolio-chf", type=float, default=50000.0)
    parser.add_argument("--restore", type=str, default="")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args()

    if args.list:
        print(json.dumps(load_index(), indent=2))
        return
    if args.restore:
        restore_snapshot(args.restore)
        return
    run_scan(portfolio_chf=args.portfolio_chf)


if __name__ == "__main__":
    main()
