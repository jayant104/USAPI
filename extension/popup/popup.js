const serverUrlInput = document.getElementById("server-url");
const apiKeyInput = document.getElementById("api-key");
const siteDomainEl = document.getElementById("site-domain");
const connPillEl = document.getElementById("conn-pill");
const apiCountEl = document.getElementById("api-count");
const recStatusEl = document.getElementById("rec-status");
const toggleRecBtn = document.getElementById("toggle-rec");
const pushBtn = document.getElementById("push-usapi");
const copyAiBtn = document.getElementById("copy-ai");
const downloadBtn = document.getElementById("download-json");
const outputEl = document.getElementById("output");

let activeTab = null;
let isRecording = false;
let lastAiPrompt = "";

function showOutput(text) {
  outputEl.textContent = text;
  outputEl.classList.remove("hidden");
}

async function autoConnectLocal(serverUrl) {
  try {
    const res = await fetch(`${serverUrl}/v1/local/bootstrap`);
    if (res.ok) {
      const data = await res.json();
      if (data.api_key) {
        apiKeyInput.value = data.api_key;
        chrome.storage.local.set({ usapiServerUrl: serverUrl, usapiApiKey: data.api_key });
      }
      connPillEl.textContent = "Connected to local USAPI (Auto-ready)";
      return;
    }
  } catch {}
  connPillEl.textContent = apiKeyInput.value
    ? "API Key saved — ready"
    : "Start local USAPI or paste API Key below";
}

async function refreshStatus() {
  if (!activeTab) return;
  const res = await chrome.runtime.sendMessage({
    type: "USAPI_GET_STATUS",
    tabId: activeTab.id,
  });
  isRecording = Boolean(res?.recording);
  apiCountEl.textContent = String(res?.apiCount || 0);
  recStatusEl.textContent = isRecording ? "Recording" : "Idle";
  recStatusEl.className = `stat-value ${isRecording ? "recording" : "idle"}`;
  toggleRecBtn.textContent = isRecording ? "Stop Recording" : "1. Start Recording APIs";
}

async function init() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  activeTab = tab;
  try {
    siteDomainEl.textContent = new URL(tab.url).hostname;
  } catch {
    siteDomainEl.textContent = "Unsupported tab";
  }

  const saved = await chrome.storage.local.get(["usapiServerUrl", "usapiApiKey"]);
  const serverUrl = (saved.usapiServerUrl || "http://localhost:8000").replace(/\/+$/, "");
  serverUrlInput.value = serverUrl;
  apiKeyInput.value = saved.usapiApiKey || "";

  await autoConnectLocal(serverUrl);
  await refreshStatus();
}

serverUrlInput.addEventListener("change", () => {
  chrome.storage.local.set({ usapiServerUrl: serverUrlInput.value.trim() });
});

apiKeyInput.addEventListener("change", () => {
  chrome.storage.local.set({ usapiApiKey: apiKeyInput.value.trim() });
});

toggleRecBtn.addEventListener("click", async () => {
  if (!activeTab) return;
  if (isRecording) {
    await chrome.runtime.sendMessage({ type: "USAPI_STOP_RECORDING", tabId: activeTab.id });
  } else {
    await chrome.runtime.sendMessage({
      type: "USAPI_START_RECORDING",
      tabId: activeTab.id,
      domain: siteDomainEl.textContent,
    });
  }
  await refreshStatus();
});

pushBtn.addEventListener("click", async () => {
  if (!activeTab) return;
  const serverUrl = (serverUrlInput.value || "http://localhost:8000").replace(/\/+$/, "");
  const apiKey = apiKeyInput.value.trim();
  if (!apiKey) {
    showOutput("Error: Start local USAPI server or enter API Key in Settings.");
    return;
  }

  chrome.storage.local.set({ usapiServerUrl: serverUrl, usapiApiKey: apiKey });
  showOutput("Building fast API & semantic map...");

  const built = await chrome.runtime.sendMessage({
    type: "USAPI_BUILD_PACKAGE",
    tabId: activeTab.id,
  });

  try {
    const resp = await fetch(`${serverUrl}/v1/discovery/import`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${apiKey}`,
      },
      body: JSON.stringify(built.payload),
    });
    const data = await resp.json();
    if (!resp.ok) {
      showOutput(`Import failed (${resp.status}): ${data.detail || JSON.stringify(data)}`);
      return;
    }

    const slug = data.website.slug;
    const ops = data.operations || [];
    const opsList = ops.slice(0, 8).join(", ") + (ops.length > 8 ? ` (+${ops.length - 8} more)` : "");
    lastAiPrompt = [
      `Use USAPI at ${serverUrl} for ${data.website.domain} (slug: ${slug}).`,
      `API Key: ${apiKey}`,
      `1) Instant Captured Page Data (text/phones/emails): GET ${serverUrl}/v1/site/${slug}/snapshot`,
      `2) Universal Web Actions (extract, research_batch, interact+scroll, upload, download): POST ${serverUrl}/v1/web`,
      `   Example: {"action":"extract","website":"${slug}","url":"${activeTab.url}"}`,
      `3) MCP Endpoint: ${serverUrl}/mcp (tool: usapi_web)`,
      ops.length ? `4) Captured APIs: ${opsList}` : "",
    ]
      .filter(Boolean)
      .join("\n");

    copyAiBtn.classList.remove("hidden");
    showOutput(`Ready! ${data.operations_compiled} APIs compiled for ${slug}. Click button #3 to copy for your AI Agent.`);
  } catch (err) {
    showOutput(`Connection failed: ${err.message}`);
  }
});

copyAiBtn.addEventListener("click", async () => {
  if (!lastAiPrompt) return;
  await navigator.clipboard.writeText(lastAiPrompt);
  copyAiBtn.textContent = "Copied! Paste into your AI Agent";
  setTimeout(() => {
    copyAiBtn.textContent = "3. Copy Prompt & Key for AI Agent";
  }, 2500);
});

downloadBtn.addEventListener("click", async () => {
  if (!activeTab) return;
  const built = await chrome.runtime.sendMessage({
    type: "USAPI_BUILD_PACKAGE",
    tabId: activeTab.id,
  });
  const blob = new Blob([JSON.stringify(built.payload, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${siteDomainEl.textContent}-usapi-blueprint.json`;
  a.click();
  URL.revokeObjectURL(url);
});

init();
