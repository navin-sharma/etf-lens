cd ~/etf-lens
cat <<'EOF' > etf_scanner.py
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
CRITERIA_FILE = ROOT / "discovery_criteria.json"

DEFAULT_CRITERIA_QUERIES = [
    "UCITS ETF S&P 500 accumulating",
    "UCITS ETF MSCI World ex USA",
    "UCITS ETF MSCI Emerging Markets IMI",
    "UCITS ETF Swiss Performance Index SPI",
]

DEFAULT_SLEEVE_CRITERIA = [
    (r"\b(spi|swiss performance|smi|swiss equity)\b", "Swiss Home Bias", 0.10, "CHF"),
    (r"\b(emerging|em imi|msci em)\b", "Emerging Markets", 0.10, "USD"),
    (r"\b(ex-?us|ex-?usa|developed ex|world ex)\b", "Developed Markets ex-US", 0.20, "USD"),
    (r"\b(s&p\s*500|us large|usa large)\b", "US Large Cap (Swap / 0% WHT)", 0.60, "USD"),
]

ALLOWED_EXCHANGE_MARKERS = ("EBS", "SWX", "SIX")
ALLOWED_SUFFIXES = (".SW",)
EXCLUDED_NAME_PATTERNS = re.compile(
    r"\b(leveraged|2x|3x|-2x|-3x|inverse|short|hedged\s+eur|hedged\s+gbp|bond|treasury|money\s+market)\b",
    re.I,
)


def utc_now_slug() -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    return now.isoformat(), now.strftime("%Y%m%dT%H%M%SZ")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_index() -> list[dict]:
    if not INDEX_PATH.exists():
        return []
    try:
        payload = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
        return payload if isinstance(payload, list) else []
    except Exception:
        return []


def save_index(entries: list[dict]) -> None:
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    PUBLIC_SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(entries, indent=2)
    INDEX_PATH.write_text(serialized, encoding="utf-8")
    PUBLIC_INDEX_PATH.write_text(serialized, encoding="utf-8")


def sync_latest(csv_path: Path) -> None:
    PUBLIC_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(csv_path, LATEST_CSV)
    shutil.copyfile(csv_path, PUBLIC_LATEST_CSV)


def load_criteria_config() -> tuple[list[str], list[tuple[re.Pattern, str, float, str]], int, int]:
    queries = list(DEFAULT_CRITERIA_QUERIES)
    max_per_sleeve = 2
    max_total = 12
    sleeve_source = None

    env_queries = os.getenv("ETF_DISCOVERY_QUERIES", "").strip()
    if env_queries:
        parsed = [q.strip() for q in env_queries.split("||") if q.strip()]
        if parsed:
            queries = parsed

    if CRITERIA_FILE.exists():
        try:
            cfg = json.loads(CRITERIA_FILE.read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                if not env_queries and isinstance(cfg.get("queries"), list) and cfg["queries"]:
                    queries = [str(q).strip() for q in cfg["queries"] if str(q).strip()]
                if isinstance(cfg.get("sleeves"), list) and cfg["sleeves"]:
                    sleeve_source = cfg["sleeves"]
                if isinstance(cfg.get("limits"), dict):
                    max_per_sleeve = int(cfg["limits"].get("max_per_sleeve", max_per_sleeve))
                    max_total = int(cfg["limits"].get("max_total", max_total))
        except Exception:
            pass

    compiled_rules: list[tuple[re.Pattern, str, float, str]] = []
    if sleeve_source:
        for rule in sleeve_source:
            compiled_rules.append((
                re.compile(str(rule["pattern"]), re.I),
                str(rule["sleeve"]),
                float(rule["weight"]),
                str(rule.get("currency", "USD")).upper(),
            ))
    else:
        for pattern, sleeve, weight, currency in DEFAULT_SLEEVE_CRITERIA:
            compiled_rules.append((re.compile(pattern, re.I), sleeve, weight, currency))

    return queries, compiled_rules, max_per_sleeve, max_total


def is_eligible_ucits_six(symbol: str, quote_type: str, exchange: str, name: str) -> bool:
    if quote_type and quote_type.upper() != "ETF":
        return False
    sym_upper = symbol.upper()
    ex_upper = exchange.upper()
    on_venue = sym_upper.endswith(ALLOWED_SUFFIXES) or any(
        marker in ex_upper for marker in ALLOWED_EXCHANGE_MARKERS
    )
    if not on_venue:
        return False
    if EXCLUDED_NAME_PATTERNS.search(name):
        return False
    return True


def discover_by_criteria(
    queries: list[str],
    max_per_sleeve: int = 2,
    max_total: int = 12,
) -> list[dict]:
    discovered: dict[str, dict] = {}
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Accept": "application/json",
    }

    for query in queries:
        base_url = (
            f"https://query1.finance.yahoo.com/v1/finance/search"
            f"?q={quote(query)}&quotesCount=15&newsCount=0&listsCount=0"
        )
        payload = None
        for endpoint in (base_url, base_url.replace("query1.", "query2.")):
            try:
                req = Request(endpoint, headers=headers)
                with urlopen(req, timeout=10) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                break
            except Exception:
                continue

        if not isinstance(payload, dict):
            continue

        query_hits = 0
        for item in payload.get("quotes", []):
            symbol = str(item.get("symbol", "")).strip()
            quote_type = str(item.get("quoteType", "")).strip()
            exchange = str(item.get("exchange", "")).strip()
            name = str(item.get("longname") or item.get("shortname") or symbol).strip()

            if not symbol or not is_eligible_ucits_six(symbol, quote_type, exchange, name):
                continue

            norm_sym = symbol if symbol.upper().endswith(".SW") else f"{symbol.split('.')[0]}.SW"
            if norm_sym not in discovered:
                discovered[norm_sym] = {
                    "yf_ticker": norm_sym,
                    "ticker": norm_sym.rsplit(".", 1)[0],
                    "name": name,
                    "exchange": exchange or "SIX",
                    "discovered_via": query,
                }
                query_hits += 1
                if query_hits >= max_per_sleeve or len(discovered) >= max_total:
                    break

        if len(discovered) >= max_total:
            break

    return list(discovered.values())


