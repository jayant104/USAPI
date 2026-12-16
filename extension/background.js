// USAPI Background Service Worker — Network API Recorder & Session Packager

const STATIC_EXT_RE = /\.(css|js|mjs|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|eot|map)(\?|$)/i;
const NOISE_HOST_RE = /(google-analytics\.com|googletagmanager\.com|doubleclick\.net|facebook\.net|hotjar\.com|sentry\.io|play\.google\.com)/i;
const NOISE_PATH_RE = /(log204|gen_204|\/maps\/vt|vt\/pb|vt\/stream|pinlet|passiveassist|survey\/event|cleardot|metrics)/i;

// tabId -> { recording: boolean, domain: string, calls: Map<string, object> }
const tabState = new Map();

function getTabState(tabId) {
  if (!tabState.has(tabId)) {
    tabState.set(tabId, { recording: false, domain: "", calls: new Map() });
  }
  return tabState.get(tabId);
}

function shouldCapture(url) {
  if (!url || (!url.startsWith("http://") && !url.startsWith("https://"))) return false;
  if (STATIC_EXT_RE.test(url)) return false;
  if (NOISE_PATH_RE.test(url)) return false;
  try {
    const parsed = new URL(url);
    if (NOISE_HOST_RE.test(parsed.hostname)) return false;
  } catch {
    return false;
  }
  return true;
}

function endpointSignature(method, rawUrl) {
  try {
    const u = new URL(rawUrl);
    return `${method.toUpperCase()} ${u.origin}${u.pathname}`;
  } catch {
    return `${method.toUpperCase()} ${rawUrl}`;
  }
}

chrome.webRequest.onBeforeRequest.addListener(
  (details) => {
    if (details.tabId < 0) return;
    if (details.type !== "xmlhttprequest" && details.type !== "fetch") return;
    const state = getTabState(details.tabId);
    if (!state.recording || !shouldCapture(details.url)) return;

    const sig = endpointSignature(details.method, details.url);
    const parsed = new URL(details.url);
    const queryParams = {};
    for (const [k, v] of parsed.searchParams.entries()) {
      queryParams[k] = v;
    }

    let requestBody = null;
    if (details.requestBody?.raw?.[0]?.bytes) {
      try {
        const text = new TextDecoder().decode(details.requestBody.raw[0].bytes);
        requestBody = JSON.parse(text);
      } catch {
        requestBody = null;
      }
    } else if (details.requestBody?.formData) {
      requestBody = details.requestBody.formData;
    }

    const existing = state.calls.get(sig) || {
      method: details.method.toUpperCase(),
      url: `${parsed.origin}${parsed.pathname}`,
      query_params: queryParams,
      request_body: requestBody,
      headers: {},
      sample_status: null,
      sample_response: null,
      hit_count: 0,
    };
    existing.hit_count += 1;
    if (Object.keys(queryParams).length > 0) existing.query_params = queryParams;
    if (requestBody !== null) existing.request_body = requestBody;
    state.calls.set(sig, existing);
  },
  { urls: ["<all_urls>"] },
  ["requestBody"]
);

chrome.webRequest.onBeforeSendHeaders.addListener(
  (details) => {
    if (details.tabId < 0) return;
    if (details.type !== "xmlhttprequest" && details.type !== "fetch") return;
    const state = getTabState(details.tabId);
    if (!state.recording || !shouldCapture(details.url)) return;

    const sig = endpointSignature(details.method, details.url);
    const existing = state.calls.get(sig);
    if (!existing) return;

    const safeHeaders = {};
    for (const h of details.requestHeaders || []) {
      const name = h.name.toLowerCase();
      if (["accept", "content-type", "x-requested-with", "authorization"].includes(name)) {
        safeHeaders[h.name] = h.value || "";
      }
    }
    existing.headers = safeHeaders;
  },
  { urls: ["<all_urls>"] },
  ["requestHeaders"]
);

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    if (msg.type === "USAPI_PAGE_API_SAMPLE" && sender.tab?.id >= 0) {
      const state = getTabState(sender.tab.id);
      if (!state.recording || !shouldCapture(msg.url)) return;
      const sig = endpointSignature(msg.method || "GET", msg.url);
      const existing = state.calls.get(sig);
      if (existing) {
        existing.sample_status = msg.status;
        existing.sample_response = msg.sample;
      }
      return;
    }

    if (msg.type === "USAPI_GET_STATUS") {
      const state = getTabState(msg.tabId);
      sendResponse({
        recording: state.recording,
        apiCount: state.calls.size,
        apis: Array.from(state.calls.values()),
      });
      return;
    }

    if (msg.type === "USAPI_START_RECORDING") {
      const state = getTabState(msg.tabId);
      state.recording = true;
      state.domain = msg.domain || "";
      try {
        await chrome.tabs.sendMessage(msg.tabId, { type: "USAPI_INJECT_HOOK" });
      } catch {
        // Content script may not be ready on restricted pages
      }
      sendResponse({ ok: true, recording: true });
      return;
    }

    if (msg.type === "USAPI_STOP_RECORDING") {
      const state = getTabState(msg.tabId);
      state.recording = false;
      sendResponse({ ok: true, recording: false, apiCount: state.calls.size });
      return;
    }

    if (msg.type === "USAPI_CLEAR_RECORDING") {
      const state = getTabState(msg.tabId);
      state.calls.clear();
      sendResponse({ ok: true, apiCount: 0 });
      return;
    }

    if (msg.type === "USAPI_BUILD_PACKAGE") {
      const tab = await chrome.tabs.get(msg.tabId);
      const parsed = new URL(tab.url);
      const cookies = await chrome.cookies.getAll({ url: tab.url });
      let domSnapshot = {
        local_storage: {},
        session_storage: {},
        user_agent: navigator.userAgent,
        semantic_map: { title: tab.title || "", url: tab.url, element_count: 0, elements: [] },
      };
      try {
        domSnapshot = await chrome.tabs.sendMessage(msg.tabId, { type: "USAPI_EXTRACT_PAGE" });
      } catch {
        // Fallback if content script unavailable
      }

      const state = getTabState(msg.tabId);
      const payload = {
        website: {
          name: tab.title || parsed.hostname,
          base_url: `${parsed.protocol}//${parsed.host}`,
          domain: parsed.hostname,
        },
        session: {
          label: "chrome-extension",
          auth_method: "extension_import",
          user_agent: domSnapshot.user_agent,
          cookies: cookies.map((c) => ({
            name: c.name,
            value: c.value,
            domain: c.domain,
            path: c.path,
            httpOnly: c.httpOnly,
            secure: c.secure,
            sameSite: c.sameSite === "no_restriction" ? "None" : c.sameSite === "strict" ? "Strict" : "Lax",
            expires: c.expirationDate || null,
          })),
          local_storage: domSnapshot.local_storage || {},
          session_storage: domSnapshot.session_storage || {},
        },
        discovered_apis: Array.from(state.calls.values()),
        semantic_map: domSnapshot.semantic_map,
        page_snapshot: domSnapshot.page_snapshot || {},
      };
      sendResponse({ ok: true, payload });
    }
  })();
  return true;
});

