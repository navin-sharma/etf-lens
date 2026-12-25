import React, { useEffect, useMemo, useState } from "react";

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

function downloadText(filename, content, mime = "text/csv;charset=utf-8") {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export default function App() {
  const [totalChf, setTotalChf] = useState(50000);
  const [rows, setRows] = useState([]);
  const [historyIndex, setHistoryIndex] = useState([]);
  const [activeSnapshot, setActiveSnapshot] = useState("latest");
  const [filter, setFilter] = useState("");
  const [status, setStatus] = useState("Discovering latest snapshot...");

  const base = import.meta.env.BASE_URL || "/";

  const loadSnapshotFile = async (relativePath, label, snapId) => {
    const res = await fetch(`${base}${relativePath}?t=${Date.now()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const csvText = await res.text();
    const parsed = parseCsv(csvText);
    setRows(parsed);
    setActiveSnapshot(snapId);
    setStatus(`${label} (${parsed.length} ETFs)`);
  };

  useEffect(() => {
    (async () => {
      try {
        const idxRes = await fetch(`${base}history/index.json?t=${Date.now()}`);
        if (idxRes.ok) {
          const idx = await idxRes.json();
          if (Array.isArray(idx)) setHistoryIndex(idx);
        }
      } catch {
        // Ignore missing index on first run
      }
      try {
        await loadSnapshotFile("etf_scan_latest.csv", "Active snapshot", "latest");
      } catch {
        setStatus("No snapshot found yet — run ETF Scan and Deploy to discover ETFs.");
      }
    })();
  }, [base]);

  const handleFileUpload = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const parsed = parseCsv(String(reader.result || ""));
      setRows(parsed);
      setActiveSnapshot(file.name);
      setStatus(`Loaded local file ${file.name} (${parsed.length} ETFs)`);
    };
    reader.readAsText(file);
  };

  const restoreCommand = useMemo(() => {
    if (!activeSnapshot || activeSnapshot === "latest") return "";
    const cleanId = activeSnapshot.replace(/^scan_/, "").replace(/\.csv$/, "");
    return `python3 etf_scanner.py --restore ${cleanId} && git add -A && git commit -m "restore: ${cleanId}" && git push`;
  }, [activeSnapshot]);

  const filteredRows = useMemo(() => {
    const q = filter.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((r) =>
      Object.values(r).some((v) => String(v).toLowerCase().includes(q))
    );
  }, [rows, filter]);

  return (
    <main
      style={{
        fontFamily: "system-ui, -apple-system, sans-serif",
        maxWidth: 1160,
        margin: "32px auto",
        padding: "0 16px",
        color: "#111827",
      }}
    >
      <header style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
        <div>
          <h1 style={{ margin: 0, fontSize: 28 }}>ETF Lens</h1>
          <p style={{ margin: "4px 0 0", color: "#4b5563" }}>
            {status} · Snapshot: <strong>{activeSnapshot}</strong>
          </p>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <label style={{ fontSize: 14 }}>
            Portfolio (CHF):{" "}
            <input
              type="number"
              value={totalChf}
              onChange={(e) => setTotalChf(Number(e.target.value) || 0)}
              style={{ width: 110, padding: "6px 8px" }}
            />
          </label>
          <select
            value={activeSnapshot}
            onChange={async (e) => {
              const val = e.target.value;
              if (val === "latest") {
                await loadSnapshotFile("etf_scan_latest.csv", "Active snapshot", "latest");
                return;
              }
              const item = historyIndex.find((h) => h.snapshot_id === val);
              if (item?.public_file || item?.file) {
                await loadSnapshotFile(
                  item.public_file || item.file,
                  `Point-in-time ${item.created_utc || val}`,
                  val
                );
              }
            }}
            style={{ padding: "6px 10px", borderRadius: 6, border: "1px solid #d1d5db" }}
          >
            <option value="latest">Latest (Active)</option>
            {historyIndex.map((h) => (
              <option key={`${h.snapshot_id}-${h.event}`} value={h.snapshot_id}>
                {h.snapshot_id} ({h.event || "scan"})
              </option>
            ))}
          </select>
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

      {restoreCommand && (
        <section
          style={{
            marginTop: 14,
            padding: 12,
            background: "#fffbeb",
            border: "1px solid #f59e0b",
            borderRadius: 8,
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          <div style={{ fontSize: 13 }}>
            Viewing historical snapshot <strong>{activeSnapshot}</strong>. Restore to repo &amp; Pages:
            <code style={{ display: "block", marginTop: 4 }}>{restoreCommand}</code>
          </div>
          <button
            type="button"
            onClick={() => downloadText(`restore_${activeSnapshot}.json`, JSON.stringify(rows, null, 2), "application/json")}
            style={{ padding: "6px 12px", borderRadius: 6, border: "1px solid #b45309", cursor: "pointer" }}
          >
            Export Snapshot JSON
          </button>
        </section>
      )}

      <div style={{ marginTop: 16 }}>
        <input
          type="search"
          placeholder="Filter discovered ETFs by ticker, name, sleeve, or query..."
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          style={{ width: "100%", padding: "8px 12px", borderRadius: 6, border: "1px solid #d1d5db" }}
        />
      </div>

      <table style={{ width: "100%", borderCollapse: "collapse", marginTop: 20, fontSize: 14 }}>
        <thead>
          <tr style={{ borderBottom: "2px solid #e5e7eb", textAlign: "left" }}>
            <th style={{ padding: 8 }}>Ticker</th>
            <th style={{ padding: 8 }}>Discovered ETF</th>
            <th style={{ padding: 8 }}>Sleeve</th>
            <th style={{ padding: 8, textAlign: "right" }}>Weight</th>
            <th style={{ padding: 8, textAlign: "right" }}>Target CHF</th>
            <th style={{ padding: 8, textAlign: "right" }}>Last Close</th>
            <th style={{ padding: 8, textAlign: "right" }}>CHF Price</th>
            <th style={{ padding: 8, textAlign: "right" }}>Est. Shares</th>
          </tr>
        </thead>
        <tbody>
          {filteredRows.map((r, i) => {
            const weight = Number(r.target_weight) || 0;
            const targetChf = totalChf * weight;
            const priceChf = Number(r.price_chf);
            const estShares =
              Number.isFinite(priceChf) && priceChf > 0
                ? (targetChf / priceChf).toFixed(2)
                : r.est_shares || "—";

            return (
              <tr key={`${r.yf_ticker || r.ticker}-${i}`} style={{ borderBottom: "1px solid #f3f4f6" }}>
                <td style={{ padding: 8, fontWeight: 600 }}>{r.ticker}</td>
                <td style={{ padding: 8 }}>
                  {r.name}
                  <div style={{ fontSize: 12, color: "#6b7280" }}>
                    {r.yf_ticker} · via "{r.discovered_via}"
                  </div>
                </td>
                <td style={{ padding: 8 }}>{r.sleeve}</td>
                <td style={{ padding: 8, textAlign: "right" }}>{(weight * 100).toFixed(1)}%</td>
                <td style={{ padding: 8, textAlign: "right" }}>CHF {Math.round(targetChf).toLocaleString()}</td>
                <td style={{ padding: 8, textAlign: "right" }}>
                  {r.last_close ? `${r.last_close} ${r.currency || ""}`.trim() : "—"}
                </td>
                <td style={{ padding: 8, textAlign: "right" }}>
                  {r.price_chf ? Number(r.price_chf).toFixed(2) : "—"}
                </td>
                <td style={{ padding: 8, textAlign: "right" }}>{estShares}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </main>
  );
}
