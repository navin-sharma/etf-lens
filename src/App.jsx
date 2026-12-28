import { useCallback, useEffect, useMemo, useState } from "react";
import {
  dispatchWorkflow,
  getSavedToken,
  saveToken,
  waitForLatestRun,
} from "./githubDispatch";

function parseCsvLine(line) {
  const result = [];
  let current = "";
  let inQuotes = false;

  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (ch === '"') {
      if (inQuotes && line[i + 1] === '"') {
        current += '"';
        i += 1;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (ch === "," && !inQuotes) {
      result.push(current);
      current = "";
    } else {
      current += ch;
    }
  }
  result.push(current);
  return result;
}

function parseCsv(text) {
  const lines = text
    .split(/\r?\n/)
    .map((l) => l.trimEnd())
    .filter(Boolean);
  if (lines.length < 2) return [];

  const headers = parseCsvLine(lines[0]).map((h) => h.trim());
  return lines.slice(1).map((line) => {
    const values = parseCsvLine(line);
    const row = {};
    headers.forEach((h, idx) => {
      row[h] = values[idx] !== undefined ? values[idx].trim() : "";
    });
    return row;
  });
}

function formatNum(value, decimals = 2) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  return n.toLocaleString("en-CH", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function formatPct(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  return `${(n * 100).toFixed(1)}%`;
}

export default function App() {
  const [history, setHistory] = useState([]);
  const [selectedSnapshot, setSelectedSnapshot] = useState("latest");
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [portfolioChf, setPortfolioChf] = useState(50000);

  // GitHub Actions dispatch state
  const [tokenInput, setTokenInput] = useState(() => getSavedToken());
  const [tokenSaved, setTokenSaved] = useState(() => Boolean(getSavedToken()));
  const [showTokenPanel, setShowTokenPanel] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionStatus, setActionStatus] = useState("");
  const [actionUrl, setActionUrl] = useState("");

  const loadData = useCallback(async (snapshotId = "latest") => {
    setLoading(true);
    setError("");
    try {
      const bust = `?t=${Date.now()}`;
      const idxRes = await fetch(`./history/index.json${bust}`);
      let idxData = [];
      if (idxRes.ok) {
        const parsed = await idxRes.json();
        if (Array.isArray(parsed)) idxData = parsed;
      }
      setHistory(idxData);

      let csvPath = `./etf_scan_latest.csv${bust}`;
      if (snapshotId !== "latest") {
        const entry = idxData.find((item) => item.snapshot_id === snapshotId);
        if (entry?.public_file) {
          csvPath = `./${entry.public_file.replace(/^\.?\//, "")}${bust}`;
        } else if (entry?.file) {
          csvPath = `./${entry.file.replace(/^\.?\//, "")}${bust}`;
        } else {
          csvPath = `./history/snapshots/scan_${snapshotId}.csv${bust}`;
        }
      }

      const csvRes = await fetch(csvPath);
      if (!csvRes.ok) {
        throw new Error(`Could not load CSV (${csvRes.status}) from ${csvPath}`);
      }
      const csvText = await csvRes.text();
      setRows(parseCsv(csvText));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setRows([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData(selectedSnapshot);
  }, [loadData, selectedSnapshot]);

  const sleeveSummary = useMemo(() => {
    const map = new Map();
    for (const r of rows) {
      const sleeve = r.sleeve || "Unclassified";
      const weight = Number(r.target_weight) || 0;
      const targetChf = Number(r.target_chf) || 0;
      const prev = map.get(sleeve) || { sleeve, weight: 0, targetChf: 0, count: 0 };
      map.set(sleeve, {
        sleeve,
        weight: prev.weight + weight,
        targetChf: prev.targetChf + targetChf,
        count: prev.count + 1,
      });
    }
    return Array.from(map.values()).sort((a, b) => b.weight - a.weight);
  }, [rows]);

  const totals = useMemo(() => {
    const totalChf = rows.reduce((sum, r) => sum + (Number(r.target_chf) || 0), 0);
    const totalWeight = rows.reduce((sum, r) => sum + (Number(r.target_weight) || 0), 0);
    const updatedUtc = rows[0]?.updated_utc || "";
    const activeSnapshotId = rows[0]?.snapshot_id || "";
    return { totalChf, totalWeight, updatedUtc, activeSnapshotId };
  }, [rows]);

  const handleSaveToken = () => {
    saveToken(tokenInput);
    const exists = Boolean(tokenInput.trim());
    setTokenSaved(exists);
    setActionStatus(exists ? "GitHub PAT saved locally in browser storage." : "GitHub PAT cleared.");
  };

  const handleTrigger = async (mode) => {
    const activeToken = tokenInput.trim() || getSavedToken();
    if (!activeToken) {
      setShowTokenPanel(true);
      setActionStatus("Enter a fine-grained GitHub PAT (Actions: Read and write) first.");
      return;
    }

    if (mode === "restore" && selectedSnapshot === "latest") {
      setActionStatus("Select a historical snapshot from the dropdown before restoring.");
      return;
    }

    setActionBusy(true);
    setActionUrl("");
    setActionStatus(
      mode === "restore"
        ? `Dispatching restore for ${selectedSnapshot}...`
        : "Dispatching criteria-based ETF discovery..."
    );

    try {
      await dispatchWorkflow({
        token: activeToken,
        mode,
        restoreSnapshot: mode === "restore" ? selectedSnapshot : "",
        portfolioChf,
      });

      setActionStatus("Workflow dispatched. Waiting for GitHub Actions run...");

      const run = await waitForLatestRun(activeToken, {
        onStatus: (status, conclusion, url) => {
          if (url) setActionUrl(url);
          setActionStatus(
            conclusion
              ? `Run ${status}: ${conclusion}`
              : `Run status: ${status}...`
          );
        },
      });

      if (run.conclusion === "success") {
        setActionStatus("Workflow succeeded. Refreshing data from GitHub Pages...");
        // Brief pause for Pages CDN propagation
        await new Promise((r) => setTimeout(r, 4000));
        setSelectedSnapshot("latest");
        await loadData("latest");
        setActionStatus("Dashboard refreshed with the latest snapshot.");
      } else {
        setActionStatus(`Workflow finished with conclusion: ${run.conclusion || "unknown"}`);
      }
    } catch (err) {
      setActionStatus(err instanceof Error ? err.message : String(err));
    } finally {
      setActionBusy(false);
    }
  };

  return (
    <div style={styles.page}>
      <header style={styles.header}>
        <div>
          <h1 style={styles.title}>ETF Lens</h1>
          <p style={styles.subtitle}>
            Criteria-driven UCITS ETF discovery &amp; point-in-time snapshot dashboard
          </p>
        </div>

        <div style={styles.headerActions}>
          <button
            type="button"
            style={styles.secondaryBtn}
            onClick={() => setShowTokenPanel((v) => !v)}
          >
            {tokenSaved ? "PAT Connected" : "Set GitHub PAT"}
          </button>
          <button
            type="button"
            style={styles.primaryBtn}
            disabled={actionBusy}
            onClick={() => handleTrigger("scan")}
          >
            {actionBusy ? "Running..." : "Run Discovery"}
          </button>
        </div>
      </header>

      {showTokenPanel && (
        <section style={styles.panel}>
          <div style={styles.panelRow}>
            <label style={styles.label}>
              Fine-grained GitHub PAT (stored only in browser localStorage)
            </label>
            <input
              type="password"
              value={tokenInput}
              onChange={(e) => setTokenInput(e.target.value)}
              placeholder="github_pat_..."
              style={styles.input}
            />
            <button type="button" style={styles.secondaryBtn} onClick={handleSaveToken}>
              Save Token
            </button>
            <button
              type="button"
              style={styles.ghostBtn}
              onClick={() => {
                setTokenInput("");
                saveToken("");
                setTokenSaved(false);
                setActionStatus("GitHub PAT cleared.");
              }}
            >
              Clear
            </button>
          </div>
          <p style={styles.hint}>
            Scope: repository <strong>navin-sharma/etf-lens</strong> only &middot; Repository
            permissions: <strong>Actions: Read and write</strong>.
          </p>
        </section>
      )}

      <section style={styles.toolbar}>
        <div style={styles.controlGroup}>
          <label style={styles.label}>Snapshot</label>
          <select
            value={selectedSnapshot}
            onChange={(e) => setSelectedSnapshot(e.target.value)}
            style={styles.select}
          >
            <option value="latest">Latest (etf_scan_latest.csv)</option>
            {history.map((entry) => (
              <option key={`${entry.snapshot_id}-${entry.event}`} value={entry.snapshot_id}>
                {entry.snapshot_id} ({entry.event}
                {entry.row_count ? ` · ${entry.row_count} ETFs` : ""})
              </option>
            ))}
          </select>
          <button
            type="button"
            style={styles.secondaryBtn}
            disabled={actionBusy || selectedSnapshot === "latest"}
            onClick={() => handleTrigger("restore")}
          >
            Restore Selected
          </button>
        </div>

        <div style={styles.controlGroup}>
          <label style={styles.label}>Portfolio (CHF)</label>
          <input
            type="number"
            min="1000"
            step="1000"
            value={portfolioChf}
            onChange={(e) => setPortfolioChf(Number(e.target.value) || 50000)}
            style={{ ...styles.input, width: 120 }}
          />
          <button
            type="button"
            style={styles.ghostBtn}
            disabled={loading}
            onClick={() => loadData(selectedSnapshot)}
          >
            Refresh View
          </button>
        </div>
      </section>

      {actionStatus && (
        <div style={styles.statusBanner}>
          <span>{actionStatus}</span>
          {actionUrl && (
            <a href={actionUrl} target="_blank" rel="noreferrer" style={styles.link}>
              View Run &rarr;
            </a>
          )}
        </div>
      )}

      {error && <div style={styles.errorBanner}>{error}</div>}

      <section style={styles.kpiGrid}>
        <div style={styles.card}>
          <div style={styles.cardLabel}>Active Snapshot</div>
          <div style={styles.cardValue}>{totals.activeSnapshotId || "—"}</div>
        </div>
        <div style={styles.card}>
          <div style={styles.cardLabel}>Discovered ETFs</div>
          <div style={styles.cardValue}>{rows.length}</div>
        </div>
        <div style={styles.card}>
          <div style={styles.cardLabel}>Total Target</div>
          <div style={styles.cardValue}>CHF {formatNum(totals.totalChf, 0)}</div>
        </div>
        <div style={styles.card}>
          <div style={styles.cardLabel}>Last Updated (UTC)</div>
          <div style={styles.cardValueSmall}>
            {totals.updatedUtc ? totals.updatedUtc.replace("T", " ").slice(0, 19) : "—"}
          </div>
        </div>
      </section>

      {sleeveSummary.length > 0 && (
        <section style={styles.panel}>
          <h2 style={styles.sectionTitle}>Sleeve Allocation</h2>
          <div style={styles.sleeveList}>
            {sleeveSummary.map((s) => (
              <div key={s.sleeve} style={styles.sleeveItem}>
                <div style={styles.sleeveHeader}>
                  <span>
                    {s.sleeve} <span style={styles.muted}>({s.count})</span>
                  </span>
                  <span>
                    {formatPct(s.weight)} &middot; CHF {formatNum(s.targetChf, 0)}
                  </span>
                </div>
                <div style={styles.barTrack}>
                  <div
                    style={{
                      ...styles.barFill,
                      width: `${Math.min(100, Math.max(0, s.weight * 100))}%`,
                    }}
                  />
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      <section style={styles.panel}>
        <h2 style={styles.sectionTitle}>Discovered Holdings</h2>
        {loading ? (
          <p style={styles.muted}>Loading snapshot data...</p>
        ) : rows.length === 0 ? (
          <p style={styles.muted}>No ETF rows found in the selected snapshot.</p>
        ) : (
          <div style={styles.tableWrap}>
            <table style={styles.table}>
              <thead>
                <tr>
                  <th style={styles.th}>Ticker</th>
                  <th style={styles.th}>Name</th>
                  <th style={styles.th}>Sleeve</th>
                  <th style={styles.thRight}>Ccy</th>
                  <th style={styles.thRight}>Last</th>
                  <th style={styles.thRight}>Price (CHF)</th>
                  <th style={styles.thRight}>Weight</th>
                  <th style={styles.thRight}>Target (CHF)</th>
                  <th style={styles.thRight}>Est. Shares</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={`${r.yf_ticker || r.ticker}-${i}`} style={styles.tr}>
                    <td style={styles.tdMono}>{r.ticker || r.yf_ticker || "—"}</td>
                    <td style={styles.td}>{r.name || "—"}</td>
                    <td style={styles.td}>{r.sleeve || "—"}</td>
                    <td style={styles.tdRight}>{r.currency || "—"}</td>
                    <td style={styles.tdRight}>{formatNum(r.last_close, 2)}</td>
                    <td style={styles.tdRight}>{formatNum(r.price_chf, 2)}</td>
                    <td style={styles.tdRight}>{formatPct(r.target_weight)}</td>
                    <td style={styles.tdRight}>{formatNum(r.target_chf, 0)}</td>
                    <td style={styles.tdRight}>{formatNum(r.est_shares, 2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

const styles = {
  page: {
    fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
    maxWidth: 1180,
    margin: "0 auto",
    padding: "24px 20px 60px",
    color: "#e6edf3",
    backgroundColor: "#0d1117",
    minHeight: "100vh",
  },
  header: {
    display: "flex",
    justifyContent: "space-between",
    alignItems: "center",
    flexWrap: "wrap",
    gap: 16,
    marginBottom: 20,
  },
  title: { margin: 0, fontSize: 28, fontWeight: 700, letterSpacing: "-0.02em" },
  subtitle: { margin: "4px 0 0", color: "#8b949e", fontSize: 14 },
  headerActions: { display: "flex", gap: 10, alignItems: "center" },
  toolbar: {
    display: "flex",
    justifyContent: "space-between",
    flexWrap: "wrap",
    gap: 12,
    marginBottom: 16,
  },
  controlGroup: { display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" },
  panel: {
    background: "#161b22",
    border: "1px solid #30363d",
    borderRadius: 10,
    padding: 16,
    marginBottom: 16,
  },
  panelRow: { display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" },
  label: { fontSize: 13, color: "#8b949e" },
  hint: { margin: "8px 0 0", fontSize: 12, color: "#8b949e" },
  input: {
    background: "#0d1117",
    border: "1px solid #30363d",
    borderRadius: 6,
    color: "#e6edf3",
    padding: "7px 10px",
    fontSize: 13,
    minWidth: 220,
  },
  select: {
    background: "#0d1117",
    border: "1px solid #30363d",
    borderRadius: 6,
    color: "#e6edf3",
    padding: "7px 10px",
    fontSize: 13,
  },
  primaryBtn: {
    background: "#238636",
    border: "1px solid #2ea043",
    borderRadius: 6,
    color: "#fff",
    padding: "8px 14px",
    fontSize: 13,
    fontWeight: 600,
    cursor: "pointer",
  },
  secondaryBtn: {
    background: "#21262d",
    border: "1px solid #30363d",
    borderRadius: 6,
    color: "#e6edf3",
    padding: "8px 12px",
    fontSize: 13,
    cursor: "pointer",
  },
  ghostBtn: {
    background: "transparent",
    border: "1px solid #30363d",
    borderRadius: 6,
    color: "#8b949e",
    padding: "8px 12px",
    fontSize: 13,
    cursor: "pointer",
  },
  statusBanner: {
    display: "flex",
    justifyContent: "space-between",
    alignItems: "center",
    background: "#1f2937",
    border: "1px solid #388bfd",
    borderRadius: 8,
    padding: "10px 14px",
    marginBottom: 16,
    fontSize: 13,
  },
  errorBanner: {
    background: "#3d1a1f",
    border: "1px solid #f85149",
    borderRadius: 8,
    padding: "10px 14px",
    marginBottom: 16,
    fontSize: 13,
    color: "#ffb4b0",
  },
  link: { color: "#58a6ff", textDecoration: "none", fontWeight: 600 },
  kpiGrid: {
    display: "grid",
    gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))",
    gap: 12,
    marginBottom: 16,
  },
  card: {
    background: "#161b22",
    border: "1px solid #30363d",
    borderRadius: 10,
    padding: 14,
  },
  cardLabel: { fontSize: 12, color: "#8b949e", marginBottom: 6 },
  cardValue: { fontSize: 20, fontWeight: 700 },
  cardValueSmall: { fontSize: 15, fontWeight: 600 },
  sectionTitle: { margin: "0 0 12px", fontSize: 16, fontWeight: 600 },
  sleeveList: { display: "flex", flexDirection: "column", gap: 10 },
  sleeveItem: { display: "flex", flexDirection: "column", gap: 4 },
  sleeveHeader: { display: "flex", justifyContent: "space-between", fontSize: 13 },
  barTrack: {
    height: 8,
    borderRadius: 999,
    background: "#0d1117",
    overflow: "hidden",
    border: "1px solid #30363d",
  },
  barFill: { height: "100%", background: "#58a6ff", borderRadius: 999 },
  muted: { color: "#8b949e" },
  tableWrap: { overflowX: "auto" },
  table: { width: "100%", borderCollapse: "collapse", fontSize: 13 },
  th: {
    textAlign: "left",
    padding: "8px 10px",
    borderBottom: "1px solid #30363d",
    color: "#8b949e",
    fontWeight: 600,
    whiteSpace: "nowrap",
  },
  thRight: {
    textAlign: "right",
    padding: "8px 10px",
    borderBottom: "1px solid #30363d",
    color: "#8b949e",
    fontWeight: 600,
    whiteSpace: "nowrap",
  },
  tr: { borderBottom: "1px solid #21262d" },
  td: { padding: "8px 10px", verticalAlign: "top" },
  tdMono: {
    padding: "8px 10px",
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
    fontWeight: 600,
    color: "#79c0ff",
    whiteSpace: "nowrap",
  },
  tdRight: { padding: "8px 10px", textAlign: "right", whiteSpace: "nowrap" },
};
