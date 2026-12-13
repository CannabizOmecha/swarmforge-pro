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
  show("agents", await call("/agents"));
  show("revenue", await call("/revenue"));
}

document.getElementById("deploy").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  const key = document.getElementById("key").value;
  const headers = { "Content-Type": "application/json" };
  if (key) headers["X-API-Key"] = key;
  show("deployResult", await call("/deploy", {
    method: "POST",
    headers,
    body: JSON.stringify({ dry_run: true }),
  }));
  button.disabled = false;
});

refresh();