// --- Live Verification Auto-Popup (Floating Single Window, Zero Reload) ---
let verifyWs = null;
let activePopupWindowId = null;
let activePopupToken = null;
let reconnectTimer = null;

async function getUsapiBaseUrl() {
  try {
    const data = await chrome.storage.local.get(["usapiUrl"]);
    const raw = (data && data.usapiUrl) ? String(data.usapiUrl).trim() : "";
    return (raw || "http://localhost:8000").replace(/\/+$/, "");
  } catch {
    return "http://localhost:8000";
  }
}

async function openOrFocusVerifyPopup(token) {
  if (!token) return;
  const baseUrl = await getUsapiBaseUrl();
  const verifyUrl = `${baseUrl}/verify/${token}`;

  if (activePopupWindowId !== null) {
    try {
      const win = await chrome.windows.get(activePopupWindowId, { populate: true });
      if (win) {
        if (activePopupToken !== token && win.tabs && win.tabs[0]?.id) {
          await chrome.tabs.update(win.tabs[0].id, { url: verifyUrl });
        }
        activePopupToken = token;
        await chrome.windows.update(activePopupWindowId, { focused: true });
        return;
      }
    } catch {
      activePopupWindowId = null;
      activePopupToken = null;
    }
  }

  try {
    const win = await chrome.windows.create({
      url: verifyUrl,
      type: "popup",
      width: 1320,
      height: 920,
      focused: true,
    });
    activePopupWindowId = win?.id ?? null;
    activePopupToken = token;
  } catch {
    // Ignore window creation errors if browser has no active display
  }
}

async function closeVerifyPopupIfMatches(token) {
  if (activePopupWindowId === null) return;
  if (token && activePopupToken && token !== activePopupToken) return;
  const winId = activePopupWindowId;
  activePopupWindowId = null;
  activePopupToken = null;
  try {
    await chrome.windows.remove(winId);
  } catch {
    // Already closed by user
  }
}

async function ensureVerifyEventSocket() {
  if (verifyWs && (verifyWs.readyState === WebSocket.OPEN || verifyWs.readyState === WebSocket.CONNECTING)) {
    return;
  }
  const baseUrl = await getUsapiBaseUrl();
  // Quietly verify backend is online before opening WebSocket to avoid red error spam when USAPI is stopped.
  try {
    const health = await fetch(`${baseUrl}/health`, { signal: AbortSignal.timeout(1500) });
    if (!health.ok) return;
  } catch {
    return;
  }

  const wsUrl = baseUrl.replace(/^http:/i, "ws:").replace(/^https:/i, "wss:") + "/v1/verifications/events";
  try {
    const ws = new WebSocket(wsUrl);
    verifyWs = ws;

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "verification_required" && msg.token) {
          openOrFocusVerifyPopup(msg.token);
        } else if (msg.type === "verification_completed") {
          closeVerifyPopupIfMatches(msg.token);
        }
      } catch {
        // ignore malformed frames
      }
    };

    ws.onclose = () => {
      if (verifyWs === ws) verifyWs = null;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(ensureVerifyEventSocket, 5000);
    };

    ws.onerror = () => {
      try {
        ws.close();
      } catch {
        // ignore
      }
    };
  } catch {
    // Retry on next alarm tick
  }
}

chrome.windows.onRemoved.addListener((windowId) => {
  if (windowId === activePopupWindowId) {
    activePopupWindowId = null;
    activePopupToken = null;
  }
});

chrome.alarms.create("usapi-verify-keepalive", { periodInMinutes: 0.4 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "usapi-verify-keepalive") {
    ensureVerifyEventSocket();
  }
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && changes.usapiUrl) {
    if (verifyWs) {
      try {
        verifyWs.close();
      } catch {
        // ignore
      }
      verifyWs = null;
    }
    ensureVerifyEventSocket();
  }
});

chrome.runtime.onInstalled.addListener(() => ensureVerifyEventSocket());
chrome.runtime.onStartup.addListener(() => ensureVerifyEventSocket());
ensureVerifyEventSocket();
