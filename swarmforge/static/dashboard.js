"use strict";

// All calls go to the same server that served this page (no hard-coded hosts).
async function call(path, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  try {
    const res = await fetch(path, { ...options, signal: controller.signal });
    let body;
    try { body = await res.json(); } catch { body = { note: "Response was not JSON." }; }
    return { status: res.status, body };
  } catch (err) {
    return { status: 0, body: { error: err.name === "AbortError" ? "Timed out after 10s." : "Could not reach the server." } };
  } finally {
    clearTimeout(timer);
  }
}

function show(id, result) {
  const el = document.getElementById(id);
  el.textContent = `HTTP ${result.status || "—"}\n` + JSON.stringify(result.body, null, 2);
  el.hidden = false;
}

async function refresh() {
  show("health", await call("/readyz"));
  show("engine", await call("/engine"));
  show("agents", await call("/agents"));
  show("revenue", await call("/revenue"));
}

document.getElementById("deploy").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  show("deployResult", await call("/deploy", {
    method: "POST",
    headers: keyHeaders(),
    body: JSON.stringify({ dry_run: true }),
  }));
  button.disabled = false;
});

function keyHeaders() {
  const key = document.getElementById("key").value;
  const headers = { "Content-Type": "application/json" };
  if (key) headers["X-API-Key"] = key;
  return headers;
}

let currentRunId = null;

function showRun(result) {
  show("runResult", result);
  const waiting = result.status < 300 && result.body && result.body.status === "awaiting_approval";
  currentRunId = waiting ? result.body.id : null;
  document.getElementById("decision").hidden = !waiting;
}

async function decide(approve) {
  if (!currentRunId) return;
  const note = document.getElementById("note").value;
  showRun(await call(`/runs/${encodeURIComponent(currentRunId)}/decision`, {
    method: "POST",
    headers: keyHeaders(),
    body: JSON.stringify({ approve, note }),
  }));
}

document.getElementById("approve").addEventListener("click", () => decide(true));
document.getElementById("reject").addEventListener("click", () => decide(false));

document.getElementById("startRun").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  const goal = document.getElementById("goal").value;
  let result = await call("/runs", { method: "POST", headers: keyHeaders(), body: JSON.stringify({ goal }) });
  showRun(result);
  // Poll every 3 seconds for up to 15 minutes while the run is in progress.
  const id = result.body && result.body.id;
  for (let i = 0; id && result.status < 300 && result.body.status === "running" && i < 300; i++) {
    await new Promise((resolve) => setTimeout(resolve, 3000));
    result = await call(`/runs/${encodeURIComponent(id)}`, { headers: keyHeaders() });
    showRun(result);
  }
  show("engine", await call("/engine"));
  button.disabled = false;
});

document.getElementById("initLedger").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  show("ledgerResult", await call("/engine/ledger", { method: "POST", headers: keyHeaders() }));
  show("engine", await call("/engine"));
  button.disabled = false;
});

refresh();