def classify_by_criteria(
    name: str,
    currency: str,
    rules: list[tuple[re.Pattern, str, float, str]],
) -> tuple[str, float]:
    for pattern, sleeve, weight, _ in rules:
        if pattern.search(name):
            return sleeve, weight
    return ("Swiss Home Bias", 0.10) if currency == "CHF" else ("Global UCITS Discovery", 0.10)


def fetch_usd_chf() -> float | None:
    try:
        hist = yf.Ticker("USDCHF=X").history(period="5d")
        if hist is not None and not hist.empty and "Close" in hist:
            series = hist["Close"].dropna()
            if not series.empty:
                return float(series.iloc[-1])
    except Exception:
        pass
    return None


def fetch_quote_metrics(yf_ticker: str, fallback_currency: str) -> tuple[str, float | None]:
    currency = fallback_currency
    last_close = None
    ticker_obj = yf.Ticker(yf_ticker)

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
                series = hist["Close"].dropna()
                if not series.empty:
                    last_close = float(series.iloc[-1])
        except Exception:
            pass

    return currency, last_close


def run_scan(portfolio_chf: float = 50000.0) -> dict:
    queries, sleeve_rules, max_per_sleeve, max_total = load_criteria_config()
    candidates = discover_by_criteria(queries, max_per_sleeve=max_per_sleeve, max_total=max_total)
    usd_chf = fetch_usd_chf()
    updated_utc, slug = utc_now_slug()

    raw_rows = []
    for cand in candidates:
        yf_ticker = cand["yf_ticker"]
        currency, last_close = fetch_quote_metrics(yf_ticker, "USD")
        sleeve, raw_weight = classify_by_criteria(cand["name"], currency, sleeve_rules)
        price_chf = (
            last_close * usd_chf
            if (last_close is not None and currency == "USD" and usd_chf)
            else last_close
        )

        raw_rows.append({
            "snapshot_id": slug,
            "ticker": cand["ticker"],
            "yf_ticker": yf_ticker,
            "name": cand["name"],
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
        raise RuntimeError("Criteria-based discovery returned 0 eligible ETFs; aborting snapshot write.")

    weight_sum = sum(row["raw_weight"] for row in raw_rows) or 1.0
    for row in raw_rows:
        norm_weight = row["raw_weight"] / weight_sum
        target_chf = portfolio_chf * norm_weight
        price_chf = float(row["price_chf"]) if row["price_chf"] != "" else 0.0
        row["target_weight"] = round(norm_weight, 4)
        row["target_chf"] = round(target_chf, 2)
        row["est_shares"] = round(target_chf / price_chf, 4) if price_chf > 0 else ""
        del row["raw_weight"]

    snap_name = f"scan_{slug}.csv"
    snap_path = SNAPSHOTS_DIR / snap_name
    pub_snap_path = PUBLIC_SNAPSHOTS_DIR / snap_name
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    PUBLIC_SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)

    pd.DataFrame(raw_rows).to_csv(snap_path, index=False)
    shutil.copyfile(snap_path, pub_snap_path)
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
        "criteria_queries": queries,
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
    shutil.copyfile(snap_path, PUBLIC_SNAPSHOTS_DIR / snap_name)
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


def verify_history() -> None:
    index = load_index()
    mismatches = []
    for entry in index:
        rel = entry.get("file", "")
        expected = entry.get("sha256", "")
        path = ROOT / rel
        if not path.exists():
            mismatches.append((entry.get("snapshot_id"), "missing", rel))
            continue
        actual = sha256_file(path)
        if expected and actual != expected:
            mismatches.append((entry.get("snapshot_id"), "checksum_mismatch", rel))
    print(json.dumps({"total_entries": len(index), "mismatches": mismatches}, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="Criteria-driven UCITS ETF discovery & snapshot history")
    parser.add_argument("--portfolio-chf", type=float, default=50000.0)
    parser.add_argument("--restore", type=str, default="")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()

    if args.list:
        print(json.dumps(load_index(), indent=2))
        return
    if args.verify:
        verify_history()
        return
    if args.restore:
        restore_snapshot(args.restore)
        return
    run_scan(portfolio_chf=args.portfolio_chf)


if __name__ == "__main__":
    main()
EOF

