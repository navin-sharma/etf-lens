const OWNER = "navin-sharma";
const REPO = "etf-lens";
const WORKFLOW_FILE = "scan-and-deploy.yml";
const TOKEN_KEY = "etf_lens_gh_pat";

export function getSavedToken() {
  return window.localStorage.getItem(TOKEN_KEY) || "";
}

export function saveToken(token) {
  const cleaned = token.trim();
  if (cleaned) {
    window.localStorage.setItem(TOKEN_KEY, cleaned);
  } else {
    window.localStorage.removeItem(TOKEN_KEY);
  }
}

export async function dispatchWorkflow({ token, mode = "scan", restoreSnapshot = "", portfolioChf = 50000 }) {
  const res = await fetch(
    `https://api.github.com/repos/${OWNER}/${REPO}/actions/workflows/${WORKFLOW_FILE}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        ref: "main",
        inputs: {
          mode,
          restore_snapshot: restoreSnapshot,
          portfolio_chf: String(portfolioChf),
        },
      }),
    }
  );
  if (!res.ok) {
    const body = await res.text();
    throw new Error(`Dispatch failed (${res.status}): ${body}`);
  }
}

export async function waitForLatestRun(token, { timeoutMs = 180000, pollMs = 5000, onStatus } = {}) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    await new Promise((r) => setTimeout(r, pollMs));
    const res = await fetch(
      `https://api.github.com/repos/${OWNER}/${REPO}/actions/workflows/${WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=1`,
      {
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: "application/vnd.github+json",
        },
      }
    );
    if (!res.ok) continue;
    const data = await res.json();
    const run = data.workflow_runs?.[0];
    if (!run) continue;
    if (onStatus) onStatus(run.status, run.conclusion, run.html_url);
    if (run.status === "completed") {
      return run;
    }
  }
  throw new Error("Timed out waiting for GitHub Actions run to complete.");
}
