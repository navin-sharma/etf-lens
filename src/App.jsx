import React, { useEffect, useMemo, useState } from "react";

const PORTFOLIO_CORE = [
  {
    ticker: "SPXS",
    name: "Invesco S&P 500 UCITS ETF Acc (SIX, USD)",
    isin: "IE00B3YCGJ38",
    category: "US Large Cap (Swap / 0% WHT)",
    targetChf: 30000,
    targetPct: 60,
  },
  {
    ticker: "XUSE",
    name: "iShares MSCI World ex-USA UCITS ETF (SIX, USD)",
    isin: "IE000R4ZNTN3",
    category: "Developed Markets ex-US",
    targetChf: 10000,
    targetPct: 20,
  },
  {
    ticker: "EIMI",
    name: "iShares Core MSCI EM IMI UCITS ETF (SIX, USD)",
    isin: "IE00BKM4GZ66",
    category: "Emerging Markets",
    targetChf: 5000,
    targetPct: 10,
  },
  {
    ticker: "CHSPI",
    name: "iShares Core SPI ETF (SIX, CHF)",
    isin: "CH0237935652",
    category: "Swiss Home Bias",
    targetChf: 5000,
    targetPct: 10,
  },
];

function parseCsv(text) {
  const lines = text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length < 2) return [];
  const headers = lines[0].split(",").map((h) => h.trim().toLowerCase());
  return lines.slice(1).map((line) => {
    const cols = line.split(",").map((c) => c.trim());
    const row = {};
    headers.forEach((h, i) => {
      row[h] = cols[i] ?? "";
    });
    return row;
  });
}

export default function App() {
  const [totalChf, setTotalChf] = useState(50000);
  const [rows, setRows] = useState([]);
  const [filter, setFilter] = useState("");
  const [status, setStatus] = useState("Showing core SIX/SWX targets");

  useEffect(() => {
    const base = import.meta.env.BASE_URL || "/";
    fetch(`${base}etf_scan_latest.csv`)
      .then((res) => (res.ok ? res.text() : Promise.reject(new Error("No CSV"))))
      .then((csvText) => {
        const parsed = parseCsv(csvText);
        if (parsed.length > 0) {
          setRows(parsed);
          setStatus(`Loaded ${parsed.length} rows from etf_scan_latest.csv`);
        }
      })
      .catch(() => {
        // Keep core fallback when CSV hasn't been generated yet
      });
  }, []);

  const handleFileUpload = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const parsed = parseCsv(String(reader.result || ""));
      setRows(parsed);
      setStatus(`Imported ${parsed.length} rows from ${file.name}`);
    };
    reader.readAsText(file);
  };

  const filteredCore = useMemo(() => {
    const q = filter.trim().toLowerCase();
    if (!q) return PORTFOLIO_CORE;
    return PORTFOLIO_CORE.filter(
      (item) =>
        item.ticker.toLowerCase().includes(q) ||
        item.name.toLowerCase().includes(q) ||
        item.category.toLowerCase().includes(q)
    );
  }, [filter]);

  return (
    <main
      style={{
        fontFamily: "system-ui, -apple-system, sans-serif",
        maxWidth: 960,
        margin: "32px auto",
        padding: "0 16px",
        color: "#111827",
      }}
    >
      <header style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
        <div>
          <h1 style={{ margin: 0, fontSize: 28 }}>ETF Lens</h1>
          <p style={{ margin: "4px 0 0", color: "#4b5563" }}>{status}</p>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <label style={{ fontSize: 14 }}>
            Portfolio (CHF):{" "}
            <input
              type="number"
              value={totalChf}
              onChange={(e) => setTotalChf(Number(e.target.value) || 0)}
              style={{ width: 110, padding: "6px 8px" }}
            />
          </label>
          <label
            style={{
              padding: "6px 12px",
              border: "1px solid #d1d5db",
              borderRadius: 6,
              cursor: "pointer",
              fontSize: 14,
            }}
          >
            Import CSV
            <input type="file" accept=".csv,text/csv" onChange={handleFileUpload} hidden />
          </label>
        </div>
      </header>

      <div style={{ marginTop: 16 }}>
        <input
          type="search"
          placeholder="Filter by ticker, ISIN, or sleeve..."
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          style={{ width: "100%", padding: "8px 12px", borderRadius: 6, border: "1px solid #d1d5db" }}
        />
      </div>

      <table style={{ width: "100%", borderCollapse: "collapse", marginTop: 20, fontSize: 14 }}>
        <thead>
          <tr style={{ borderBottom: "2px solid #e5e7eb", textAlign: "left" }}>
            <th style={{ padding: 8 }}>Ticker</th>
            <th style={{ padding: 8 }}>Instrument</th>
            <th style={{ padding: 8 }}>Sleeve</th>
            <th style={{ padding: 8, textAlign: "right" }}>Target %</th>
            <th style={{ padding: 8, textAlign: "right" }}>Target CHF</th>
          </tr>
        </thead>
        <tbody>
          {filteredCore.map((item) => (
            <tr key={item.ticker} style={{ borderBottom: "1px solid #f3f4f6" }}>
              <td style={{ padding: 8, fontWeight: 600 }}>{item.ticker}</td>
              <td style={{ padding: 8 }}>
                {item.name}
                <div style={{ fontSize: 12, color: "#6b7280" }}>{item.isin}</div>
              </td>
              <td style={{ padding: 8 }}>{item.category}</td>
              <td style={{ padding: 8, textAlign: "right" }}>{item.targetPct}%</td>
              <td style={{ padding: 8, textAlign: "right" }}>
                CHF {Math.round((totalChf * item.targetPct) / 100).toLocaleString()}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {rows.length > 0 && (
        <section style={{ marginTop: 28 }}>
          <h2 style={{ fontSize: 18 }}>Latest Scanner Rows ({rows.length})</h2>
          <pre style={{ background: "#f9fafb", padding: 12, borderRadius: 6, overflowX: "auto" }}>
            {JSON.stringify(rows.slice(0, 10), null, 2)}
          </pre>
        </section>
      )}
    </main>
  );
}
