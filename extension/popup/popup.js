const serverUrlInput = document.getElementById("server-url");
const apiKeyInput = document.getElementById("api-key");
const siteDomainEl = document.getElementById("site-domain");
const apiCountEl = document.getElementById("api-count");
const recStatusEl = document.getElementById("rec-status");
const toggleRecBtn = document.getElementById("toggle-rec");
const pushBtn = document.getElementById("push-usapi");
const downloadBtn = document.getElementById("download-json");
const outputEl = document.getElementById("output");

let activeTab = null;
let isRecording = false;

function showOutput(text) {
  outputEl.textContent = text;
  outputEl.classList.remove("hidden");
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
  toggleRecBtn.textContent = isRecording ? "Stop Recording" : "Start Recording APIs";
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
  serverUrlInput.value = saved.usapiServerUrl || "http://localhost:8000";
  apiKeyInput.value = saved.usapiApiKey || "";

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
    showOutput("Error: Enter your USAPI API Key first.");
    return;
  }

  chrome.storage.local.set({ usapiServerUrl: serverUrl, usapiApiKey: apiKey });
  showOutput("Packaging session, APIs, and semantic DOM map...");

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
    showOutput(
      `Ready! Site: ${data.website.slug} | Operations: ${data.operations_compiled} | OpenAPI: ${serverUrl}${data.openapi_url}`
    );
  } catch (err) {
    showOutput(`Connection failed: ${err.message}`);
  }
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
