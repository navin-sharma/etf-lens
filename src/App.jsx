import { useEffect } from "react";

// Inside App(), assuming setRows is your screener state setter:
useEffect(() => {
  let active = true;
  fetch(`${import.meta.env.BASE_URL}etf_scan_latest.csv`, { cache: "no-store" })
    .then((res) => (res.ok ? res.text() : Promise.reject(new Error("No CSV"))))
    .then((csvText) => {
      if (!active || !csvText.trim()) return;
      // Replace parseCsvText with your existing CSV importer parser function
      const parsed = typeof parseCsvText === "function" ? parseCsvText(csvText) : null;
      if (Array.isArray(parsed) && parsed.length > 0) {
        setRows(parsed);
      }
    })
    .catch(() => {
      // Keep built-in sample dataset on first deploy before first scan
    });
  return () => {
    active = false;
  };
}, []);
